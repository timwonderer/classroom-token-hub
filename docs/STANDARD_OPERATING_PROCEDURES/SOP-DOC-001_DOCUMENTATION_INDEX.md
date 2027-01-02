# SOP-DOC-001: Documentation Index

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-DOC-001 | 3.107 | 2027-01-02 | 3.106 | Normative |

---

## I. Purpose

This document is the canonical master index of all formal documentation within the Classroom Token Hub (CTH) repository. It lists every numbered constitutional, normative, and informative document, and records where superseded v1 material is archived (§VI). Completeness is the point: a partial index reads exactly like a complete one.

---

## II. Scope

This index tracks all formally registered, numbered documents. The following folders/files are intentionally out of scope:
- `docs/user-guides/` (User-facing help/tutorials)
- `docs/README.md` (General repository navigation)

---

## III. Authority Level

Normative (Tier 2). Subordinate to Core and Constitutional Invariants (`INV-CORE-000`, `INV-CORE-001`).

---

## IV. Dependencies

- `docs/STANDARD_OPERATING_PROCEDURES/SOP-DOC-000_DOCUMENTATION_STANDARD.md`
- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`

---

## V. Registered Documents

Every numbered document in the repository, by namespace, ordered by reference number.
Archived material is deliberately absent; see §VI.

### Invariants — Core (INV-CORE)
- [INV-CORE-000 — Core Invariants](../INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md)
- [INV-CORE-001 — Capability Based Architecture and Authority Model](../INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md)

### Invariants — Architecture (INV-ARC)
- [INV-ARC-000 — Execution Model](../INVARIANT/ARCHITECTURE/INV-ARC-000_EXECUTION_MODEL.md)
- [INV-ARC-001 — Scoped Request Context](../INVARIANT/ARCHITECTURE/INV-ARC-001_SCOPED_REQUEST_CONTEXT.md)
- [INV-ARC-002 — No Implicit Global Access](../INVARIANT/ARCHITECTURE/INV-ARC-002_NO_IMPLICIT_GLOBAL_ACCESS.md)
- [INV-ARC-003 — Scoped Capability Evaluation](../INVARIANT/ARCHITECTURE/INV-ARC-003_SCOPED_CAPABILITY_EVALUATION.md)
- [INV-ARC-004 — Cross Tenant Isolation](../INVARIANT/ARCHITECTURE/INV-ARC-004_CROSS_TENANT_ISOLATION.md)
- [INV-ARC-005 — No PII Leakage in Execution Layer](../INVARIANT/ARCHITECTURE/INV-ARC-005_NO_PII_LEAKAGE_IN_EXECUTION_LAYER.md)
- [INV-ARC-006 — Command Boundary for Mutation](../INVARIANT/ARCHITECTURE/INV-ARC-006_COMMAND_BOUNDARY_FOR_MUTATION.md)
- [INV-ARC-007 — GET Must Be Pure](../INVARIANT/ARCHITECTURE/INV-ARC-007_GET_MUST_BE_PURE.md)
- [INV-ARC-008 — Identity Resolution and Seat Scope](../INVARIANT/ARCHITECTURE/INV-ARC-008_IDENTITY_RESOLUTION_AND_SEAT_SCOPE.md)
- [INV-ARC-009 — Domain Authority for State](../INVARIANT/ARCHITECTURE/INV-ARC-009_DOMAIN_AUTHORITY_FOR_STATE.md)
- [INV-ARC-010 — Explicit Context Switching](../INVARIANT/ARCHITECTURE/INV-ARC-010_EXPLICIT_CONTEXT_SWITCHING.md)
- [INV-ARC-011 — No Phantom Scope Access](../INVARIANT/ARCHITECTURE/INV-ARC-011_NO_PHANTOM_SCOPE_ACCESS.md)
- [INV-ARC-012 — Hard Deletion Enforcement](../INVARIANT/ARCHITECTURE/INV-ARC-012_HARD_DELETION_ENFORCEMENT.md)
- [INV-ARC-013 — Membership by Existence](../INVARIANT/ARCHITECTURE/INV-ARC-013_MEMBERSHIP_BY_EXISTENCE.md)
- [INV-ARC-014 — No Label Based Logic](../INVARIANT/ARCHITECTURE/INV-ARC-014_NO_LABEL_BASED_LOGIC.md)
- [INV-ARC-015 — Temporal Model and Boundary Enforcement](../INVARIANT/ARCHITECTURE/INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md)
- [INV-ARC-016 — Lawful Existence and Audit Lineage](../INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md)
- [INV-ARC-017 — General Testing Invariants](../INVARIANT/ARCHITECTURE/INV-ARC-017_GENERAL_TESTING_INVARIANTS.md)
- [INV-ARC-018 — PII Storage and Retention Enforcement](../INVARIANT/ARCHITECTURE/INV-ARC-018_PII_STORAGE_AND_RETENTION_ENFORCEMENT.md)
- [INV-ARC-019 — Identity and Ownership Model](../INVARIANT/ARCHITECTURE/INV-ARC-019_IDENTITY_AND_OWNERSHIP_MODEL.md)
- [INV-ARC-020 — Accessibility Requirements and Template Contract](../INVARIANT/ARCHITECTURE/INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md)
- [INV-ARC-021 — Cross-Domain Reference and Coordination Semantics](../INVARIANT/ARCHITECTURE/INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md)
- [INV-ARC-022 — Request Context and Page Rendering Pipeline](../INVARIANT/ARCHITECTURE/INV-ARC-022_REQUEST_CONTEXT_AND_PAGE_RENDERING.md)

### Domains (DOM)
- [DOM-CLASS-001 — Class Configuration Domain](../DOMAIN/DOM-CLASS-001_CLASS_CONFIGURATION_DOMAIN.md)
- [DOM-CLASS-002 — Class Economy Governance](../DOMAIN/DOM-CLASS-002_CLASS_ECONOMY_GOVERNANCE.md)
- [DOM-CLASS-003 — Economic Policy](../DOMAIN/DOM-CLASS-003_ECONOMIC_POLICY.md)
- [DOM-CORE-000 — Domain Foundation](../DOMAIN/DOM-CORE-000_DOMAIN_FOUNDATION.md)
- [DOM-CORE-001 — Domain Authority Summary](../DOMAIN/DOM-CORE-001_DOMAIN_AUTHORITY_SUMMARY.md)
- [DOM-CORE-002 — Canonical Schema Definition](../DOMAIN/DOM-CORE-002_CANONICAL_SCHEMA_DEFINITION.md)
- [DOM-IDEN-001 — Canonical Identity Model](../DOMAIN/DOM-IDEN-001_CANONICAL_IDENTITY_MODEL.md)
- [DOM-IDEN-002 — Student Identity Architecture](../DOMAIN/DOM-IDEN-002_STUDENT_IDENTITY_ARCHITECTURE.md)
- [DOM-IDEN-003 — Teacher Identity Architecture](../DOMAIN/DOM-IDEN-003_TEACHER_IDENTITY_ARCHITECTURE.md)
- [DOM-IDEN-005 — Identity Binding and Lifecycle](../DOMAIN/DOM-IDEN-005_IDENTITY_BINDING_AND_LIFECYCLE.md)
- [DOM-IDEN-006 — Canonical Context Resolution](../DOMAIN/DOM-IDEN-006_CANONICAL_CONTEXT_RESOLUTION.md)
- [DOM-IDEN-007 — Identity Models and References](../DOMAIN/DOM-IDEN-007_Identity_Models_and_References.md)
- [DOM-ITR-001 — Interpretation Domain](../DOMAIN/DOM-ITR-001_INTERPRETATION_DOMAIN.md)
- [DOM-JOB-001 — Jobs Domain](../DOMAIN/DOM-JOB-001_JOBS_DOMAIN.md)
- [DOM-LED-001 — Ledger Domain](../DOMAIN/DOM-LED-001_LEDGER_DOMAIN.md)
- [DOM-OBL-001 — Obligations Domain](../DOMAIN/DOM-OBL-001_OBLIGATIONS_DOMAIN.md)
- [DOM-OPS-001 — Operations Domain](../DOMAIN/DOM-OPS-001_OPERATIONS_DOMAIN.md)
- [DOM-OPS-002 — Audit Lineage Integrity](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md)
- [DOM-POL-001 — Policies Domain](../DOMAIN/DOM-POL-001_POLICIES_DOMAIN.md)
- [DOM-POL-001A — Policies Schema Appendix](../DOMAIN/DOM-POL-001A_POLICY_SCHEMA_APPENDIX.md)
- [DOM-PROD-001 — Productivity and Payroll Domain](../DOMAIN/DOM-PROD-001_PRODUCTIVITY_AND_PAYROLL_DOMAIN.md)
- [DOM-STORE-001 — Store and Entitlements Domain](../DOMAIN/DOM-STORE-001_STORE_AND_ENTITLEMENTS_DOMAIN.md)
- [DOM-SUP-001 — Support Domain](../DOMAIN/DOM-SUP-001_SUPPORT_DOMAIN.md)

### Feature Execution (FEAT)
- [FEAT-CLASS-001 — Creating New Class Boundary](../FEATURE-EXECUTION/FEAT-CLASS-001_CREATING_NEW_CLASS_BOUNDARY.md)
- [FEAT-CLASS-002 — Modifying Existing Class Boundary](../FEATURE-EXECUTION/FEAT-CLASS-002_MODIFYING_EXISTING_CLASS_BOUNDARY.md)
- [FEAT-CLASS-003 — Insurance Policy Management](../FEATURE-EXECUTION/FEAT-CLASS-003_INSURANCE_POLICY_MANAGEMENT.md)
- [FEAT-CLASS-004 — Feature Enablement](../FEATURE-EXECUTION/FEAT-CLASS-004_FEATURE_ENABLEMENT.md)
- [FEAT-CLASS-005 — Economic Engine Evolution](../FEATURE-EXECUTION/FEAT-CLASS-005_ECONOMIC_ENGINE_EVOLUTION.md)
- [FEAT-CLASS-006 — Destroying a Class Boundary](../FEATURE-EXECUTION/FEAT-CLASS-006_DESTROYING_CLASS_BOUNDARY.md)
- [FEAT-CLASS-008 — Acknowledge the Unpaid-Work Notice](../FEATURE-EXECUTION/FEAT-CLASS-008_ACKNOWLEDGE_UNPAID_WORK_NOTICE.md)
- [FEAT-CORE-000 — Feature Execution Constitutional Directive](../FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md)
- [FEAT-ECON-001 — Economic Policy Transition Execution and Activation Orchestration](../FEATURE-EXECUTION/FEAT-ECON-001_ECONOMIC_POLICY_TRANSITION_EXECUTION_AND_ACTIVATION_ORCHESTRATION.md)
- [FEAT-IDEN-001 — Unauthenticated Student Seat Claim](../FEATURE-EXECUTION/FEAT-IDEN-001_UNAUTHENTICATED_STUDENT_SEAT_CLAIM_REMEDIATED.md)
- [FEAT-IDEN-002 — Student Credential Setup](../FEATURE-EXECUTION/FEAT-IDEN-002_STUDENT_CREDENTIAL_SETUP.md)
- [FEAT-IDEN-003 — Teacher-Initiated Reset Code Generation](../FEATURE-EXECUTION/FEAT-IDEN-003_TEACHER_RESET_CODE_GENERATION.md)
- [FEAT-IDEN-004 — Student Recovery Code Acceptance & Session Authorization](../FEATURE-EXECUTION/FEAT-IDEN-004_STUDENT_RECOVERY_CODE_VALIDATION.md)
- [FEAT-IDEN-006 — Provision Student Seat in Existing Class](../FEATURE-EXECUTION/FEAT-IDEN-006_PROVISION_STUDENT_SEAT.md)
- [FEAT-IDEN-007 — Teacher Account Destruction](../FEATURE-EXECUTION/FEAT-IDEN-007_TEACHER_ACCOUNT_DESTRUCTION.md)
- [FEAT-IDEN-008 — Operator Sysadmin Bootstrap](../FEATURE-EXECUTION/FEAT-IDEN-008_OPERATOR_SYSADMIN_BOOTSTRAP.md)
- [FEAT-IDEN-009 — Identity Session Lifecycle](../FEATURE-EXECUTION/FEAT-IDEN-009_IDENTITY_SESSION_LIFECYCLE.md)
- [FEAT-IDEN-101 — Teacher TOTP Setup](../FEATURE-EXECUTION/FEAT-IDEN-101_TEACHER_TOTP_SETUP.md)
- [FEAT-IDEN-102 — Teacher Passkey Enrollment](../FEATURE-EXECUTION/FEAT-IDEN-102_TEACHER_PASSKEY_ENROLLMENT.md)
- [FEAT-IDEN-103 — Teacher Recovery Proof and Random Recipient Selection](../FEATURE-EXECUTION/FEAT-IDEN-103_TEACHER_RECOVERY_INITIATION.md)
- [FEAT-IDEN-104 — Student Recovery Code Issuance](../FEATURE-EXECUTION/FEAT-IDEN-104_STUDENT_RECOVERY_CODE_GENERATION_FOR_TEACHER.md)
- [FEAT-IDEN-105 — Private Class Confirmation and Aggregate Validation](../FEATURE-EXECUTION/FEAT-IDEN-105_TEACHER_RECOVERY_CODE_VALIDATION.md)
- [FEAT-IDEN-106 — Teacher Update TOTP Secret](../FEATURE-EXECUTION/FEAT-IDEN-106_TEACHER_UPDATE_TOTP_SECRET.md)
- [FEAT-IDEN-107 — Teacher Revoke Passkey](../FEATURE-EXECUTION/FEAT-IDEN-107_TEACHER_REVOKE_PASSKEY.md)
- [FEAT-IDEN-108 — Credential Operation Expiry](../FEATURE-EXECUTION/FEAT-IDEN-108_CREDENTIAL_RECONCILIATION.md)
- [FEAT-JOB-001 — Job Contract Lifecycle](../FEATURE-EXECUTION/FEAT-JOB-001_JOB_CONTRACT_LIFECYCLE.md)
- [FEAT-LED-000 — Canonical Monetary Resolution Workflow](../FEATURE-EXECUTION/FEAT-LED-000_CANONICAL_MONETARY_RESOLUTION_WORKFLOW.md)
- [FEAT-LED-001 — Post Ledger Transaction](../FEATURE-EXECUTION/FEAT-LED-001_POST_LEDGER_TRANSACTION.md)
- [FEAT-LED-002 — Reversal of Monetary Transaction](../FEATURE-EXECUTION/FEAT-LED-002_VOID_REVERSE_TRANSACTION.md)
- [FEAT-LED-003 — Ledger Settlement Sweep](../FEATURE-EXECUTION/FEAT-LED-003_LEDGER_SETTLEMENT_SWEEP.md)
- [FEAT-LED-005 — Internal Account Transfer](../FEATURE-EXECUTION/FEAT-LED-005_INTERNAL_ACCOUNT_TRANSFER.md)
- [FEAT-LED-006 — Apply Teacher Penalty](../FEATURE-EXECUTION/FEAT-LED-006_APPLY_TEACHER_PENALTY.md)
- [FEAT-OBL-002 — Schedule Next Bill Cycle](../FEATURE-EXECUTION/FEAT-OBL-002_ADVANCE_BILL_CYCLE.md)
- [FEAT-OBL-003 — Satisfy Obligation](../FEATURE-EXECUTION/FEAT-OBL-003_SATISFY_OBLIGATION.md)
- [FEAT-OBL-004 — Insurance Policy Purchase / Enrollment](../FEATURE-EXECUTION/FEAT-OBL-004_INSURANCE_POLICY_PURCHASE.md)
- [FEAT-OBL-001 — Assess Obligation](../FEATURE-EXECUTION/FEAT-OBL-001_ASSESS_OBLIGATION.md)
- [FEAT-OPS-001 — Audit Protected Emission](../FEATURE-EXECUTION/FEAT-OPS-001_AUDIT_PROTECTED_EMISSION.md)
- [FEAT-POL-001 — Policy Reference Management](../FEATURE-EXECUTION/FEAT-POL-001_POLICY_REFERENCE_MANAGEMENT.md)
- [FEAT-PROD-001 — Record Attendance Session](../FEATURE-EXECUTION/FEAT-PROD-001_RECORD_ATTENDANCE_SESSION.md)
- [FEAT-PROD-002 — Record Hall Pass Log](../FEATURE-EXECUTION/FEAT-PROD-002_RECORD_HALL_PASS_LOG.md)
- [FEAT-PROD-003 — Record Payroll Event](../FEATURE-EXECUTION/FEAT-PROD-003_RECORD_PAYROLL_EVENT.md)
- [FEAT-PROD-004 — Complete Payroll Cycle](../FEATURE-EXECUTION/FEAT-PROD-004_COMPLETE_PAYROLL_CYCLE.md)
- [FEAT-PROD-005 — Invalidate Attendance Interval](../FEATURE-EXECUTION/FEAT-PROD-005_INVALIDATE_ATTENDANCE_INTERVAL.md)
- [FEAT-PROD-006 — Assess Historical Attendance Proof](../FEATURE-EXECUTION/FEAT-PROD-006_ASSESS_HISTORICAL_ATTENDANCE_PROOF.md)
- [FEAT-STOR-001 — Store Purchase and Entitlement Grant](../FEATURE-EXECUTION/FEAT-STOR-001_STORE_PURCHASE.md)
- [FEAT-STOR-002 — Entitlement Lifecycle Transition](../FEATURE-EXECUTION/FEAT-STOR-002_ENTITLEMENT_LIFECYCLE_TRANSITION.md)
- [FEAT-STOR-003 — Insurance Claim Lifecycle](../FEATURE-EXECUTION/FEAT-STOR-003_INSURANCE_CLAIM_LIFECYCLE.md)
- [FEAT-STOR-004 — Direct Entitlement Grant](../FEATURE-EXECUTION/FEAT-STOR-004_DIRECT_ENTITLEMENT_GRANT.md)
- [FEAT-STOR-007 — Insurance Coverage Renewal](../FEATURE-EXECUTION/FEAT-STOR-007_INSURANCE_COVERAGE_RENEWAL.md)
- [FEAT-SUP-001 — Issue Submission and Escalation](../FEATURE-EXECUTION/FEAT-SUP-001_ISSUE_SUBMISSION_AND_ESCALATION.md)
- [FEAT-SUP-002 — Class Announcement Management](../FEATURE-EXECUTION/FEAT-SUP-002_CLASS_ANNOUNCEMENT_MANAGEMENT.md)

### Specifications (SPEC)
- [SPEC-DES-001 — Design System and Visual Identity](../SPEC/SPEC-DES-001_DESIGN_SYSTEM_AND_VISUAL_IDENTITY.md) — v2.6: the Hugo developer-docs site is a brand surface subordinate to the token layers it loads.
- [SPEC-DES-002 — HTTP Error Page Presentation](../SPEC/SPEC-DES-002_HTTP_ERROR_PAGE_PRESENTATION.md) — v1.0: presentation of application-generated HTTP error pages (layout, tokens, icons, alert levels, default theme).
- [SPEC-DISPLAY-001 — Display Metadata Resolver](../SPEC/SPEC-DISPLAY-001_DISPLAY_IDENTITY_METADATA_RESOLVER.md)
- [SPEC-IDEN-001 — Username Retention Verification](../SPEC/SPEC-IDEN-001_USERNAME_RETENTION_VERIFICATION.md) — incorporated by FEAT-IDEN-002; memory-only setup staging, retrieval verification and page-bound proof.
- [SPEC-IDEN-002 — Credential Lifecycle Protocol](../SPEC/SPEC-IDEN-002_CREDENTIAL_LIFECYCLE_PROTOCOL.md) — incorporated by DOM-IDEN-003 and INV-ARC-019. Covers local WebAuthn verification, lifecycle state, atomic teacher destruction and validation.
- [SPEC-ECON-001 — Savings Interest Accrual and Disbursement Specification](../SPEC/SPEC-ECON-001_SAVINGS_INTEREST_ACCRUAL_AND_DISBURSEMENT_SPECIFICATION.md)
- [SPEC-ECON-002 — Economic Policy Visibility and Disclosure](../SPEC/SPEC-ECON-002_ECONOMIC_POLICY_VISIBILITY_AND_DISCLOSURE.md)
- [SPEC-ECON-003 — Economic Engine Calculation and Reference Specification](../SPEC/SPEC-ECON-003_ECONOMIC_ENGINE_CALCULATION_AND_REFERENCE_SPECIFICATION.md)
- [SPEC-INV-001 — Invariant Enforcement via Continuous Integration](../SPEC/SPEC-INV-001_INVARIANT_ENFORCEMENT_VIA_CI.md)
- [SPEC-ITR-001 — Interpretation Observation Specification](../SPEC/SPEC-ITR-001_INTERPRETATION_OBSERVATION_SPECIFICATION.md)
- [SPEC-LED-001 — Ledger Verification Proof Surfaces](../SPEC/SPEC-LED-001_LEDGER_VERIFICATION_PROOF_SURFACES.md)
- [SPEC-LED-002 — Command Idempotency Reservation and Structural Enforcement](../SPEC/SPEC-LED-002_COMMAND_IDEMPOTENCY_RESERVATION_AND_ENFORCEMENT.md)
- [SPEC-OPS-001 — Reversal, Void, and Transaction Finality Specification](../SPEC/SPEC-OPS-001_REVERSAL_AND_VOID.md)
- [SPEC-OPS-002 — External Status Persistence Model](../SPEC/SPEC-OPS-002_EXTERNAL_STATUS_PERSISTENCE_MODEL.md) — v1.7: 30-day observed request-error rollup semantics; retains `AWARE` notice state.
- [SPEC-OPS-003 — Application Observability Contract](../SPEC/SPEC-OPS-003_APPLICATION_OBSERVABILITY_CONTRACT.md)
- [SPEC-OPS-004 — System Administration Console](../SPEC/SPEC-OPS-004_SYSTEM_ADMINISTRATION_CONSOLE.md)
- [SPEC-OPS-005 — Feature Health Evidence (internal integrity)](../SPEC/SPEC-OPS-005_FEATURE_HEALTH_EVIDENCE.md)
- [SPEC-OPS-006 — Public Request Monitoring](../SPEC/SPEC-OPS-006_PUBLIC_REQUEST_MONITORING.md) — v1.9 (2026-12-09): public availability requires privacy-bounded scheduler execution evidence. v1.8 (owner ruling 2026-11-24): the sampler excludes the `/teapot` 418 easter egg. v1.7 (2026-11-23): 30-day 4xx/5xx error distribution, non-overlapping counts, last observation windows and explicit coverage replace historical reliability scores. v1.5 (owner ruling 2026-10-21): the endpoint check fails only on an HTTP 5xx; a 429, 404 or other refusal is UNKNOWN `HTTP_REFUSED`, never `Mostly unavailable`. v1.4 (ratified 2026-10-02): a Hall passes line; 404s on the hall-pass approve, reject and cancel routes count as failed requests at 3 or more and above 2%, on the card and the hero. v1.3: plain-language hero states and area labels, Under maintenance from the access-gate check.
- [SPEC-OPS-007 — HTTP Error Communication](../SPEC/SPEC-OPS-007_HTTP_ERROR_COMMUNICATION.md) — v1.0: approved content, actions, outcome notice and support references for application-generated HTTP error responses.
- [SPEC-PROD-001 — Attendance Interval Eligibility and Payroll Correction](../SPEC/SPEC-PROD-001_ATTENDANCE_INTERVAL_ELIGIBILITY_AND_PAYROLL_CORRECTION.md) — incorporated by DOM-PROD-001/DOM-LED-001 and FEAT-PROD-003/005/006 for canonical interval eligibility, exact historical reconstruction/graph attribution and atomic correction.
- [SPEC-PROD-002 — Historical Attendance Proof Assessment](../SPEC/SPEC-PROD-002_HISTORICAL_ATTENDANCE_PROOF_ASSESSMENT.md) — incorporated by owning PROD/Ledger/Operations/Policies contracts and FEAT-PROD-006/005/003: pure assessment, distinct immutable-source historical reconstruction and existing atomic correction; original canonical lineage remains separately reported.
- [SPEC-SEC-001 — Credentials and Identity Lookup Code Contract](../SPEC/SPEC-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_CODE_CONTRACT.md)
- [SPEC-STORE-001 — Store Product Policy Payload Schema](../SPEC/SPEC-STORE-001_PRODUCT_POLICY_PAYLOAD_SCHEMA.md)
- [SPEC-TEST-001 — Canonical Test Initializer](../SPEC/SPEC-TEST-001_CANONICAL_TEST_INITIALIZER.md)
- [SPEC-TEST-002 — Canonical Test Identities](../SPEC/SPEC-TEST-002_CANONICAL_TEST_IDENTITIES.md)
- [SPEC-TIME-001 — Canonical Temporal Resolver](../SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md)
- [SPEC-UI-001 — Canonical Page Rendering Specification](../SPEC/SPEC-UI-001_PAGE_RENDERING_SPECIFICATION.md)

### Standards & Procedures (SOP)
- [SOP-CORE-000 — Standard Operating Procedures Foundation](SOP-CORE-000_Sop_Foundation.md)
- [SOP-DOC-000 — Documentation Standard](SOP-DOC-000_DOCUMENTATION_STANDARD.md)
- [SOP-DOC-001 — Documentation Index](SOP-DOC-001_DOCUMENTATION_INDEX.md)

### Procedures — Database (SOP-DB)
- [SOP-DB-001 — Database Migration Specifications](DATABASE/SOP-DB-001_Migration_Specifications.md)
- [SOP-DB-002 — Deprecated Symbols Registry](DATABASE/SOP-DB-002_Deprecated_Symbols_Registry.md)
- [SOP-DB-003 — Schema Change Gate](DATABASE/SOP-DB-003_Schema_Change_Proposals.md)
- [SOP-DB-004 — Live-v2 Migration Contract](DATABASE/SOP-DB-004_Live_V2_Migration_Contract.md)
- [SOP-DB-005 — Database Backup and Restore](DATABASE/SOP-DB-005_Database_Backup_And_Restore.md) — v1.3 (2026-12-26; points on the drive only, pre-release points temporary). v1.2 (2026-12-22; credential-empty restore admission). v1.0 (2026-11-25): scheduled, encrypted, verified recovery points on an encrypted external drive from the operator's computer; one copy of the newest verified point; no restore of destroyed identities. Installed 2026-12-01.

### Procedures — Deployment (SOP-DEP)
- [SOP-DEP-001 — v2 Live-Test Runbook](DEPLOYMENT/SOP-DEP-001_Live_Test_Runbook.md) — v2.16: verify real scheduler execution and domain completion with explicit log-level prerequisites. v2.13: initial-host and rehearsal scope; §VI lists `CONFIGURATION_EXPORT_KEY`; §XI points to the two browser-validation templates; §XI.A no cross-scope attempts on a host serving live classes.
- [SOP-DEP-001A — Initial Deployment Browser Validation](DEPLOYMENT/SOP-DEP-001A_Initial_Deployment_Browser_Validation.md) — v1.3: first deployment, rehearsal host or owner-designated full validation; every item evidenced before the gate opens; validation is development and operations alone (§V.5).
- [SOP-DEP-001B — Release Functional Browser Validation](DEPLOYMENT/SOP-DEP-001B_Release_Functional_Browser_Validation.md) — v1.3: every other release; scope from the release diff (directly changed, connected, known problem); out-of-scope features need no row; validation is development and operations alone, and no check expects a teacher or student to act (the operator may use a test account of their own in a live class); the required check follows what the release changed (browser for what a browser observes, server-side evidence of the changed behaviour for server-only changes); each row separates evidence type from result.
- [SOP-DEP-002 — Production Release Runbook](DEPLOYMENT/SOP-DEP-002_Production_Transition_Runbook.md)
- [SOP-DEP-003 — User Guide Publication](DEPLOYMENT/SOP-DEP-003_User_Guide_Publication.md)

### Procedures — DevOps (SOP-DEV)
- [SOP-DEV-001 — Refactor Best Practices](DEVOPS/SOP-DEV-001_REFACTOR_BEST_PRACTICES.md)
- [SOP-DEV-002 — Canonical Domain Construction and Reconstruction Workflow](DEVOPS/SOP-DEV-002_CANONICAL_DOMAIN_CONSTRUCTION_AND_RECONSTRUCTION_WORKFLOW.md)

### Procedures — Operations (SOP-OPS)
- [SOP-OPS-001 — Service Status and Incident Communication](OPERATIONS/SOP-OPS-001_SERVICE_STATUS_AND_INCIDENT_COMMUNICATION.md)
- [SOP-OPS-002 — Support IFTTT Notification Setup](OPERATIONS/SOP-OPS-002_SUPPORT_IFTTT_NOTIFICATION_SETUP.md)

### Procedures — Security (SOP-SEC)
- [SOP-SEC-001 — Credentials and Identity Lookup Operations](SECURITY/SOP-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_OPERATIONS.md)
- [SOP-SEC-002 — SAST Findings Review and Disposition](SECURITY/SOP-SEC-002_SAST_FINDINGS_REVIEW_AND_DISPOSITION.md)

### Procedures — Testing (SOP-TEST)
- [SOP-TEST-001 — Validation Execution and Reporting](TESTING/SOP-TEST-001_Validation_Execution_And_Reporting.md)
- [SOP-TEST-002 — Accessibility Validation and PR Gate](TESTING/SOP-TEST-002_Accessibility_Validation_And_PR_Gate.md)
- [SOP-TEST-003 — Test Creation](TESTING/SOP-TEST-003_Test_Creation.md)
- [SOP-TEST-004 — Release Evidence and Compatibility Validation](TESTING/SOP-TEST-004_Release_Evidence_And_Compatibility_Validation.md)

### Maps (MAP)
- [MAP-ADV-001 — Adversarial Evidence Documentation Protocol](../MAP/MAP-ADV-001_ADVERSARIAL_EVIDENCE_DOCUMENTATION_PROTOCOL.md)
- [MAP-CORE-001 — Domain to FEAT Capability Map](../MAP/MAP-CORE-001_DOMAIN_TO_FEAT_CAPABILITY_MAP.md)
- [MAP-UI-001 — Template to FEAT Wiring Map](../MAP/MAP-UI-001_TEMPLATE_TO_FEAT_WIRING_MAP.md)
- [MAP-UI-002 — Request Context and View Model Pipeline](../MAP/MAP-UI-002_REQUEST_CONTEXT_AND_VIEW_MODEL_PIPELINE.md)

### Reference (REF)
- [REF-API-001 — HTTP Interface Reference](../REFERENCE/REF-API-001_HTTP_INTERFACE_REFERENCE.md)
- [REF-DES-001 — Visual Identity History](../REFERENCE/REF-DES-001_VISUAL_IDENTITY_HISTORY.md)
- [REF-TERM-001 — Developer Vocabulary](../REFERENCE/REF-TERM-001_DEVELOPER_VOCABULARY.md)
- [REF-TERM-002 — User Vocabulary](../REFERENCE/REF-TERM-002_USER_VOCABULARY.md)

### Principles (PRN)
- [PRN-PHL-001 — Design Principles, Philosophy, and Memory](../PRINCIPLES/PROJECT_PHILOSOPHY/PRN-PHL-001_Design_Principles_And_Project_History.md)
- [PRN-PHL-002 — Classroom Token Hub Open-Source Philosophy](../PRINCIPLES/PROJECT_PHILOSOPHY/PRN-PHL-002_Classroom_Token_Hub_Open_Source_Philosophy.md)
- [PRN-SNP-001 — Why Classroom Token Hub Does Not Implement SSO](../PRINCIPLES/SECURITY_AND_PRIVACY/PRN-SNP-001_Why_Classroom_Token_Hub_Does_Not_Implement_SSO.md)
- [PRN-SNP-002 — Trust-Based Account Recovery](../PRINCIPLES/SECURITY_AND_PRIVACY/PRN-SNP-002_Trust_Based_Account_Recovery.md)

### Related tracking records (unnumbered)

These are descriptive records, not registered documents. They are listed because the sections above
cite them and a reader following an argument needs to reach them.

They are given as repository paths rather than links. `docs/TRACKING/` holds dated working state and
is not published to the documentation site, so a link here would resolve in the repository and 404
on the site — and a normative index is the wrong place to depend on a descriptive record's being
published at all.

- `docs/TRACKING/BATCH-B_OPERATIONS_VERIFIER_POLICY_DECISION_PACKAGE_20260901.md` — Operations freshness, aggregation, and evidence-registry owner decisions
- `docs/archive/v2-tracking-2026/V2_INVARIANT_VERIFIER_RECONCILIATION_20260831.md` — v1 economic checker to v2 verifier disposition (archived 2026-09-28; its §VIII records the reconciliation as closed)

---

## VI. Legacy Specifications (v1 — Archived)

**Every document formerly listed in this section is archived.** This section previously read
"these legacy specifications remain active for reference during the transitional phase of the V2
port" and then listed roughly 90 links: the `ARC-*` architecture specs, the v1 `FEATURES/*` and
`DOMAINS/*` trees, the `SEC-*` audit corpus, and the v1 deployment/database SOPs. Of those links,
about two-thirds resolved to nothing at all — the paths pointed at repository-root directories
(`ARCHITECTURE/`, `FEATURES/`, `SECURITY/`) that have not existed since the v2 reorganization — and
the remainder pointed into `docs/archive/` without saying so.

An unlabelled link to archived material is indistinguishable from a citation of current authority
(`SOP-DOC-000` §V, *Citing archived material*), and a link that resolves to nothing is
indistinguishable from one that was satisfied. Enumerating them here reproduced both failures at
once, so the enumeration is removed rather than repaired.

The material itself is preserved and browsable:

| Archive location | Contents |
|---|---|
| `docs/archive/v1-architecture/` | Early v1 identity and core architectural specs (`ARC-*`) |
| `docs/archive/v1-docs/` | v1 security audits (`SEC-*`), deployment SOPs, `ARC-*` specs, `FEATURES/*`, `DOMAINS/*` |
| `docs/archive/v1-development/` | v1→v2 migration planning and legacy schema analysis |
| `docs/archive/v2-tracking-2026/` | Superseded v2 tracking, audits, and migration plans, including the pre-launch ship tracker `PRODUCTION_READINESS_2026-09.md` (archived 2026-09-28) |
| `docs/archive/STANDARD_OPERATING_PROCEDURES/` | Retired SOPs, at their original namespace paths (`DATABASE/`, `DEPLOYMENT/`, `DEVOPS/`) |
| `docs/archive/MAP/` | Retired maps: `MAP-CLASS-002` (class-scope normalization target, archived 2026-09-28; its `class_id`-first target is the current model under INV-ARC-019 and DOM-IDEN-001) |
| `docs/archive/PHASE_PLANNING/` | Phase 3–5 roadmaps and store domain implementation tracking |
| `docs/archive/github-pages/` | Historical GitHub Pages landing site assets |

None of it is authority. For current architecture read `docs/INVARIANT/`; for current domain truth
read `docs/DOMAIN/`; for current procedures read the SOP sections above.

## VII. Informative Logs (LOG)

**The `LOG-*` namespace and the `docs/LOGS/` tree no longer exist.** They were removed on 2026-09-05
to prevent v1 material from being cited as authority. Nothing in this repository should link into
`docs/LOGS/`; the five entries formerly listed here resolved to deleted files.

Their surviving content lives at:

| Removed | Now |
|---|---|
| `LOG-REL-002_Changelog_Mirror` | Root `CHANGELOG.md` — maintained for developers and deliberately **not** published to the documentation site |
| `LOG-ARC-031_Project_History` | [PRINCIPLES/PROJECT_PHILOSOPHY/PRN-PHL-001](../PRINCIPLES/PROJECT_PHILOSOPHY/PRN-PHL-001_Design_Principles_And_Project_History.md) |
| `LOG-REL-003` / `LOG-REL-016` release notes | Root `CHANGELOG.md` version sections |
| `LOG-DEP-022_Scripts_Operations_Reference` | Not carried forward |

---

## VIII. Change Notes

**Version 3.107 (2027-01-02):**
- Register FEAT-STOR-002 v2.8: §IX.D excepts denial of a delayed-use redemption request from the bar on revoking a `PERK` entitlement, following DOM-STORE-001 §VIII.E.4.
- Register SPEC-STORE-001 v1.8: rent-granted entitlements end at the instant the seat's rent becomes past due, and none are granted while any is past due (owner ruling 2026-12-31).
- Register DOM-OBL-001 v3.8 and DOM-STORE-001 v5.15: rent is past due from the end of the due date's class day, rent perks end then and are not restored, and an assessed late fee is part of its rent bill, including under waiver (owner ruling 2026-12-31). The late-fee grace period counts from the end of the due date; rent perks change over when the due date ends, and a payment or waiver recorded while rent is disabled earns no new grant; a rent bill takes one late fee and recurring late fees are removed (owner rulings 2027-01-01).
- Register DOM-POL-001A v2.8 and FEAT-STOR-007 v1.3, and extend DOM-OBL-001 v3.8 and DOM-STORE-001 v5.15: every obligation, insurance premiums included, is past due from the end of the class-local day of its due date (owner ruling 2027-01-01). DOM-OBL-001 §IX.3 is reworded so the period boundary opens the period and §VIII alone says when nonpayment consequences begin.

**Version 3.106 (2027-01-02):**

- Register DOM-CORE-001 v1.6: the requirement that every change to a `DOM-*` document be reflected in the summary is removed; an amendment is recorded within the amended document (owner ruling 2027-01-02).

**Version 3.105 (2026-12-31):**

- Register DOM-SUP-001 v1.14: historical `sysadmin_notes` served both general updates and teacher-facing developer resolutions (owner ruling 2026-12-31).

**Version 3.104 (2026-12-31):**
- Register INV-ARC-022 v1.2 (§V.10: routine reads across authenticated and public HTML, fragments, JSON and polling). Owner ruling 2026-12-31, with the 2026-12-29 read rulings it does not contradict.

**Version 3.103 (2026-12-31; amended 2027-01-02 before merge):**
- Register owner ruling 2026-12-31 (test state and transitional migration tests): SPEC-TEST-002 v2.4 (§IX.A, ordinary domain tests use current lawful configuration; §IX.B, transitional migration tests and their retirement), SPEC-TEST-001 v1.4 (§XI.C governs deliberately constructing impossible system state; input rejected through a legitimate interface is an ordinary test) and SOP-TEST-004 v1.3 (§X.1, the fixed v2.5.0 fixture floor is removed). SPEC-TEST-002 §IX.A/§IX.B keep two sentences of the 2026-12-29 ruling (no constraint added merely to permit a test; no historical evidence manufactured under a production command name). Owner ruling 2027-01-02: §IX.B distinguishes transitional tests that depend on teacher configuration migration from those that do not wait on teachers.

**Version 3.102 (2026-12-31; amended 2027-01-02 before merge):**
- Register DOM-OBL-001 v3.7 §X (actor and target of rent, premium and waiver; an automatic premium payment names the student, mechanism `SYSTEM`), DOM-LED-001 v2.21 §VII.3 (scheduled savings interest: determined by Class Configuration, teacher seat actor, saver beneficiary, mechanism `SYSTEM`), DOM-STORE-001 v5.14 §VII.A (unmet collective-goal refund: teacher actor, contributor target, mechanism `SYSTEM`), DOM-IDEN-003 v2.20 §IX.A (scheduled retention is one atomic account destruction per eligible account) and DOM-OPS-001 v2.22 (nightly platform maintenance belongs to no class; audit chain verification is per chain with no teacher actor; INV-OPS-005A, one scope per verification execution). Owner rulings 2026-12-29, 2026-12-31, 2027-01-01 and 2027-01-02.

**Version 3.101 (2026-12-30):**
- Register owner rulings 2026-12-29 (product versioning authority; documentation readiness): SOP-DEP-002 v1.34 (§VII.D, sole authority for product release classification, semantic versioning and tagging, with PATCH, MINOR and MAJOR decided by the release approver from what users must newly understand; §VII.E, verified user guides as a release requirement) and SOP-DB-004 v1.6 (retitled Live-v2 Migration Contract and renamed; §X no longer assigns a version; §VIII.3 clarified as governing contraction only; classification, evidence and recovery rules unchanged). SOP-DB-001 v1.10, SOP-DB-003 v1.5, SOP-DEP-001 v2.18 and SOP-TEST-004 v1.2 follow the reference.

**Version 3.100 (2026-12-30):**
- Register DOM-IDEN-006 v1.5 (intended-class assertion on non-safe teacher requests) and REF-TERM-001 v1.5. Owner ruling 2026-12-28.

**Version 3.99 (2026-12-30):**
- Register DOM-IDEN-003 v2.19 and FEAT-CLASS-006 v1.3. The owner requires fresh authenticator proof for class destruction even when the teacher account survives.

**Version 3.98 (2026-12-30):**
- Register SPEC-TEST-001 v1.3: aligned with the test initializer that provisions through the application's real pages (source files, `initialize_custom`, the migrated and preset template databases, custom scenarios without hand-added rows), and §XI, test instrumentation: tests may control the conditions under which the application operates but must not substitute their own implementation of application behavior; deliberately invalid input is a separate, owner-authorized category. Owner rulings 2026-12-30.
- Register SPEC-TEST-002 v2.3: aligned with SPEC-TEST-001 v1.3. Provisioning and sign-in happen on real pages; the exception that let a test add `Seat` rows by hand is removed; deliberately invalid state is governed by SPEC-TEST-001 §XI.C. Owner ruling 2026-12-30.

**Version 3.97 (2026-12-27):**
- Register SOP-DB-005 v1.3 and SOP-DEP-002 v1.33: backups are written to the encrypted drive only; the scheduled point is the main backup and a pre-release point is kept only until the next one. Owner ruling 2026-12-26.

**Version 3.96 (2026-12-27):**
- Register INV-ARC-015 v2.4 and SPEC-TIME-001 v1.4: calendar days are counted only by the resolver, through `calendar_days_between`.

**Version 3.95 (2026-12-26):**
- Register SPEC-ECON-003 v2.8: one rounded Jobs payout reference, the authority of Jobs guidance, and no percentage allowance without a CWI.

**Version 3.94 (2026-12-26):**
- Register SPEC-ECON-003 v2.7: one "Ignore CWI warning" rule for the health summary, the live warning and the pricing review.

**Version 3.93 (2026-12-26):**
- Register the v2 Jobs contracts under the owner rulings of 2026-12-23: new DOM-JOB-001 v1.0 and FEAT-JOB-001 v1.0, with DOM-LED-001 v2.20, DOM-POL-001A v2.7, DOM-CLASS-002 v2.2, DOM-CLASS-003 v2.8, DOM-CORE-001 v1.5, DOM-CORE-002 v1.26, DOM-OPS-002 v1.18, FEAT-LED-002 v2.6, FEAT-CLASS-005 v1.6, FEAT-CLASS-006 v1.2, FEAT-IDEN-006 v1.1, FEAT-IDEN-007 v1.4, SPEC-ECON-002 v2.3, SPEC-ECON-003 v2.6, SPEC-ITR-001 v1.8, SPEC-CLASS-001 v1.2, SPEC-LED-002 v1.4 and REF-TERM-001 v1.4. These describe target behavior; Jobs is not implemented.

**Version 3.92 (2026-12-26):**

- Register SOP-DEV-002 v1.1 under its new title: the domain workflow governs construction as well as reconstruction. SOP-CORE-000 v1.5 describes the subdivision accordingly.

**Version 3.91 (2026-12-26):**

- Register DOM-SUP-001 v1.13, FEAT-SUP-001 v1.2, SOP-OPS-002 v1.2 and SPEC-OPS-004 v1.11 for requester access, successive developer review, teacher-controlled publication and terminal closure.

- Register FEAT-SUP-001 v1.3 for the class-scoped Student Issues navigation count.

**Version 3.90 (2026-12-24):**

- Register DOM-STORE-001 v5.13, DOM-CORE-002 v1.25, FEAT-STOR-001 v3.4, FEAT-STOR-002 v2.7 and FEAT-LED-002 v2.5: a collective goal's outcome is a class-owned, append-only record, and an unclaimed contributor is settled after the seat is claimed again (owner ruling 2026-12-24).

**Version 3.89 (2026-12-23):**

- Register FEAT-LED-002 v2.4, SPEC-OPS-001 v1.5, DOM-STORE-001 v5.12, DOM-PROD-001 v1.19, DOM-SUP-001 v1.12, DOM-OBL-001 v3.5, DOM-ITR-001 v1.14, FEAT-PROD-001 v1.6, FEAT-PROD-003 v1.9, FEAT-STOR-001 v3.3, FEAT-STOR-002 v2.6, FEAT-STOR-003 v1.7 and SPEC-PROD-001 v1.6: only listed operations may be reversed, judged by provenance; automatic payroll is corrected only through its attendance; refund-and-keep is withdrawn; collective goals are open, met or redeemed (owner ruling 2026-12-23).

**Version 3.88 (2026-12-23):**
- Register the owner ruling that checking/savings transfers cannot be reversed: FEAT-LED-002 v2.3, FEAT-LED-005 v1.5 and SPEC-OPS-001 v1.4.

**Version 3.87 (2026-12-22):**
- Register the owner-approved local WebAuthn amendments to Identity invariants, credential contracts and database restore procedures, including DOM-OPS-001 v2.21.

**Version 3.86 (2026-12-22):**
- Register SOP-DEP-002 v1.32: the production CI key's gate accepts the login notice with levels beside the previous one until that is retired.
- Register owner approval 2026-12-22 (one login page notice with levels): DOM-OPS-001 v2.20 (§Login Page Notice: closed levels, fixed presentation, host-enforced payload contract, no history or delivery guarantee; replaces the single-message maintenance notice), SPEC-DES-001 v2.8 (§IX Login page notice; Reminder uses the existing `--steward-blue`) and SOP-OPS-001 v1.3 (when and how to publish it).

**Version 3.85 (2026-12-20):**
- Register INV-ARC-016 v2.4 and DOM-OPS-002 v1.16: integrity status is the derived `invariant_verification` outcome, produced by one read-only execution per chain scope and read by `/health/status` (D-3c, owner rulings AC-3, AC-4, AC-7).

**Version 3.84 (2026-12-20):**
- Register DOM-OPS-002 v1.15: the nightly audit chain walk runs to the stored head, and `VERIFIED` means the complete chain (D-3).

**Ratified v3.83 · 2026-12-16 · #1972.** Coordinate atomic local teacher destruction and independent hourly reconciliation across INV-ARC-019 v1.9, DOM-IDEN-003 v2.17, DOM-IDEN-005 v2.5, DOM-OPS-002 v1.14, FEAT-CORE-000 v1.5, FEAT-IDEN-007 v1.2, FEAT-IDEN-106 v1.5, FEAT-IDEN-107 v1.6, FEAT-IDEN-108 v1.1 and SPEC-IDEN-002 v1.5.

- Coordinate FEAT-CLASS-001 v0.3, FEAT-CLASS-006 v1.1, FEAT-IDEN-002 v2.4, FEAT-IDEN-003 v1.2, FEAT-IDEN-004 v1.5, FEAT-IDEN-006 v1.0 and FEAT-IDEN-009 v1.1 for shared membership, session and recovery lock ordering. FEAT-IDEN-007 and SPEC-IDEN-002 consume destruction authority only at commit.

**Version 3.82 (2026-12-09):**
- Register SPEC-DES-002 v1.0 and SPEC-OPS-007 v1.0: the HTTP error-page presentation and communication contracts, from the owner's error-page decisions D1–D7, the D3 review, and the 2026-12-09 rulings on the 418 page, the wait time, the safe destination for unrecognized visitors, the generic wording, and scope. Incorporated into INV-ARC-020 v1.4, DOM-OPS-001 v2.19, SPEC-DES-001 v2.7 and SPEC-OPS-004 v1.9.
- Archive the HTTP error-page decision package (`docs/archive/v2-tracking-2026/`). Its ratification plan is complete, and the specifications above replace it.

**Version 3.81 (2026-12-09):**

- Register DOM-OPS-001 v2.18, SPEC-OPS-003 v1.3, SPEC-OPS-006 v1.9 and SOP-DEP-001 v2.16: scheduler recovery and privacy-bounded executor liveness required for public availability; completion evidence and log-level prerequisites.

**Version 3.80 (2026-12-06):**

- Register owner direction 2026-12-06 (release and self-hosting assurances separated): SOP-DEP-002 v1.31 (§VII.B: software release, upstream production deployment and supported self-hosting established independently; per-release self-hosting validation designation, with Validation withdrawn rather than support withdrawal; recommended release for running installations, moved only once tagged; security notices with a vendor-neutral pre-upgrade exposure rule) and SOP-TEST-004 v1.1 (§VI.1, validation separate from release; per-path evidence; prioritized upgrade rehearsal for a recommended but unvalidated release). First used for v2.7.1.

**Version 3.79 (2026-12-03):**

- Register owner approval 2026-11-29 (release evidence inheritance): INV-ARC-017 v1.4 (§V.A, evidence inheritance as a general validation principle), new SOP-TEST-004 v1.0 (release evidence and compatibility validation: five validation dimensions, two routine rehearsals per release, automated skipped-release validation on historical fixtures, synthetic keysets, structural fingerprint, invalidation and matrix evidence classes), and reference-only amendments SOP-TEST-001 v1.2, SOP-DB-004 v1.5 and SOP-DEP-002 v1.30. No tooling is introduced; v2.7.0 is unaffected.

**Version 3.78 (2026-12-01):**
- SOP-DB-005 v1.1: D6 uses one YubiKey (owner ruling 2026-12-01); installed the same day.

**Version 3.77 (2026-11-28):**

- Register owner approval 2026-11-28 (credential compliance gate enforcement and the Security page): SOP-DEP-002 v1.28 (§VII.C: the dependency-gated pyotp migration is superseded by the credential compliance gate, DOM-IDEN-003 §VII.A; the rule against accelerating a credential migration is kept), SPEC-OPS-004 v1.8 (§6.1: the Passkeys navigation destination becomes Security, covering passkeys and the authenticator app), SPEC-TEST-001 v1.2 and SPEC-TEST-002 v2.2 (canonical teachers and sysadmins are credential-compliant by default; noncompliant principals are explicit scenarios).

**Version 3.76 (2026-11-27):**

- Register DOM-IDEN-003 v2.16, DOM-CORE-002 v1.23, FEAT-IDEN-106 v1.4 and SPEC-IDEN-002 v1.4: TOTP replacement is authorized by dedicated provider step-up evidence (purpose `totp-replace`) consumed against a stored single-use challenge, with a consumed-token receipt retained until its retention time and a point-of-use provider configuration check. Target behavior and its required validation; no live-provider ceremony is claimed.

**Version 3.75 (2026-11-27):**

- Register DOM-IDEN-003 v2.15, FEAT-IDEN-102 v1.4, FEAT-IDEN-107 v1.5 and SPEC-IDEN-002 v1.3. Owner ruling 2026-11-27: passkey replacement removed; replacement is enrollment followed by revocation. The rule that a principal always holds at least one activated passkey, and that revoking the last one is refused, is unchanged; TOTP replacement (FEAT-IDEN-106) is unchanged.

**Version 3.74 (2026-11-27):**

- Register owner authorization 2026-11-27 (removal of the signup-derived passkey enrollment capability; fresh TOTP authorizes every enrollment): DOM-IDEN-003 v2.14, FEAT-IDEN-101 v1.6, FEAT-IDEN-102 v1.3 and SPEC-IDEN-002 v1.2. Explicit cancellation and stale-operation protections are unchanged.

**Version 3.73 (2026-11-26):**

- Register owner rulings of 2026-11-26 (mandatory dual enrollment, TOTP seed-length floor, credential compliance gate): DOM-IDEN-003 v2.13, FEAT-IDEN-101 v1.5, FEAT-IDEN-102 v1.2, FEAT-IDEN-106 v1.3, FEAT-IDEN-107 v1.4, FEAT-CORE-000 v1.4, SPEC-SEC-001 v1.8, SPEC-IDEN-002 v1.1, SPEC-OPS-004 v1.7 (sysadmin personal credential management), DOM-CORE-002 v1.22 (`credential_operations`, `users.credential_generation`) and SOP-DEP-002 v1.27 (§VII.C pyotp gating). Target behavior, not implementation.

**Version 3.72 (2026-11-26), merge of the 2026-11-23 credential-lifecycle branch entry (originally numbered 3.64 on that branch):**

- Register FEAT-IDEN-108 v1.0 and SPEC-IDEN-002 v1.0 for unified credential reconciliation and lifecycle protocol.
- Coordinate INV-ARC-001/002/003 v1.2, INV-ARC-008 v1.4, INV-ARC-018 v1.7 and INV-ARC-019 v1.8: explicit principal/system scopes, local authentication authority, activation and minimal retention.
- Register DOM-IDEN-003 v2.12, DOM-IDEN-005/006 v2.4/v1.4, DOM-OPS-001/002 v2.16/v1.13 and FEAT-CORE-000 v1.3 for credential-generation, session, reconciliation and non-identifying outcome contracts.
- Register FEAT-IDEN-007 v1.1, FEAT-IDEN-101 v1.4, FEAT-IDEN-102 v1.1, FEAT-IDEN-105 v1.4, FEAT-IDEN-106 v1.2 and FEAT-IDEN-107 v1.3; distinguish atomic TOTP replacement from recoverable passkey replacement.
- Register SPEC-SEC-001 v1.7 and SPEC-OPS-004 v1.6; shared teacher/sysadmin validation is side-effect free. These amendments specify target behavior, not application implementation or deployment.
- Register DOM-OPS-001 v2.17 (reconciles the 2026-11-23 amendment with v2.16 documentation modernization; no substantive rule changed).

**Version 3.71 (2026-11-25):**
- Register SOP-DEP-002 v1.26: §VII.A step 2 lets an earlier full-suite result stand for a release SHA when only `CHANGELOG.md` or documentation changed since, with the applicable documentation tests run on the release SHA; any other change needs a new full suite. Untagged hotfixes take step 2 too, and the dispatch-before-suite exception is removed.

**Version 3.70 (2026-11-25):**
- Register SOP-DB-005 v1.0 (Database Backup and Restore): scheduled, encrypted, verified recovery points taken from the operator's computer (macOS or Linux) to an encrypted external drive with the existing `cth_db_backup.py`, the replacement-baseline purge after a destruction, and the eleven owner decisions issue #1639's failure-mode review required, all settled 2026-11-25.

**Version 3.69 (2026-11-25):**
- Register SOP-DEP-003 v1.0 (User Guide Publication) and SOP-DEP-002 v1.25: production serves user guides from a separately published documentation artifact. SOP-DEP-003 covers eligibility, compatibility with deployed behavior, droplet-side scope enforcement, deployment, rollback and evidence; SOP-DEP-002 step 10a publishes a release's guides before the gate reopens. Owner ruling 2026-11-25.

**Version 3.68 (2026-11-25):**
- Register SOP-DEP-002 v1.24 and SOP-DEP-001 v2.15: the supported fresh-install release is declared once in `migrations/fresh/supported_release.json`, kept separate from the latest stable release, and advanced only deliberately (SOP-DEP-002 §VII.B). New installations start from it and upgrade before classroom use (SOP-DEP-001 §IX.5). Owner ruling 2026-11-25.

**Version 3.67 (2026-11-25):**
- Register SOP-DB-001 v1.9 and SOP-DB-004 v1.4: schema eras and the v2 launch baseline (owner rulings 2026-11-24). The supported v2 lineage begins at the v2.0.0 launch revision `d7a3e9b1c5f2`; the 171 pre-launch revisions are provenance in `migrations/archive/v2_prelaunch/`; SOP-DB-001 §V.B is retired as an exception; SOP-DB-004 §V.1 now separates what production executed, what the lineage contains and what a new installation executes. Evidence: `docs/ops/audits/BASELINE_REPLACEMENT_2026-11-24.md`.

**Version 3.66 (2026-11-25):**
- Register FEAT-IDEN-009 (Identity Session Lifecycle) and FEAT-LED-003 (Ledger Settlement Sweep):
  both PRs that introduced these contracts (#1831, #1832) landed without adding their entries to
  this index, which `tests/dom/docs/test_documentation_index_complete.py` should have caught.
  Documents only; no content change to either FEAT.

**Version 3.65 (2026-11-24):**
- Register SPEC-OPS-006 v1.8: the status sampler excludes `/teapot`, the 418 easter egg, from request counts (owner ruling 2026-11-24).

**Version 3.64 (2026-11-24):**
- Register DOM-SUP-001 v1.11: `issues.eligible_for_reward` is physically dropped by migration `4fad9d362d0d`, completing the v1.10 bug-reward retirement (owner ruling 2026-10-27; issue #1678). `Issue.eligible_for_reward` no longer exists on the model.

**Version 3.63 (2026-11-23):**
- Register owner-approved SPEC-OPS-002 v1.7 and SPEC-OPS-006 v1.7: 30-day overall error observations replace 90-day reliability history, with non-overlapping totals and explicit coverage.

**Version 3.62 (2026-11-16):**

- Registered FEAT-IDEN-008 under the operator-only context defined in FEAT-CORE-000 v1.2.
- Updated DOM-OPS-002 v1.12 and FEAT-OPS-001 v1.1 for audit verification evidence.
- Updated SOP-DEP-001 v2.14 for current-release fresh database initialization and existing installation upgrades.

**Version 3.61 (2026-11-15):**
- Register PRN-PHL-002 v1.2: CTH's own, noncommercial definition of open source, held as a separate philosophy from the OSI definition (two non-overlapping circles); upstream contributions welcome but voluntary; informative only, grants no license, and the commercial-services permission it describes is not yet effective.

**Version 3.60 (2026-11-15):**
- Register FEAT-CORE-000 v1.2: seat scope stays the rule; §III.1.A names five exception classes (identity establishment including additional classroom creation, session boundary, principal lifecycle for manual and scheduled account deletion, system administration, out-of-band operator), each limited to listed operations with a governing citation; §III.4 records unresolved actor fields as absent; §III.5 defines workflows; §V.1 allows at most one FEAT per request. Owner ruling, 2026-11-15.

**Version 3.59 (2026-11-11):**
- Register SOP-DEP-001B v1.3 and SOP-DEP-001A v1.3: the validation-responsibility rule is that no check expects a teacher or student to act, not that no live class may be used; the operator may run a check in a live class through a test account the operator holds. Corrects the misstatement introduced in SOP-DEP-001B v1.1 and SOP-DEP-001A v1.2. Owner correction, 2026-11-11.

**Version 3.58 (2026-11-10):**
- Register DOM-ITR-001 v1.11, DOM-CORE-001 v1.4, DOM-CORE-002 v1.21, and SPEC-ITR-001 v1.7: correct the implementation-status appendices across all four documents, which described the cycle-record materialization writer (`materialize_interpretation_cycle`, invoked by `FEAT-PROD-004`) as absent from runtime; it has existed and been wired in since slice 8.3d. DOM-ITR-001's §XIII.b Historical Configuration Binding row is marked PARTIALLY RESOLVED, not fully resolved: `capture_reference_configuration` binds `hourly_pay_rate`/`policy` to the cycle boundary but reads `expected_weekly_hours`/`cwi` from the current, not boundary-scoped, Economic Engine. Status corrections only; no doctrine or invariant change.

**Version 3.57 (2026-11-08):**
- Register SOP-DEP-001A v1.2: validation is a development and operations responsibility as SOP-DEP-001B §V.A defines; teachers and students take no part, and on a host serving live classes no live class is used and live classroom activity is never orchestrated.

**Version 3.56 (2026-11-08):**
- Register SOP-DEP-002 v1.22 as the Production Release Runbook following the completed v2 launch; retain its source path and existing release safeguards.
- Register SOP-DEP-001 v2.13: distinguish initial-host/rehearsal setup from recurring production releases and remove the stale holding-page host assumption.
- Register SOP-DEP-001A v1.1, SOP-DB-004 v1.3, SOP-OPS-002 v1.1 and SOP-CORE-000 v1.4: update descriptions of the production release procedure without changing their operational requirements.
- Register SPEC-SEC-001 v1.6: identify the lookup encoding cutover as historical; the pre-launch absence of data is not permission to replace live credential data.
- Register INV-ARC-018 v1.6: §VII.2 governs what the application stores, not what a user types into a persisted free-text field; the platform attaches no PII to generated text and stays ignorant of what users enter.

**Version 3.55 (2026-11-08):**
- Register SOP-DEP-001B v1.2: the required check follows what the release changed in a feature, a browser check for what a browser observes and server-side evidence of the changed behaviour for server-only changes; classroom activity in its own course may satisfy a server-side check; a check that waits on a time boundary after the release window is *pending*, not a deviation; a release's checks are sub-issues of one parent Backlog issue, linked from the release record.

**Version 3.54 (2026-11-08):**
- Register SOP-DEP-001B v1.1: release validation is a development and operations responsibility; teachers and students take no part and live classroom activity is never orchestrated to satisfy a gate; server-side evidence establishes server behaviour only; *not exercised* is kept for a required check the operator could have run and did not.

**Version 3.53 (2026-11-07):**
- Register SPEC-PROD-001 v1.5: a payroll share's seconds truncate once over its members' exact durations (SPEC-TIME-001 v1.3), so frozen membership is consistent by the members' sum or that total.

**Version 3.52 (2026-11-06):**
- Register SOP-DEP-002 v1.21: a `new` release-notes tag; release notes gain a *New* section between Highlights and Fixed.

**Version 3.51 (2026-11-05):**
- Register SOP-DEP-002 v1.20: release records name no class by `class_id`, `join_code` or name (`DOM-OPS-001` §7); the step 8 balance baseline is one summary row with a fingerprint of the per-class table, not a row per class.

**Version 3.50 (2026-11-04):**
- Register DOM-STORE-001 v5.10, FEAT-STOR-004 v1.1, and FEAT-STOR-002 v2.5: independent teacher hall-pass adjustments limited to 100 passes per student per request, request replay protection, direct-grant-only removal, and purchased hall passes shown as available count and transaction rather than My Items.

**Version 3.49 (2026-11-04):**
- Register FEAT-LED-006 v1.0 (Apply Teacher Penalty), DOM-LED-001 v2.19, DOM-PROD-001 v1.15, DOM-OBL-001 v3.4, DOM-CORE-001 v1.3, DOM-CORE-002 v1.20, DOM-POL-001 v2.11 and DOM-ITR-001 v1.10: a teacher-applied fine is a Ledger `penalty`, not an obligation; there is no fine or reward catalog; the NSF fee was never an obligation (owner ruling 2026-11-04, issue #1701).

**Version 3.48 (2026-11-03):**
- Register DOM-STORE-001 v5.9, FEAT-STOR-003 v1.6, and SPEC-ECON-003 v2.4: weekly filing limits, rejection releases target reservations but retains allowance usage, atomic submission, and claim-level rejection of incomplete claims.

**Version 3.47 (2026-11-01):**
- Register DOM-STORE-001 v5.8 and FEAT-PROD-002 v1.2: a hall-pass request still open at the end of its class-local day closes like a rejection and consumes nothing, and an approved pass never left on reads Revoked once its day has ended, derived and never stored (owner ruling 2026-11-01).

**Version 3.46 (2026-10-28):**
- Register DOM-CORE-002 v1.19, DOM-POL-001 v2.10, DOM-POL-001A v2.6, FEAT-POL-001 v2.3, FEAT-CLASS-003 v0.4, SPEC-CLASS-001 v1.1 and SPEC-STORE-001 v1.7: configuration export includes rent-linked store products without their rent-product links; a product not directly purchasable imports HIDDEN with its terms unchanged (owner ruling 2026-10-28).

**Version 3.45 (2026-10-27):**
- Register DOM-OPS-001 v2.15: `classes.class_id`, `seats.id` and `users.id` stay inside the database; log lines, telemetry, operator-facing pages and URLs name a class by `class_public_id` or `join_code` and an actor by `seats.public_id`, including inside composed idempotency keys and correlation ids (owner ruling 2026-10-27).

**Version 3.44 (2026-10-27):**
- Register SOP-DEP-001 v2.12: `CONFIGURATION_EXPORT_KEY` joins the deployment secrets; class configuration export/import (SPEC-CLASS-001) refuses every transfer without it.

**Version 3.43 (2026-10-27):**
- Register DOM-LED-001 v2.18: `bug_reward` leaves INV-LED-017's closed `ledger_transaction.type` vocabulary with the retired sysadmin bug reward (owner ruling 2026-10-27). Migration `e3b7c1d9a2f4` re-creates `ck_ledger_transaction_type_closed_vocabulary` without it and refuses to run while any `bug_reward` row exists.

**Version 3.42 (2026-10-27):**
- Register DOM-SUP-001 v1.10 and SPEC-OPS-004 v1.5: the sysadmin bug reward is retired until badges are formally implemented (owner ruling 2026-10-27). Resolving an escalated issue returns it to the teacher and moves no money; `issues.eligible_for_reward` is no longer set, and is dropped by a later contract migration; `user_reports` loses its reward status and fields.

**Version 3.40 (2026-10-24):**
- Register SPEC-TIME-001 v1.3: `shift_calendar_days`, `localize_timestamp` and `same_instant` primitives; `elapsed_duration` truncates once; a decision may not compare timestamps directly; no private resolver wrappers; the resolver's `utc_now` is its internal clock and test seam (owner rulings 2026-10-24).
- Register SPEC-TEST-001 v1.1: tests take time from `tests/helpers/temporal.py`, thin wrappers over the production resolver.
- Register REF-TERM-001 v1.3: *Canonical Temporal Resolver* added; *Canonical Class Time* and *Class Day* follow SPEC-TIME-001 1.3.

**Version 3.39 (2026-10-23):**
- Register DOM-OPS-001 v2.14, SPEC-OPS-006 v1.6, SOP-DEP-001 v2.11 and SOP-DEP-002 v1.16: health endpoints are public and need no credential; while the Access gate is closed the status collector reads nothing from the application (owner ruling 2026-10-23).

**Version 3.38 (2026-10-22):**
- Register SPEC-ECON-001 v1.4, SOP-DB-001 v1.8 and SOP-DEP-002 v1.15: the backlog moved from the post-launch tracker (archived to `docs/archive/v2-tracking-2026/POST_LAUNCH_TRACKER_2026.md`) to GitHub Issues and the CTH Backlog project; release-record follow-ups are filed as issues.

**Version 3.37 (2026-10-22):**
- Register SOP-DEP-002 v1.14: CHANGELOG entries carry a release-notes section tag; release notes are rendered as Highlights, Fixed, Security & Reliability, Accessibility and Internal Changes.

**Version 3.36 (2026-10-22):**
- Register SOP-DEP-002 v1.13: §VII.A step 7 closes the pre-release SSH tunnel to production (`prerelease.sh restore`, or `close-tunnel` for an abandoned run).

**Version 3.35 (2026-10-22):**
- Register SOP-DEP-001A v1.0 (Initial Deployment Browser Validation) and SOP-DEP-001B v1.0 (Release Functional Browser Validation), extracted from SOP-DEP-001 §XI with separate mechanisms: initial deployment requires every item; a release checks directly changed, connected and known-problem features. Register SOP-DEP-001 v2.10 (§XI points to the templates) and SOP-DEP-002 v1.12 (§VIII uses them). Owner rulings, 2026-10-22 (v2.3.0).

**Version 3.34 (2026-10-21):**
- Register SPEC-OPS-006 v1.5: the endpoint check is FAIL (`HTTP_UNAVAILABLE`) only on an HTTP 5xx; any other non-redirect, non-authentication HTTP error (e.g. 429, 404) is UNKNOWN under the new closed diagnostic `HTTP_REFUSED` (owner ruling 2026-10-21).

**Version 3.33 (2026-10-19):**
- Register DOM-LED-001 v2.17: deploys the DB `CHECK` constraint half of INV-LED-017 (migration `a4d7e9c2f1b6`, `ck_ledger_transaction_type_closed_vocabulary`), enumerating the invariant's own canonical/legacy table as the only lawful `ledger_transaction.type` values (`NULL` still permitted). Closes the set of lawful values; does not yet enforce canonical spelling on new rows (the write-time casing validator is separate, later scope). Also registers FEAT-LED-005 v1.3 (reconciles this PR's and #1599's independently-recorded v1.2 histories into one: both the route/registry cutover and the DB `CHECK` constraint have now landed) and SPEC-ITR-001 v1.6 (§6.6/P4 updated to reflect the constraint's partial enforcement). No existing row's `type` value changes. PR 5 of the approved PR sequence from the SYSTEM_ORIGINATED_FEAT_CODES investigation.

**Version 3.32 (2026-10-18):**
- Register the `FEAT-LED-005` route cutover (internal-transfer route now opens `FEAT-LED-005`, not `FEAT-LED-000`; `app/feats/base.py` registry entry added; `FEAT-LED-005` v1.2 and `FEAT-LED-000` v0.7 update from prospective to live-runtime status) and the SPEC-ITR-001 v1.4/DOM-ITR-001 v1.9 code cutover: `ledger_provenance_query_service.py`'s §6.3 classifier now uses the closed `Transaction.type` exclusion set (`SYSTEM_ORIGINATED_TYPE_VALUES`) instead of the removed `SYSTEM_ORIGINATED_FEAT_CODES` `feat_code` membership test. DOM-ITR-001 §XIII's INV-ITR-015 row moves from KNOWN NONCOMPLIANCE to RESOLVED. The DB `CHECK` constraint and write-time casing validator on `Transaction.type` remain a separate, not-yet-landed PR (SPEC-ITR-001 §6.6). PR 4 of the approved PR sequence from the SYSTEM_ORIGINATED_FEAT_CODES investigation (#1599).

**Version 3.31 (2026-10-18):**
- Register DOM-LED-001 v2.16: INV-LED-014 names `build_transfer_effect_pair` (`app/services/ledger_transfer_service.py`) as the sole pure constructor of a transfer's two-leg effect vector's shared fields, replacing the standalone internal-transfer command's and the overdraft-protection funding legs' independent inline effect-dict construction with one shared builder. `create_transfer_pair` keeps its own dedicated `_command_fingerprint` reservation/replay path (SPEC-LED-002 §4.2); only the two effects' shared fields are now built in common. No effect shape, invariant, or historical row changes. PR 3 of the approved PR sequence from the SYSTEM_ORIGINATED_FEAT_CODES investigation.

**Version 3.30 (2026-10-18):**
- Register DOM-LED-001 v2.15 (INV-LED-016 mechanism actor attribution, INV-LED-017 closed type vocabulary with its authoritative canonical/legacy enumeration table), FEAT-LED-000 v0.6 (disclaims prior route-level orchestration misuse), and the new FEAT-LED-005 v1.1 (Internal Account Transfer; prospective pending its own cutover PR). Contracts only; no code changed. Part of the approved PR sequence from the SYSTEM_ORIGINATED_FEAT_CODES investigation.

**Version 3.29 (2026-10-16):**
- Register SOP-DEP-001 v2.9: §XI evidence standard and per-line results table recorded during the checks; §XI.A forbids deliberate cross-scope attempts on a host serving live classes (owner rulings, 2026-10-16).

**Version 3.28 (2026-10-14), developer-documentation modernization pass:**
- Register the Authority Level correction: `INV-ARC-000` through `INV-ARC-016`, `INV-ARC-021` and `INV-ARC-022` (all v+0.1, "Foundational" → "Constitutional"), and `DOM-OPS-001` v2.13, `DOM-ITR-001` v1.8, `DOM-STORE-001` v5.6, `DOM-SUP-001` v1.9 (all "Normative" → "Constitutional," `DOM-STORE-001`'s header now matching its own already-correct body). Label corrections only; no dependency, scope, or rule changed in any of the 23 documents. Also registers `SOP-DOC-000` v3.5, carved out of the same reconciliation since it is the document defining the tier scheme: corrected from "Foundational (Tier 0)" to "Normative (Tier 2 — SOP Tier)," matching its own §V/§VI taxonomy.

**Version 3.27 (2026-10-14), developer-documentation modernization pass:**
- Register SOP-SEC-002 v1.0 (2026-10-11): CodeQL gating configuration, per-alert disposition and recurring backlog review, written off `INCIDENT_2026-10-11_SEC-SAST-GAP-001.md`. This index had already listed SOP-SEC-002 but carried no Change Note for it.
- Register SOP-DEP-002 v1.11: corrected its post-migration verification checklist from `join_code`-keyed routes to the actual route contract, matching SOP-DEP-001 §XI.
- Register SOP-DB-003 v1.4: added SOP-DB-004 to Dependencies and a pointer to its `M2 DATA` classification, which SOP-DB-003's own three-box classification doesn't cover.
- Register INV-ARC-020 v1.2: a later edit reintroduced the same archived `docs/TRACKING/V2_REBUILD_VALIDATION_REPORT.md` citation an earlier revision had already dropped from its Dependencies; removed again.
- Register FEAT-OBL-004 v1.0: promoted from DRAFT to final Normative (owner ruling), resolving the open question that `FEAT-STOR-001` v3.2 already shipped assuming its authority.

**Version 3.26 (2026-10-14), developer-documentation modernization pass:**
- Register DOM-CLASS-003 v2.6 and FEAT-CLASS-005 v1.3: §V/§IX and §XI stopped describing the overdraft/NSF fee as an active charge (CTH charges none, owner ruling 2026-10-07, `DOM-OBL-001` §II.C), and now name only the flat fee as rebalance-selectable — the overdraft-protection setting (`economic_engine.overdraft_protection_enabled`) and the progressive fee are changed through the Economic Engine evolution command directly, not through the rebalance preview.
- Register FEAT-IDEN-101 v1.3, FEAT-IDEN-107 v1.2, DOM-IDEN-007 v1.3, DOM-IDEN-002 v2.10, FEAT-OBL-002 v2.2 and FEAT-OBL-004 v0.5 (DRAFT): staleness corrections (credential-hashing wording, an idempotency-lock gap, a table-name typo, and a broken dependency citation) — see `CHANGELOG.md` for detail.

**Version 3.25 (2026-10-06):**
- Register INV-ARC-008 v1.2, DOM-OPS-002 v1.11, SPEC-PROD-002 v1.4 and SOP-DB-004 v1.2: the owner's compatibility ruling (no bridge, dual-write, fallback or heuristic interpretation; versioned read-side interpretation of retained history only) now stands in the governing documents. INV-ARC-008 drops its "approved bridge code" allowance.

**Version 3.24 (2026-10-06):**
- Register SOP-DB-004 v1.1, SOP-DEP-001 v2.8 and SOP-DEP-002 v1.8: the forward-only revision register, and removal of archived/nonexistent dependency citations.

**Version 3.23 (2026-10-06):**
- Register SOP-DB-004 v1.0: classification, history, rollback/cutover evidence and semantic-versioning rules for changes to live-v2 production state; SOP-DB-001 v1.7 aligns expand/contract Phase 1 with it.

**Version 3.22 (2026-10-04):**
- Register DOM-SUP-001 v1.8 and FEAT-SUP-001 v1.1: optional non-identifying IFTTT filing notifications after successful outer commit, with teacher-filing and student-escalation triggers only.

**Version 3.21 (2026-10-04):**
- Register SOP-DEP-001 v2.7 with its explicit forward-only attendance/payroll recovery revision list; supersedes the incomplete v2.6 registration.

**Version 3.20 (2026-10-03):**

- Registers FEAT-LED-001 v1.6, SPEC-LED-002 v1.3 and FEAT-OBL-004 v0.3 (DRAFT): complete multi-seat prelocking, version-5 compensation-subtype replay binding, and removal of the superseded premium affordability denial. Accepted serializers 1–4 retain their original interpretation.

- Registers DOM-LED-001 v2.13, FEAT-LED-002 v2.2, DOM-CORE-002 v1.16 and DOM-OPS-002 v1.9. Reversal state derives from immutable exact-origin effects with original correlation; original Ledger rows never gain reversal pointers. Unique exact-origin reversal admission and debit/credit lock order enforce INV-LED-013 without rewriting facts. Existing signatures/registries and historical values remain unchanged; no invariant amendment or compatibility bridge is introduced.

**Version 3.19 (2026-10-03):**
- Registers the immutable-source historical reconstruction ruling: DOM-PROD-001 v1.14, DOM-LED-001 v2.12, DOM-OPS-002 v1.8, DOM-POL-001 v2.8, FEAT-PROD-003 v1.8, FEAT-PROD-005 v1.4, FEAT-PROD-006 v1.3, SPEC-PROD-001 v1.4 and SPEC-PROD-002 v1.3. Supersedes blanket legacy missing-modern-field/visibility denials, preserving exact modern creation proof, actual integrity rejection and current audit on new writes. No invariant, original record, signature, schema or historical backfill changes.


**Version 3.18 (2026-10-03):**
- Registers Phase 3 separate conditional multi-payment graph design: DOM-PROD-001 v1.13, DOM-LED-001 v2.11, DOM-POL-001 v2.7, SPEC-PROD-001 v1.3, SPEC-PROD-002 v1.2, FEAT-PROD-003 v1.7, FEAT-PROD-005 v1.3 and FEAT-PROD-006 v1.2. Complete original source/writer/visibility and per-origin monetary proof remain mandatory; no new schema, protected registry, writer, implemented API or historical recovery is added.

**Version 3.17 (2026-10-03):**
- Registers Phase 2 conditional historical priced whole-pair business-proof authority: DOM-PROD-001 v1.12, DOM-LED-001 v2.10, DOM-POL-001 v2.6, SPEC-PROD-001 v1.2, SPEC-PROD-002 v1.1, FEAT-PROD-005 v1.2 and FEAT-PROD-006 v1.1. Explicit original evidence gates and derived historical attribution supersede no canonical lineage or monetary execution rule; runtime and production remain unchanged.

**Version 3.16 (2026-10-03):**
- Registers FEAT-PROD-006 and SPEC-PROD-002; DOM-PROD-001 v1.11, DOM-LED-001 v2.9 and DOM-OPS-002 v1.7 and DOM-POL-001 v2.5 authorize bounded pure historical assessment, without recovery enablement or modified signature proof.

**Version 3.15 (2026-10-03):**
- Registers the interval invalidation/correction runtime authority amendments: DOM-PROD-001 v1.10, SPEC-PROD-001 v1.1, FEAT-PROD-005 v1.1, FEAT-PROD-003 v1.6, DOM-CORE-002 v1.15, DOM-OPS-002 v1.6, DOM-LED-001 v2.8, FEAT-LED-000 v0.4, FEAT-LED-001 v1.5, SPEC-LED-002 v1.2, DOM-CLASS-001 v3.8, FEAT-OBL-003 v1.1, FEAT-OBL-004 v0.2 and FEAT-STOR-007 v1.1. Complete invalidation creation linkage, exact Ledger v3/v2 payload coverage and typed FEAT-supplied funding authority preserve immutable historical evidence.

**Version 3.14 (2026-10-03):**
- Registers the bounded reconciliation-derived Ledger status repair: DOM-LED-001 v2.7, FEAT-LED-001 v1.4, DOM-OPS-002 v1.5 and SPEC-LED-001 v1.1. Immutable creation sequence/signature version 2 and explicit independent proof boundaries replace stored lifecycle state. Historical signatures and correction execution remain outside this cutover.

**Version 3.13 (2026-10-03):**
- Registers the attendance details/prospective settlement foundation amendments: DOM-PROD-001 v1.9, FEAT-PROD-001 v1.5, FEAT-PROD-003 v1.5, FEAT-PROD-004 v1.4, DOM-OPS-002 v1.4, and DOM-CORE-002 v1.14. These incorporate persisted system closures and immutable payroll creation lineage; interval invalidation remains a subsequent operation.

**Version 3.12 (2026-10-03):**
- Registered `SPEC-PROD-001` and `FEAT-PROD-005` under the approved documentation-only attendance interval invalidation authority package. Canonical schema and audit registry authorization are updated separately; runtime implementation is not part of this registration.


**Version 3.11 (2026-10-01):**
- Registered `FEAT-CLASS-008` (Acknowledge the Unpaid-Work Notice), added under owner rulings 2026-10-01. `FEAT-CLASS-007` is left unassigned: the 2026-09-19 FEAT registry reconciliation proposes it for the successor of `FEAT-SETTINGS-001`.

**Version 3.10 (2026-09-29):**
- Removed `MAP-CLASS-002` from the Maps listing and recorded it under §VI as archived. The
  `class_id`-first scoping it described as a future target is the current model (INV-ARC-019,
  DOM-IDEN-001). Its text still called `join_code` the main operational class boundary.
- Added the `docs/archive/STANDARD_OPERATING_PROCEDURES/` and `docs/archive/MAP/` locations to the
  §VI archive table.
- Repointed the `V2_INVARIANT_VERIFIER_RECONCILIATION_20260831.md` tracking record to its archived
  location.
- Versions 3.7 and 3.8 were published without change notes; their content is in the repository
  history.

**Version 3.9 (2026-09-28):**
- Registered `SPEC-IDEN-001`, the first specification in the `IDEN` area.

**Version 3.6 (2026-09-20):**
- Registered `REF-DES-001`, an informative, commit-cited history of visual identity,
  role palettes, brand assets, typography, and public/documentation surfaces.

**Version 3.5 (2026-09-20):**
- Added `SPEC-OPS-005_FEATURE_HEALTH_EVIDENCE`, registered on `main` while 3.4 was in review.
- Merged with 3.4's completion of §V. `main` had bumped the header to 3.5 over the 3.3 body;
  this revision keeps that number and the completed listing, so the version reflects both.


**Version 3.4 (2026-09-19):**
- Completed the index. Version 3.3 listed 85 of the 131 numbered documents in the repository while
  §I claimed to be "the canonical master index of all formal documentation". The 46 absences
  included nearly every `FEAT-*` contract, `SOP-DB-001`, `SOP-DEP-001`/`002`, `SOP-SEC-001`,
  `SPEC-DES-001`, `SPEC-UI-001` and `INV-ARC-022` — that is, most of the procedures a contributor
  needs before touching the database, the design system, or a mutation path. Every link in 3.3
  resolved, so nothing here was visibly broken; the index was simply silent about a third of the
  corpus, which is the failure mode an index cannot show on its face.
- Renamed §V from "V2 Restructured Specifications" to "Registered Documents". The old title framed
  the list as the subset that had been ported, which is what licensed it to stay partial; there is
  no unported remainder to distinguish it from.
- Each entry now carries its document title, and sections are ordered by reference number.
- Moved the two unnumbered `docs/TRACKING/` records that §V cited into their own subsection, marked
  as descriptive rather than registered, per §II.
- `tests/dom/docs/test_documentation_index_complete.py` now fails when a numbered document exists
  without an entry here, so the gap cannot reopen silently.

**Version 3.2 (2026-09-06):**
- Audited every link in this index: 69 of 158 did not resolve. All 87 surviving links now resolve.
- Replaced §VI (`Legacy Specifications`) with an archive pointer. It had claimed ~90 v1 documents
  "remain active for reference"; two-thirds of those paths no longer existed and the rest pointed
  into `docs/archive/` unlabelled.
- Replaced §VII (`Informative Logs`) with a removal notice and supersession table. The `LOG-*`
  namespace and `docs/LOGS/` tree were deleted on 2026-09-05; all five entries were dead.
- Repaired five near-miss paths (`SOP-TEST-001/002/003`, the savings-interest spec, `FEAT-IDEN-001`)
  that pointed one directory level wrong or at a since-renamed file.
- Added the `PRN-PHL` section for `PRN-PHL-001`, which supersedes `LOG-ARC-031` and root
  `PROJECT_HISTORY.md`.

**Version 3.1 (2026-08-03):**
- Consolidated Phase 3-5 planning and store domain implementation logs into `docs/archive/PHASE_PLANNING/` (20 documents archived)
- Moved root-level phase/store execution docs to archive
- Consolidated `docs/SPECS/SPEC-STORE-001_*` into `docs/SPEC/` directory; removed empty `docs/SPECS/` directory
- Updated MAP-UI-001 to note store domain completion and removal of redemption_disposition FEAT
- Updated DEVELOPMENT.md to reflect store domain completion and current v2 status

---

## IX. Amendment

Revisions to this document must increment the version number, update the effective date, and remain consistent with the CTH documentation standard.

## Configuration portability registration (2026-10-25)

- [FEAT-CLASS-010_CONFIGURATION_IMPORT](../FEATURE-EXECUTION/FEAT-CLASS-010_CONFIGURATION_IMPORT.md)
- [FEAT-CLASS-011_CONFIGURATION_RECEIPT_CLEANUP](../FEATURE-EXECUTION/FEAT-CLASS-011_CONFIGURATION_RECEIPT_CLEANUP.md)
- [FEAT-CLASS-009](../FEATURE-EXECUTION/FEAT-CLASS-009_CONFIGURATION_EXPORT.md)
- [SPEC-CLASS-001](../SPEC/SPEC-CLASS-001_CONFIGURATION_PORTABILITY.md)
