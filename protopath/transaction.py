"""Atomic transaction boundary for validated deep-merge batches."""

from __future__ import annotations

import copy
import hashlib
import json

from .errors import ProtopathError, TransactionCommitError
from .merge_plan import Policy, _Planner, ensure_plain_data


def canonical_digest(node):
    """SHA-256 over canonical, key-sorted JSON bytes."""
    encoded = json.dumps(
        node,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def default_committer(tree):
    return tree


class Transaction:
    def __init__(self, base, policy=None, committer=default_committer):
        ensure_plain_data(base)
        self.base = base
        self.policy = policy or Policy()
        self.committer = committer
        self.result_tree = None
        self.committed = False

    def run(self, operations):
        before_digest = canonical_digest(self.base)
        planner = _Planner(self.base, self.policy)
        try:
            planned = planner.plan(copy.deepcopy(operations))
        except ProtopathError as error:
            self.result_tree = None
            self.committed = False
            return self._rejected_report(error, planner, before_digest)

        after_digest = canonical_digest(planned.tree)
        try:
            published = self.committer(planned.tree)
        except Exception as error:  # publish failure must never leak the tree
            self.result_tree = None
            self.committed = False
            raise TransactionCommitError(
                f"commit callback failed before publication: {error}"
            ) from error

        self.result_tree = published if published is not None else planned.tree
        self.committed = True
        return {
            "status": "accepted",
            "normalized_paths": planned.normalized_paths,
            "change_plan": [change.as_report() for change in planned.change_plan],
            "rejected_segment": None,
            "error": None,
            "node_budget": planned.budget.as_report(),
            "before_digest": before_digest,
            "after_digest": after_digest,
        }

    def _rejected_report(self, error, planner, before_digest):
        rejected_segment = None
        segment = getattr(error, "segment", None)
        if segment is not None:
            rejected_segment = {
                "path": getattr(error, "raw_path", None),
                "segment": segment,
                "segment_index": getattr(error, "segment_index", None),
                "reason": getattr(error, "reason", None),
            }
        return {
            "status": "rejected",
            "normalized_paths": list(planner.normalized_paths),
            "change_plan": [],
            "rejected_segment": rejected_segment,
            "error": {
                "type": type(error).__name__,
                "message": str(error),
            },
            "node_budget": planner.budget.as_report(),
            "before_digest": before_digest,
            "after_digest": None,
        }
