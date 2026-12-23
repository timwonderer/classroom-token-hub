# Release record: v2.8.1, `2dccf8c`

## Release identity

| Item | Evidence |
| --- | --- |
| Release SHA | `2dccf8c0cf62d5916e3e72ed5b11939b1ed5867c`, merge of [#2006](https://github.com/timwonderer/classroom-token-hub/pull/2006), tag `v2.8.1` (annotated, pushed before dispatch) |
| Lineage | `main` |
| Previous deployment | `3a3b7ed2c727733ee1747079e66e73aac1920bce`, v2.8.0 |
| Release run | [51279714037](https://github.com/timwonderer/classroom-token-hub/actions/runs/51279714037), 07:48:53–07:49:30 UTC, success, dispatched once |
| Roles | Timothy Chang holds production operator, verifier and rollback approver roles under the solo-operator exception, SOP-DEP-001 §XIII. There is no independent human verifier. |
| Operator actions | Authorized the `guarded-ci.sh` install; controlled Cloudflare Access; supplied the `age` identity for the restore; approved the balance query; viewed the test notice in a browser; reopened access. |
| Claude Code assistance | Wrote this record and the SOP-DEP-001B issues. At the operator's direction: installed `guarded-ci.sh`, merged #2006, and ran the repository-side and host checks, the backup, counts, restore and evidence, both balance baselines, the tag and dispatch, the user-guide publication, the test notices and the post-release checks. All automated observations are advisory, not independent verification. |

## Contents and migrations

One change to the application, plus documentation and infrastructure that this release does not activate:

- [#2005](https://github.com/timwonderer/classroom-token-hub/pull/2005): the login page notice has four levels (Update, Reminder, Heads Up, Urgent), a title, a description and an expiry. It has its own workflow, gate command and file. The previous notice's workflow and gate command stay in place, but the login pages no longer read its file.
- [#2003](https://github.com/timwonderer/classroom-token-hub/pull/2003) and [#2004](https://github.com/timwonderer/classroom-token-hub/pull/2004): the drift check and state folder for the service-account baseline. Neither is installed or activated on production.
- [#1997](https://github.com/timwonderer/classroom-token-hub/pull/1997): the accessibility statement.
- [#2000](https://github.com/timwonderer/classroom-token-hub/pull/2000), [#2001](https://github.com/timwonderer/classroom-token-hub/pull/2001) and [#2002](https://github.com/timwonderer/classroom-token-hub/pull/2002): developer documentation navigation, heading levels and the archived roadmap.
- [#1996](https://github.com/timwonderer/classroom-token-hub/pull/1996): the v2.8.0 release record.

Full contents are in CHANGELOG `[2.8.1]`.

- **Migrations.** None. Single head `e6f0a4b8c2d5`, unchanged.
- **Dependencies.** None changed.
- **Settings.** None new.
- **User guides.** None changed since v2.8.0. Published at the release SHA before reopening.

## Validation

- **Full suite.** [51253565737](https://github.com/timwonderer/classroom-token-hub/actions/runs/51253565737) on `228dfb0e5`: 7,943 passed, 21 skipped, 0 failed. The release SHA differs from it only in `CHANGELOG.md` and `docs/self-hosting/upgrades.md`. Under SOP-DEP-002 step 2 that run stands.
- **Documentation tests.** On #2006's head, whose tree is identical to the release SHA: `check_release_compatibility_matrix.py` and `check_supported_release.py` passed, and the release, changelog and documentation tests passed (217).
- **Migration checks.** `scripts/check-migrations.sh` reported Safe to deploy.
- **Self-hosting.** Not yet validated; the matrix row says so. The project-hosted deployment below is not self-hosting evidence (`SOP-TEST-004` §VI.1). This release fixes no defect reachable on self-hosted installations, so no security notice was added.

## Pre-release checks and backup

| Check | Result |
| --- | --- |
| Gate script | `guarded-ci.sh` from `228dfb0e5` installed alone at 05:22 UTC, before the window, and confirmed beside the previous notice ([#2009](https://github.com/timwonderer/classroom-token-hub/issues/2009)); SHA-256 `12cd852b1a24f1223943905b09164cb1c41ec76ae44337e05d9213cf4b0526ad`. `guarded-deploy.sh` and `guarded-docs.sh` unchanged |
| Host | HEAD `3a3b7ed`, clean tree; `classroom-economy`, `cth-student-setup` and `redis-server` active |
| Access | Gate up before the backup: five public paths redirected to the Access login |
| Backup | `cth-db-20261223T074725Z-manual`; 39,818 rows, 48 tables; application stopped |
| Point identity | `taken_at=2026-12-23T07:47:25.998030Z`; revision `e6f0a4b8c2d5`; `artifact_sha256=8fc7addc8dfd46cd881274d32aaffcb5a91d5af4678b6f30a50d83ee59735b8d` |
| Point against live | `manifest == live` |
| Restore | Restored and matched manifest; no destroyed seat, class or user would be resurrected. Identity deleted, tunnel closed. |
| Storage status | Local-only prerelease point, so backup health DEGRADED is expected. |
| Signed evidence | Uploaded for exact revision `2dccf8c0cf62d5916e3e72ed5b11939b1ed5867c`; the release run's gated SSH calls accepted it |

### Balance baseline and post-release comparison

The SOP-DEP-002 aggregate query ran through an SSH tunnel with `psql` in a forced read-only session twice: at 07:48:38 UTC with the app stopped, and at 07:49:45 UTC after the restart. Both returned the same row:

| classes | account_rows | txns | ledger_posted_cents | snapshot_cents | pending_cents | mismatched_rows | fingerprint |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 8 | 16 | 5719 | 21740643 | 21740643 | 0 | 0 | `41d330268f117189026e1eb52b7e15ea` |

The release changes no balance, so an unchanged fingerprint is the expected result.

## Post-release verification

| Check | Result |
| --- | --- |
| Host HEAD | Exact release SHA `2dccf8c0c`, clean tree |
| Service and health | `classroom-economy`, `cth-student-setup` and `redis-server` active; host-local `/health` returned `ok`; workflow health step passed |
| Routes | `/docs` followed to final 200; `/student/login` and `/admin/login` 200 |
| Scheduler | Scheduler lock held by the new process from the 07:49:27 UTC restart; `/health/status` reported `SCHEDULER_EXECUTING` at 07:51:28 UTC |
| Audit chains | `/health/status` reported `invariant_verification` `PASS`, from the 03:00 UTC nightly run before the release |
| Logs | Zero ERROR, CRITICAL, Traceback or WORKER TIMEOUT lines since restart, rechecked after reopening at 07:54 UTC |
| Database | No migration; zero balance mismatches; fingerprint as above |
| User guides | `docs-deploy.yml` run [51279884966](https://github.com/timwonderer/classroom-token-hub/actions/runs/51279884966) at the release SHA; `/srv/cth-docs/current/SOURCE` records `docs_sha` and `app_sha_at_publish` `2dccf8c0c` |
| Reopen | Owner reopened by changing the Access policy; at 07:54:42 UTC `/student/login`, `/admin/login`, `/docs/` and `/health` on the app hostname returned 200 publicly |

## Release-scoped functional validation (SOP-DEP-001B)

Parent [#2007](https://github.com/timwonderer/classroom-token-hub/issues/2007) tracks the scope, with one sub-issue per in-scope feature. This table records each result at record time.

| Feature | Why in scope | Result at release | Sub-issue |
| --- | --- | --- | --- |
| Login page notice on both login pages | Direct: #2005 | In part: teacher page in a browser; student page server-side and by the axe suite only | [#2008](https://github.com/timwonderer/classroom-token-hub/issues/2008) |
| Login notice gate command | Direct: #2005 | Evidenced (server-side) | [#2009](https://github.com/timwonderer/classroom-token-hub/issues/2009) |
| Archived roadmap redirect | Direct: #2002 | Evidenced (server-side) | [#2010](https://github.com/timwonderer/classroom-token-hub/issues/2010) |

**Known risk.** The request log shows no `/student/login` request from the operator while the test notice was up. #2008 stays open until the student page is viewed in a browser with a notice posted.

## Deviations

None.

## Recommended release for running installations

Unchanged at v2.8.0. SOP-DEP-002 §VII.B.6 moves it in a release that fixes defects reachable on self-hosted installations, and this release fixes none.

## Rollback and follow-ups

No rollback was needed. There is no migration, so redeploying `3a3b7ed` is a code-only return, and it brings the previous notice back with no change to the gate. The verified point above remains the recovery of last resort.

- [#2008](https://github.com/timwonderer/classroom-token-hub/issues/2008): view the student login page in a browser with a notice posted.
- [#2011](https://github.com/timwonderer/classroom-token-hub/issues/2011): retire the previous notice's workflow, gate command and file, once the owner authorizes it.
- [#1994](https://github.com/timwonderer/classroom-token-hub/issues/1994) and [#1995](https://github.com/timwonderer/classroom-token-hub/issues/1995): open from v2.8.0. [#1993](https://github.com/timwonderer/classroom-token-hub/issues/1993) closed on the 2026-12-23 nightly audit run.
