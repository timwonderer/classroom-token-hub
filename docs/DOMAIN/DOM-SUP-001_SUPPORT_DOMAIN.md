# DOM-SUP-001: Support Domain

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| DOM-SUP-001 | 1.14 | 2026-12-31 | 1.13 | Constitutional |

## I. Purpose

Define the Support domain as the authority over issue lifecycle state, resolution action
history, correlation artifacts, user-submitted feedback, and teacher-to-class
communication records.

The Support domain records what actors reported and what corrective actions were taken.
It does not execute those corrective actions itself.

## II. Scope

This domain owns:

- support issue taxonomy
- student and direct teacher issue records and their lifecycles
- issue status audit trail
- resolution action records (what action was declared, not the effect)
- correlation packs (immutable diagnostic snapshot at submission time)
- user-submitted bug reports and suggestions
- teacher- and sysadmin-authored announcements

This domain does not own:

- ledger mutations (resolution actions that affect money go through FEAT → Ledger)
- identity records
- attendance facts
- configuration policy
- analytics snapshots

## III. Dependencies

- `INV-CORE-000_CORE_INVARIANTS.md`
- `DOM-CORE-000_DOMAIN_FOUNDATION.md`
- `DOM-LED-001_LEDGER_DOMAIN.md` (resolution actions may reference transactions; Ledger owns those rows)
- `DOM-ITR-001_INTERPRETATION_DOMAIN.md` (correlation packs read from observability tables at submission time)

## IV. Schema Authority Declaration

This domain is the sole schema and mutation authority over:

- `issue_categories`
- `issues`
- `issue_status_history`
- `issue_resolution_actions`
- `ticket_correlation_packs`
- `user_reports`
- `announcements`

No other domain may define fields, impose lifecycle rules, or mutate these tables directly.

## V. Owned Tables

### `issue_categories`

Taxonomy of support issue types. Defines the vocabulary used to classify student issues.

### `issues`

Class-scoped support tickets submitted by a student or teacher. The issue
records the immutable submission and the subsequent review and closure decisions.

### `issue_status_history`

Complete audit trail of every status transition on an issue. Append-only.

### `issue_resolution_actions`

Log of corrective actions declared by teachers or sysadmins against an issue. Records
the declared action and outcome but does not own the economic side-effects.

### `ticket_correlation_packs`

Immutable diagnostic snapshot captured at issue-submission time. Links the issue to
the actor's recent request traces and error events at the moment of filing.

### `user_reports`

Anonymous or attributed bug reports, suggestions, and comments submitted by any user
type. Separate from the issue ticket system; lighter-weight free-form channel.

### `announcements`

Teacher-authored or sysadmin-authored communications displayed to class or system-wide
audiences.

## VI. Schema Contract

### `issue_categories`

Key fields:

- `id`
- `name` — unique; the canonical category label
- `description`
- `category_type` — `transaction` | `general`
- `is_active`
- `display_order`

Rules:

- Categories are system-managed. Students select from this list at submission time;
  they do not create categories.
- `is_active = false` categories may not be selected for new issues but must be
  retained for display on historical issues.

### `issues`

Key fields:

- `id`
- `actor_public_id` — public reference to the requesting seat in the issue class
- `class_public_id` — required public reference to the issue class
- `reviewer_public_id` — teacher seat public reference scoped to the issue class
- `category_id` — FK to issue_categories
- `status` — `OPEN` | `TEACHER_REVIEW` | `ESCALATED_TO_DEV` | `DEV_RESOLVED` | `TEACHER_FINAL_REVIEW` | `CLOSED`
- `issue_type` — `transaction` | `general`
- Immutable submission fields:
  - `student_explanation`
  - `student_expected_outcome`
  - `submitted_at`
- Class context cache:
  - `class_label` — frozen display name at submission time
- Related record context:
  - `related_transaction_id` — nullable FK to transaction
  - `related_record_type` — `transaction` | `tap_event` | `rent_payment`
  - `related_record_id` — opaque ID of the related record
  - `context_snapshot` — JSON; frozen state of the related record at submission time
  - `page_url`
  - `system_metadata` — JSON
- Teacher review fields:
  - `reviewed_at`
  - `reviewer_notes`
  - `resolution`
  - `resolved_at`
  - `support_permissions` — per-ticket boolean grants for individual diagnostic categories (§X)
  - `share_class_name_with_sysadmin` — explicit teacher consent for escalation context
  - `escalated_at`
  - `escalation_reason`
  - `diagnostic_note`
- Sysadmin fields:
  - `sysadmin_reviewed_at`
  - `sysadmin_notes`
  - `sysadmin_resolved_at`
  - `developer_requester_resolution` — nullable current proposal for the authorized audience
- Requester publication:
  - `student_facing_resolution` — nullable final text published by the adjudicating teacher
- Closure:
  - `closed_at`
  - `closed_by_type` — `teacher` for new closures

Rules:

- Submission fields (`student_explanation`, `student_expected_outcome`, `submitted_at`,
  `context_snapshot`) are immutable after creation.
- `actor_public_id` is the seat's UUID public ID and the only participant identity
  value visible to sysadmin; the raw `seat_id` FK is not surfaced in sysadmin views.
- `class_label` is cached at submission time; it must not be re-fetched live from
  ClassEconomy after submission.
- `share_class_name_with_sysadmin` defaults to false; it is set only by explicit
  teacher action during escalation. Class name must not be included in escalation
  payload without this flag being true.
- Status transitions follow a defined state machine (see §VIII).
- An issue is locked to student mutation once it reaches `TEACHER_REVIEW`.

### `issue_status_history`

Key fields:

- `id`
- `issue_id` — FK to issues (CASCADE)
- `previous_status`
- `new_status`
- `changed_at`
- `changed_by_type` — `student` | `teacher` | `sysadmin` | `system`
- `changed_by_public_id` — class-local seat public reference when applicable
- `notes` — internal audit text, including return justification
- `developer_proposal` — nullable immutable proposal snapshot on entry into `DEV_RESOLVED`

Rules:

- Every status transition on an issue MUST produce a history row atomically with the
  status change on the `issues` row.
- History rows are append-only. No row is edited or deleted after creation.

### `issue_resolution_actions`

Key fields:

- `id`
- `issue_id` — FK to issues (CASCADE)
- `action_type` — `reverse_transaction` | `correct_amount` | `waive_fee` | or other enumerated types
- `action_description`
- `performed_by_type` and `performed_by_public_id` — role plus class-scoped teacher seat public reference; external operator review has no participant identifier
- `related_transaction_id` — nullable FK to transaction (cross-domain reference)
- `amount_changed`
- `before_value` / `after_value`
- `created_at`

Rules:

- Resolution actions are a declaration log, not an execution mechanism. The Support
  domain records that an action was taken; it does not own the ledger rows created
  or reversed as a result.
- `related_transaction_id` is a cross-domain reference to the Ledger domain. It does
  not transfer ledger ownership to the Support domain.
- Resolution action rows are append-only. Actions declared in error must be addressed
  by subsequent actions, not by editing history.

### `ticket_correlation_packs`

Key fields:

- `issue_id` — PK and FK to issues (CASCADE); one-to-one
- `correlation_version` — identifies the correlation schema used
- `actor_type`
- `actor_public_id` — UUID-encoded `seats.public_id`; matches the actor reference used
  in `actor_request_trace` and `error_events`
- `class_id`
- `request_trace_json` — frozen list of relevant request trace entries at submission time
- `error_refs_json` — frozen list of relevant error event references at submission time
- `created_at`

Rules:

- Correlation packs are created once at issue-submission time and are never mutated.
- `request_trace_json` and `error_refs_json` are frozen snapshots; they are not live
  references. Even if the source rows in `actor_request_trace` or `error_events` are
  purged, the pack retains its captured data.
- `actor_public_id` is the canonical deidentified seat actor reference. It resolves
  through Identity under the ticket's `class_id`; it does not grant authority by itself.

### `user_reports`

Key fields:

- `id`
- `anonymous_code` — HMAC-derived opaque reference; indexed; used for sysadmin display
  instead of raw identity
- `user_type` — `student` | `teacher` | `anonymous`
- `join_code` — nullable; present for class-contextual reports
- `report_type` — `bug` | `suggestion` | `comment`
- `error_code` — nullable HTTP status code associated with the report
- `title`
- `description`
- `steps_to_reproduce` — nullable
- `expected_behavior` — nullable
- `page_url`
- `submitted_at`
- `ip_address` / `user_agent`
- `status` — `new` | `reviewed` | `closed` | `spam`
- `admin_notes`
- `reviewed_at`
- Internal FK (hidden from sysadmin): `actor_public_id` — UUID-encoded `seats.public_id`;
  never surfaced in sysadmin views

Rules:

- `anonymous_code` and `user_type` are the only actor identifiers surfaced in sysadmin
  views. `actor_public_id` must not appear in any sysadmin display.
- Report submission content (`title`, `description`, `steps_to_reproduce`,
  `expected_behavior`) is immutable after creation.

### `announcements`

Key fields:

- `id`
- `created_by_seat_id` — teacher seat author, FK to `seats`
- `class_id` — required class boundary, FK to `classes`
- `title`
- `message`
- `is_active`
- `priority` — `low` | `normal` | `high` | `urgent`
- `created_at` / `updated_at`
- `expires_at` — nullable; announcement becomes inert after this timestamp

Rules:

- Announcements are informational only. They do not grant permissions, alter capability
  state, change configuration, or affect any other domain's tables.
- These announcements are class-scoped. Authentication principal IDs are neither authors nor audiences.
- `expires_at` is a display hint. The announcement row is not deleted when it expires;
  display logic uses `expires_at` to suppress rendering.
- A teacher may only create announcements for classes they hold a teacher seat in
  (`created_by_seat_id` must resolve to a teacher seat in the explicit `class_id`).
  FEAT-SUP-002 enforces this on create, and on every edit, toggle and delete, for
  the announcement's own class; the domain stores the result.

## VII. Constraints

- Issue submission content is immutable after creation.
- Correlation packs are immutable after creation.
- Resolution actions are append-only; correction of an erroneous action requires a
  subsequent action row, not in-place editing.
- Issue status transitions must atomically produce a history row.
- The Support domain reads ledger, attendance, and identity data for context but does
  not mutate those domains directly.
- Corrective money effects (e.g., transaction reverse or refund outcomes) must be executed via FEAT,
  which invokes Ledger. The resolution action row records the declaration; Ledger owns
  the resulting transaction row.
- Sysadmin-accessible actor references use UUID-encoded `seats.public_id`, carried as
  `actor_public_id` where a support-specific column name is needed.
- Sysadmins must not be exposed to raw `seat_id` or `user_id` values via the support
  system. All sysadmin-accessible actor references must use UUID-encoded
  `seats.public_id`.

## VIII. Issue Status Machine

A direct teacher issue belongs to the submitting teacher seat. A student
issue is adjudicated by the teacher who owns its class.

| Issue origin | From | To | Actor and action |
|---|---|---|---|
| Teacher | `OPEN` or `ESCALATED_TO_DEV` | `DEV_RESOLVED` | Sysadmin records a new requester-facing proposal |
| Teacher | `DEV_RESOLVED` | `CLOSED` | Submitting teacher accepts the outcome and closes |
| Teacher | `DEV_RESOLVED` | `ESCALATED_TO_DEV` | Submitting teacher returns with a justification |
| Student | `OPEN` | `TEACHER_REVIEW` | Class-owning teacher begins review |
| Student | `TEACHER_REVIEW` | `ESCALATED_TO_DEV` | Class-owning teacher escalates with explicit diagnostic permissions |
| Student | `TEACHER_REVIEW` | `TEACHER_FINAL_REVIEW` | Class-owning teacher adjudicates locally |
| Student | `ESCALATED_TO_DEV` | `DEV_RESOLVED` | Sysadmin records a new proposal for teacher review |
| Student | `DEV_RESOLVED` | `TEACHER_FINAL_REVIEW` | Class-owning teacher accepts the proposal and commits to classroom adjudication |
| Student | `DEV_RESOLVED` | `ESCALATED_TO_DEV` | Class-owning teacher returns with a justification |
| Student | `TEACHER_FINAL_REVIEW` | `CLOSED` | Class-owning teacher closes and chooses whether to publish |

A teacher command beginning review from `OPEN` may record the next authorized
transition in the same transaction. Every transition has its own atomic history
row. `CLOSED` is terminal and all ticket content and decisions are read-only
after closure. Only the authorized adjudicating teacher can close a ticket.
Mandatory destruction applies in every state.

A return requires a non-blank justification, clears the current proposal, and
puts the same issue back in the developer work queue. Proposal history and
return justifications are readable only by the authorized operator and the
adjudicating teacher. Returns preserve submission, diagnostic grants and frozen
capture, and have no count limit. A fresh developer proposal is required for
the next developer resolution.

A direct teacher requester may read the current developer requester resolution
when one exists. At student closure the teacher may publish the saved current
developer proposal, publish their own student-facing explanation, or close
without disclosure (the default). Publication and closure metadata commit with
the terminal transition. Before PR #2032, `sysadmin_notes` served both general
updates and teacher-facing developer resolutions, so a historical note is not
presumed to be either. Teacher-facing visibility is restored only for a
historical resolution that recorded transitions prove to be one; no historical
note is published in bulk. Restoration preserves the original evidence and does
not change the student disclosure controls above. Any other historical note
stays private and is never copied into publication fields. Existing resolved
direct tickets without publishable text may be accepted or returned. Existing
closed tickets retain their stored
closure metadata. The predecessor spelling `developer_resolved` denotes the
same handoff as `DEV_RESOLVED`. Upgrade normalizes that spelling on the current
issue row and preserves the recorded transitions and their original values.

Requester history includes retained closed issues and is scoped to the exact
submitting seat in the active class. The requester sees Submitted for `OPEN`,
Closed for `CLOSED`, and Under review for intermediate states. A direct teacher
requester also sees when the developer outcome awaits their decision. Developer
queues show actionable work by default, with history available to authorized
operators. No ticket-age retention or automatic closure applies under this
contract. Published text and proposal history follow the issue destruction rules
in §X.

## IX. Derived / Cross-Domain Rules

- Filing, escalating, resolving, or closing an issue confers no economic
  entitlement. A discretionary award requires a separately authorized economy
  mechanism outside the Support lifecycle.
- When a resolution action involves a transaction reversal, FEAT coordinates the
  Ledger reversal and the Support resolution action row in a single operation. Ledger
  owns the resulting transaction rows; Support owns the resolution action row.
- An issue may reverse only the submitter's related Store purchase, and only when
  `FEAT-LED-002` §VI.1.2 permits it. The money is returned and the item is revoked
  together; no new resolution lets the student keep an item whose price was returned. The outcome
  is terminal and preserves the original `correlation_id`. For anything else, a
  teacher manual credit is a separate new transaction. `refund_transaction` rows
  written before version 1.12 remain as history, and their entitlements stand
  (`SPEC-OPS-001` §3.1A).
- `related_transaction_id` on `issue_resolution_actions` is a read-only reference to
  the Ledger domain for audit traceability. It does not transfer ledger write authority.
- `ticket_correlation_packs` read from `actor_request_trace` and `error_events` at
  issue-submission time. After pack creation, the Support domain is self-contained;
  it does not re-query observability tables for existing packs.

## X. Teacher-authorized diagnostic disclosure

The correlation pack (including route information), IP address, browser details,
page URL, and capture timestamp remain technical support context. They are not
removed by the optional class-data permissions.

`issues.support_permissions` is a JSON object of independently selected boolean
permissions: `balances`, `transaction` (the reported transaction),
`recent_transactions` (up to ten frozen transactions), and `student_report`
(the student's explanation and expected outcome). Each permission defaults to
false, is specific to one ticket, and is set only by its class-owning teacher on
escalation. Class-name disclosure keeps its separate existing checkbox.
No blanket permission, inferred consent, or student-supplied grant is accepted.
Escalation records the teacher's public actor reference and time atomically with
the selections. Missing permissions on older tickets grant no access.

The student submission snapshot remains immutable context for its teacher.
System-support projections include only selected categories from that frozen
snapshot. The gate is server-side and applies to every operator list/detail
surface, including alternate report URLs. Unknown snapshot fields are withheld.
This is disclosure of a teacher-authorized diagnostic copy, not authority to
query or mutate live class instances. Permission in one category grants no
permission in another, and does not authorize future data capture.

### Frozen capture and deletion closure

Capture snapshot values and correlation rows once at submission. Never refresh,
recompute, or overwrite them when permissions, review status, profile names,
balances, or other source facts change. Escalation selects from saved values only;
operator reads do not return to teacher or student seats for context. Ticket
workflow and disclosure-permission fields are distinct from the immutable capture.

There is no account-level or unscoped ticket category. Every ticket is seat-scoped
and therefore class-scoped; a teacher reporting a problem about themselves still
uses their active seat and class. `issues.class_public_id` is required.

Every student and teacher ticket, regardless of the problem being reported, references
its originating seat by canonical public ID. Support holds only that public ID: there is
no foreign key to `seats`, because INV-ARC-021 §V.7 permits cross-domain foreign keys
only to `class_id`, `seat_id`, and `user_id`. Seat deletion resolves the seat's public ID
and deletes its issues in the same transaction; database cascades within Support then
remove the correlation pack, history, and resolution records. Account deletion
removes its seats and therefore these support rows; class deletion likewise
removes its owned seats and tickets. Immutable means unchanged while retained,
not exempt from identity deletion. Do not preserve a detached sysadmin copy.

The source `actor_request_trace` rows obey the same ownership lifetime. Each
trace requires an existing canonical Seat public ID and class ID. Deleting that Seat
or its User deletes its traces explicitly by public ID in the same transaction;
deleting its class deletes them through the `class_id` foreign key. Nulling the class
reference is not deletion. TTL/count pruning is supplemental
retention management, never a substitute for deletion closure. A request that
finishes after destroying its own seat or class must not recreate a trace from
cached context. The writers of issues and traces validate the live seat/class pair under a share lock
on the seat row, so a concurrent seat deletion waits for them or they observe that the
seat is gone and write nothing.


A teacher's directly submitted report is an explicit submission of that text;
class names must not be silently embedded in metadata headers. Such a form does
not automatically attach balances, transactions, or roster notes. No assertion
is made about the contents of user-entered free text.

## XI. Outbound filing notification

Support authorizes one best-effort outbound IFTTT notification when a teacher
files a direct ticket or escalates a student ticket for system support. Student
submission alone does not notify the external operator. Escalation changes an
existing issue; it does not insert a second issue. Reads, review, resolution,
closure, and rejected submissions do not trigger filing notifications.

Only a successful outer database commit authorizes delivery. Rollback discards
the transaction-local notification; a savepoint release is not delivery authority.
Notification failure never changes the committed issue, history, or response.
Delivery uses the existing application process, a fixed IFTTT HTTPS destination,
a three-second socket timeout, and no redirects, retries, durable outbox, or
additional service. Process loss can lose an alert; exactly-once delivery and
email receipt are not promised.

The complete external payload allow-list is a fixed teacher-filing or student-
escalation label, an encrypted opaque issue reference, and the UTC event timestamp.
No participant or class identifiers, names, free text (including title), category
labels, page URLs, IP/browser information, diagnostics, permissions, correlation
packs, or economic records may be sent. In-app diagnostic consent does not widen
this external allow-list. The reference identifies a Support record only and
grants no access; authenticated operator visibility checks still apply. The email
recipient is configured within IFTTT, never collected or processed by CTH.

`SUPPORT_IFTTT_EVENT` and `SUPPORT_IFTTT_KEY` configure this optional integration.
Both unset disables it. Partial or invalid configuration is a delivery failure,
not a ticket failure. Credentials, webhook URL, payload, response bodies, and
exception text must never be logged or traced. Logs record delivery outcome only.

## XII. Amendment

> **v1.14 (2026-12-31), owner ruling 2026-12-31.** §VIII: corrects the assumption that every historical note is private. `sysadmin_notes` also carried teacher-facing developer resolutions before PR #2032; visibility is restored only for those proven by recorded transitions.

> **v1.13 (2026-12-26).** Defines both ticket workflows, requester access, return to developer, teacher-controlled student disclosure, and terminal closure.

> **v1.12 (2026-12-23).** §IX: the `REFUND` resolution, which returned money while the student kept the item, is withdrawn (owner ruling 2026-12-23). An issue may reverse an eligible Store purchase, which also revokes the item.

### Revision History

> [!IMPORTANT]
> **v1.11 (2026-11-24), issue #1678.** `issues.eligible_for_reward` is physically dropped by migration `4fad9d362d0d`, completing the v1.10 ruling below. `Issue.eligible_for_reward` no longer exists on the model; there is nothing left to read, set, or migrate.

> [!IMPORTANT]
> **v1.10 (2026-10-27), owner ruling 2026-10-27.** The sysadmin bug reward is retired until badges are formally implemented. Resolving an escalated issue records the technical fix and returns the ticket to the teacher; it moves no money. `issues.eligible_for_reward` is no longer set and is dropped by a later contract migration; `user_reports` loses its reward status and fields.

> **v1.9 (2026-10-14), developer-documentation modernization pass.** Corrected a mislabeled Authority Level: `DOM-*` documents are Tier 1 (Constitutional), not Tier 2 (Normative) — Normative is reserved for `SPEC-*`/`FEAT-*`/`SOP-*`. No substantive rule in this document changed.

Revisions require version increment, effective-date update, and continued consistency
with higher-order invariants.
