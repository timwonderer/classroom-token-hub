# FEAT-PROD-003: Record Payroll Event

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
| :--- | :--- | :--- | :--- | :--- |
| FEAT-PROD-003 | 1.10 | 2026-12-31 | 1.9 | Normative |

## I. Purpose

Record append-only payroll business events and compose their monetary effects through owning domain commands inside one atomic FEAT context, preserving original payroll and attendance facts.

## II. Scope

Covers attendance-based payroll credits, manual credits, and exact reversal of a manual credit a teacher entered. Automatic payroll is never reversed here: a teacher invalidates the interval through FEAT-PROD-005. The residual and historical recovery rules of §VI define what earlier recoveries mean and bound the shared cap; no new recovery of a `payroll` event is authorized. Interval invalidation is coordinated by FEAT-PROD-005; each composes its declared PROD business writer. Class-level settlement under FEAT-PROD-004 likewise composes that domain command and the monetary/audit commands inside its own transaction and command namespace, consuming this contract without executing this FEAT. This document does not authorize direct persistence writes or nested FEAT execution.

## III. Authority Level

Normative; subordinate to INV-CORE-000 §III.1–6, INV-CORE-001 §III, VIII, DOM-PROD-001 §VII–XI, XV, and DOM-LED-001. INV-ARC-006 §V–VII and INV-ARC-009 §V–VII require owning domain commands and authoritative queries. INV-ARC-021 §V, VII and FEAT-CORE-000 §II–V require one FEAT context and transaction, with no direct domain-to-domain calls.

## IV. Dependencies

- [DOM-PROD-001](../DOMAIN/DOM-PROD-001_PRODUCTIVITY_AND_PAYROLL_DOMAIN.md) §VIII.3–6, XI.3–4, XIII, XV — payroll business authority and lawful writers.
- [DOM-LED-001](../DOMAIN/DOM-LED-001_LEDGER_DOMAIN.md) — monetary amounts, balances, compensation linkage, and aggregate recovery cap.
- [DOM-IDEN-006](../DOMAIN/DOM-IDEN-006_CANONICAL_CONTEXT_RESOLUTION.md) §VII–XI — canonical context and scoped actor/target resolution; §XII.A — system execution scope for `SYSTEM` runs.
- [DOM-CLASS-001](../DOMAIN/DOM-CLASS-001_CLASS_CONFIGURATION_DOMAIN.md) §VII, X and [DOM-CLASS-002](../DOMAIN/DOM-CLASS-002_CLASS_ECONOMY_GOVERNANCE.md) §V, VII — authoritative configuration and funding applicability.
- [DOM-POL-001](../DOMAIN/DOM-POL-001_POLICIES_DOMAIN.md) §X.1–3 — retained original setting inputs composed by this FEAT for historical recovery.
- [DOM-OPS-002](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md) §5–6 — protected mutation lineage, canonical modern creation proof and separate original legacy audit observations.
- [DOM-ITR-001](../DOMAIN/DOM-ITR-001_INTERPRETATION_DOMAIN.md) §VIII–IX — preserve completed observations; no Interpretation command is executed by a correction.
- [FEAT-CORE-000](FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md) §II–V — single orchestration and transaction.
- [FEAT-LED-000](FEAT-LED-000_CANONICAL_MONETARY_RESOLUTION_WORKFLOW.md) §VII, XI and [FEAT-LED-001](FEAT-LED-001_POST_LEDGER_TRANSACTION.md) — incorporated domain-command resolution and posting contracts, never second FEAT execution.
- [FEAT-LED-002](FEAT-LED-002_VOID_REVERSE_TRANSACTION.md) — exact full reversal contract; §VI defines what earlier partial/residual corrections mean.
- [SPEC-PROD-001](../SPEC/SPEC-PROD-001_ATTENDANCE_INTERVAL_ELIGIBILITY_AND_PAYROLL_CORRECTION.md) — incorporated settlement membership, pricing provenance, and correction interaction contract.
- [SPEC-PROD-002](../SPEC/SPEC-PROD-002_HISTORICAL_ATTENDANCE_PROOF_ASSESSMENT.md) §V–VIII — incorporated immutable-source reconstruction for historical original-credit and complete recovery evidence.
- [SPEC-LED-001](../SPEC/SPEC-LED-001_LEDGER_VERIFICATION_PROOF_SURFACES.md) §III–V and [SPEC-LED-002](../SPEC/SPEC-LED-002_COMMAND_IDEMPOTENCY_RESERVATION_AND_ENFORCEMENT.md) §III–VIII — incorporated monetary proof, reservation, replay, and concurrency requirements.
- [SPEC-ECON-003](../SPEC/SPEC-ECON-003_ECONOMIC_ENGINE_CALCULATION_AND_REFERENCE_SPECIFICATION.md) §4.5.1.1 — incorporated funding rule; payroll corrections incur no NSF fee.
- [SPEC-OPS-001](../SPEC/SPEC-OPS-001_REVERSAL_AND_VOID.md) §II (2.3), III, X — artifact-specific correction, not generic undo.
- [INV-ARC-008](../INVARIANT/ARCHITECTURE/INV-ARC-008_IDENTITY_RESOLUTION_AND_SEAT_SCOPE.md), [INV-ARC-015](../INVARIANT/ARCHITECTURE/INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md) §VI–VII, [INV-ARC-016](../INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md) §V–VI, IX–XI — seat, UTC/class-local time, and audit authority.
- [SPEC-TIME-001](../SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md) — incorporated temporal primitives.

## V. Inputs and Pure Preview

Required inputs: `ctx` (for a `TEACHER` run a `CanonicalContext`; for a `SYSTEM` run a system execution scope (`DOM-IDEN-006` §XII.A) naming the class and the Productivity domain, with no principal and no Seat, and no `CanonicalContext` is constructed), `target_seat_id`, `idempotency_key`, `mechanism` (`TEACHER` or `SYSTEM`), `payroll_run_type` (`payroll`, `manual_credit`, `reversal`, or `correction`), `correlation_id`, and structured business intent. `reference_time_utc` may supply a deterministic evaluation timestamp.

For manual credit, the caller may supply the explicit lawful credit intent. A teacher-entered manual credit requires no payroll policy; another domain's policy-priced credit retains that calculation's provenance. For attendance payroll, the caller cannot select a pricing policy: PROD establishes original policy inputs for each canonical interval. A class with no payroll settings cannot price payroll, but its earlier attendance remains eligible unless separately invalidated.

Recovery additionally requires `original_payroll_event_id` and `expected_preview_identity`; `correction` here means a `RESIDUAL_RECOVERY` recorded before version 1.9. The caller supplies no recovery amount. Pure preview composes PROD business authority, Ledger's original credit/attributable compensation and resulting balance queries, and Class Configuration's protection settings. It returns the original settlement, previous recovery, proposed remaining recovery, protection transfer, projected balances, and an opaque identity covering those authoritative facts. It performs no writes, flush, reservation, or commit (INV-ARC-007 §V).

## VI. Canonical Execution

1. Resolve current canonical actor/class context and target seat through Identity; a `SYSTEM` run takes the class from its system execution scope, resolves no actor context, and names on its records the actor Seat `DOM-PROD-001` §VIII designates, as attribution only. For recovery, require the class-bound teacher and domain-owned capability checks, and require the original to be a `manual_credit` with `mechanism = TEACHER` whose one Ledger credit carries this FEAT's provenance (`DOM-PROD-001` §XIII.6). Deny a `payroll` original `AUTOMATIC_PAYROLL` and anything else `NOT_REVERSIBLE`, in preview and command alike. No target identity or cached preview grants authority.
2. Resolve accepted command replay before fresh pricing, balance reads, or temporal evaluation. Command identity is `(class_id, originating_feat_code, idempotency_key)`. Exact immutable intent returns the original business and Ledger result; mismatched intent fails closed. Monetary commands use Ledger reservations under SPEC-LED-002, not transaction-level uniqueness. Original result locators resolve through owning domain queries.
3. For a new command, serialize with payroll, interval invalidation, and all recovery on `(class_id, target_seat_id)`. Lock target seat first, then ClassEconomy, original credit, then pending/snapshot monetary sources under the common Ledger order. Multi-seat runs lock target seats in stable identifier order. Requery authority after serialization.
4. Resolve canonical time once. For payroll, PROD establishes eligible, completed, not previously settled intervals, original settings, exact seconds, and allocation-version 1 inputs. Preserve per-setting aggregate quantization once; retain interval IDs, credited seconds, original rates, and policy identifiers in `summary_json` under SPEC-PROD-001. Persist no monetary totals or earnings cache in PROD.
5. For recovery, establish original business permission through PROD and obtain Ledger's proven original amount and compensation total. Revalidate preview identity against current authoritative facts. A changed preview denies before any business or monetary effect.
6. Compose intended, resolved, and applied monetary plans through Ledger domain commands. Append the PROD payroll event through `record_payroll_event` for credit or `record_payroll_business_recovery` for exact reversal of a teacher-entered manual credit. Interval correction uses `record_payroll_business_correction` under FEAT-PROD-005. All business records, reservations, protection legs, monetary effects, protected audit evidence, and correlation bindings commit together exactly once. Any failure rolls back every effect.

### Exact reversal

`record_payroll_business_recovery(recovery_kind=EXACT_REVERSAL)` appends `payroll_event_type = reversal`, reuses the original `correlation_id` and original policy/cycle lineage, and records opaque effect provenance after Ledger posts the exact negative of the original credit through the whole-entry reversal contract. It is lawful only if Ledger proves zero previous attributable compensation. It never mutates the original row or attendance.

### Residual correction

This section interprets residual corrections recorded before version 1.9 and their effect on the shared cap and later invalidation. It authorizes no new residual recovery of a `payroll` event (§II).

`record_payroll_business_recovery(recovery_kind=RESIDUAL)` appends `payroll_event_type = correction` with `original_payroll_event_id` and `correction_intent = RESIDUAL_RECOVERY` in `summary_json`, retaining policy/cycle provenance and opaque Ledger locators. It uses a new correction correlation and a Ledger-owned payroll-correction effect, not a partial `REVERSAL` or `VOID`.

Ledger determines remaining recovery as original credited cents minus prior attributable compensation cents and enforces the aggregate cap. Protection transfer legs carry no attributable compensation. If remaining recovery is zero, deny `ALREADY_RECOVERED` without a new correction or debit; exact replay of a prior successful command still returns its original result. Partial interval corrections followed by residual correction recover exactly the original credit, never more.

### Historical reconstruction and graph interaction

`recover_payroll_payment` and its pure signed preview may directly compose the immutable-source reconstruction interfaces under DOM-PROD-001 §XV.9–10 and DOM-LED-001 §IX.3–4; no nested FEAT-PROD-006 execution occurs. Recognized legacy original credits use distinct validated reconstruction evidence; modern business/monetary effects keep exact creation evidence. Missing new fields alone is not historical denial, and known authenticated integrity contradictions always deny. Original pending credit denies PAYROLL_PENDING without forcing reconciliation.

Full reversal applies only with zero prior attributable compensation. After partial recovery, a residual correction recorded before version 1.9 recovers exactly the selected original credit's complete remaining amount, including validated legacy reversals and all accepted pending/posted modern recovery. One graph origin's recovery never implicitly recovers another; subsequent interval invalidation sees each independently. Ambiguous partial interval attribution blocks paid interval correction; residual may proceed only when its own complete aggregate credit/recovery identity is proven. Fully recovered origins permit no new recovery; exact accepted retries return their original outcome before fresh calculations.

Preview binds complete original graph/credit/recovery, banking and balance evidence. Confirmation revalidates under target seat → ClassEconomy → stable origin → monetary-source locks and shares the same cap/serialization with interval recovery. Use one command reservation for all effects, current complete audits and the existing protected business receipt; never modify or re-sign an original. No correction advances original windows, occurrences or cycles.

### Funding

For a charge/deduction leaving checking negative, protection enabled plus sufficient savings transfers the entire shortfall atomically. Insufficient savings remains untouched; the full deduction posts and checking may become negative. Disabled protection transfers nothing. Own-account transfers retain their sufficient-funds rule. Payroll corrections incur no NSF fee and create no obligation or deferred deduction.

## VII. Temporal and History Rules

Timestamps persist UTC and display/evaluate in canonical class time. Only `payroll` events advance payroll windows and automatic scheduled occurrences. `manual_credit`, `reversal`, and `correction` are non-boundary events. Corrections retain historical pricing and never advance or reopen an economic cycle, rewrite completed Interpretation, or turn reversed/corrected work into unpaid work. Class-level completion remains governed by FEAT-PROD-004.

## VIII. Denials and Acceptance

Deny unauthorized context/scope, missing target/original event, unavailable original settlement or compensation proof, preview changes, replay mismatch, absent pricing settings for payroll, unlawful policy provenance, exact reversal after partial compensation, already-complete recovery, and integrity failure. Report unavailable historical evidence explicitly; do not fabricate linkage or use current rates as a substitute. A failure never commits partial business or monetary state.

Targeted contract scenarios: positive payroll retains exact allocation inputs; teacher manual credit needs no policy; automatic payroll and a `SYSTEM` manual credit are refused in preview and command; a full recovery recorded before version 1.9 leaves later eligibility invalidation with no debit; same-key replay returns original recovery and different-key recovery cannot exceed the cap; concurrent payroll/invalidation serializes; cross-class and unprovable-history commands fail closed. Verify funding examples through SPEC-PROD-001 and preserve lifecycle destruction under DOM-PROD-001 §VII.1.a.

## IX. Amendment

Version 1.9 (2026-12-23) limits recovery to a teacher-entered manual credit (owner ruling 2026-12-23). Automatic payroll is corrected only through FEAT-PROD-005. Recoveries already recorded keep their effect on the cap and on later invalidation.

Version 1.8 (2026-10-03) supersedes v1.7 historical future-only and blanket original-creation coverage denial for recognized immutable-source reconstruction. Full/residual cap and replay remain shared with interval correction; original records and modern/new-write lineage remain protected.


Version 1.7 (2026-10-03) defines historical graph interaction with per-origin exact/residual recovery while preserving existing inputs, receipts, writers and caps. It supersedes no mutation authority and enables no historical runtime path.


Version 1.4 (2026-10-03) supersedes v1.3's exclusive payroll writer, whole-event-only recovery, and pre-command-reservation execution wording. This amendment authorizes domain-command writes coordinated by FEAT-PROD-003 and FEAT-PROD-005, exact uncompensated reversal, and residual correction. Runtime implementation is not included. Revisions must increment version/date, identify superseded rules, and preserve governing INV and DOM contracts.

### Version 1.5: prospective provenance foundation (2026-10-03)

Supersedes 1.4's exclusive writer wording only for canonical due system closure. Incorporates DOM-PROD-001 §XV.7–8 and [SPEC-PROD-001](../SPEC/SPEC-PROD-001_ATTENDANCE_INTERVAL_ELIGIBILITY_AND_PAYROLL_CORRECTION.md) §VI: preserve pair IDs, freeze version-1 settlement inputs, protect complete payroll summaries, and expose pure evidence queries. Every attendance writer locks its class/target seat before selection. New payroll composes `close_due_attendance_intervals` within one FEAT transaction before pricing; class completion resolves completed-run replay first and locks eligible seats in stable order. Audit linkage initializes once within creation and cannot change after commit. No nested FEAT, historical backfill, or correction button is authorized by this foundation.

### Version 1.6: canonical recovery writers (2026-10-03)

Supersedes obsolete `record_payroll_reversal`/`record_payroll_correction` command names and generic payroll-event recovery writes. `recover_payroll_payment` is the FEAT-PROD-003 coordinator: pure signed preview, complete Operations evidence mapped to Ledger-owned proof inputs, scope/original locking, accepted receipt replay before repricing, bounded recovery, and protected business evidence commit atomically. Business writers retain opaque Ledger result locators and never import Ledger to infer money. Ledger v3 covers all nineteen immutable creation fields; retained v2 covers its original sixteen only (DOM-OPS-002 §5.4).

### Version 1.10: system execution (2026-12-31)

Owner rulings 2026-12-28 and 2026-12-29. A `SYSTEM` run carries a system execution scope instead of a `CanonicalContext` (§V, step 1; `DOM-IDEN-006` §XII.A). Teacher runs, pricing, recovery and idempotency are unchanged. Runtime implementation is not included.
