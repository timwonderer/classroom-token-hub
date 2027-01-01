# Historical attendance reconstruction and correction: implementation verification

Date: October 3, 2026 (America/Los_Angeles). Classification: **informative working verification report** under SOP-DOC-000 §V–VI. Status: **local implementation, targeted verification and final independent package review complete; ready for local commit**. This report records evidence; it grants no runtime authority, production certification or deployment permission.

## Outcome and authority

The user authorized reconstructing attendance compensation from complete immutable attendance in the original payroll windows, immutable versioned original settings and the exact original selection/pricing algorithm. A uniquely selected reconstruction whose aggregate paid cents exactly equal the original scoped Ledger credit can derive fixed per-interval attribution for the existing invalidation/recovery command. Missing newly introduced membership, allocation, command-reservation or compensation fields alone cannot blanket-reject recognized old sources. Conflicting selection, amounts, credit identity or actual authenticated integrity evidence still denies.

The governing authority is:

| Owner | Incorporated contract |
|---|---|
| [DOM-PROD-001](../DOMAIN/DOM-PROD-001_PRODUCTIVITY_AND_PAYROLL_DOMAIN.md) v1.14 §XIII.9, XV.9–10 | Complete original-window source graph, canonical pair identity, fragments/remainders/top-up membership and current business writers |
| [DOM-POL-001](../DOMAIN/DOM-POL-001_POLICIES_DOMAIN.md) v2.8 §X.1–3 | Retained original immutable configuration and separately described raw/legacy effective rate inputs |
| [DOM-LED-001](../DOMAIN/DOM-LED-001_LEDGER_DOMAIN.md) v2.12 §VII.1A, IX.3–4 | Exact original aggregate replay, derived cent allocation, distinct reconstruction evidence, complete prior recovery and per-origin caps |
| [DOM-OPS-002](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md) v1.8 §5.4, 6.2–6.2A | Original version-specific coverage, complete authenticated envelope/chain and full current lineage on new writes |
| [FEAT-PROD-005](../FEATURE-EXECUTION/FEAT-PROD-005_INVALIDATE_ATTENDANCE_INTERVAL.md) v1.4 §V–VIII | Pure signed preview and one atomic terminal interval command across all contributing credits |
| [FEAT-PROD-003](../FEATURE-EXECUTION/FEAT-PROD-003_RECORD_PAYROLL_EVENT.md) v1.8 §V–VIII | Exact full recovery while uncompensated, residual recovery after prior compensation, shared serialization/replay |
| [FEAT-PROD-006](../archive/FEATURE-EXECUTION/FEAT-PROD-006_ASSESS_HISTORICAL_ATTENDANCE_PROOF.md) (archived) v1.3 §V–VII | Pure assessment composition; never executed as a nested mutation FEAT |
| [SPEC-PROD-001](../SPEC/SPEC-PROD-001_ATTENDANCE_INTERVAL_ELIGIBILITY_AND_PAYROLL_CORRECTION.md) v1.4 §VI–VIII and [SPEC-PROD-002](../SPEC/SPEC-PROD-002_HISTORICAL_ATTENDANCE_PROOF_ASSESSMENT.md) v1.3 §V–VIII | Incorporated source/rule reconstruction, exact allocation, coverage distinctions, atomicity and acceptance requirements |

[INV-CORE-000](../INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md) §III.1–6, [INV-CORE-001](../INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md) §III/VIII, [INV-ARC-016](../INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md) §II/V–VI and [INV-ARC-021](../INVARIANT/ARCHITECTURE/INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md) §V/VII remain unchanged. The revised lower contracts supersede the earlier blanket historical proof stop; the [dated investigation](HISTORICAL_ATTENDANCE_PHASE4_PROOF_REVIEW_20261003.md) retains its original production observations and marks that decision superseded. The [decision package](HISTORICAL_ATTENDANCE_PROOF_DECISION_PACKAGE_20261003.md#current-ruling--immutable-source-reconstruction-and-lawful-new-correction) records the current ruling.

## Evidence and immutability boundary

Ledger returns immutable `ReconstructedSettlement` / `ReconstructedOrigin` evidence from internally validated domain inputs. These are separate from `LedgerCreationEvidence` and Operations `VerifiedCreationEvidence`; no caller boolean, copied signature or guessed creation value supplies either type. Reconstruction does not declare an original protected row lawful or VERIFIED. `ReconstructedSettlement(graph, origins, material, creation_evidence=())` preserves the complete modern creation-proof set for recovery revalidation, including a graph with no monetary origins; this never creates a fictional zero Ledger credit or upgrades old lineage.

Original NULL linkage remains UNVERIFIED. Retired v1 payload coverage that cannot be faithfully reconstructed remains DEGRADED/VERIFIER_COVERAGE_UNAVAILABLE; where an original link exists, its actual complete envelope/chain must authenticate. A known payload/HMAC/chain/scope contradiction remains INVALID and denies. Modern v2/v3 originals and modern recovery/business effects retain complete exact creation proof; a malformed modern record cannot fall through to historical reconstruction.

Only the new correction decisions and effects acquire current lawful lineage. No original attendance, payroll, policy, signature, posting sequence, reservation or compensation field is mutated or backfilled. No persisted earnings cache, proof enrollment, replacement historical signature, guessed PENDING value, status enumeration or digest search is introduced. Original cycles and completed Interpretation remain unchanged.

## Historical source and scope

| Pinned source | Required reproduction |
|---|---|
| `ad9574334d72fd92cc93402e851ab0ebc22aaad9`, attendance/pricing | Closed-session continuation on repeated active scans, original class-day cap/window exclusion, original setting at close, raw rate including zero; divide rate by 60 at precision 28/HALF_EVEN, multiply original aggregate whole seconds, quantize each setting share once |
| `c42f882b8e610d43f355d684a8632d1fa8d50f72` (exact parent of `bc5c07a2ee71138fdad492358951c331b8c85eb4`), original payroll selection | Original inclusive prior-window bound, repeated-active restart, open-at-run fragment and class-day cap; retained original boundary rate with its documented falsy-rate constant |
| `ad9574334d72fd92cc93402e851ab0ebc22aaad9`, incident correction | Exact `source=payroll_correction`, `incident=PROD-PAY-001` and corrected-payroll-event references; separate per-window quantized worked minus replay-paid amounts; exact temporal loss weights |
| Current modern frozen settlements | Exact recorded canonical membership and modern pricing rule; strict original business/monetary creation proof |

Every relevant zero payroll run remains a boundary and supplies no fictional zero credit. Complete canonical pairs may close after an original fragment payment; later closure assigns the selected subsegment to the completed pair and never inserts a close into the original window. Group exact microsecond weights by pair before rational largest remainder; preserve original aggregate truncation separately. Shares/windows and every original credit conserve cents independently. Same totals cannot resolve conflicting source assignments.

Prior legacy full reversal requires its original business reference, unique scoped monetary counterpart and exact original credit magnitude. Count each negative principal once. Modern partial recovery requires signed origin/intent/magnitude and protected business pair association. Both accepted pending and posted recovery count against each cap; absence of new fields never means zero. Pending originals, ambiguous/unassociated recovery or unsupported writer/version deny.

Historical pending classification is checked through a scoped reconciliation-cursor observation seam over genuinely created, settled immutable v1 sources. It does not prove migration of genuine old pending rows: the old pending writer had no positive posting sequence, and the forward migration correctly rejects those rows. Genuine end-to-end predecessor creation/migration checks and existing PostgreSQL modern-pending regressions are recorded separately; no historical sequence is backfilled to manufacture a qualifying fixture.

## Command and presentation verification

The existing teacher controls compose a pure signed preview, accepted replay before recalculation, complete graph/configuration/balance identity and explicit confirmation. New commands lock target seat → ClassEconomy → stable original credits → monetary sources, resolve combined protection once and use one reservation for all principals/funding legs. Each origin retains its independent cap and intent uniqueness. One correction business row per recovered origin retains original-event/intent/principal lineage; the protected invalidation receipt retains complete opaque original-business/origin/effect locators, with reconstruction identity bound through its preview and request digest. Any failure rolls back the whole command. Zero-cent or fully recovered work records eligibility only after complete evidence. No correction fees or obligations are created.

Completed route/browser observations, targeted concurrency/rollback checks and emitted lineage/reservation evidence are recorded below. This report does not infer browser correctness from an HTTP status or infer production readiness from local fixtures.

## Targeted verification results

| Verification | Evidence/status |
|---|---|
| Prior results consulted | Existing `pytest_result` historical assessment, original command and documentation results inspected before new checks |
| Affected authority/index/link checks | 41 passed, 666 deselected; `/tmp/reconstruction-authority-docs.log`, `pytest_result/20261004_pytest_test_documentation_index_complete_summary_7.md` |
| New report links and publication exclusion | Three selected checks passed; two add distinct coverage beyond the 41 above. `/tmp/reconstruction-report-docs.log`, `pytest_result/20261004_pytest_specific_summary_6.md` |
| Pure historical assessment and strict modern v2 preservation | 36 distinct selected nodes passed across `test_historical_attendance_assessment.py` and `test_historical_v2_correction_proof.py`: initial run 35 passed with one superseded diagnostic-only expectation; that regression now asserts frozen distinct reconstruction evidence, unchanged original coverage/signature/exact creation proof and no flush/commit, then passed alone. Artifacts: `pytest_result/20261004_pytest_test_historical_attendance_assessment_results_6.csv`, `pytest_result/20261004_pytest_test_historical_attendance_assessment_results_8.csv` and matching summaries. The intervening coverage-comparison assertion was corrected to scope its observation to the original credit; no runtime behavior was changed. |
| Final version/registration review | Ten exact incremented version/supersedes pairs checked; existing DOM dependency sections unchanged; final root authority/source review approved |
| Reconstruction, Ledger and original command regressions | 19 new historical command nodes passed, plus one updated v1 assessment, 30 baseline command nodes and 17 immutable-lineage nodes. Exact accepted artifacts are listed below. The independent reviewer verified 207 distinct current passing nodes across the complete selected package; overlapping retries never add coverage. |
| Genuine predecessor creation and migration | Genuine original v1 writer creation and forward migration passed for paid, split, reversed, multi-origin graph, zero-payment and mixed old/current settlements. Current commands recover their proven cents without rewriting original signatures; modified v1 assessment preserves original degraded coverage while returning distinct reconstruction. The historical pending case uses the separately qualified cursor observation seam above. |
| Independent PROD/Ledger/concurrency/route/detail checks | 61 distinct current nodes passed: 20 PROD graph/selection, 15 Ledger cap guards, 11 student detail, nine routes and six independent-session concurrency checks. Deduplicated review: `/tmp/attendance-reconstruction-independent-review-20261003.md`; CSVs: `pytest_result/20261004_pytest_test_attendance_invalidation_routes_results_2.csv`, `pytest_result/20261004_pytest_test_historical_payroll_reconstruction_results_10.csv`, `pytest_result/20261004_pytest_test_student_detail_attendance_intervals_results_1.csv` and `pytest_result/20261004_pytest_test_student_detail_attendance_intervals_results_2.csv`. Superseded unparameterized definitions are excluded. Intermediate UI assertions were corrected and their accepted retries passed. |
| PostgreSQL failure injection and historical races | Genuine historical command failures at business insertion, audit and reservation all rolled back. Two independent-session historical recovery races passed; aggregate funding examples, actual chain corruption denial and malformed residual evidence denial passed. Existing modern concurrency and cap checks are recorded separately above. |
| Routes, confirmation/retry and browser accessibility | The reviewer confirms signed scope, CSRF, response-loss retry, conflict/unavailable presentation and 390px keyboard/touch/axe checks passed in the selected route/detail coverage above. New historical presentation tests use a FEAT DTO seam and do not themselves prove genuine historical command execution; that evidence is recorded separately. |
| Independent review and final whitespace checks | Final root authority/source review approved: no INV changes, exact pinned original arithmetic, distinct reconstruction evidence, strict modern sources, original immutable facts, stable locks/caps, one combined funding reservation and complete business/zero-record locators. Final whitespace check passed. Newly added runtime-artifact links passed the existing report-link node (`pytest_result/20261004_pytest_test_docs_archive_citations_results_3.csv`); this rerun adds no distinct node. |

Accepted runtime artifacts (a CSV may retain an earlier failing sibling; only the listed accepted nodes and later accepted retries supply final coverage):

- Historical paid/split/reversed: three nodes (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_7.csv`).
- Complete multi-origin graph: one node (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_11.csv`).
- Zero-payment eligibility and business receipt: one accepted node (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_13.csv`); its pending sibling failed migration as expected and is superseded by the qualified cursor-seam check below.
- Pending cursor seam, exact historical full reversal and three rollback points: five nodes (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_15.csv`).
- Three aggregate protection examples, chain tampering and malformed residual proof: five nodes (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_17.csv`).
- Mixed old/current settlement and two historical recovery races: three nodes (local artifact: `20261004_pytest_test_historical_reconstruction_recovery_results_18.csv`).
- Stable historical preview under unrelated clock advancement, updated v1 assessment and repaired baseline zero-event command: three nodes (local artifact: `20261004_pytest_test_historical_v1_assessment_results.csv`). The preview node completes the 19 historical command nodes; the other two belong to their separately counted regression groups.
- Combined baseline artifact: 29 command nodes plus 15 already-counted PROD graph nodes (local artifact: `20261004_pytest_test_historical_payroll_reconstruction_results_5.csv`), completing 30 baseline commands with the repaired zero-event node above. The artifact’s 15 PROD nodes are already in the independent reviewer’s graph count and add no unique coverage.
- Immutable creation/linkage/lifecycle regressions: 17 nodes (local artifact: `20261004_pytest_test_historical_payroll_reconstruction_results_2.csv`).

Final selected-package accounting is **207 distinct current passing nodes**: 61 independent PROD/Ledger/detail/route/concurrency + 43 documentation + 36 assessment/modern proof + 19 historical command + one modified v1 assessment + 30 baseline command + 17 immutable-lineage. The reviewer’s exact artifact/node map is `/tmp/attendance-reconstruction-package-dedup-20261003.json`. Collection of 919 current nodes was used only to exclude two retired unparameterized UI definitions; it was not a 919-test run. No unrepaired latest selected outcome remains.

No full suite was run for this delivery. Report each final distinct test count once; overlapping author/reviewer reruns do not add unique coverage. New report links/publication exclusion are checked separately before handoff.

## Commit and production boundary

Included in the verified local implementation commit; its hash is recorded in the task handoff. No push, merge or deployment is recorded here.

No production database or historical command was changed by this implementation. The earlier read-only production findings are dated observations, not current certification or a live reconstruction qualification. Deployment remains gated on the separately authorized read-only production preflight and a separate deployment instruction. Historical remediation or execution is not silently authorized by a local fixture passing.


## PR #1477 review follow-up — 2026-10-03

Read-only production preflight observed revision `a4b50fee84c3` and 854 Ledger rows, with zero missing/nonpositive sequences, zero monetary VOID rows, and zero stored-label/scoped-cursor disagreements. Queries ran in `BEGIN READ ONLY` and changed no data. This clears only those migration predicates at inspection time; deployment still needs a fresh preflight and separate instruction. Historical audit coverage remains a separate qualification.

All four new migrations now guard additive DDL and reinstall functions/triggers transactionally. Removing the forbidden status column is guarded on rerun. Reapplying the earlier Ledger migration preserves compensation-field immutability if later columns already exist. The forward-only downgrade remains deliberate under DOM-LED-001 and INV-ARC-016: restoring mutable status or deleting terminal correction evidence is not an authorized rollback. Under [SOP-DEP-001 §XIV](../STANDARD_OPERATING_PROCEDURES/DEPLOYMENT/SOP-DEP-001_Live_Test_Runbook.md#xiv-decision-and-rollback), deployment must retain a recoverable snapshot and choose fix-forward or restore on verified evidence; no new compatibility bridge or historical backfill is introduced.

The owner reaffirmed original-row immutability. Modern and historical reversal state now derives from a new exact reversal effect carrying original correlation and exact original-effect ID; pointer writes are removed. DOM-LED-001 §VII.0 and FEAT-LED-002 §VII clarify this existing authority, with immutable historical pointer retention and structural unique-child admission. A malformed reconstructed recovery result receives a named integrity denial and rolls back. Day-bounded observations without closing IDs remain ineligible under FEAT-PROD-005, and are labelled separately from still-open work. Local ephemeral test artifacts above are recorded as plain text, not published links.


Review-fix verification consulted prior `pytest_result` first. The command, immutable-lineage, rerun
migration, selected accessibility, projection and documentation batch passed 760 checks with two
expected standalone-fragment skips. An initial combined run also passed 38
route/browser/serialization/historical checks, while exposing a malformed local accessibility
selector and three obsolete tenancy fixtures; corrected selectors and fixtures subsequently passed.

The separate tenancy/seat-serialization batch passed 17 checks, with the two final boundary-safe
fixtures passing again. Three genuine historical full-reversal/malformed-result regressions passed
after the proposed original-pointer mutation was removed. Final rerun of the stronger migration
guard test and sanitized route denial passed; the operator verifier and pure open/day-boundary
distinction passed separately. These sets overlap and are not added as distinct coverage. No full
suite ran.

Existing audit-verifier Query.get deprecation warnings remain.

Migration lint against the existing baseline reports zero errors and four pre-existing warnings outside the new migrations. All four changed migrations lint without errors or warnings. CI migration-chain validation and policy guardrails pass locally. New checks preserve original monetary/audit fields and reject rewriting every v3 compensation field immediately after rerunning the earlier guard installer. GitHub CI on the pushed fix remains separately observed; local results do not imply merge readiness. The owner has approved the immutable-effect linkage repair; subsequent validation is recorded below.


Additional read-only production preflight for exact-reversal uniqueness observed zero REVERSAL rows and zero duplicate original locators. No original or historical material was changed. New unique-child admission remains deployment-gated with the rest of this package.

The derived-linkage command, migration, attendance route and documentation batch passed 784 targeted checks. Independent consumer checks passed 30; rent retry and effective immutability checks passed 29; genuine archived lineage, assessment, Operations diagnostics and migration checks passed 45. These sets overlap and are not summed. Historical fixtures upgrade forward from the actual predecessor, and CI fetches required immutable Git sources. No full suite or production writes ran.

Version-5 attendance/payroll/reversal integration passed 43 targeted PostgreSQL checks; changed Interpretation fixtures and documentation passed 725. The new serializer retains versions 1–4 exactly and binds compensation subtype for new effect plans. Rent overpayment replay retains the accepted clamped debit, and banking GET exposes only currently eligible unused-purchase reversal controls without emitting writes. Independent-session interest contention proves all affected seats are locked before the class monetary lock.

Final focused replay/raw-guard/historical coexistence checks passed 18. Accepted reversal replay now checks the stored-version complete effect fingerprint, rejecting changed actor/mechanism/reason without repricing. Proven signed version-3 reversals of another credit are excluded from historical payment compensation candidates; missing/dangling proof and legacy/v2 unsigned attribution remain fail-closed availability limits. Batch reversals passed two additional checks for unchanged originals, duplicate recovery denial and cross-class atomic denial.
