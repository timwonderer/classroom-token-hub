# SOP-TEST-001: Validation Execution and Reporting

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-TEST-001     | 1.2     | 2026-11-29     | SOP-TEST-001 v1.1 | Standard Operating Procedure |

## I. Purpose

This SOP defines how repository validation is executed and reported after the testing invariants in `INV-ARC-017` determine that testing is required.

## II. Dependencies

- `docs/INVARIANT/ARCHITECTURE/INV-ARC-017_GENERAL_TESTING_INVARIANTS.md`
- `docs/SPEC/SPEC-TEST-001_CANONICAL_TEST_INITIALIZER.md`
- `docs/SPEC/SPEC-TEST-002_CANONICAL_TEST_IDENTITIES.md`
- `docs/SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-003_Test_Creation.md`
- `docs/STANDARD_OPERATING_PROCEDURES/DATABASE/SOP-DB-006_Upgrade_Path_Evidence_And_Fixture_Lineage.md`
  (inherited/automated/scope-labeled evidence for self-hosted upgrade paths, implementing `INV-ARC-017` §VIII)

## III. Canonical Test Scope Sets

The repository standardizes the following execution sets:

### A. Micro Set

- one test file, one test function, or one narrow `-k` expression

### B. Slice Set

- the changed feature slice and nearest regressions
- usually 2 to 6 related files

### C. Domain Set

- an entire domain contract plus adjacent boundary tests

### D. Gate Set

- a milestone, migration, or cross-cutting checkpoint

### E. Full Suite

- `pytest` without narrowing

## IV. Default Event Mapping

### 1. Small Code Fix

- Micro Set
- one adjacent regression test when needed

### 2. Route Change

- Slice Set
- authorization or scoping tests for affected class or seat boundaries

### 3. FEAT Change

- Slice Set
- mutation ownership and idempotency validation

### 4. Service Change

- Slice Set
- domain-contract and adjacent invariant tests

### 5. Model Change

- model-specific tests
- migration validation if schema changed

### 6. Migration Change

- migration lint when available
- upgrade, downgrade, re-upgrade, and head verification

### 7. Tenancy or Authority Change

- class-scoped tests
- cross-class rejection tests
- fail-closed lookup tests

### 8. Temporal or Scheduled Behavior Change

- class-local time tests
- deterministic boundary tests
- scheduler or idempotency tests if applicable
- use `SPEC-TIME-001` for canonical temporal authority and boundary setup

### 9. Documentation-Only Change

- no runtime test execution unless the doc changes a runtime, migration, protocol, or validation claim

### 10. Wave or Release Validation

- the wave-specific gate set from the tracker
- any migration or invariant gate referenced by the wave

## V. Execution Procedure

1. Identify the changed contract.
2. Select the smallest test set that proves it.
3. Run the narrowest proving set first.
4. Expand only when the change crosses more boundaries or an earlier run exposes broader risk.
5. Escalate to the full suite only when a gate, milestone, or evidence gap requires it.

## VI. Reporting Requirements

Every validation report must include:

- exact command
- scope class
- result
- relevant failures, skips, deselections, or xfails
- what changed since the last validated run, when that context matters

Permitted outcome labels:

- pass
- fail
- partial
- skipped
- blocked

## VII. Preferred Execution Patterns

- single file: `pytest -q tests/test_example.py`
- explicit subset: `pytest -q tests/test_a.py tests/test_b.py`
- scoped expression: `pytest -q tests/test_domain.py -k "keyword"`
- migration gate: `flask db upgrade`, `flask db downgrade`, `flask db upgrade`
- syntax smoke: `python3 -m py_compile <files>`

## VIII. Self-Hosted Upgrade-Path Evidence

A validation claim for a self-hosted upgrade path (rehearsed, automated, or composed) follows
`SOP-DB-006`, not this document — including what "inherited," "automated," and "scope-labeled"
mean for such a claim, per `INV-ARC-017` §VIII. This document's ordinary evidence-based reporting
requirements (§VI) still apply to every such claim; `SOP-DB-006` adds release-specific procedure on
top, it does not replace this section.
