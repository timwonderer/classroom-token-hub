# INV-ARC-017: General Testing Invariants

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| INV-ARC-017      | 1.5     | 2026-12-31     | INV-ARC-017 v1.4 | Constitutional |

## I. Purpose

This document defines the canonical testing invariants for the v2 rebuild. It standardizes what testing must prove, when testing is required, and which reporting behaviors are mandatory before a change can be represented as validated.

Execution details, command sequences, and PR-operational gates belong in SOP documents, not here. Canonical test initializer, canonical identity, and canonical temporal behavior belong in SPEC documents, not here.

## II. Scope

This invariant applies to all repository changes that can affect runtime behavior, migration behavior, documentation claims about runtime behavior, or release readiness.

It governs:

- local development validation expectations
- feature and bug-fix verification expectations
- migration and schema validation expectations
- cross-domain and regression validation expectations
- tracker and documentation claims about test status
- release and deployment readiness claims

## III. Authority Level

Constitutional within `INV-ARC`. Derived from `INV-CORE-000` Section III.7, `No Unnecessary Barriers to Supported Use`, and governed within the hierarchy described by `INV-CORE-001`. It standardizes repository-wide testing expectations and is subordinate to foundational invariants and may not weaken them.

## IV. Dependencies

- `docs/STANDARD_OPERATING_PROCEDURES/SOP-DOC-000_DOCUMENTATION_STANDARD.md`
- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-007_GET_MUST_BE_PURE.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md`
- `docs/SPEC/SPEC-TEST-001_CANONICAL_TEST_INITIALIZER.md`
- `docs/SPEC/SPEC-TEST-002_CANONICAL_TEST_IDENTITIES.md`
- `docs/SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-001_Validation_Execution_And_Reporting.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-002_Accessibility_Validation_And_PR_Gate.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-004_Release_Evidence_And_Compatibility_Validation.md`
- `docs/FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`

## V. Testing Invariants

1. Testing must be proportional to the change.
2. Tests must prove the changed behavior and the most likely adjacent regressions.
3. Tests must be scoped to the affected contract, domain, or subsystem before broader suites are considered.
4. The full suite must not be treated as the default action for every change.
5. A test result may only be reported as passing when the exact command and scope are recorded.
6. A claim of coverage must be tied to concrete execution evidence, not inference.
7. Testing is required before any claim of completion, merge readiness, release readiness, or tracker advancement when the change can affect runtime behavior, migration behavior, or a validation-backed documentation claim.
8. Documentation may not assert runtime behavior, migration state, or validation status without supporting test evidence that already exists or is rerun for the claim.
9. When a change affects scoping, authority, tenancy, migration safety, temporal boundaries, or template accessibility, the validation set must explicitly include that boundary.
10. A partial run must not be represented as whole-scope validation.
11. Canonical test setup must use the SPEC-defined initializer, identity scenarios, and temporal resolver when those contracts are in scope.
12. Test state is current lawful, historical lawful or invalid. `SPEC-TEST-002` §IX.A defines how each is obtained and tested.

### V.A Evidence Inheritance

These principles govern any claim that rests on validation evidence produced for an earlier release, path, environment or state. Procedures, record formats, rehearsal counts, fingerprint formats and commands belong to `SOP-TEST-004`, not here.

1. An **executed result** is the outcome of a check that ran against specific state in a specific environment. A **validation method** is the definition of a check: a query, a comparison rule, a verifier, a test. Reusing a method never substitutes for executing it against the state a claim is about.
2. A result that describes particular state, such as a migrated database's structure, its data, its protected audit lineage or the behavior of the application against it, is never inherited. It is executed against the actual state the claim concerns.
3. Any other executed result may be inherited only when an explicit check, recorded with the claim, shows that the result's preconditions, inputs, prerequisites and upstream dependencies are unchanged for the new claim, or demonstrably equivalent. A change to an earlier step's output invalidates every later result that consumed it, even if the later step itself is unchanged.
4. A successful sequence of validated steps does not establish a path that skips any of them. A skipped path accounts for the cumulative requirements of every step it crosses and is validated as its own path.
5. Inherited evidence remains traceable to the release, path, environment, method and scope that produced it, and to the check that justified its inheritance.
6. Distinct kinds of evidence are reported as distinct, even when each is sufficient for the claim. Automated runtime evidence with a declared scope is not represented as a manual operational rehearsal, and structural equivalence or audit continuity is not represented as proof of behavior or of data integrity.
7. Validation inputs run through the genuine implementation. No authentication, authorization or cryptographic verification is bypassed, exempted or weakened to produce evidence. Test-only key material is isolated from, and refused by, supported installations.

## VI. Required Coverage Categories

Every change set must validate the following as applicable:

1. Changed path success behavior.
2. Changed path failure and denial behavior.
3. Relevant authorization and scoping behavior.
4. Relevant migration upgrade and downgrade behavior.
5. Relevant invariant behavior.
6. Adjacent regression surfaces.
7. Any contract explicitly mentioned in tracker, spec, or issue text.

When a change touches one of the following, the corresponding category must be included:

- `class_id` or `join_code` logic: cross-class scoping, fail-closed lookup, and public/private boundary behavior
- FEAT code: mutation ownership, idempotency, and commit behavior
- GET handlers: no-write behavior and side-effect suppression
- migrations: upgrade, downgrade, re-upgrade, and head validation
- time-sensitive logic: class-local temporal boundaries and UTC storage behavior
- documentation claims: supporting runtime or test evidence must exist
- template or UI accessibility surfaces: semantic structure, user-perceivable state, and relevant accessibility guards

## VII. Reporting Invariants

All validation reporting must be concise, concrete, and evidence-based.

Every validation claim must preserve:

- exact command disclosure
- truthful scope disclosure
- accurate result labeling
- explicit acknowledgment of remaining untested or blocked surface when present

Do not claim broader coverage than the executed evidence supports.

## VIII. Amendment

### Revision History

**Version 1.5 (2026-12-31):** Adds §V item 12, naming the three categories of test state and pointing to `SPEC-TEST-002` §IX.A. Owner ruling 2026-12-29.

**Version 1.4 (2026-11-29):** Adds §V.A, evidence inheritance, as a general validation principle; release procedures are in `SOP-TEST-004`. Owner approval 2026-11-29.

Revisions to this document must increment the version number, update the effective date, preserve compatibility with `INV-CORE-000` and `INV-CORE-001`, and update any dependent SOP or tracker references that rely on this invariant.
