# protopath

Python 3.11+ standard-library prototype-pollution guard for deep object merge
and path-write batches. The same normalized path tree is used by `set`,
`merge` and `delete`; quoted escape sequences are restored before dangerous
segment inspection, so encoding cannot hide `__proto__` or `prototype`.

## Threat model

Untrusted configuration can contain dotted and bracket-quoted paths whose
segments target object prototype machinery. The library treats every batch as
untrusted data and applies these rules:

- `__proto__` is forbidden at every depth, including hex/unicode escaped forms.
- `prototype` is forbidden at every depth.
- A `constructor` segment immediately followed by `prototype` is forbidden as a
  `constructor.prototype` chain.
- Negative array indices are lexically rejected; bracket indices must be plain
  non-negative integers.
- Only plain JSON data nodes (`dict`, `list`, `str`, `int`, `float`, `bool`,
  `null`) are accepted. Callables, custom classes and non-finite floats never
  enter a merge; no expression is evaluated.
- String values that merely contain tokens such as `__proto__` are harmless and
  are never blocked. Only path segments are inspected.

## Pipeline and atomicity

1. `protopath/path_lexer.py` tokenizes each path independently, decodes quoted
   escapes (`\xHH`, `\uHHHH`, `\u{...}` and common short escapes), then runs
   dangerous-segment and depth checks on the decoded segments.
2. All operations in a batch are validated before any effect is published. A
   dangerous write fails the batch even if a later `delete` targets the same
   path; validation has no "undo" phase because nothing has been published.
3. `protopath/merge_plan.py` executes the validated order on a detached deep
   copy. Array replacement and subsequent element merge happen in explicit
   operation order, and the final diff is computed entirely on the copy.
4. `protopath/transaction.py` only hands the planned tree to the committer
   after the complete plan succeeds. A committer exception raises
   `TransactionCommitError` and never publishes a partial tree.

Source input is never mutated. Rejected batches leave the original tree and any
shared references byte-for-byte unchanged. In-memory aliases inside an accepted
tree are preserved structurally by the memoized copy; JSON files cannot encode
object aliases after deserialization.

## Budgets and units

Budgets count JSON value nodes, where one node is one object, array or scalar
value. Object keys and path segments are not counted as nodes.

- `parsed_nodes`: nodes visited while validating payloads and descending paths.
- `new_nodes`: nodes created in the working copy, including auto-vivified
  containers and explicit `null` holes used to reach a sparse array index.
- The two limits are independent. Exceeding either one rejects the batch.
- Default policy: depth 32, parsed limit 5000, new limit 2000, maximum array
  index 10000. Fixture policy limits are smaller to make boundary tests
  deterministic.

## Report fields

Every run writes a JSON report containing:

- `status`: `accepted` or `rejected`.
- `normalized_paths`: first-seen canonical paths from the whole batch.
- `change_plan`: ordered per-operation effects (`node_created`,
  `node_replaced`, `removed`, `noop`); empty on rejection.
- `rejected_segment`: decoded dangerous segment metadata, or `null`.
- `node_budget`: node counts, limits, unit and within-budget booleans.
- `before_digest`: SHA-256 of canonical JSON for the source tree.
- `after_digest`: SHA-256 of canonical JSON for the planned tree, or `null` on
  rejection. Canonical JSON uses sorted keys and compact separators.

## CLI

```sh
python3 tools/build_protopath_fixtures.py --dest fixtures/protopath
python3 -m unittest tests.test_protopath -v
python3 -m protopath apply \
  --batch fixtures/protopath/ordinary_merge.json \
  --base fixtures/protopath/object.json 
  --report out/protopath/ordinary_merge.json
python3 -m protopath apply \
  --batch fixtures/protopath/escaped_key.json \
  --base fixtures/protopath/object.json \
  --report out/protopath/escaped_key.json
```

A policy-rejected batch still produces a report and exits `0` by default; add
`--fail-on-reject` to exit `2`. Malformed inputs, missing files and commit
failures exit non-zero. An optional `--policy` JSON file overrides the default
depth, budget and array-index limits.

## Assumptions and uncovered boundaries

- The model covers JSON-compatible trees only; it does not secure arbitrary
  Python objects, descriptors, metaclasses or native extension types.
- Path grammar is intentionally strict: identifiers use JavaScript-like
  `[A-Za-z_$][A-Za-z0-9_$]*`, bracket keys must quote strings or use integer
  indices, and whitespace inside paths is rejected.
- Sparse arrays use explicit JSON `null` holes; native JavaScript `undefined`
  holes have no JSON representation.
- Digests establish byte-level deterministic equivalence for tested trees but
  are not an authenticated integrity mechanism (no HMAC or signature).
- The library does not provide concurrency control, filesystem ACLs, schema
  validation of business semantics, or protection against denial of service
  from enormous but within-budget inputs beyond the configured limits.
- Deserialized JSON cannot preserve object identity aliases; alias guarantees
  apply to in-memory trees before serialization.
- `set` overwrites type mismatches at the terminal path, while descending
  through a scalar is rejected; there is no implicit string/number coercion.
