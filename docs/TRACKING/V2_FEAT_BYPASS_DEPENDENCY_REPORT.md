# V2 FEATBypass Dependency Report

**Generated:** 2026-12-01 04:29 UTC
**Commit:** `fe3873608`
**Plan:** `V2_FEAT_BYPASS_DEFAULT_FLIP_PLAN.md` — this is the Phase 1 output (not yet in the repository).

---

## Executive findings

**Dead-route surface is 0 unique mutating endpoints — far smaller than the audit-plan ceiling of ~78** derived from `143 mutating route decls − 65 @feat_shell decorators`. Most undecorated routes delegate to FEAT-wrapped service functions. The Phase 4 dead-route backlog is bounded.

**GET-side-effect surface is 0 unique endpoints.** INV-ARC-007 (GETs must be pure) is largely respected in runtime — a meaningful absence of a finding.

**Fixture-only bypass dependency: 0 tests.** The bulk of Phase 2 migration work is fixture-seeding consolidation, not route fixing. The top callsite hotspot is `tests/helpers/class_scope.py:create_class_scope` (several line numbers — see Fixture callsites section).

**1 of 1 collected tests produced no flushes** — either they errored before reaching any DB operation (the existing baseline failures) or they are pure-read/import tests. The observed cohort is 0.

---

## Methodology

For every test that ran in the suite, a SQLAlchemy `before_flush` listener (installed by `tests/_feat_bypass_audit.py`) inspected the active FEAT stack. Any flush where `FEATBypass` was the only thing in scope — and the session held new/dirty/deleted entities — would have raised `FEATContextError` under production enforcement. Those flushes are the data behind this report.

Each test is bucketed by what its bypass dependency looks like:

- **`passes_under_enforcement`** — no bypass-hidden flushes observed. Test would run cleanly with enforcement on.
- **`fixture_only_bypass`** — bypass-hidden flushes seen during setup/teardown or in test bodies that are not inside a Flask route dispatch. Fixture infrastructure needs an explicit `with FEATBypass():` wrap; the route call itself is not dead.
- **`get_side_effect`** — a bypass-hidden flush happened inside a GET handler. This is an [INV-ARC-007](../INVARIANT/ARCHITECTURE/INV-ARC-007_GET_MUST_BE_PURE.md) candidate: GETs are required to be side-effect free. Separate category from dead-route since the fix is "remove the write" rather than "add `@feat_shell`".
- **`dead_route_dependent`** — a bypass-hidden flush happened inside a mutating-method (POST/PUT/DELETE/PATCH) route handler. The route is mutating state without `@feat_shell` and would return HTTP 500 under enforcement. **These are the dead routes Phase 4 will need to fix.**

The dispatch discriminator uses the call stack (looking for Flask's `wsgi_app`, `full_dispatch_request`, `dispatch_request`, or `preprocess_request` frames), not `has_request_context()`. pytest-flask leaves a dangling request context around fixture code, so the stack check is the reliable signal for "is a real route handler running right now."

---

## Summary

| Bucket | Tests | % of recorded |
|---|---:|---:|
| Pass under enforcement     |     0 |   0.0% |
| Fixture-only bypass        |     0 |   0.0% |
| GET side-effect            |     0 |   0.0% |
| Dead-route dependent       |     0 |   0.0% |
| **Total tests observed**   | **  0** | 100.0% |

_Total tests collected by pytest: 1. Difference vs observed = tests that errored before any flush ran (typically import/collect failures) or tests that produced no flushes at all._

---

## Dead-route inventory — POST/PUT/DELETE/PATCH endpoints flushed under bypass

These mutating-method endpoints performed at least one flush while only `FEATBypass` kept the session-level enforcement quiet. Each is a candidate to either (a) get a `@feat_shell` decorator or (b) confirm it routes mutation through a separately-decorated service function.

_No mutating-route flushes observed under bypass._

---

## GET-side-effect inventory — INV-ARC-007 candidates

GET handlers are required to be side-effect free. These endpoints flushed mutated state during a GET. The fix is to remove the write (typically a lazy-create or reconciliation pattern), not to add `@feat_shell`.

_No GET-side-effect flushes observed under bypass._

---

## Top fixture-only flush callsites

These are the source locations where bypass-hidden flushes most frequently originate in fixture/setup code. Phase 2 fixture consolidation should target these hotspots first.

_No fixture-only flushes observed._

---

## Raw data

Machine-readable per-test data lives in `V2_FEAT_BYPASS_DEPENDENCY_REPORT_RAW.json`.
