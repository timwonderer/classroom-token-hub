# INV-ARC-022: Request Context and Page Rendering Pipeline

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| INV-ARC-022      | 1.2     | 2026-12-31     | 1.1        | Constitutional   |

## I. Purpose

Define the canonical request-to-page rendering pipeline for CTH.

This invariant establishes the architectural separation between runtime authority, temporal interpretation, presentation metadata, domain read models, and template rendering.

---

## II. Scope

Applies to:

- authenticated page requests
- route handlers
- request context assembly
- page rendering
- page view models
- template rendering
- routine reads across authenticated and public HTML, fragments, JSON and polling (§V.10)

Does not govern:

- mutation authority
- domain ownership
- FEAT orchestration
- persistence contracts

---

## III. Authority Level

Constitutional within `INV-ARC`.

Derived from:

- `INV-CORE-000_CORE_INVARIANTS.md`
- `INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`

Governed in conjunction with:

- `INV-ARC-008_IDENTITY_RESOLUTION_AND_SEAT_SCOPE.md`
- `INV-ARC-009_DOMAIN_AUTHORITY_FOR_STATE.md`
- `INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md`
- `INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md`

---

## IV. Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`
- `INV-ARC-008_IDENTITY_RESOLUTION_AND_SEAT_SCOPE.md`
- `INV-ARC-009_DOMAIN_AUTHORITY_FOR_STATE.md`
- `INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md`
- `INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md`

---

## V. Core Rules

### V.1 Canonical Rendering Pipeline

Every authenticated page request MUST follow the canonical rendering pipeline.

```text
Request
    ↓
Canonical Context
    ↓
Temporal Context
    ↓
Identity Display Context
    ↓
Lawful Domain Reads
    ↓
Page View Model
    ↓
Template
```

No layer may be skipped, reordered, or merged unless explicitly authorized by a governing architectural invariant.

---

### V.2 Separation of Architectural Responsibility

Each layer exists to answer exactly one architectural question.

| Layer | Question |
|--------|----------|
| Canonical Context | What makes you think you can do this? |
| Temporal Context | What time do you think it is? |
| Identity Display Context | How are you presented here? |
| Page View Model | What information belongs on this page? |

A layer MUST NOT answer another layer's question.

Architectural boundaries are defined by responsibility, not by implementation convenience.

---

### V.3 Canonical Context Is Authority Only

Canonical Context defines execution authority.

It MAY contain only canonical execution identity such as:

- `user_id`
- `seat_id`
- `class_id`
- `actor_role`

It MUST NOT contain:

- presentation metadata
- page-specific data
- business projections
- display formatting
- temporal interpretation

---

### V.4 Temporal Context Is Interpretation Only

Temporal Context defines how time is interpreted.

It determines temporal authority only.

It MUST NOT:

- authorize operations
- expose presentation metadata
- compute unrelated business projections
- replace Canonical Context

---

### V.5 Identity Display Context Is Presentation Only

Identity Display Context provides reusable presentation metadata.

It MUST be derived from canonical identity and class records.

It MUST NOT:

- authorize operations
- own business state
- expose legacy identity authority
- duplicate Canonical Context

---

### V.6 Page View Models Are Read Projections

A Page View Model is the presentation contract for one rendered surface.

A Page View Model MUST:

- be built from lawful domain reads
- expose presentation-ready data
- hide persistence shape
- remain independent of storage implementation

A Page View Model MUST NOT:

- mutate state
- own business authority
- perform authorization
- become a persistence model

---

### V.7 Domain Ownership of Presentation

Each domain owns the presentation shape of the information it exposes.

Page-level composition MAY aggregate multiple domain-owned presentation objects into a single page contract.

Page composition MUST NOT:

- reinterpret another domain's presentation contract
- duplicate another domain's business logic
- centralize unrelated domain presentation into a generic builder

---

### V.8 Templates Are Pure Consumers

Templates consume presentation contracts.

Templates MUST NOT:

- query persistence
- compute authoritative business state
- reconstruct domain logic
- perform authorization
- derive canonical context

Templates exist solely to render the supplied presentation contract.

---

### V.9 Routes Assemble the Pipeline

Routes coordinate pipeline execution.

Routes MAY:

- resolve canonical context
- resolve temporal context
- assemble identity display context
- invoke lawful domain reads
- assemble page view models

Routes MUST NOT:

- reconstruct domain truth
- duplicate business calculations
- become business services
- become presentation models

---

### V.10 Routine Reads

A routine read is defined by its purpose. This rule applies across authenticated and public HTML, fragments, JSON and polling.

A routine read MUST be read-only, bounded and purpose-specific. It MUST NOT perform authoritative mutation, unrelated verification or maintenance.

Necessary calculations, joins and aggregates remain allowed. The metric determines the aggregation scope, including complete authorized history when necessary. A historical aggregation MUST have an explicit, justified scope. Materialization is not mandatory.

This rule does not require constant-time queries regardless of database size. Materialized state or redundant persistence MUST NOT be introduced merely to satisfy a performance requirement.

Lists and collections:

- An accumulating historical list MUST be paginated.
- A current collection MUST be bounded according to its size and purpose.
- Each surface MUST set a server-enforced maximum.
- Search, filtering and sorting MUST be applied server-side to the entire authorized matching set, with a stable tie-breaker, before a page is retrieved.
- The sort field, sort direction, search and filters MUST be preserved across pages.
- A change of search, filter or sort MUST reset to page one.
- Records MUST NOT all be loaded into application memory merely to paginate.

Domain reads, application composition and presentation remain distinct. Page View Models consume lawful reads for rendered surfaces. There is no universal JSON view model.

---

## VI. Architectural Intent

This invariant separates execution authority, temporal interpretation, presentation identity, domain projections, and rendering into independent architectural layers.

The objective is to eliminate duplicated business decisions across routes, templates, and presentation code while preserving strict ownership boundaries between runtime authority, domain authority, and presentation.

**Scope note on mutations:** This pipeline governs page rendering only. FEAT commands and mutation orchestration operate in a separate, parallel flow. The page-rendering pipeline itself MUST remain read-only: it queries domain state but does not execute writes. Routes MAY coordinate both flows (mutations followed by page rendering), but the two flows are architecturally distinct.

---

## VII. Downstream Consequences

Domain specifications MAY define presentation read models.

FEAT specifications MAY coordinate mutations but MUST NOT construct page rendering contracts.

Routes MUST assemble page rendering through the canonical rendering pipeline.

Templates MUST consume page view models rather than persistence objects.

Future abstractions MUST fit within this pipeline rather than introducing parallel rendering paths.

---

## VIII. Amendment

### Revision History

*Revision 1.2 (2026-12-31; owner ruling of 2026-12-31 on read boundaries): §V.10 adds the routine-read rule, covering authenticated and public HTML, fragments, JSON and polling (§II). It keeps the 2026-12-29 read rulings that the later ruling does not contradict (explicit, justified aggregation scope; no constant-time requirement; no materialized state or redundant persistence merely for performance). Search is a filter: changing it also resets to page one.*

> [!IMPORTANT]
> **v1.1 (2026-10-14), developer-documentation modernization pass.** Corrected a mislabeled Authority Level: this is a Tier 1 (`INV-ARC`) document and must read **Constitutional**, not Foundational -- "Foundational" is reserved for `INV-CORE` (Tier 0). No substantive rule in this document changed.

Revisions must preserve:

- the canonical rendering pipeline
- strict separation of authority, interpretation, presentation, and rendering
- domain ownership of presentation contracts
- template purity
- route orchestration without business ownership