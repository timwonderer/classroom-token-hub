# v2 Live-Test Runbook

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-DEP-001      | 2.18    | 2026-12-29     | 2.17 | Normative |

## I. Purpose

Provide the operator workflow for the first controlled test deployment of the
complete v2 application onto the deployment host, and for the live test that
follows it.

**This is not launch certification.** The goal is to prove that the application
installs, boots, migrates, and can be exercised on the host behind a restricted Cloudflare Access
policy. A successful boot, or a passing subset of routes, is not certification.

## II. Scope

Test deployments of the repository `main` branch onto the deployment host, from
release gate through go/no-go decision. Recurring production releases are governed
by SOP-DEP-002. The v2 launch completed on 2026-09-26; this runbook remains applicable
to initial-host deployments and controlled rehearsals. Its fresh-database steps
are not instructions to recreate an existing production database.

Version 2.0 of this runbook was a rewrite. Version 1.2 described the pre-v2 identity model
(`ClassMembership`, `TeacherBlock`), a fixed 664-test baseline, a `join_code`
form of the student switch-class route, a `/health/deep` endpoint, and record
storage under `docs/LOGS/` — each of which is now false or prohibited. It was
replaced rather than amended, reconciled against the host state recorded at the
time by the operator's working checklist. That checklist is deliberately not
tracked: it carries live host state, and it duplicated §VI–§XVI of this document
without their authority. **This document is the checklist.** §V below is the
only record of environment truth, and an operator needing a worksheet copies
this runbook rather than maintaining a parallel one.

## III. Authority Level

Normative (SOP Tier). Subordinate to INV-CORE-000.

## IV. Dependencies

- `INV-CORE-000_CORE_INVARIANTS.md`
- `DOM-IDEN-002_STUDENT_IDENTITY_ARCHITECTURE.md` (seat state; §VIII participation and visibility)
- `SOP-DB-004_Live_V2_Migration_Contract.md`
- `SOP-DB-001_Migration_Specifications.md`
- `SOP-TEST-001_Validation_Execution_And_Reporting.md`

## V. Environment Truth

- Release source: repository `main`. The names `codex/v2.0` and `CTH_v2.0`
  are retired and resolve to nothing.
- **Deployable ref: an annotated tag, never a branch.** `main` moves the moment
  the deployment record is committed to it, so a host told to check out `main`
  gets a tree no suite ran against. The tag is what the host checks out and
  what the record names (§VI.1a).
- Host access: the approved Tailscale/SSH path to the deployment host.
- Service: `classroom-economy` systemd unit, fronted by Nginx, with PostgreSQL
  on the host.
- The original v1 removal and Nginx holding page were pre-launch host state.
  For an existing host, establish its current service, deployed revision and database
  from the release record and fresh read-only checks; do not assume an empty host.
- Local dev and test databases are never deployment targets. The test database
  is addressed only by `TEST_DATABASE_URL` and its name contains `test`.

## VI. Release and Authority Gate

1. Confirm the release commit is on `main`, and record the full 40-character SHA.
2. Confirm the working tree at that SHA carries no unapproved local changes.
3. Confirm exactly one migration head, and that migration safety checks pass:

```bash
bash scripts/check-migrations.sh
python scripts/lint_migrations.py --baseline migrations/lint_baseline.txt
```

   `check-migrations.sh` must report a single head. The linter must report
   **zero errors**; warnings accepted by `migrations/lint_baseline.txt` are
   pre-gate debt under SOP-DB-009 §VI (archived; superseded by `SOP-DB-001`) and do not block. The baseline only
   shrinks — a new migration never goes into it.

4. Run the PostgreSQL-backed test suite and attach its artifact:

```bash
pytest -q
```

   Record the summary from `pytest_result/` (the CSV, summary and failures log
   for the run). Do **not** compare against a fixed historical pass count; the
   suite grows. The gate is: no failures attributable to the release, and any
   skip or failure explicitly dispositioned in the record.

5. Record SHA, branch, migration head, operator, verifier, and test window.

### VI.A Pin the release

Before the deployment record is committed, and before anything else is pushed,
create an annotated tag on the release SHA and push it:

```bash
git tag -a live-test/<date> <release-sha> -m "<gate summary>"
git push origin live-test/<date>
```

The tag is the deployable ref for §VII.2. It exists because committing the
record moves `main` past the release: the record itself is the first thing to
make `main` and the tested tree disagree. That first divergence is
documentation-only and harmless, which is exactly why it is dangerous — the
habit of deploying `main` survives it, and the next divergence is code.

Verify before proceeding:

```bash
test "$(git rev-parse <tag>^{commit})" = "<release-sha>"
git diff --name-only <tag> main   # know precisely what main carries that the release does not
```

Record the tag name alongside the SHA. A deployment that cannot name its ref
cannot prove what it deployed.

## VII. Runtime Preparation

1. Put the domain in a restricted Cloudflare Access policy and confirm the public response.
2. Replace the existing checkout with the release tag from §VI.A — never a
   branch name:

```bash
git fetch --tags origin
git checkout --detach live-test/<date>
git rev-parse HEAD      # must equal the recorded release SHA
git status --porcelain  # must be empty
```

   Confirm the resolved SHA against the record before continuing. A detached
   checkout at a tag cannot silently advance; a branch checkout can.
3. Create or refresh the virtual environment from the pinned requirements.
4. Install the systemd unit with an explicit protected environment source.
5. Confirm bind address, worker count, timeout, logging, and restart policy.
6. `systemctl daemon-reload`, and confirm the unit does not start before the
   environment completeness check in §VIII passes.

> **Worker count: production runs ONE worker.** More than one is permitted only
> when no request or workflow state is held in process memory: every worker must
> see the same pending requests, sessions and queues, which therefore live in
> PostgreSQL (or another store shared by all workers), never in a module global.
> `tests/test_process_local_state_guard.py` enforces this for `app/`: it refuses a
> module-level dict, list or set that a function mutates, outside a short
> allowlist of read memos whose value is the same in every worker.
>
> Production was reverted from two workers to one on 2026-10-01. Pending
> hall-pass requests were kept in a per-process dict
> (`app/services/hall_pass_request_queue.py`), so with two workers a request
> enqueued by one was invisible to the other, and teachers' Approve and Reject
> answered "Pending request not found." about half the time. Pending requests
> are now `pending_actions` rows (DOM-STORE-001 §VII.B, §IX; owner ruling
> 2026-10-01). Two workers may be restored, as a separate operations step, only
> after that change is deployed and approvals are verified under it. Until then
> run one.
>
> Single-runner scheduling is enforced in code (`app/scheduler_ownership.py`,
> since 2026-09-27). Nothing starts the scheduler on import or in `create_app`;
> each gunicorn worker's `post_worker_init` hook asks, and only the process
> holding a PostgreSQL session-level advisory lock (`pg_try_advisory_lock`) runs
> the hourly jobs — ledger settlement, savings interest, automatic payroll, rent
> reconciliation, insurance expiry. Every other worker waits and retries, and
> takes over only after the owner's database session ends.
> On ownership loss, shutdown waits for in-flight jobs and removes the closed
> default executor. Reacquisition creates a fresh executor before jobs resume;
> a shut-down Python thread pool cannot accept new work.
> `tests/test_scheduler_ownership.py` holds this, including a second worker
> running as a separate process.
>
> The operator ruling of 2026-10-01 to run **two** sync workers, so that one
> stalled request cannot make the site unavailable (under one worker, four hung
> requests did exactly that for about eight minutes on 2026-09-30, incident
> OPS-DB-001), stands as the target. It is suspended until the condition above
> holds in the deployed release.
>
> After any restart or worker-count change, verify **current** ownership in the
> database: exactly one backend holds the scheduler advisory lock
> (`SCHEDULER_LOCK_KEY` = 7425163849122001 in `app/scheduler_ownership.py`):
>
> ```sql
> SELECT count(*) FROM pg_locks
> WHERE locktype = 'advisory' AND granted AND objsubid = 1
>   AND ((classid::bigint << 32) | objid::bigint) = 7425163849122001;
> ```
>
> The result must be `1`. `0` means no scheduled jobs are running; more than one
> is impossible for one key and means the query is wrong. As supporting
> evidence only, the unit's journal since the restart
> (`journalctl -u classroom-economy --since <restart time>`) shows one
> `Scheduler started in pid <pid>: this process holds the scheduler lock.` line;
> a startup-line count alone cannot show who holds the lock now, since the owner
> can lose it (`Scheduler lock no longer held`) and another worker take over.
>
> Ownership is necessary but does not prove jobs can execute. After application
> recovery or a database restart, also observe a subsequent scheduled job's
> completion in the journal, with its outcome counters (requires `LOG_LEVEL=INFO`
> configured during the authorized maintenance restart; WARNING filters these
> INFO completion records), and check for
> `Error submitting job` / `cannot schedule new futures after shutdown`.
> A successful `/health` response or `Scheduler started` message is insufficient.
> Independently of log level, `/health/status` must show `background_jobs` PASS
> with an advancing execution timestamp. All workers must share a writable
> `SCHEDULER_HEALTH_PATH` (default: application instance directory); hardened
> self-hosted units use `/run/cth-web/scheduler-heartbeat.json`. While the Access
> gate is closed, verify the host-local source only: the collector deliberately
> stores NOT_COLLECTED and does not read the application. After reopening the gate,
> verify collector ingestion, the persisted platform record and the rendered
> Automatic processing row.
> The probe has a 30-second interval and a 120-second freshness limit. It proves
> executor liveness only; it does not replace domain completion evidence.
> Verify affected domain backlogs separately through scoped reads; a successful
> job submission does not prove settlement or other business work completed.
> Missed cron invocations are not automatically replayed: any recovery command
> must use the existing owning FEAT and its idempotency contract.

### Cloudflare Access gate verification

Before a restricted work window, confirm an unauthenticated browser reaches Access,
an unauthorized identity cannot enter, and an authorized operator can reach the
normal application sign-in. Verify the origin cannot be reached around Cloudflare.
Health endpoints are public and need no credential; while the gate is closed the status
collector reads nothing from the application (SPEC-OPS-006 1.6). Host-local probes
do not traverse Access. Never record tokens in logs or deployment evidence.

At the end of the window, change the Access policy only when public access is
intended and release checks have passed. Deploying the app does not change that
policy. Remove obsolete `MAINTENANCE_*` settings from deployment configuration;
there is no application flag, sysadmin bypass, or query-token alternative.

## VIII. Environment and Secrets

Provision through the approved secret-management path or a root-owned service
environment file with mode `600`. Never copy a local `.env` wholesale, and
never print or commit values.

- `SECRET_KEY` — new, high-entropy, deployment-specific.
- `ENCRYPTION_KEY` — PII-encryption key with controlled custody. It also
  encrypts TOTP secrets, so rotation touches both.
- `PEPPER_KEY` — lookup-HMAC key for username and claim-name digests,
  independent of all other keys. Rotation is an identity-reset ceremony, not a
  transparent re-key.
- `AUDIT_HMAC_KEY` — audit-lineage key, independent of all other keys.
- `CONFIGURATION_EXPORT_KEY` — signing key for class configuration files and
  import confirmations (SPEC-CLASS-001), independent of all other keys. If it is
  missing or blank, every export and import is refused. Rotation invalidates every outstanding
  configuration file and confirmation.
- `DATABASE_URL` — the explicitly verified database for this deployment target.
- `FLASK_ENV=production`, and `FLASK_APP` where CLI operations require it.
- `PASSKEY_EXPECTED_ORIGIN` — the deployment’s configured HTTPS WebAuthn origin.
- `TURNSTILE_SECRET_KEY` / `TURNSTILE_SITE_KEY` — pair registered for the
  deployment domains.
- `REDIS_URL`, or the explicitly approved rate-limit storage configuration.
- `CSRF_SECRET_KEY` where the security configuration requires it.
- `SUPPORT_EMAIL`, `MARKETING_SITE_URL`, `EXTERNAL_DOCS_BASE_URL`, and the
  status/operations URLs.
- Status variables and Cloudflare Access policy for the test window.

Then confirm: no test, development, or legacy database value is present; the
service identity can read the environment and no other identity can; and the
service is restarted only after the completeness check passes.

## IX. Fresh Database and Migration

1. Create one empty PostgreSQL database with the approved owner.
2. Confirm the connection target is not a local, test, or legacy database.
3. Confirm PostgreSQL version and required extensions match the rehearsal.
4. Confirm no application process is writing to the database.
5. A new installation starts from the **supported fresh-install release** (`SOP-DEP-002` §VII.B),
   declared in `migrations/fresh/supported_release.json`. Follow the [fresh database installation
   procedure](../../self-hosting/fresh-database.md) with a checkout of that release.

   Install only on an explicitly identified, enrolled, offline, empty target.

   Verify the complete installed schema and required initial data before recording its single
   Alembic revision.

   If verification fails, keep the database offline and unversioned; do not stamp or serve it. When
   the intended release is newer, the installation then reaches it by `flask db upgrade` through the
   supported lineage, as an ordinary upgrade, before any classroom use.

   No other release is initialized from empty: replaying the lineage from the era baseline is the CI
   and test path, not an installation path. If no safe supported fresh-install release is declared,
   no new installation starts.

   Existing installations continue to use the migration path under SOP-DB-004 and SOP-DEP-002; never
   enroll or initialize them as new.

6. Confirm `flask db current` reports the expected single head.
7. Confirm the schema contains no v1-only objects. The v1 identity tables
   (`student`, `admin`, `teacher_block`, `student_teacher`, `class_membership`,
   `student_block`, `balance_cache`) must not exist.
8. Record migration output and the resulting revision.

## X. Application Start and Health Checks

1. Start the service under Cloudflare Access gating.
2. Confirm `systemctl is-active classroom-economy`.
3. Confirm the logs carry no missing-key, database, Redis, import, or migration
   errors.
4. Confirm `/health` returns `ok` with HTTP 200 (it executes `SELECT 1`).
5. Confirm the host-local `/health/status` returns its bounded signal set:
   `database` is PASS/KNOWN after SELECT 1, and `background_jobs` is PASS/KNOWN
   once the scheduler probe has executed. Before its first execution (30-second
   interval), a missing heartbeat reports FAIL/KNOWN `SCHEDULER_EXECUTION_MISSING`;
   evidence older than 120 seconds reports `SCHEDULER_EXECUTION_OVERDUE`.
   Unreadable, malformed or future evidence is UNKNOWN/UNAVAILABLE. Wait for a
   fresh, advancing execution timestamp before accepting scheduler readiness;
   this proves no domain completion. Follow §VII for log evidence and post-gate
   collector verification. The `login`, `attendance`, `payroll`, `roster` and
   `classroom_economy` capabilities and the `external_integrations`,
   `monitoring_freshness` and `invariant_verification` platform signals remain
   UNKNOWN/UNAVAILABLE with `CHECK_NOT_REGISTERED`. An unmonitored surface must
   not read as a healthy one (INV-ARC-017).
6. `/health/deep` is retired and returns 404 by design. A 404 there is correct;
   a 200 means something reintroduced it.
7. Point Nginx at the service only after local health passes, then confirm
   HTTPS certificate, host routing, and security headers.

## XI. Browser Validation

Browser validation follows one of two templates:

- **`SOP-DEP-001A`, Initial Deployment Browser Validation:** the first deployment of the v2 application onto a
  host, a rehearsal host or fresh database, or a release the owner designates as full. Every item is checked and
  evidenced before the gate opens.
- **`SOP-DEP-001B`, Release Functional Browser Validation:** every other release. The scope comes from the release
  diff: features the release changes directly, features connected to those changes, and features with a known
  problem. A feature outside that scope needs no row.

Both record results during or after the checks from contemporaneous evidence, and both use §XI.A below for items
that assert something cannot happen.

### XI.A How to exercise the adversarial items

Several §XI lines assert that something **cannot** happen — a query parameter
cannot choose the class, an action cannot cross the class boundary.

**On a host serving live classes, no deliberate cross-scope attempt is made.**
A crafted request against another class, or a stale form submitted into a class
other than the one it was rendered for, is a vulnerability test against real
classrooms, and that is not the operator's role, even for classes the operator
owns (owner ruling, 2026-10-16). There, such a line is split: its positive half
is evidenced by normal use (every exercised action landed in its own class, as
item 5 confirms at the data layer), and its negative half by the release suite's
class-isolation tests, named in the record with their result on the suite run.
Items 2 and 3 below apply as written only on a host holding no live classroom
data, such as a rehearsal deployment. A negative
result is weak evidence by default, because "the protection worked" and "the
request never really arrived" look identical from the outside. The techniques
below exist to tell those apart, and were derived from the 2026-09-20 session
where each changed what a result was worth.

**1. Predict the outcome before producing it.**

Read the guard in the source, write down what should happen, then run the test.
State it concretely: which row should not appear, which message should be shown,
which status code should come back.

A pass recorded without a prior expectation cannot distinguish a guard that
fired from a request that was never dispatched, a form that failed validation
first, or a session that had already expired. With the expectation written down,
a pass confirms a specific mechanism and a failure names a specific place to
look.

**2. Prefer a controlled comparison over a single negative.**

Run the *same* request from two contexts that should give different answers,
rather than one request expected to give nothing.

Testing `/admin/export-students?class_id=<other class>` from the wrong class and
receiving an empty file proves little: the export might be empty for unrelated
reasons. Running the identical URL from both the matching and non-matching
session, and observing different responses, isolates the session context as the
only variable that moved.

**3. Reach the adversarial state the way a user would.**

Where a realistic sequence produces the condition, use it in preference to a
crafted request.

Cross-context writes are usually tested by hand-building a POST. They occur in
practice because class context is one server-side value per teacher while a
browser holds many tabs: switching class in a second tab leaves the first tab
displaying the old class and posting into the new one. Submitting that
already-rendered form is both more faithful and easier than crafting a request,
and it exercises the same guard. It also surfaces usability consequences a
crafted request would hide, since a real operator sees whatever the application
says afterwards.

**4. Arrange the fixture so the two outcomes cannot be confused.**

Give the compared scopes *different* observable content before testing them.

Two classes each holding one claimed seat make a scoping bug and a correct
result look similar. One class with a claimed seat and one with none make them
unmistakable: the correct answer is one row in the first case and a bare header
in the second, and any leak appears as content where there should be none.

**5. Confirm at the data layer, not the response.**

An HTTP status says what the application chose to return. Whether a write
occurred is a question for the database.

Check the affected rows directly — before and after, by count and by content. A
refusal that returns 302 and still writes is a worse defect than one that
returns 500, and only the data layer distinguishes them. The same applies in
reverse: a route may report success while skipping the work.

**6. Record the evidence, not the verdict.**

Write down the request, the session context it ran under, the response size or
status, and the row counts on both sides. "Isolation verified" is not reviewable
six months later; the log line carrying `actor=`, `class_id=`, and the byte count
is.

## XII. Seed and Fixture Expectations

Use the canonical identity model: `User` (authentication principal), `Seat`
(class-local actor, the activity anchor), `IdentityProfile` (display only), and
`ClassEconomy` (table `classes`, the isolation boundary). `class_id` is the
scope key; `join_code` is an ingress alias and user-facing display only.
Teacher authority is `User.user_role` plus `ClassEconomy.teacher_user_id`.

- Provision at least **two teacher-owned classes**, so current-class switching,
  selected-class export, and student switch-class are meaningful.
- Provision at least one **unclaimed** roster seat alongside claimed seats. Per
  DOM-IDEN-002 §VIII it must appear in Student Management only, and in no
  count, total, list, log or economic run elsewhere. The live test is the first
  place this is observable with real data.
- Do not hand-assemble identity rows for fixtures; provision a classroom.

## XIII. Roles and the Solo-Operator Exception

Named roles for each rehearsal or smoke pass:

- **Primary operator** — runs the upgrade and captures command output.
- **Independent verifier** — executes or witnesses the smoke routes; must not
  be the branch author.
- **Engineering escalation owner** — approves hold, fix-forward, or rollback.

Primary operator and escalation owner may be the same person. In a
single-operator environment the operator MAY assume all three roles provided
the test suite passes with no unexplained failures, the browser validation the
deployment requires (`SOP-DEP-001A` or `SOP-DEP-001B`) is executed and recorded,
and results and known risks are written into the record.

AI assistance MAY be used to look for defects or invariant violations. Its
output is advisory only and is **not** independent verification authority.

## XIV. Decision and Rollback

1. The verifier reviews service, database, browser and security evidence.
2. If migration or boot fails, keep Cloudflare Access restricted and stop. Do not retry
   blindly.
3. If the application fails after migration, choose fix-forward or restore on
   the evidence.
4. Do **not** use `alembic downgrade` / `flask db downgrade` as automatic
   recovery. Downgrade is a rehearsed, explicitly targeted operation; the bare
   form aborts with "Ambiguous walk" when the head is a merge point.
5. **Some revisions cannot be downgraded at all.** `c7a7b8c9d0e1` (seat-owned records) raises on
   downgrade: it removes principal references from classroom facts, and rebinding cannot reconstruct
   which principal a seat previously carried. `c1a1b2d3e4f5` (claim-artifact cleanup) downgrades to
   a no-op for the same reason — erased claim material is not recoverable.

   Three attendance/payroll recovery revisions also reject every downgrade, including on empty
   tables: `e7c2a9d4f610` (derive Ledger posting from reconciliation; restoring mutable status would
   weaken immutable audit evidence), `f8b2d6e0a410` (immutable compensation provenance), and
   `f9a3c7d1e620` (terminal attendance invalidation evidence). Their schema protections must not be
   removed through a backward migration.

   The complete list is `migrations/forward_only_register.txt`, which
   `tests/test_forward_only_revision_register.py` holds equal to the revisions whose own
   `downgrade()` raises or does nothing (`SOP-DB-004` §V.5); the revisions named above are examples,
   not the set.

   Rolling back past any of these revisions requires restoring the database snapshot taken in step
   6; otherwise use a separately reviewed forward fix. Confirm that snapshot exists before applying
   them.

   *Version 2.7 supersedes 2.6's incomplete revision list; the fix-forward/restore policy is
   unchanged.*
6. Confirm a recoverable snapshot of the target database exists before the test
   window opens.
7. Reopen traffic only after the decision is recorded.

## XV. Record Storage

Capture: migration head before and after, the `pytest_result/` artifact
reference, health output, browser validation results (`SOP-DEP-001A` or `SOP-DEP-001B`), failures, and the go/no-go decision.

Store the finalized record as a repository artifact under `docs/ops/audits/`,
or as a retained PR/ticket comment. **Do not create `docs/LOGS/`** — that root
was removed on 2026-09-05 and must not be reintroduced; chronology belongs in
`CHANGELOG.md` and rationale in `docs/PRINCIPLES/`.

### Preserving the gate suite

`pytest_result/` is gitignored and stays that way: every targeted run during
ordinary development writes its own CSV, summary and failures log, which would
accumulate into thousands of files a week.

**Only the deployed full suite is preserved.** Copy that one run's artifacts
verbatim into `docs/ops/audits/evidence/<date>_<label>_<short-sha>/` and link
them from the record. Do not promote targeted runs, and do not edit or
regenerate a promoted artifact — its value is that it is the file the run
produced.

Two mechanical points, both of which will otherwise cost an operator time:

- `*.log` is gitignored repository-wide, so a failures log must be renamed
  (`.txt`) to be tracked. Preserve it even when it records no failures: an
  empty result is evidence, an absent file is not.
- The promoted summary's own `git_commit` field must match the release SHA.
  That is what proves the suite ran against the release rather than a nearby
  tree, and it is worth checking rather than assuming.

The record must name the exact deployed SHA (`git rev-parse HEAD`) and be
immutable once finalized.

## XVI. Completion Condition

The first test deployment is complete only when the exact SHA runs from a fresh
database, the required integrations work, every `SOP-DEP-001A` item has recorded evidence,
and the operator/verifier decision is stored.

## XVII. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Qualify the local WebAuthn origin instead of provider keys.
Revisions require incrementing the version, updating the effective date, and
populating the Supersedes field. A claim about codebase behavior in this
document must be verifiable against the release artifact at the time of
revision; where they disagree, the code wins and this document is corrected.

### Revision History

| Version | Date | Change |
|---------|------|--------|
| 2.18 | 2026-12-29 | Dependencies: `SOP-DB-004` is renamed `SOP-DB-004_Live_V2_Migration_Contract.md` (its v1.6; owner ruling 2026-12-29). No procedure changes. |
| 2.16 | 2026-12-09 | §VII: describe executor replacement after ownership loss and require actual job-completion evidence plus scoped backlog checks after scheduler recovery. |
| 2.15 | 2026-11-25 | §IX.5: a new installation starts from the declared supported fresh-install release (`SOP-DEP-002` §VII.B) and reaches a newer intended release by ordinary upgrade before classroom use. Initializing any other release from empty is withdrawn; replaying the lineage is the CI/test path. Owner ruling 2026-11-25. |
| 2.14 | 2026-11-15 | §IX: distinguish the release-specific, verified empty-database installation from Alembic upgrades of existing installations. |
| 2.13 | 2026-11-04 | Clarify initial-host/rehearsal scope after the completed v2 launch, replace the stale holding-page assumption with target verification, and point recurring releases to SOP-DEP-002. |
| 2.12 | 2026-10-26 | §VI secrets: add `CONFIGURATION_EXPORT_KEY`, required by class configuration export/import (SPEC-CLASS-001). If it is missing or blank, the page loads but every transfer is refused, which the browser check before release found. |
| 2.11 | 2026-10-23 | §VI Access gate verification: health endpoints are public and need no credential; the status collector reads nothing from the application while the gate is closed (DOM-OPS-001 2.14, SPEC-OPS-006 1.6). Owner ruling, 2026-10-23. |
| 2.10 | 2026-10-22 | §XI's checklist is extracted into two templates with separate mechanisms: `SOP-DEP-001A` (initial deployment: every item evidenced before the gate opens) and `SOP-DEP-001B` (release: scope from the diff, covering directly changed, connected and known-problem features; out-of-scope features need no row). Both allow results recorded after the checks from contemporaneous evidence. §XI.A stays here. §XIII, §XV and §XVI cite the templates; §XIII drops the before-go/no-go ordering for known risks. Owner rulings, 2026-10-22 (v2.3.0). |
| 2.9 | 2026-10-16 | §XI: one result set for every line (*evidenced*, *in part*, *failed*, *blocked*, *not exercised*), replacing pass/fail/blocked; a line is evidenced when the exercised features ran through it and behaved as asserted; a per-line results table, recorded during the checks and complete before go/no-go. §XI.A: no deliberate cross-scope attempt on a host serving live classes; the negative half of a "cannot" line is evidenced by the release suite, the positive half by normal use. Both owner rulings of 2026-10-16, after the v2.2.4 record had to reconstruct §XI from logs. |
| 2.8 | 2026-10-06 | §XIV: the forward-only list is `migrations/forward_only_register.txt`, enforced against the chain by a test; the prose list was incomplete. Dependencies: `SOP-DB-009` (archived) replaced by `SOP-DB-004`. |
| 2.7 | 2026-10-04 | §XIV: register the three attendance/payroll recovery revisions that reject all downgrades; preserve snapshot restore or reviewed fix-forward recovery. |
| 2.6 | 2026-10-01 | §VII: production runs one worker, reverted 2026-10-01 after pending hall-pass requests held in per-process memory failed under two. More than one worker is permitted only when no request or workflow state is held in process memory (enforced by `tests/test_process_local_state_guard.py`). Two workers may be restored after pending hall-pass requests, now `pending_actions` rows, are deployed and verified. |
| 2.5 | 2026-10-01 | §VII: more than one worker permitted; production to run two (operator ruling after incident OPS-DB-001). Scheduler ownership by advisory lock; verification query. |
