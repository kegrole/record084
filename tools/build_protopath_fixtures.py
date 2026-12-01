#!/usr/bin/env python3
"""Build deterministic local fixtures for the protopath regression suite.

Run from the repository root:

    python3 tools/build_protopath_fixtures.py --dest fixtures/protopath

The script only uses the Python standard library and is idempotent: running it
twice produces byte-identical files.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from protopath.transaction import canonical_digest  # noqa: E402


def write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False, sort_keys=True)
        handle.write("\n")


def base_object():
    return {
        "name": "protopath-demo",
        "users": [
            {"id": 1, "role": "member", "profile": {"theme": "dark"}},
            {"id": 2, "role": "member"},
        ],
        "flags": {"beta": False},
        "safe_labels": ["alpha", "beta"],
    }


def alias_object():
    shared = {"kind": "shared", "value": 1}
    return {"a": shared, "b": {"mirror": shared}, "untouched": True}


def ordinary_batch():
    return [
        {
            "op": "merge",
            "path": "flags",
            "value": {"beta": True, "rollout": "stable"},
        },
        {
            "op": "set",
            "path": "users[0].profile.language",
            "value": "zh-CN",
        },
        {
            "op": "merge",
            "path": "users",
            "value": [
                {"role": "admin"},
                {"profile": {"team": "platform"}},
                {"id": 3, "role": "viewer"},
            ],
        },
        {
            "op": "set",
            "path": "safe_labels[2]",
            "value": "gamma",
        },
        {
            "op": "set",
            "path": "safe_note",
            "value": "the token __proto__ is harmless inside a string value",
        },
    ]


def escaped_batch():
    return [
        {
            "op": "set",
            "path": "flags.preflight",
            "value": "legal-write-before-danger",
        },
        {
            "op": "set",
            "path": "users[0][\"\\x5f\\x5fproto\\x5f\\x5f\"].admin",
            "value": True,
        },
    ]


def array_hole_batch():
    return [
        {"op": "set", "path": "slots[2]", "value": {"filled": True}},
        {"op": "set", "path": "slots[4]", "value": "tail"},
    ]


def alias_batch():
    return [
        {"op": "set", "path": "a.kind", "value": "changed"},
        {"op": "set", "path": "b.mirror.value", "value": 42},
    ]


def chain_batch():
    return [
        {
            "op": "set",
            "path": 'users[0]["constructor"]["prototype"].polluted',
            "value": True,
        }
    ]


def negative_index_batch():
    return [{"op": "set", "path": "users[-1].role", "value": "owner"}]


def deep_batch(limit):
    segments = ["level0"] + [f"level{index}" for index in range(1, limit + 2)]
    return [{"op": "set", "path": ".".join(segments), "value": "too-deep"}]


def build(dest):
    base = base_object()
    policy = {
        "max_path_depth": 8,
        "parsed_node_budget": 200,
        "new_node_budget": 80,
        "max_array_index": 32,
    }
    documents = {
        "object.json": base,
        "alias_object.json": alias_object(),
        "policy_limits.json": policy,
        "ordinary_merge.json": ordinary_batch(),
        "escaped_key.json": escaped_batch(),
        "array_holes.json": array_hole_batch(),
        "alias_mutation.json": alias_batch(),
        "constructor_chain.json": chain_batch(),
        "negative_index.json": negative_index_batch(),
        "over_depth.json": deep_batch(policy["max_path_depth"]),
    }
    for name, payload in documents.items():
        write_json(os.path.join(dest, name), payload)
    metadata = {
        "base_digest": canonical_digest(base),
        "files": sorted(documents),
        "encoding": "utf-8",
        "json_digest": "sha256 of json.dumps(sort_keys=True, separators=(',', ':'))",
    }
    write_json(os.path.join(dest, "fixture_manifest.json"), metadata)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, help="destination fixture directory")
    args = parser.parse_args(argv)
    build(os.path.abspath(args.dest))
    print(f"wrote fixtures to {args.dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
