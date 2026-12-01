from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from protopath import (
    NegativeIndexError,
    NodeBudgetError,
    NonPlainDataError,
    PathDepthError,
    PathSyntaxError,
    Policy,
    Transaction,
    TransactionCommitError,
    UnsafePathError,
    canonical_digest,
    parse_path,
)
from protopath.merge_plan import apply_batch, ensure_plain_data
from protopath.path_lexer import PathLexer

FIXTURE_DIR = os.path.join(ROOT, "fixtures", "protopath")


def fixture(name):
    with open(os.path.join(FIXTURE_DIR, name), "r", encoding="utf-8") as handle:
        return json.load(handle)


def run_transaction(base, operations, policy=None):
    transaction = Transaction(copy.deepcopy(base), policy=policy)
    report = transaction.run(operations)
    return report, transaction


class LexerTests(unittest.TestCase):
    def test_dotted_and_bracket_paths_normalize(self):
        parsed = parse_path('users[0]["profile"].theme')
        self.assertEqual(parsed.canonical(), "users[0].profile.theme")
        self.assertEqual(
            [segment.key for segment in parsed.segments[:2]], ["users", "0"]
        )

    def test_hex_escape_is_decoded_before_danger_check(self):
        hex_path = 'a["' + chr(92) + 'x5f' + chr(92) + 'x5fproto' + chr(92) + 'x5f' + chr(92) + 'x5f"]'
        with self.assertRaises(UnsafePathError) as caught:
            parse_path(hex_path)
        self.assertEqual(caught.exception.segment, "__proto__")

    def test_unicode_escape_is_decoded_before_danger_check(self):
        unicode_path = 'a["' + chr(92) + 'u005f' + chr(92) + 'u005fproto' + chr(92) + 'u005f' + chr(92) + 'u005f"]'
        with self.assertRaises(UnsafePathError):
            parse_path(unicode_path)

    def test_dangerous_segments_are_rejected_at_any_depth(self):
        for path in (
            "__proto__.admin",
            'users["__proto__"].admin',
            "constructor.prototype.polluted",
            'users[0]["constructor"]["prototype"]',
            "a.prototype.b",
        ):
            with self.subTest(path=path):
                with self.assertRaises(UnsafePathError):
                    parse_path(path)

    def test_negative_index_is_syntactically_rejected(self):
        with self.assertRaises(NegativeIndexError):
            parse_path("items[-2]")

    def test_syntax_errors(self):
        for path in ("", "a..b", "a.", ".a", "a[0", "a[\"k]", "a[]"):
            with self.subTest(path=path):
                with self.assertRaises(PathSyntaxError):
                    PathLexer(path).parse()

    def test_depth_limit_is_enforced(self):
        with self.assertRaises(PathDepthError):
            parse_path("a.b.c.d", max_depth=3)


class MergeSemanticsTests(unittest.TestCase):
    def test_two_level_merge_preserves_siblings(self):
        base = {
            "outer": {"inner": {"keep": 1, "replace": 0}, "sibling": True}
        }
        operations = [
            {
                "op": "merge",
                "path": "outer.inner",
                "value": {"replace": 2, "added": 3},
            }
        ]
        report, transaction = run_transaction(base, operations)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(
            transaction.result_tree,
            {
                "outer": {
                    "inner": {"keep": 1, "replace": 2, "added": 3},
                    "sibling": True,
                }
            },
        )
        self.assertEqual(base["outer"]["inner"], {"keep": 1, "replace": 0})

    def test_array_index_write_within_budget(self):
        base = {"items": ["a"]}
        operations = [
            {"op": "set", "path": "items[2]", "value": "c"}
        ]
        report, transaction = run_transaction(base, operations)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(transaction.result_tree["items"], ["a", None, "c"])
        self.assertLessEqual(
            report["node_budget"]["new_nodes"],
            report["node_budget"]["new_limit"],
        )

    def test_array_replacement_then_merge_are_ordered(self):
        base = {"rows": [{"id": 1, "old": True}, {"id": 2}]}
        operations = [
            {
                "op": "set",
                "path": "rows",
                "value": [{"id": 1}, {"id": 2}, {"id": 3}],
            },
            {
                "op": "merge",
                "path": "rows",
                "value": [
                    {"fresh": True},
                    {"fresh": True},
                    {"fresh": True},
                ],
            },
        ]
        report, transaction = run_transaction(base, operations)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(
            transaction.result_tree["rows"],
            [
                {"id": 1, "fresh": True},
                {"id": 2, "fresh": True},
                {"id": 3, "fresh": True},
            ],
        )
        self.assertNotIn("old", transaction.result_tree["rows"][0])

    def test_array_holes_are_allowed_but_metered(self):
        batch = fixture("array_holes.json")
        report, transaction = run_transaction(
            {}, batch, Policy(new_node_budget=20)
        )
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(
            transaction.result_tree["slots"],
            [None, None, {"filled": True}, None, "tail"],
        )

    def test_hole_budget_rejection_changes_nothing(self):
        base = {"slots": []}
        before = canonical_digest(base)
        report, _ = run_transaction(
            base, fixture("array_holes.json"), Policy(new_node_budget=2)
        )
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(report["before_digest"], before)
        self.assertIsNone(report["after_digest"])
        self.assertEqual(base, {"slots": []})

    def test_string_containing_dangerous_token_is_not_rejected(self):
        base = {"notes": []}
        operations = [
            {
                "op": "set",
                "path": "notes[0]",
                "value": "__proto__ constructor.prototype prototype",
            }
        ]
        report, transaction = run_transaction(base, operations)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(
            transaction.result_tree["notes"][0],
            "__proto__ constructor.prototype prototype",
        )

    def test_delete_cannot_cancel_an_earlier_dangerous_write(self):
        operations = [
            {"op": "set", "path": "__proto__.admin", "value": True},
            {"op": "delete", "path": "__proto__"},
        ]
        report, transaction = run_transaction({}, operations)
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(
            report["rejected_segment"]["reason"], "__proto__"
        )
        self.assertFalse(transaction.committed)

    def test_delete_missing_path_is_noop(self):
        base = {"keep": 1}
        report, transaction = run_transaction(
            base, [{"op": "delete", "path": "missing.child"}]
        )
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(transaction.result_tree, base)

    def test_parsed_and_new_budgets_are_separate(self):
        large_payload = {"leaf": list(range(20))}
        ensure_plain_data(large_payload)
        with self.assertRaises(NodeBudgetError):
            apply_batch(
                {},
                [
                    {
                        "op": "set",
                        "path": "payload",
                        "value": large_payload,
                    }
                ],
                Policy(new_node_budget=3),
            )

    def test_parsed_budget_rejects_large_payload_even_with_new_headroom(self):
        payload = {"leaf": list(range(10))}
        with self.assertRaises(NodeBudgetError):
            apply_batch(
                {},
                [
                    {
                        "op": "set",
                        "path": "payload",
                        "value": payload,
                    }
                ],
                Policy(parsed_node_budget=3, new_node_budget=100),
            )

    def test_digest_is_stable_for_unicode_and_key_order(self):
        first = canonical_digest({"b": 1, "a": "键"})
        second = canonical_digest({"a": "键", "b": 1})
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_non_plain_payload_is_rejected(self):
        class ExpressionLike:
            pass

        with self.assertRaises(NonPlainDataError):
            ensure_plain_data({"evil": ExpressionLike()})
        with self.assertRaises(NonPlainDataError):
            ensure_plain_data({"evil": lambda: 1})

    def test_type_conflict_is_rejected_without_partial_write(self):
        base = {"leaf": 1}
        before = canonical_digest(base)
        report, _ = run_transaction(
            base, [{"op": "set", "path": "leaf.child", "value": 2}]
        )
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(report["error"]["type"], "ContainerTypeError")
        self.assertEqual(canonical_digest(base), before)

    def test_bracket_index_on_object_is_type_conflict(self):
        report, _ = run_transaction(
            {"o": {}}, [{"op": "set", "path": "o[0]", "value": 1}]
        )
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(report["error"]["type"], "ContainerTypeError")

    def test_normalized_paths_deduplicate_keep_first_seen_order(self):
        operations = [
            {"op": "set", "path": 'b["k"]', "value": 1},
            {"op": "set", "path": "b.k", "value": 2},
            {"op": "set", "path": "a[0]", "value": 3},
        ]
        report, transaction = run_transaction({}, operations)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(report["normalized_paths"], ["b.k", "a[0]"])
        self.assertEqual(
            transaction.result_tree, {"b": {"k": 2}, "a": [3]}
        )


class AtomicityTests(unittest.TestCase):
    def test_unsafe_users_path_blocks_legal_predecessor(self):
        base = fixture("object.json")
        snapshot = copy.deepcopy(base)
        operations = [
            {"op": "set", "path": "flags.preflight", "value": True},
            {
                "op": "set",
                "path": 'users[0]["__proto__"].admin',
                "value": True,
            },
        ]
        report, transaction = run_transaction(base, operations)
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(
            report["rejected_segment"]["segment"], "__proto__"
        )
        self.assertEqual(canonical_digest(base), canonical_digest(snapshot))
        self.assertEqual(base, snapshot)
        self.assertIsNone(transaction.result_tree)

    def test_fixture_escaped_hex_key_is_rejected_and_bytes_unchanged(self):
        base_path = os.path.join(FIXTURE_DIR, "object.json")
        with open(base_path, "rb") as handle:
            before_bytes = handle.read()
        base = json.loads(before_bytes.decode("utf-8"))
        snapshot = copy.deepcopy(base)
        report, _ = run_transaction(base, fixture("escaped_key.json"))
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(
            report["rejected_segment"]["segment"], "__proto__"
        )
        self.assertEqual(base, snapshot)
        with open(base_path, "rb") as handle:
            self.assertEqual(handle.read(), before_bytes)

    def test_chain_negative_and_depth_batches_reject_wholly(self):
        base = fixture("object.json")
        cases = (
            ("constructor_chain.json", UnsafePathError),
            ("negative_index.json", NegativeIndexError),
            ("over_depth.json", PathDepthError),
        )
        for batch_name, error_type in cases:
            with self.subTest(batch=batch_name):
                snapshot = copy.deepcopy(base)
                report, _ = run_transaction(
                    base, fixture(batch_name), Policy(max_path_depth=8)
                )
                self.assertEqual(report["status"], "rejected")
                self.assertEqual(
                    report["error"]["type"], error_type.__name__
                )
                self.assertEqual(base, snapshot)

    def test_shared_alias_is_not_mutated_on_rejection(self):
        base = fixture("alias_object.json")
        operations = fixture("alias_mutation.json") + [
            {"op": "set", "path": "__proto__.x", "value": 1}
        ]
        snapshot_bytes = json.dumps(base, sort_keys=True).encode("utf-8")
        report, _ = run_transaction(base, operations)
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(
            json.dumps(base, sort_keys=True).encode("utf-8"), snapshot_bytes
        )
        self.assertEqual(base["a"]["kind"], "shared")
        self.assertEqual(base["a"], base["b"]["mirror"])

    def test_accepted_alias_batch_preserves_alias_inside_published_tree(self):
        shared = {"kind": "shared", "value": 1}
        base = {"a": shared, "b": {"mirror": shared}, "untouched": True}
        report, transaction = run_transaction(
            base, [{"op": "set", "path": "untouched", "value": "still-true"}]
        )
        self.assertEqual(report["status"], "accepted")
        self.assertIs(
            transaction.result_tree["a"],
            transaction.result_tree["b"]["mirror"],
        )
        self.assertEqual(base["a"], transaction.result_tree["a"])

    def test_commit_exception_never_publishes_partial_tree(self):
        base = {"safe": 1}

        def failing_committer(_tree):
            raise RuntimeError("injected publish failure")

        transaction = Transaction(copy.deepcopy(base), committer=failing_committer)
        with self.assertRaises(TransactionCommitError):
            transaction.run(
                [{"op": "set", "path": "safe", "value": 2}]
            )
        self.assertFalse(transaction.committed)
        self.assertIsNone(transaction.result_tree)
        self.assertEqual(base, {"safe": 1})

    def test_accepted_batch_preserves_unchanged_node_identity(self):
        base = {"keep": {"nested": [1, 2, 3]}, "replace": 0}
        source_snapshot = copy.deepcopy(base)
        report, transaction = run_transaction(
            base, [{"op": "set", "path": "replace", "value": 1}]
        )
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(
            transaction.result_tree["keep"], {"nested": [1, 2, 3]}
        )
        self.assertEqual(base, source_snapshot)
        self.assertEqual(transaction.result_tree["replace"], 1)


class FixtureAndCliTests(unittest.TestCase):
    REQUIRED = (
        "object.json",
        "ordinary_merge.json",
        "escaped_key.json",
        "array_holes.json",
        "alias_object.json",
        "alias_mutation.json",
        "constructor_chain.json",
        "negative_index.json",
        "over_depth.json",
        "policy_limits.json",
        "fixture_manifest.json",
    )

    def setUp(self):
        missing = [
            name
            for name in self.REQUIRED
            if not os.path.exists(os.path.join(FIXTURE_DIR, name))
        ]
        if missing:
            self.skipTest(
                "run python3 tools/build_protopath_fixtures.py --dest fixtures/protopath"
            )

    def test_fixture_builder_is_idempotent(self):
        before = {}
        for name in os.listdir(FIXTURE_DIR):
            with open(os.path.join(FIXTURE_DIR, name), "rb") as handle:
                before[name] = handle.read()
        result = subprocess.run(
            [
                sys.executable,
                "tools/build_protopath_fixtures.py",
                "--dest",
                FIXTURE_DIR,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        after = {}
        for name in os.listdir(FIXTURE_DIR):
            with open(os.path.join(FIXTURE_DIR, name), "rb") as handle:
                after[name] = handle.read()
        self.assertEqual(before, after)

    def test_ordinary_merge_cli_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            report_path = os.path.join(temporary, "ordinary_merge.json")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "protopath",
                    "apply",
                    "--batch",
                    os.path.join(FIXTURE_DIR, "ordinary_merge.json"),
                    "--base",
                    os.path.join(FIXTURE_DIR, "object.json"),
                    "--report",
                    report_path,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(report_path, encoding="utf-8") as handle:
                report = json.load(handle)
        self.assertEqual(report["status"], "accepted")
        for field_name in (
            "normalized_paths",
            "change_plan",
            "rejected_segment",
            "node_budget",
            "before_digest",
            "after_digest",
        ):
            self.assertIn(field_name, report)
        self.assertNotEqual(
            report["before_digest"], report["after_digest"]
        )
        self.assertEqual(
            report["node_budget"]["unit"], "json_value_nodes"
        )

    def test_escaped_key_cli_report_is_rejected_without_exit_failure(self):
        base_path = os.path.join(FIXTURE_DIR, "object.json")
        with open(base_path, "rb") as handle:
            base_bytes = handle.read()
        with tempfile.TemporaryDirectory() as temporary:
            report_path = os.path.join(temporary, "escaped_key.json")
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "protopath",
                    "apply",
                    "--batch",
                    os.path.join(FIXTURE_DIR, "escaped_key.json"),
                    "--base",
                    base_path,
                    "--report",
                    report_path,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with open(report_path, encoding="utf-8") as handle:
                report = json.load(handle)
        self.assertEqual(report["status"], "rejected")
        self.assertEqual(report["change_plan"], [])
        self.assertEqual(
            report["rejected_segment"]["segment"], "__proto__"
        )
        self.assertIsNone(report["after_digest"])
        with open(base_path, "rb") as handle:
            self.assertEqual(handle.read(), base_bytes)

    def test_fail_on_reject_flag_returns_nonzero(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "protopath",
                "apply",
                "--batch",
                os.path.join(FIXTURE_DIR, "escaped_key.json"),
                "--base",
                os.path.join(FIXTURE_DIR, "object.json"),
                "--report",
                os.path.join(tempfile.gettempdir(), "protopath-reject.json"),
                "--fail-on-reject",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)

    def test_bad_batch_path_returns_nonzero(self):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "protopath",
                "apply",
                "--batch",
                os.path.join(FIXTURE_DIR, "does-not-exist.json"),
                "--base",
                os.path.join(FIXTURE_DIR, "object.json"),
                "--report",
                os.path.join(tempfile.gettempdir(), "protopath-missing.json"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
