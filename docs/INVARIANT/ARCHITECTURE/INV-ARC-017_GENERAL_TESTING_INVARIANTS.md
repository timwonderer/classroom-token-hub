# INV-ARC-017: General Testing Invariants

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| INV-ARC-017      | 1.4     | 2026-11-29     | INV-ARC-017 v1.3 | Constitutional |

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
- `docs/FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`
- `docs/STANDARD_OPERATING_PROCEDURES/DATABASE/SOP-DB-006_Upgrade_Path_Evidence_And_Fixture_Lineage.md` (implements §VIII)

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

## VIII. Evidence Inheritance for Upgrade-Path Validation

Validating every upgrade path between every pair of supported releases by full manual rehearsal does not scale with the number of supported releases. This section establishes, as a constitutional validation principle, when and how evidence already established for one upgrade path may justify treating a related, not-yet-rehearsed path as validated — without weakening §V.6 or §V.10 above. It states the principle and its limits only; release-specific procedure is implemented by the dedicated SOP named in Dependencies, which may not narrow or contradict it.

1. **Dimensions.** Evidence for an upgrade path is evaluated across five independent dimensions, each proven or not on its own terms: Structural equivalence (S), Data integrity (D), Audit continuity (A), Operational correctness (O), and Runtime evidence (R — itself split into locally-exercisable behavior and externally-dependent behavior requiring a live third party). No dimension may be inferred from another, and no compatibility claim may cite fewer dimensions than it actually covers.
2. **Methodology reuse is not result inheritance.** An unchanged domain contract permits reusing the same validation methodology — the same invariant query, the same structural comparator, the same audit-continuity check — against a new path. It never permits treating that methodology's prior output as proof for the new path. Every applicable dimension's check executes fresh against the actual migrated state of the specific path being evaluated, consistent with §V.6.
3. **Composed evidence is a distinct, labeled category.** A validation claim for a path established through automated execution against representative historical data, rather than through a full manual rehearsal, must be labeled as such and must state which dimensions it covers and which it does not — it is never represented as equivalent to a full rehearsal, consistent with §V.10 and §VII.
4. **Invalidation is path-specific, not merely step-specific.** A procedure, check, or operational step being textually unchanged does not establish that it is unaffected; an explicit applicability check must confirm that nothing upstream of it in the validated span changed what it actually receives or produces, particularly for cumulative operational prerequisites across every intermediate release.
5. **Historical representativeness cannot be assumed from structural similarity.** Data reaching a given release through its actual historical migration path is not established to be equivalent to freshly-synthesized data at the same schema revision. Representative historical data used for composed evidence must be reconstructed through the actual chain of lawful release execution it is meant to represent, not synthesized independently at each revision.
6. **No cryptographic or authentication bypass.** Nothing in this section authorizes weakening, replacing, or exempting any authentication, authorization, or cryptographic verification step to make evidence easier to produce or compare. A reproducible, isolated synthetic environment for generating and reusing evidence is permitted; a verification exemption is not.

## IX. Amendment

Revisions to this document must increment the version number, update the effective date, preserve compatibility with `INV-CORE-000` and `INV-CORE-001`, and update any dependent SOP or tracker references that rely on this invariant.

> v1.4 (2026-11-29): adds §VIII, Evidence Inheritance for Upgrade-Path Validation (owner rulings 2026-11-29), establishing the five-dimension (S/D/A/O/R) evidence model and the methodology-reuse-not-result-inheritance principle for self-hosted upgrade-path compatibility claims. Procedure, fixture-lineage construction, and compatibility-matrix labeling are implemented by `SOP-DB-006`, not by this invariant. No other rule changes.
