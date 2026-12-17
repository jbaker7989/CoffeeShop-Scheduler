# SDD — BUG-114: traceability gate ignores the manager UI's frontend tests

Feature: [F6](../FEATURES.md) (CI gates) · acceptance **F6.ac7** · Backlog: BUG-114.

## Problem

`scripts/ci/check_spec_traceability.py` collects `spec: F<id>.ac<n>` tags only from
`coffee-scheduler/test/test_*.py`. The manager UI's behavioral tests live in the sibling project at
`coffee_shop/test/*.test.mts` and carry standalone spec tags (for example F31.ac8–ac14 in
`coffee_shop/test/filters.test.mts`). The gate therefore reported those ACs as uncovered once their story was
Done, never checked frontend tags for dangling AC ids, and never required a changed frontend test to carry a tag.

## Contract

- **F6.ac7** — Traceability counts and validates tagged tests in both scheduler Python tests and sibling
  `coffee_shop/test/*.test.mts`, and rejects changed untagged frontend tests.

Details:

1. Frontend test files are exactly the direct children `coffee_shop/test/*.test.mts` of the scheduler's sibling
   `coffee_shop` project — the same set `npm test` runs (`node --test "test/*.test.mts"`). Helpers
   (`test/*.mts` without `.test`), nested directories, app sources and other sibling projects are excluded.
2. Frontend tags count toward Done-story coverage (rule 3) and are checked for dangling AC ids (rule 1).
3. Rule 2 also applies to frontend test files changed relative to `--base` (or the working tree when `--base`
   is omitted). Changed paths come from the existing `changed_files()` helper called a second time with the
   frontend project as its root, so the helper's project scoping is unchanged for its other callers.
4. Paths are normalized relative to the scheduler project, matching the existing Python keys
   (`test/test_x.py`); frontend files appear as `../coffee_shop/test/<name>.test.mts` in gate messages.
5. A checkout without a sibling `coffee_shop/test` directory behaves exactly as before. Python collection,
   `known_gaps.txt` handling and messages are unchanged.

## Tests

`test/test_bug114_frontend_traceability.py` builds a disposable git repository with the real nested layout
(`coffee-scheduler/` beside `coffee_shop/`) and runs the copied gate:

| Case | Expectation |
| --- | --- |
| Done AC tagged only by a frontend test | gate passes |
| Frontend tag naming an undefined AC | `dangling spec tag` failure |
| Changed untagged frontend test (`--base` and working tree) | `untagged test file: ../coffee_shop/test/…` failure |
| Tags/untagged files in helpers, nested dirs, app sources and other siblings | neither counted nor flagged |
| Python-only behavior and a checkout with no `coffee_shop` | unchanged |
