# Production Release Runbook

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SOP-DEP-002 | 1.35 | 2026-12-30 | 1.34 | Normative |

## I. Purpose

Define the operator workflow for recurring production releases: preparation, release classification and product versioning, user-facing documentation readiness, protected deployment, verification, rollback decisions, and release evidence.

## II. Scope

Tagged releases and untagged hotfixes from the approved `main` lineage, with or without database migrations. The v2 production launch completed with v2.0.0 on 2026-09-26; this runbook governs subsequent releases, not an unfinished v1-to-v2 transition.

For a first deployment onto a new host or a fresh-database rehearsal, use `SOP-DEP-001` and `SOP-DEP-001A`. Recurring releases use the ordered procedure in §VII.A and the release-scoped browser validation in `SOP-DEP-001B`.

## III. Authority Level

Normative (SOP Tier). Subordinate to `INV-CORE-000`.

## IV. Dependencies

- `INV-CORE-000_CORE_INVARIANTS.md`
- `SOP-DB-004_Live_V2_Migration_Contract.md`
- `SOP-DEP-001_Live_Test_Runbook.md`

## V. Preconditions

- `main` is the approved deployment branch.
- Live-test runbook has been executed successfully.
- Migration compliance status has been reviewed.
- Backup, maintenance window, and rollback contacts are confirmed.
- Team-owned production and pre-production database targets are identified before any migration step begins.
- Named production operator, independent verifier, and rollback approver are assigned before the maintenance window starts.

### V.1 Single-maintainer limitation

This project has one maintainer. The GitHub `production` environment therefore has **no required reviewers**: its
only protection is a deployment branch policy that limits deploys to `main` (verified 2026-10-13). A release
dispatch is not gated by a second person's approval in GitHub. Where this runbook refers to environment
approval (§IX.1), it means the environment's branch policy plus the operator's own go-ahead, recorded under the
solo-operator exception (`SOP-DEP-001` §XIII); it is not independent review. Each release record states this.
When a second maintainer joins, add them as required reviewers on the `production` environment and remove this
subsection.

## VI. Pre-Release Checklist

1. Enable Cloudflare Access gating if the deployment requires a protected window.
2. Verify current production backup or snapshot and test restore instructions.
3. Confirm migration head state and target revision.
4. Confirm operator sign-off from engineering and operations.
5. Reconfirm smoke checklist and escalation path.
6. Confirm the student-setup memory store is running on the production host. The username-retention check
   (FEAT-IDEN-002, SPEC-IDEN-001; memory-only under INV-ARC-018 §IX) has needed it since release `29b99b14`
   (2026-09-29). On a new or rebuilt host, provision and verify it per `infra/student-setup/README.md`, set
   `STUDENT_SETUP_REDIS_URL` in the application environment, and restart the workers. There is no fallback: without the store, student claim and
   recovery setup fail closed with a 503. After the release, exercise claim and recovery setup as that
   README's step 6 describes.

Current branch verification references:

- access gate: Cloudflare Zero Trust policy for the application hostname
- release workflow: `.github/workflows/release-v2.yml` (manual exact-SHA release)
- deployment transport: GitHub Actions connects to the production host through
  Tailscale using `PRODUCTION_TAILSCALE_HOST`; public-IP SSH is not the
  approved deployment path;
- transport smoke test: `.github/workflows/tailscale-ssh-smoke-test.yml`
- migration safety check: `bash scripts/check-migrations.sh`
- droplet-side release gate: `infra/release-gate/` — two forced SSH commands, enforced by `sshd`,
  independent of anything in this repository's own CI config. `guarded-deploy.sh`, on its own
  dedicated key (`RELEASE_DEPLOY_KEY`), refuses every one of `release-v2.yml`'s calls to production
  unless the Access gate is closed and step 7a's evidence is fresh and valid. `guarded-ci.sh`, on the
  shared `DO_DEPLOY_KEY`, restricts the login notice workflows (`login-page-notice.yml` and, until it is
  retired, `login-notice.yml`) and `tailscale-ssh-smoke-test.yml` to exactly their fixed operations, so
  that repository secret cannot be used for an ungated deploy.

The production release lineage is configured as the protected environment
variable `V2_RELEASE_LINEAGE_REF`. A release request MUST provide a full
40-character commit SHA that is an ancestor of that approved lineage. A branch
name or moving branch tip is not itself a release artifact.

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

## VII. Upgrade Flow

1. Restrict the application hostname using Cloudflare Access.
2. Confirm the Access login is shown to an unauthenticated visitor, unauthorized admission is denied, and authorized operator access works.
3. Confirm migration head state and run the migration safety check.
4. Apply migrations.
5. Deploy application code.
6. Run post-deploy smoke checks before reopening the app.

### VII.A Tagged release procedure

Every tagged release follows these steps in order, whether or not it carries a migration. A step is skipped only
where this section says so, and the release record says which step and why. Commands run from the operator's Mac
at the repository root; database reads use read-only, aggregate-only queries. Release records are published in this
public repository, so nothing copied into one names a class by `class_id`, `join_code` or name, or a seat or user
by its id (`DOM-OPS-001` §7); a record carries totals, and where it must point at one class it uses
`class_public_id`.

Roles are those of §V. A single operator may hold all three under the solo-operator exception (`SOP-DEP-001`
§XIII), whose conditions the record must show met or name as a deviation. Checks run by an AI assistant are
advisory and are recorded as such, never as the independent verifier.

**Before the window**

1. **Release PR.** The release approver first decides `X.Y.Z` under §VII.D and records the rationale; the
   documentation readiness of §VII.E is established before the window opens. Move `[Unreleased]` in `CHANGELOG.md` under `## [X.Y.Z] - <UTC date> — <title>`, and check that
   every PR merged since the previous tag has an entry (`git log --merges vPREV..origin/main`) and that every entry
   in the section belongs to a PR in that range (`git merge-base --is-ancestor <merge> vPREV` is false). Subsections
   appear only from this list, in this order, each once: Added, Changed, Deprecated, Removed, Fixed, Security,
   Investigated, no code change. Each entry also names its release-notes section in an invisible tag after its
   bullet (step 13), followed by a blank line and a two-space-indented Markdown paragraph:

   ```markdown
   - <!-- notes: new, highlight -->

     **Headline** ...
   ```

   Valid tags are `new`, `fixed`, `security-reliability`, `accessibility` and `internal`, optionally
   followed by `, highlight`. The blank line ends the HTML comment block so GitHub renders the
   paragraph as Markdown. In the same PR, add the release's matrix row with its self-hosting designation
   (§VII.B.5) and, where the release fixes a problem reachable on self-hosted installations, the security
   evaluation and notice of §VII.B.3. The recommendation of §VII.B.6 moves later, in step 12. Required checks green and review threads
   resolved; merge. The merge commit, now the tip of `main`, is the release SHA.
2. **Full suite on the release SHA or a validated equivalent.** A full suite SHALL pass on the release SHA before
   deployment. If only documentation changed after a full-suite run, that run stands and the applicable documentation
   and template tests are run on the release SHA instead. Any change outside `CHANGELOG.md` and the documentation
   directories (`docs/`, including `docs/user-guides/`) requires a new full-suite result.

   | Changes since full-suite validation | Required validation |
   |---|---|
   | Changelog wording | Applicable changelog tests |
   | User-guide wording | Applicable documentation and accessibility tests |
   | Developer guide | Applicable documentation tests |
   | Application code | Full suite |
   | Templates | Full suite |
   | Database migrations | Full suite |
   | Test code or configuration | Full suite |
   | Uncertain impact | Full suite |

   The release record identifies which validation was performed against each SHA.

3. **Configuration and migration checks.**
   - `flask db heads` shows one head; `bash scripts/check-migrations.sh` reports "Safe to deploy".
   - `git diff vPREV <SHA> -- requirements.txt migrations/versions` lists what is new.
   - Read the CHANGELOG for new required settings, and confirm by name only (never values) that production's
     `/root/classroom-economy/.env` has them.
   - For each new migration, run any pre-check its docstring names against production, read-only.
   - Host: `ssh root@cth 'cd /root/classroom-economy && git rev-parse HEAD && git status --porcelain && systemctl
     is-active cth-student-setup redis-server'`. HEAD is the previous release; the tree is clean apart from
     `venv.old/`.

**In the window**

4. **Restrict access** with Cloudflare Access (§VI gate verification).
5. **Backup.** With the backup drive attached and unlocked, `bash infra/db-backup/prerelease.sh backup` stops the
   application, takes one point into the drive's `cth-db-backups/prerelease-<UTC date>/` and verifies it. Without the
   drive it refuses before touching production. The source URL comes from `~/cth-backup/source_url`; no
   one types a credential. That URL names `cth_backup_reader` (read-only, BYPASSRLS) and carries
   `options=-c%20row_security%3Doff`, so steps 5-8 read every row, and a role that row-level security would
   filter fails with an error instead of returning fewer rows (§VII.F). The application stays stopped until the release workflow restarts it.
6. **Point against live.** `bash infra/db-backup/prerelease.sh counts` must report `manifest == live`.
7. **Restore check.** The owner copies the `age` key to the clipboard and runs
   `umask 077; pbpaste > ~/cth-backup/identity.txt`. Then `bash infra/db-backup/prerelease.sh restore` checks
   the key against `recipients.txt`, restores into the in-memory database, runs the manifest and no-resurrection
   checks, deletes the identity with `rm -P`, closes the SSH tunnel to production, and stops the verify container.
   Both checks must PASS. A run abandoned before `restore` closes the tunnel with `prerelease.sh close-tunnel`.
7a. **Evidence.** `bash infra/db-backup/prerelease.sh evidence <SHA>` signs proof that steps 5-7 just
   passed, for this exact revision, and uploads it to the droplet. `release-v2.yml`'s SSH calls will
   refuse without it — see `infra/release-gate/README.md`. This step cannot be skipped by anything
   short of not installing the gate described there in the first place.
8. **Balance baseline**, read with the application stopped. Each snapshot is compared only with the ledger rows
   at or below its `reconciled_through_posting_sequence` (`DOM-LED-001` §VIII.2); later rows are pending and are
   reported apart. The query returns one row however many classes exist: totals, the number of class/account rows
   whose posted ledger differs from their snapshots, and a fingerprint of the whole per-class table, so step 10 can
   tell an unchanged table from one whose totals merely agree:

   ```sql
   WITH s AS (SELECT class_id, seat_id, account_type, posted_balance_cents, reconciled_through_posting_sequence AS cursor
              FROM ledger_balance_snapshot),
   l AS (SELECT t.class_id, t.account_type, count(*) AS txns,
           coalesce(sum(t.amount_cents) FILTER (WHERE t.posting_sequence <= s.cursor), 0) AS ledger_posted_cents,
           coalesce(sum(t.amount_cents) FILTER (WHERE s.cursor IS NULL OR t.posting_sequence IS NULL
                                                      OR t.posting_sequence > s.cursor), 0) AS pending_cents
         FROM ledger_transaction t
         LEFT JOIN s ON s.class_id = t.class_id AND s.seat_id = t.seat_id AND s.account_type = t.account_type
         GROUP BY 1, 2),
   ss AS (SELECT class_id, account_type, count(*) AS snapshots, sum(posted_balance_cents) AS snapshot_cents
          FROM s GROUP BY 1, 2),
   r AS (SELECT coalesce(l.class_id, ss.class_id) AS class_id, coalesce(l.account_type, ss.account_type) AS account,
                l.txns, l.ledger_posted_cents, ss.snapshots, ss.snapshot_cents, l.pending_cents,
                l.ledger_posted_cents IS NOT DISTINCT FROM ss.snapshot_cents AS posted_matches
         FROM l FULL JOIN ss ON ss.class_id = l.class_id AND ss.account_type = l.account_type)
   SELECT count(DISTINCT class_id) AS classes, count(*) AS account_rows, sum(txns) AS txns,
          sum(ledger_posted_cents) AS ledger_posted_cents, sum(snapshot_cents) AS snapshot_cents,
          sum(pending_cents) AS pending_cents,
          count(*) FILTER (WHERE NOT posted_matches) AS mismatched_rows,
          md5(string_agg(concat_ws('|', class_id, account, txns, ledger_posted_cents, snapshots, snapshot_cents,
                                   pending_cents), ',' ORDER BY class_id, account)) AS fingerprint
   FROM r;
   ```

   It runs over the same `source_url` as step 5. `classes` must equal the classes row count, and `txns` the
   ledger_transaction row count, in step 5's backup manifest. Matching empty baselines therefore never pass.
   `mismatched_rows` is 0; keep the row, including `pending_cents` and the fingerprint, for the record. When it is
   not 0, find the rows by rerunning `r` with `WHERE NOT posted_matches`, joined to `classes` for
   `class_public_id`; the record names those classes by `class_public_id` only.
9. **Tag and dispatch.** `git tag -a vX.Y.Z <SHA> -m "vX.Y.Z" && git push origin vX.Y.Z`, then
   `gh workflow run release-v2.yml -f revision=<full SHA> -f lineage_ref=main`. Dispatch once only: a second
   dispatch races the first. Watch the run through its health step.

**After the release**

10. **§VIII verification.** Host HEAD is the release SHA; the service is active; `127.0.0.1:8000/health` answers
    `ok`; `/docs` followed to its final response is 200 (`curl -L`), not just its 308; the scheduler has started; the journal has no `ERROR`, `CRITICAL`, `Traceback` or `WORKER TIMEOUT` lines
    since the restart; `alembic_version` is the single head; the step 8 query returns `mismatched_rows` 0 and the
    baseline's fingerprint. A different fingerprint is explained by what the release itself is meant to change,
    or by activity after the application restarted (rows timestamped after the restart, by type), and the record
    says which. The operator runs the browser checks in §VIII.
10a. **Publish the release's user guides**, where production serves guides from a documentation artifact
    (`SOP-DEP-003`). Dispatch `docs-deploy.yml` with the release SHA, and confirm its summary shows that
    revision published and served, **before** reopening, so no one sees new behavior with old instructions.
11. **Reopen** by changing the Access policy (§VI).
12. **Release record PR.** `docs/ops/audits/DEPLOY_<UTC date>_<short SHA>.md`, in the shape of the previous one:
    identity table (with the release level, the approver's rationale and the operational-risk line of §VII.D.3–4), contents, migrations, the documentation verification evidence of §VII.E.4, user-guide revisions published since the previous release (`SOP-DEP-003`), §VI checks (backup stem, `taken_at`, revision, `artifact_sha256`, both
    restore results), the step 8 summary row, release run, §VIII results, rollback, follow-ups. Each follow-up is an issue on the
    [CTH Backlog](https://github.com/users/timwonderer/projects/6) project, opened before the record merges, and the record links it rather than
    describing open work in prose. In the same PR, update the
    version in `README.md` and `DEVELOPMENT.md`; change this release's matrix row in `docs/self-hosting/upgrades.md`
    from `Pending` to `Released`, leaving its designation and path entries as their evidence supports; where §VII.B.6 calls for it, move the recommended release for running
    installations to this release and update its security notice to say the release is published; and make the first
    line of the CHANGELOG section exactly:

    ```text
    Released as `<short SHA>` on <YYYY-MM-DD> at <HH:MM> UTC by release run [<run id>](<run url>). No migration.|Migration `<rev>`. Record: <record link>.
    ```

    `<record link>` is a Markdown link whose text is the record's file name and whose target is
    `docs/ops/audits/DEPLOY_<date>_<sha>.md`, relative to the repository root.

    Further sentences may follow on that line; nothing goes before it.
13. **GitHub release**, after step 12's CHANGELOG is final. The notes are generated, never hand-written:

    ```bash
    python3 scripts/release_notes.py X.Y.Z > /tmp/notes.md
    gh release create vX.Y.Z --verify-tag --title "$(python3 scripts/release_notes.py X.Y.Z --title)" --notes-file /tmp/notes.md
    ```

    The notes are grouped for readers: Highlights (entries tagged `highlight`), then New, Fixed, Security & Reliability,
    Accessibility and Internal Changes, each listing one headline per entry with the full entries collapsed, and
    the deployment record and release run linked at the end (owner, 2026-10-22). The script refuses a section out
    of shape (heading, `Released as` line, subsection names and order), an entry without a known notes tag, and a
    tag that does not point at the `Released as` SHA. Fix the CHANGELOG, not the notes. `--raw` prints the section
    verbatim.

Untagged hotfixes follow steps 2-12 and record any step they skip, except step 2, which they never skip; they have
no tag, so no step 13.

Step 12's README update changes the deployment and latest-release lines only. The supported fresh-install release
line changes only under §VII.B.2, and the recommended release for running installations only under §VII.B.6.

### VII.B Supported fresh-install release

Three assurances are established independently, and none implies another:

- **Software release:** the release has met the runtime, regression, security and data-integrity requirements of
  §VII.A steps 1-3 and `INV-ARC-017`.
- **Upstream production deployment:** it has met §VI, §VII.A steps 4-12 and §VIII for the project-hosted service.
- **Supported self-hosting:** the handbook's documented installation and upgrade have been validated for it under
  `SOP-TEST-004`.

Neither the version number, the tag nor the GitHub release establishes self-hosting support. The self-hosting
facts are kept apart as follows:

- **Latest stable release:** the newest published stable tag. Every tagged release under §VII.A becomes it.
- **Support lifecycle:** which releases the handbook supports at all, from `oldest_supported` (rule 4), and each
  release's self-hosting designation (rule 5).
- **Supported fresh-install release:** the tagged release that the self-hosting handbook and its fresh-install
  bundle (`migrations/fresh/<revision>/`, `SOP-DB-001` §V.C.1(4)) were validated against, and from which every new
  installation starts (`SOP-DEP-001` §IX.5). It may be older than the latest stable release. Being a safe starting
  point does not make it the release to keep running.
- **Upgrade paths:** the matrix's per-path entries, each established by its own evidence (`SOP-TEST-004` §VI.1).
- **Recommended release for running installations:** the release every self-hosted installation is advised to run
  (rule 6). It is a security and operational recommendation, not a validation claim.

The one authoritative declaration is `migrations/fresh/supported_release.json` (`tag`, `commit`, `revision`). The
README and `docs/self-hosting/before-you-begin.md` each name it on one `Supported fresh-install release` line, and
CI (`scripts/check_supported_release.py`, in `check-migrations.yml`) fails unless the three agree. CI also fails
unless the declared tag resolves to the declared commit, that release's sole migration head is the declared revision,
and the release ships an intact bundle for it, byte-identical to the one in `main`. `verify_fresh_bundles.py` already
proves that bundle derives from the migration lineage.

1. **Ordinary releases need no bundle.** A release that moves the migration head without a bundle is not blocked and
   records no deviation for that reason. Migration compatibility and validation (`SOP-DB-001`, `SOP-DB-003`,
   `SOP-DB-004`, §VII.A) apply in full, regardless of bundles. Such a release cannot be installed from empty. The
   installer refuses a checkout whose head has no bundle, and new installations reach it by upgrading.
2. **Advancing the supported release is a deliberate owner decision**, never automatic. The new supported release
   must ship its own bundle, so the bundle exists before that release is tagged:
   1. on the release candidate commit on `main`, generate the bundle for its head
      (`scripts/generate_fresh_database.py --source-sha <commit>`, PostgreSQL 14) and merge it by PR, where
      `fresh-bundle-derivation` verifies it;
   2. tag and release that commit under §VII.A;
   3. in one PR, set the declaration to the new tag, commit and revision, and update the README and handbook lines and
      any handbook text that release changes. CI checks the result.

   A release tagged without its bundle cannot become the supported fresh-install release. Choose a later release
   that ships one.
3. **Security.** The supported fresh-install release must remain a safe installation starting point, even for the
   short time before the post-install upgrade. When a security defect makes it unsafe even as that temporary baseline,
   the owner either advances it under rule 2 to a release without the defect, or suspends the handbook's installation
   instructions with a notice in `before-you-begin.md` and the README until a safe release is declared. The security
   release record says which was done.

   For every release that fixes security defects, the release PR evaluates each fix for self-hosted installations,
   separating application-level exposure from the project's own infrastructure and from development-only tooling.
   Where a fix is reachable on a self-hosted installation of a supported release, a notice in the Security notices
   section of `docs/self-hosting/upgrades.md` names the affected releases, who can reach the defect, its effect, any
   mitigation available before upgrading, the fixing release, and how much of its installation and upgrade has been
   rehearsed. The notice is published whether or not the fixing release is validated. A release with a known
   reachable defect is not recommended for continued operation only because it was validated earlier. Where no
   validated, unaffected release exists, the notice says so. The release record names the notice, and the
   validation priority under `SOP-TEST-004` §VI.1(5).

   When the supported fresh-install release carries such a defect but remains a safe baseline, the handbook tells
   operators to keep a new installation inaccessible to untrusted users until it runs the recommended release. The
   requirement is stated independently of any vendor: the handbook documents one way to meet it and accepts any
   equivalent, such as a firewall, VPN, private network or local-only access.

4. **Support lifecycle.** Recommending a release and supporting a release are separate decisions. The oldest supported
   release is declared once, in `release/support.json` (`oldest_supported`), and the release compatibility matrix in
   `docs/self-hosting/upgrades.md` starts at it. Advancing the supported fresh-install release under rule 2 does not
   retire an older release, and shipping a fresh-install bundle does not confer support indefinitely. A release leaves
   support only by an explicit owner lifecycle decision that moves `oldest_supported` and removes its matrix rows in the
   same PR. The supported fresh-install release may not be older than `oldest_supported`. CI
   (`scripts/check_release_compatibility_matrix.py`) enforces both.

5. **Self-hosting designation.** Each matrix row carries one of three designations in its Self-hosting column:
   **Supported** (the `SOP-TEST-004` §VI validation set passed, with linked records), **Not yet validated**
   (released and within support, but the set is incomplete), or **Validation withdrawn** (an owner decision that the
   handbook's installation or upgrade procedure for the release is no longer relied on, because it was found to fail
   or to be unsafe, explained in a notice; the release stays within support and upgrading away from it stays
   documented). The designation records validation evidence; it is not a recommendation. A release enters the matrix as
   Not yet validated unless the set is already complete, and may become Supported later by PR without a new tag. A
   release that is no longer recommended for continued operation keeps its designation and its lifecycle support;
   withdrawal is never automatic, and leaving support altogether remains rule 4's lifecycle decision. The supported fresh-install release must be Supported. CI enforces the vocabulary, evidence
   links and that rule.
6. **Recommended release for running installations.** Declared once, as `recommended_for_operation` in
   `release/support.json`, and named on one `Recommended release for running installations` line in the README and
   `docs/self-hosting/before-you-begin.md`; CI fails unless the three agree, the release is tagged (a Released matrix
   row), it is not Validation withdrawn and it is not older than the supported fresh-install release. The owner moves
   it in the release record PR (§VII.A step 12) of a release that fixes defects reachable on self-hosted
   installations, after the tag exists, so the handbook never names a release that cannot be downloaded. Until then,
   the security notice says that the fixing release is pending. It may name a release that is Not yet validated; the handbook then says plainly which
   of its installation and upgrade paths are unrehearsed, and never presents them as validated. It is advice: the
   project adds no forced upgrade, installation restriction, telemetry or registration to enforce it, and operators
   remain free to run any published release.

### VII.C Credential migration

The `pyotp` dependency gate that stood here is superseded: enforcement is the credential compliance gate
(DOM-IDEN-003 §VII.A), which acts on live state on every request. The `pyotp` pin is an ordinary dependency
decision under §VII.A, not a stage of a credential migration.

No retention rule, deadline, destruction mechanism or compatibility bridge may be
introduced to accelerate a credential migration.

### VII.D Release classification and product version

1. **Authority.** This section is the sole governing authority for product release classification,
   product semantic versioning and release tagging. No database procedure, migration class or other
   document assigns or constrains a product version. The authority is over the product release
   only: it confers none over the versions of domain contracts, of persisted semantic records
   (`SOP-DB-004` §V.7, §VII.3), or of governing documents (`SOP-DOC-000`).
2. **What a version identifies.** A version `MAJOR.MINOR.PATCH` identifies a release of the
   application together with the set of Alembic revisions it carries. It is recorded as the Git tag
   `vMAJOR.MINOR.PATCH` on the release SHA, a `CHANGELOG.md` section of the same number, and the
   release record. The application does not report a version at runtime, and nothing here requires
   it to.
3. **The level is a judgment about the product.** The level says how much the people who use the
   product must newly understand: what changes in supported behavior, functionality and
   compatibility. The human release approver (§V) decides the level for the release as a whole and
   records the rationale in the release record. A recommendation from an AI assistant is advisory.
   The table, tests and examples below guide that judgment. They are not lookup rules, and no single
   property of a change (a migration class, a changelog tag, a file count, the size of a diff, the
   presence of a documentation change) fixes the level in either direction. Engineering effort is
   not product significance: a PATCH may rewrite ten thousand lines, and a MAJOR may change one
   foundational rule.

   | Level | What changes | The user's experience |
   |-------|--------------|-----------------------|
   | PATCH | Correctness, security, documentation, presentation, performance | Everything works as previously intended. |
   | MINOR | Capabilities, configurations, available interactions | I recognize this system, but there are new or different things I can do. |
   | MAJOR | Fundamental interaction model, domain relationships, established workflows | I recognize the purpose of the system, but I need to relearn how to use it. |

   - **PATCH** preserves or restores the product's intended behavior without requiring users to
     develop a new conceptual understanding of how the system works. Visual changes, security
     corrections and behavioral corrections may still need communication or a minor practical
     adjustment. Examples: correcting rent assessment dates; fixing an insurance grace period;
     improving query performance; redesigning the sign-in page without changing authentication
     behavior; a security update; removing behavior the existing contract never authorized.
   - **MINOR** leaves the system familiar and changes what can be done in it. Examples: introducing
     a domain such as Jobs; a new rent configuration option; a new insurance benefit; a new teacher
     dashboard. Adding or removing a configuration option or an interaction may be MINOR where the
     domain and its fundamental interaction model remain familiar.
   - **MAJOR** changes the conceptual interface, not merely the visual one: users must replace an
     established understanding of how the system itself works. A removal that fundamentally changes
     an established workflow may warrant MAJOR. Removing a capability is not MAJOR automatically.
   - **Guiding questions.** Does the product now do what it was already supposed to do, with
     nothing conceptual to learn? That points to PATCH. Must a user learn a new interaction or
     configuration within a familiar system? MINOR. Must a user replace an established understanding
     of how the system works? MAJOR.
4. **The level and the operational risk are separate statements.** A version says how much a user
   must learn. It does not say how dangerous the release is to deploy. For every release that
   carries a change classified under `SOP-DB-004`, the release record and the release notes state,
   in their own line and whatever the level: the highest applicable Migration Class; each
   applicable Historical State, listed without ranking (the states are not ordered); the operational
   risk; whether any revision is forward-only; and the recovery method (`SOP-DB-004` §IX.4). This is
   what keeps a PATCH from understating a dangerous release and a difficult migration from
   inflating a correction.
5. **Migration assessments are consumed, not translated.** The classes, historical states, risk,
   rollback boundary and recovery row of `SOP-DB-004` MUST be read and recorded, and they decide the
   evidence, the window and the recovery method exactly as that document states. They are not
   converted into a version increment. A high-risk or forward-only migration does not, by itself,
   determine whether a release is PATCH, MINOR or MAJOR.
6. **Tagging.** A release containing any migration is tagged. Only a release that is `M0` under
   `SOP-DB-004` §VI.1 may ship untagged as a hotfix from the approved lineage ref; the next tagged
   release's record names it. The absence of an Alembic revision does not establish that a change is
   `M0`: a change that alters persisted meaning or begins writing a new semantic version with no
   DDL is `M2`, and is tagged.
7. **No retroactive renumbering.** A release already shipped keeps its number, and a published tag
   is never moved. Records that cite the former `SOP-DB-004` §X stand as written, including its note
   that v2.1.1 would have been a MINOR under the rule then in force; they are history and are not
   re-judged.
8. **No safeguard is relaxed.** Nothing in this section removes or weakens a step of §VI, §VII.A,
   §VIII or §IX, or any evidence `SOP-DB-004`, `SOP-DB-003` or `SOP-TEST-004` requires.

### VII.E User-facing documentation readiness

1. **Requirement.** A MINOR or MAJOR release MUST include verified updates to the applicable user
   guides (`docs/user-guides/`) and contextual help. A PATCH release MUST review whether its changes
   affect any user guidance, and update the guidance that is affected.
2. **Verification, not presence.** That a documentation change exists is not evidence that it is
   correct. Verification establishes that the guidance is accurate, complete, and consistent with
   the behavior and workflows of the exact release SHA being deployed: each affected procedure is
   followed as written against that release and produces what the guidance says. A check run by an
   AI assistant is advisory (§VII.A) and is recorded as such.
3. **MAJOR releases.** The review also addresses how users' established understanding of the
   system changes, and the release provides transition guidance for it.
4. **Evidence.** The release record states which guides and help were reviewed, which were changed,
   how each was verified and against which SHA, by whom, and the result. For a PATCH whose review
   finds no guidance affected, the record says so and how that was established.
5. **Blocker.** An incomplete or unverified user guide blocks the release, whatever the application
   test results. It is resolved before the window opens. Publishing the guides (§VII.A step 10a,
   `SOP-DEP-003`) is a separate, later step and is not this verification.
6. **Not a classifier.** A documentation update does not determine the release level (§VII.D.3),
   and the level does not excuse the review.

### VII.F Database roles for row-level security (one time)

Class isolation is enforced in the database by row-level security (migration `a7c3e1f9b2d4`). Policies bind every
role that is neither the table owner nor BYPASSRLS. Before that release the application role `classroom_user` owns
the schema, so the policies would not apply to it. The release that first carries `a7c3e1f9b2d4` therefore includes
these steps, once, as `postgres`, inside the window after step 7 and before step 9:

1. `CREATE ROLE classroom_owner LOGIN PASSWORD '<new>' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;`
   then `ALTER ROLE classroom_owner SET lock_timeout = '10s';`, so migrations keep the limit they have today.
2. `REASSIGN OWNED BY classroom_user TO classroom_owner;` in `classroom_economy`. That moves the database, the
   `public` schema, the tables, the sequences and the functions.
3. Grant the reviewed runtime privileges, the same ones the self-hosting profile uses:
   ```sql
   GRANT CONNECT ON DATABASE classroom_economy TO classroom_user;
   GRANT USAGE ON SCHEMA public TO classroom_user;
   GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO classroom_user;
   REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM classroom_user;
   REVOKE UPDATE, DELETE ON public.audit_events FROM classroom_user;
   GRANT SELECT, USAGE ON ALL SEQUENCES IN SCHEMA public TO classroom_user;
   ```
   There are no default privileges: a later release that adds a table or function grants that object's reviewed
   privileges in its own steps, as self-hosting does. The migration grants EXECUTE on its two class-lookup functions to the
   role that holds these grants, so step 9 needs nothing more.
4. `ALTER ROLE cth_backup_reader BYPASSRLS;`. It keeps `pg_read_all_data` and `default_transaction_read_only`, and
   gains no write privilege.
5. Save the owner URL at `/root/.config/cth/owner_database_url`, mode 0600. The installed gate's migration command
   runs with `DATABASE_URL` taken from that file. The app's `.env` still names `classroom_user`. The file only
   keeps the runtime login from changing the schema or the policies. It is no protection against a compromised
   process that runs as root.
6. On the Mac, point `~/cth-backup/source_url` at `cth_backup_reader`, with `options=-c%20row_security%3Doff`.

Verification after the release, connected as `classroom_user`:
- it owns nothing, is not superuser, has no BYPASSRLS, CREATEROLE or CREATEDB, and is a member of no role;
- it has no TRUNCATE, REFERENCES or TRIGGER, no CREATE on `public`, and SELECT on every table;
- PUBLIC has no privilege on `public`;
- every class-scoped table shows row-level security enabled, not forced, with its policies;
- with no class set, `SELECT count(*) FROM seats` is 0; with one known class set through
  `set_config('app.class_id', ..., true)`, seats and identity profiles come back only for that class.

Rollback: the migration's downgrade, run as `classroom_owner`, drops the policies, the two class-lookup functions and row-level
security. Ownership can stay split. A rollback to a release before `a7c3e1f9b2d4` restores the backup as usual
(§IX).

## VIII. Post-Release Verification

Verify on the host:

- app boots normally
- `/admin/login`, `/student/login` and `/docs` load
- no unexpected migration head drift is present

Then the browser validation: `SOP-DEP-001B` for a release (the features the release changes, features connected
to those changes, and features with a known problem), or `SOP-DEP-001A` for a first deployment or a release the
owner designates as full. Features outside a release's scope are covered by the release suite, not checked in the
browser.

## IX. Rollback Policy

- If migration fails before app reopen, rollback to the pre-deploy backup/snapshot.
- If post-deploy smoke checks fail and cannot be corrected within the maintenance window, rollback.
- If migration is structurally successful but business behavior is incorrect, keep Cloudflare Access restricted until rollback or fix-forward is approved.
- An application rollback also publishes the user guides of the release rolled back to (`SOP-DEP-003` §VII.3), before reopening.

### IX.1 Exact-SHA Release Failure Handling

The release workflow does not automatically downgrade production. A failed
release MUST remain in an operator-controlled state until the production
operator and rollback approver select rollback or fix-forward.

| Failure point | Required action |
|---|---|
| Lineage, SHA, environment approval, Tailscale, or SSH preflight | No production mutation is authorized; correct the release request or transport configuration. |
| Migration fails before restart | Keep the existing service running if possible, keep the maintenance window controlled, capture migration output, and stop for operator review. Do not retry blindly. |
| Migration succeeds but restart fails | Keep the environment controlled, inspect service logs/status, and restore service using the approved operator procedure. Do not run an automatic downgrade. |
| Restart succeeds but `/health` fails | Keep Cloudflare Access restricted, capture the exact deployed SHA and health/service evidence, then choose approved fix-forward or restore-from-backup. |
| Non-backward-compatible migration requires rollback | Rollback MUST use the verified backup/restore procedure and named rollback approval; `alembic downgrade` is not an automatic production recovery mechanism. |

Every failure record MUST include the requested SHA, approved lineage ref,
migration result, service state, health result, and operator decision.

## X. Release Record Template

Use this worksheet alongside the release-record requirements in §VII.A step 12. Record browser results using the applicable §VIII validation template:

```text
Production Release Record
Date:
Branch:
Commit SHA:
Production operator:
Independent verifier:
Rollback approver:
Maintenance window:

Release classification (§VII.D)
- Version and level (PATCH / MINOR / MAJOR):
- Decided by (release approver):
- Rationale, in terms of what users must newly understand:
- Operational risk line: highest migration class; applicable historical states; risk; forward-only (yes/no); recovery method:

User-facing documentation readiness (§VII.E)
- Guides and contextual help reviewed:
- Changed:
- Verified against SHA, how, and by whom:
- Result:

Pre-window confirmation
- Backup/snapshot reference:
- Restore procedure verified:
- Release evidence uploaded (step 7a):
- flask db heads:
- flask db current:
- bash scripts/check-migrations.sh:

Cloudflare Access gate
- Enable action:
- Access login, denial, and operator admission verified:

Deployment
- Migration result:
- Application deploy result:

Post-deploy verification
- /admin/login:
- /student/login:
- /docs:
- POST /admin/current-class:
- /student/add-class:
- POST /student/switch-class/<class_id>:
- /admin/export-students:
- /verify/hallpass/<teacher_public_token>:

Outcome
- Reopen time:
- Go/no-go:
- Rollback needed:
- Operator sign-off:
- Independent verifier sign-off:
- Rollback approver sign-off:
```

## XI. Sign-Off Record

Record:

- deployment time
- operator
- branch SHA
- migration result
- smoke-check status
- reopen time
- rollback decision

## XII. Scope Boundary

- This runbook governs production release execution and operator records.
- Evidence for compatibility claims about self-hosted upgrade paths (the release compatibility matrix) follows `SOP-TEST-004`; this runbook does not restate it.
- Broader operational taxonomy changes and route-family cleanup are outside this runbook and are tracked as issues on the [CTH Backlog](https://github.com/users/timwonderer/projects/6) project.
- Version 1.5 deferred them until after two documents. One, `SPECS/V2_ADMIN_ROUTE_REFACTOR.md`, was never written. The other, `MAP-CLASS-002` (archived 2026-09-28), described the `class_id`-first model that INV-ARC-019 and DOM-IDEN-001 now govern. Version 1.6 changes no procedure in this runbook.



## XIII. Amendment

### Revision History

> [!IMPORTANT]
> **v1.11 (2026-10-14), documentation modernization.** §VIII and §X's verification checklist cited verification routes by `join_code`: `/admin/export-students?join_code=<owned-join-code>` and `POST /student/switch-class/<join_code>`. Checked against the live routes — `/admin/export-students` takes no query parameter at all (the class comes from the admin's session/sidebar context via `_resolve_admin_class_context`), and `/student/switch-class/<class_id>` takes `class_id` as its path parameter, not `join_code`. Corrected both to match, bringing this document in line with `SOP-DEP-001` §XI, which already states the canonical route takes `class_id` and that `join_code` there is the retired alias form.

Revisions to this document require incrementing the version number, updating the Effective Date, and populating the Supersedes field. Subordinate to CORE changes.

**Version 1.35 (2026-12-30):** new §VII.F, the one-time database role separation for row-level security: an owner
role, the reviewed runtime grants, BYPASSRLS for the read-only backup reader, the owner URL for migrations, and
verification as the runtime role. Step 5's `source_url` names the backup reader with `row_security=off`. Step 8's
baseline must match the backup manifest's class and ledger counts. Owner direction, 2026-12-25 (RLS initiative).

**Version 1.34 (2026-12-29):** adds §VII.D and §VII.E (owner rulings 2026-12-29). §VII.D makes this runbook the sole
authority for product release classification, semantic versioning and tagging, an authority `SOP-DB-004` §X held
until its v1.6. PATCH, MINOR and MAJOR are defined by what users must newly understand and are decided by the human
release approver, with the table and examples as guidance; migration assessments are read and recorded but not
translated into a level; the operational risk is stated separately from the level. The tagging, untagged `M0`
hotfix, no-renumbering and where-recorded rules move here from `SOP-DB-004` unchanged in substance; its former
§X.3, which derived the level from migration classes, is not carried over. §VII.E requires verified user guides
and contextual help for MINOR and MAJOR releases and an applicability review for PATCH; an incomplete or
unverified guide blocks the release. §VII.A steps 1 and 12 and the §X template record both. No existing step,
check or evidence requirement is removed. `SOP-DB-004` is renamed `SOP-DB-004_Live_V2_Migration_Contract.md`.

**Version 1.33 (2026-12-26):** §VII.A step 5: the pre-release point is written to the backup drive, never to the operator's
computer (SOP-DB-005 1.3; owner ruling 2026-12-26).

**Version 1.32 (2026-12-22):** §VI: `guarded-ci.sh` also accepts the login notice with levels
(`login-page-notice.yml`, DOM-OPS-001 §Login Page Notice) beside the previous one, until the previous one is
retired by a separately authorized change. No release step changes. Owner direction, 2026-12-22.

**Version 1.31 (2026-12-06):** §VII.B separates the three assurances (software release, upstream production
deployment, supported self-hosting) and five self-hosting facts (latest stable release, support lifecycle, supported
fresh-install release, upgrade paths, recommended release for running installations). Rule 3 adds the per-release
security evaluation and the Security notices requirement; new rule 5 is the per-release self-hosting designation and
rule 6 the recommended release for running installations (`release/support.json`), moved in the step 12 record PR
once the release is tagged. Rule 3 states the pre-upgrade exposure requirement independently of any vendor. Owner
direction 2026-12-06, refined after review the same day.

**Version 1.30 (2026-12-04):** §XII: compatibility claims for self-hosted upgrade paths follow `SOP-TEST-004`; owner approval 2026-11-29.

**Version 1.29 (2026-11-30):** §VII.B.4: support lifecycle separated from the fresh-install recommendation; the oldest supported release is declared in `release/support.json` and retired only by explicit owner decision; owner ruling 2026-11-30.

**Version 1.28 (2026-11-28):** §VII.C: the dependency-gated pyotp migration is superseded by the credential compliance gate (DOM-IDEN-003 §VII.A); the rule against accelerating a credential migration is kept; owner approval 2026-11-28.

**Version 1.27 (2026-11-26):** Adds §VII.C, the dependency-gated credential migration (pyotp); owner ruling 2026-11-26.

**Version 1.26 (2026-11-25):** §VII.A step 2: the full suite passes on the release SHA, or an earlier full-suite
result stands when only `CHANGELOG.md` or documentation changed since, with the applicable documentation, changelog
and accessibility tests run on the release SHA. Any other change needs a new full suite; the release record names
the validation run against each SHA. Untagged hotfixes now take step 2 as well; the security and data-integrity
exception for dispatching before the suite is removed, as the full suite no longer takes about four hours.

**Version 1.25 (2026-11-25):** §VII.A step 10a publishes a release's user guides through `SOP-DEP-003` before the gate
reopens, and §IX makes an application rollback publish the guides of the release rolled back to. The release record
lists docs revisions published since the previous release. Owner ruling 2026-11-25.

**Version 1.24 (2026-11-25):** §VII.B: the supported fresh-install release is declared once
(`migrations/fresh/supported_release.json`) and kept separate from the latest stable release; bundles are generated
only when it advances; ordinary releases need none; a security rule for an unsafe baseline. Step 12 no longer moves
that README line. Owner ruling 2026-11-25.

**Version 1.23 (2026-11-23):** §VII.A step 1: separate each release-notes metadata comment from its indented Markdown paragraph with a blank line. GitHub otherwise treats the following text as an HTML block and displays bold, code and links as raw Markdown. Tag meanings and generated release-note content are unchanged. Owner-reported rendering correction.

**Version 1.22 (2026-11-08):** Reframe the title, purpose, scope and record worksheet around recurring production releases following the completed v2 launch. Distinguish initial-host validation from release validation. The existing source path remains unchanged so published links and historical release citations continue to resolve. No release safeguards or SQL procedures change.

**Version 1.21 (2026-11-06):** §VII.A steps 1 and 13: a `new` release-notes tag and a *New* section, shown after Highlights and before Fixed, for something users can now do that they could not before (a feature, a guide page). Until now a new feature had to be tagged `fixed`, which misdescribed it, or `internal`, which hid it from teachers. Owner direction, 2026-11-04.

**Version 1.20 (2026-11-05):** §VII.A: release records are published in this public repository, so they name no
class by `class_id`, `join_code` or name (`DOM-OPS-001` §7, 2.15); a class a record must point at is named by
`class_public_id`. Step 8's baseline query returns one summary row (totals, `mismatched_rows`, and an `md5`
fingerprint of the per-class table) instead of a row per class and account, and step 10 compares the
fingerprint. The old query printed every class's `class_id`, so every record from v2.1.1 (2026-10-04) to v2.4.3
published them, and its table grew with the number of classes. Earlier records are left as published. Owner,
2026-11-05.

**Version 1.19 (2026-10-29):** v1.18 restricted `release-v2.yml` to its own dedicated key
(`RELEASE_DEPLOY_KEY`) but left `DO_DEPLOY_KEY` itself unrestricted — and `DO_DEPLOY_KEY` is a
repository secret, available to any workflow, so the same identity the whole gate exists to constrain
could have simply pointed `release-v2.yml` (or a new workflow) back at `DO_DEPLOY_KEY` and deployed
with no gate at all. `infra/release-gate/guarded-ci.sh` closes this: `DO_DEPLOY_KEY`'s
`authorized_keys` line now carries its own forced command, restricted to exactly the two operations
`login-notice.yml` and `tailscale-ssh-smoke-test.yml` use — a deploy-shaped command sent over this key
is refused regardless of which workflow sent it. Every key GitHub Actions can use against the droplet
is now forced-command-restricted to a fixed, hardcoded set of operations; none passes a client command
through to a shell. Found before the v1.18 install was completed, so nothing needed to be undone.
Owner direction, 2026-10-29.

**Version 1.18 (2026-10-29):** `release-v2.yml`'s SSH authentication key is now `RELEASE_DEPLOY_KEY`, a
key dedicated to that workflow, instead of the `DO_DEPLOY_KEY` secret shared with `login-notice.yml`
and `tailscale-ssh-smoke-test.yml`. Discovered while installing v1.17's gate: `guarded-deploy.sh` only
recognizes `release-v2.yml`'s three command shapes, so forcing it onto `DO_DEPLOY_KEY`'s
`authorized_keys` line would have refused every request from those other two workflows the moment it
was installed. `infra/release-gate/README.md` installs the new key directly with the forced command
already on its line; `DO_DEPLOY_KEY`'s existing line is untouched. Owner direction, 2026-10-29.

**Version 1.17 (2026-10-29):** §VI adds the droplet-side release gate (`infra/release-gate/`) and §VII.A
adds step 7a, which produces the signed evidence that gate requires. Added after v2.4.0 (2026-10-29)
was dispatched through the real, unmodified `release-v2.yml` before the maintenance window opened — an
agent misread a time hint as a deadline and skipped steps 4-8. Investigated and rejected first: a
required `workflow_dispatch` input/passphrase (the same shared GitHub identity can read or satisfy
anything checked inside the workflow), a GitHub environment's required reviewers (self-approval is
permitted there, unlike PR review), branch protection requiring review on `main` (this repository has
one collaborator, so self-approval would either deadlock every PR or be skipped via admin bypass), and
narrowing the GitHub connector's scope (owner confirmed 2026-10-29 it cannot be changed). None of those
act on anything outside the identity the incident itself used. The gate in `infra/release-gate/` is
enforced by `sshd` on the droplet from a root-owned file no PR can reach, and its evidence is signed
by a key that has never been issued to any GitHub-authenticated identity. Owner direction, 2026-10-29.

**Version 1.16 (2026-10-23):** §VI Cloudflare Access gate verification: health endpoints are public and need no credential; the status collector reads nothing from the application while the gate is closed (DOM-OPS-001 2.14, SPEC-OPS-006 1.6). Owner ruling, 2026-10-23.

**Version 1.15 (2026-10-22):** §VII.A step 12: each release-record follow-up is filed as an issue on the CTH Backlog project and linked from the record; §XII names the project instead of the archived post-launch tracker. Owner, 2026-10-22: the backlog moved to GitHub Issues.

**Version 1.14 (2026-10-22):** §VII.A steps 1 and 13: each CHANGELOG entry carries an invisible release-notes tag (`fixed`, `security-reliability`, `accessibility`, `internal`, optionally `highlight`); `scripts/release_notes.py` renders Highlights, Fixed, Security & Reliability, Accessibility and Internal Changes with full entries collapsed and the deployment record linked last, and refuses an untagged entry. Owner, 2026-10-22: the verbatim notes were unreadable. Follows 1.13 (#1632).

**Version 1.13 (2026-10-22):** §VII.A step 7: `prerelease.sh restore` also closes the SSH tunnel to production, and an abandoned run closes it with `prerelease.sh close-tunnel`. The tunnel had never been closed: the v2.2.4 one was still listening six days later and blocked the v2.3.0 backup.

**Version 1.12 (2026-10-22):** §VIII's fixed browser list is replaced by `SOP-DEP-001B` for releases and `SOP-DEP-001A` for a first deployment or a release the owner designates as full; the host checks stay. Owner rulings, 2026-10-22 (v2.3.0).

**Version 1.10 (2026-10-13):** adds §V.1, the single-maintainer limitation: the `production` environment has no
required reviewers, and environment approval means the branch policy plus the operator's recorded go-ahead under
the solo-operator exception. Owner decision of 2026-10-13 (Semgrep triage, priority 4). No procedure changes.

**Version 1.9 (2026-10-12):** adds §VII.A, the step-by-step tagged release procedure, and
`infra/db-backup/prerelease.sh`, which it runs. Owner rulings 2026-10-12: every tagged release takes the backup
and restore check, with or without a migration; the full suite passes before dispatch unless a security or
data-integrity fix goes first. Release notes come only from the CHANGELOG section, generated by
`scripts/release_notes.py` in a fixed shape (owner request 2026-10-12; the first conforming section is `[2.2.3]`).
v2.0.0 through v2.2.3 each followed a different variant of this procedure.

**Version 1.8 (2026-10-06):** §IV dependencies: archived `SOP-DB-009` is replaced by `SOP-DB-004` (classification, evidence and rollback rules), and `SOP-DEP-016`, which does not exist, is removed; rollback decisions are `SOP-DEP-001` §XIV and `SOP-DB-004` §IX.4. No procedure changes.

**Version 1.7 (2026-09-30):** §VI adds item 6, the student-setup memory store that the username-retention
check (#1442, released 2026-09-29) requires on every production host.
