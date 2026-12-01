"""Command line entry point: ``python3 -m protopath apply``."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

from .errors import ProtopathError
from .merge_plan import Policy
from .transaction import Transaction


def _load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_write_json(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".protopath-", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _build_policy(args):
    if not args.policy:
        return Policy()
    raw_policy = _load_json(args.policy)
    if type(raw_policy) is not dict:
        raise ProtopathError("policy file must contain a JSON object")
    return Policy(
        max_path_depth=int(raw_policy.get("max_path_depth", Policy.max_path_depth)),
        parsed_node_budget=int(
            raw_policy.get("parsed_node_budget", Policy.parsed_node_budget)
        ),
        new_node_budget=int(
            raw_policy.get("new_node_budget", Policy.new_node_budget)
        ),
        max_array_index=int(
            raw_policy.get("max_array_index", Policy.max_array_index)
        ),
    )


def _apply(args):
    base = _load_json(args.base)
    batch_document = _load_json(args.batch)
    if type(batch_document) is dict and "operations" in batch_document:
        operations = batch_document["operations"]
    else:
        operations = batch_document
    policy = _build_policy(args)
    transaction = Transaction(base, policy=policy)
    report = transaction.run(operations)
    _atomic_write_json(args.report, report)
    print(
        f"{report['status']}: {args.report} "
        f"(parsed={report['node_budget']['parsed_nodes']}, "
        f"new={report['node_budget']['new_nodes']})"
    )
    if report["status"] == "rejected" and args.fail_on_reject:
        return 2
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python3 -m protopath",
        description="Prototype-pollution-safe deep object merge tool",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    apply_parser = subparsers.add_parser("apply", help="apply a JSON operation batch")
    apply_parser.add_argument("--batch", required=True, help="JSON batch file")
    apply_parser.add_argument("--base", required=True, help="JSON base tree file")
    apply_parser.add_argument("--report", required=True, help="output report path")
    apply_parser.add_argument("--policy", help="optional JSON policy limits file")
    apply_parser.add_argument(
        "--fail-on-reject",
        action="store_true",
        help="return exit code 2 when the batch is policy-rejected",
    )
    apply_parser.set_defaults(func=_apply)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, json.JSONDecodeError, ProtopathError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
