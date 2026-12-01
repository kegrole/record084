"""Batch validation and copy-on-write merge planning.

Every operation is planned against a detached deep copy. A batch only becomes
visible once the whole plan succeeds, so budget, depth, index and plain-data
failures never publish a partial tree.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .errors import ContainerTypeError, NodeBudgetError, NonPlainDataError
from .path_lexer import ParsedPath, parse_path

WRITABLE_OPS = frozenset({"set", "merge"})
KNOWN_OPS = frozenset({"set", "merge", "delete"})


@dataclass(frozen=True)
class Policy:
    max_path_depth: int = 32
    parsed_node_budget: int = 5000
    new_node_budget: int = 2000
    max_array_index: int = 10_000


@dataclass
class NodeBudget:
    parsed_nodes: int = 0
    new_nodes: int = 0
    parsed_limit: int = 0
    new_limit: int = 0

    def charge_parsed(self, amount=1):
        self.parsed_nodes += amount
        if self.parsed_nodes > self.parsed_limit:
            raise NodeBudgetError(
                f"parsed node budget exceeded: {self.parsed_nodes} > {self.parsed_limit}"
            )

    def charge_new(self, amount=1):
        self.new_nodes += amount
        if self.new_nodes > self.new_limit:
            raise NodeBudgetError(
                f"new node budget exceeded: {self.new_nodes} > {self.new_limit}"
            )

    def as_report(self):
        return {
            "unit": "json_value_nodes",
            "parsed_nodes": self.parsed_nodes,
            "parsed_limit": self.parsed_limit,
            "new_nodes": self.new_nodes,
            "new_limit": self.new_limit,
            "parsed_within_budget": self.parsed_nodes <= self.parsed_limit,
            "new_within_budget": self.new_nodes <= self.new_limit,
        }


@dataclass
class PlannedChange:
    op: str
    path: str
    effects: list[dict] = field(default_factory=list)

    def as_report(self):
        return {"op": self.op, "path": self.path, "effects": list(self.effects)}


@dataclass
class PlanResult:
    tree: object
    normalized_paths: list[str]
    change_plan: list[PlannedChange]
    budget: NodeBudget


def ensure_plain_data(node, budget=None, *, location="value"):
    """Reject expressions, callables and other non-plain JSON data nodes."""
    if budget is not None:
        budget.charge_parsed()
    node_type = type(node)
    if node_type is dict:
        for key, child in node.items():
            if type(key) is not str:
                raise NonPlainDataError(
                    f"object keys must be strings at {location}"
                )
            ensure_plain_data(child, budget, location=f"{location}.{key}")
        return
    if node_type is list:
        for index, child in enumerate(node):
            ensure_plain_data(child, budget, location=f"{location}[{index}]")
        return
    if isinstance(node, bool) or node is None:
        return
    if node_type in (str, int):
        return
    if node_type is float:
        if not math.isfinite(node):
            raise NonPlainDataError(
                f"non-finite floats are not plain JSON data at {location}"
            )
        return
    raise NonPlainDataError(
        f"only plain JSON data nodes are allowed at {location}, got {node_type.__name__}"
    )


def _validate_operation(operation):
    if type(operation) is not dict:
        raise NonPlainDataError("each operation must be a plain JSON object")
    op = operation.get("op")
    if op not in KNOWN_OPS:
        raise NonPlainDataError(
            f"unknown op {op!r}; expected one of {sorted(KNOWN_OPS)}"
        )
    raw_path = operation.get("path")
    if type(raw_path) is not str or not raw_path:
        raise NonPlainDataError("operation path must be a non-empty string")
    if op in WRITABLE_OPS and "value" not in operation:
        raise NonPlainDataError(f"{op} operation requires a value")
    if op == "delete" and "value" in operation:
        raise NonPlainDataError("delete operation must not carry a value")


class _Planner:
    def __init__(self, base, policy):
        self.policy = policy
        self.budget = NodeBudget(
            parsed_limit=policy.parsed_node_budget,
            new_limit=policy.new_node_budget,
        )
        self.tree = self._deep_copy(base, {})
        self.normalized_paths = []
        self.seen_paths = set()
        self.change_plan = []

    def _deep_copy(self, node, memo):
        node_id = id(node)
        if node_id in memo:
            return memo[node_id]
        node_type = type(node)
        if node_type is dict:
            clone = {}
            memo[node_id] = clone
            clone.update(
                {key: self._deep_copy(child, memo) for key, child in node.items()}
            )
            return clone
        if node_type is list:
            clone = []
            memo[node_id] = clone
            clone.extend(self._deep_copy(child, memo) for child in node)
            return clone
        return node

    def plan(self, operations):
        if type(operations) is not list:
            raise NonPlainDataError("batch must be a list of operations")
        parsed_operations = []
        for operation in operations:
            _validate_operation(operation)
            parsed: ParsedPath = parse_path(
                operation["path"], max_depth=self.policy.max_path_depth
            )
            canonical = parsed.canonical()
            if canonical not in self.seen_paths:
                self.seen_paths.add(canonical)
                self.normalized_paths.append(canonical)
            if operation["op"] in WRITABLE_OPS:
                ensure_plain_data(operation["value"], self.budget)
            parsed_operations.append((operation, parsed))

        for operation, parsed in parsed_operations:
            change = PlannedChange(op=operation["op"], path=parsed.canonical())
            if operation["op"] == "set":
                self.tree = self._write(
                    self.tree,
                    parsed.segments,
                    0,
                    self._deep_copy(operation["value"], {}),
                    "set",
                    change,
                    "",
                )
            elif operation["op"] == "merge":
                self.tree = self._write(
                    self.tree,
                    parsed.segments,
                    0,
                    self._deep_copy(operation["value"], {}),
                    "merge",
                    change,
                    "",
                )
            else:
                self.tree = self._delete(
                    self.tree, parsed.segments, 0, change, ""
                )
            self.change_plan.append(change)

        return PlanResult(
            tree=self.tree,
            normalized_paths=list(self.normalized_paths),
            change_plan=self.change_plan,
            budget=self.budget,
        )

    @staticmethod
    def _segment_path(path, segment):
        if segment.is_index:
            return f"{path}[{segment.index}]"
        return f"{path}.{segment.key}" if path else segment.key

    def _count_attached(self, node):
        self.budget.charge_new()
        node_type = type(node)
        if node_type is dict:
            for child in node.values():
                self._count_attached(child)
        elif node_type is list:
            for child in node:
                self._count_attached(child)

    def _write(self, node, segments, index, incoming, mode, change, path):
        if index == len(segments):
            if mode == "set":
                return incoming
            return self._merge_nodes(node, incoming, change, path)
        segment = segments[index]
        child_path = self._segment_path(path, segment)
        self.budget.charge_parsed()
        if segment.is_index:
            node = self._require_container(node, list, segment, child_path)
            self._extend_list(node, segment.index, child_path)
            existed = segment.index < len(node) and node[segment.index] is not None
            child = node[segment.index] if segment.index < len(node) else None
            result = self._write(
                child, segments, index + 1, incoming, mode, change, child_path
            )
            node[segment.index] = result
            if index + 1 == len(segments):
                self._record_terminal(mode, change, child_path, existed, node, segment.index)
            return node
        node = self._require_container(node, dict, segment, child_path)
        existed = segment.key in node
        child = node[segment.key] if existed else None
        result = self._write(
            child, segments, index + 1, incoming, mode, change, child_path
        )
        node[segment.key] = result
        if index + 1 == len(segments):
            self._record_terminal(mode, change, child_path, existed, node, segment.key)
        return node

    def _record_terminal(self, mode, change, path, existed, parent, target):
        if mode == "set":
            effect = "node_replaced" if existed else "node_created"
            self._count_attached(parent[target])
            change.effects.append({"effect": effect, "path": path})
            return
        if not existed:
            self._count_attached(parent[target])
            change.effects.append({"effect": "node_created", "path": path})

    def _require_container(self, node, expected_type, segment, path):
        if node is None:
            self.budget.charge_new()
            return expected_type()
        if type(node) is expected_type:
            return node
        kind = "array" if expected_type is list else "object"
        raise ContainerTypeError(
            f"cannot descend into non-{kind} node at {path}"
        )

    def _extend_list(self, node, index, path):
        if index > self.policy.max_array_index:
            raise NodeBudgetError(
                f"array index {index} exceeds max_array_index {self.policy.max_array_index}"
            )
        while len(node) <= index:
            node.append(None)
            self.budget.charge_new()

    def _merge_nodes(self, existing, incoming, change, path):
        existing_type = type(existing)
        incoming_type = type(incoming)
        if existing_type is dict and incoming_type is dict:
            for key, child in incoming.items():
                child_path = f"{path}.{key}"
                if key not in existing:
                    existing[key] = child
                    self._count_attached(child)
                    change.effects.append(
                        {"effect": "node_created", "path": child_path}
                    )
                else:
                    existing[key] = self._merge_nodes(
                        existing[key], child, change, child_path
                    )
            return existing
        if existing_type is list and incoming_type is list:
            for index, child in enumerate(incoming):
                child_path = f"{path}[{index}]"
                while len(existing) <= index:
                    existing.append(None)
                    self.budget.charge_new()
                if existing[index] is None:
                    existing[index] = child
                    self._count_attached(child)
                    change.effects.append(
                        {"effect": "node_created", "path": child_path}
                    )
                else:
                    existing[index] = self._merge_nodes(
                        existing[index], child, change, child_path
                    )
            return existing
        self._count_attached(incoming)
        change.effects.append({"effect": "node_replaced", "path": path})
        return incoming

    def _delete(self, node, segments, index, change, path):
        segment = segments[index]
        child_path = self._segment_path(path, segment)
        self.budget.charge_parsed()
        if index == len(segments) - 1:
            if segment.is_index:
                if type(node) is not list or not (0 <= segment.index < len(node)):
                    change.effects.append({"effect": "noop", "path": change.path})
                    return node
                del node[segment.index]
            else:
                if type(node) is not dict or segment.key not in node:
                    change.effects.append({"effect": "noop", "path": change.path})
                    return node
                del node[segment.key]
            change.effects.append({"effect": "removed", "path": child_path})
            return node
        if segment.is_index:
            if type(node) is not list or not (0 <= segment.index < len(node)):
                change.effects.append({"effect": "noop", "path": change.path})
                return node
            node[segment.index] = self._delete(
                node[segment.index], segments, index + 1, change, child_path
            )
            return node
        if type(node) is not dict or segment.key not in node:
            change.effects.append({"effect": "noop", "path": change.path})
            return node
        node[segment.key] = self._delete(
            node[segment.key], segments, index + 1, change, child_path
        )
        return node


def apply_batch(base, operations, policy=None):
    if policy is None:
        policy = Policy()
    ensure_plain_data(base)
    planner = _Planner(base, policy)
    return planner.plan(operations)
