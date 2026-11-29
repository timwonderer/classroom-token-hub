# Self-hosting rehearsal record: v2.5.0 → v2.6.0 → v2.7.0 RC, and RC fresh install

**Dates:** 2026-11-28 to 2026-11-29 (America/Los_Angeles); 2026-11-29 UTC
**Release candidate:** `021d625dfccad4c61b6ce1bc5ce49cf612668ec6` (untagged; fresh-install bundle for `e6f0a4b8c2d5`, #1894)
**Host:** one disposable DigitalOcean Droplet, Ubuntu 22.04.5 x86-64, firewalled to SSH and Cloudflare IPv4 ranges, staging hostname proxied with Full (strict) TLS behind a standing Cloudflare Access application
**Method:** operator-run, following `docs/self-hosting/` Parts 2–7 and `upgrades.md` as published on `main` and in the RC; deviations are listed in §5
**Result:** **PASS** on both legs

This record is evidence for the compatibility matrix in
[`docs/self-hosting/upgrades.md`](../../self-hosting/upgrades.md#release-compatibility-matrix).
It establishes the v2.5.0 → v2.6.0 row through this handbook's own sequence. The RC
results inform v2.7.0 release validation; the v2.7.0 row changes only when v2.7.0 is
tagged, and only if the tagged commit's migration chain and handbook match this RC.

No names, keys, hashes or runtime values appear here. All accounts and classroom data
were fictional.

---

## 1. Leg A: fresh v2.5.0, then upgrade to v2.6.0

### Fresh install of v2.5.0

| Item | Value |
|---|---|
| Release | `6251659c77abf7758765eea327bb78e5d73da5e1`, revision `a0faf8b2a35d` |
| Installer stages | all ten `ok` |
| Baseline | 1 TOTP-only teacher (v2.5.0 predates passkeys), 1 class, 3 claimed students with ledger activity, 1 unclaimed seat (5 seats), 1 returned hall pass |

### Upgrade to v2.6.0 (`6f0089f5abf69b7d03392f668c1cb3f88b8137a8`)

| Step | Evidence | Result |
|---|---|---|
| 5 Backups | audit baseline, db dump, `/etc/cth` archive from one stopped window | ✅ |
| 5 Restore drill | revision `a0faf8b2a35d`, 5 seats, key archive complete | ✅ |
| 5 Services stopped | disabled/inactive, no `cthapp`/`cthowner` connections | ✅ |
| 6 Runtime validator | new parser accepts the file; generated keys unchanged | ✅ |
| 6 Migration | `a0faf8b2a35d → 4fad9d362d0d` (drops `issues.eligible_for_reward`); one head | ✅ |
| 6 Grants | none required (no new tables or sequences) | ✅ |
| 7 Unit diff | only SHA paths changed | ✅ |
| 7 Start | active; `/health` ok after a wait (finding D1) | ✅ |
| 8 Scheduler, readiness | one lock owner; readiness passed | ✅ |
| 8 Audit `extends` | 1 nonempty chain, 1 protected ledger row | ✅ |
| 8 Browser | teacher dashboard, roster, hall-pass history and student view match baseline | ✅ |
| 8 Boot settings | restored to `enabled`/`enabled` | ✅ |

Gaps on this hop: the pre-migration `exact` audit check was not run (D8), and the
reboot test was deferred. Both steps passed on the RC hop and on leg B, but those runs
do not validate them for the v2.5.0 → v2.6.0 path.

## 2. Leg A continued: upgrade v2.6.0 → RC

| Step | Evidence | Result |
|---|---|---|
| 1 Record | old SHA `6f0089f5…`, revision `4fad9d362d0d`, no drop-ins | ✅ |
| 2 Download | HEAD `021d625…`, clean tree (checked out by SHA, D4) | ✅ |
| 2 Diff review | 4 migrations; service template adds `PASSKEY_EXPECTED_ORIGIN`; `pyotp` 2.12.1, `gunicorn` 27.0.1 | ✅ |
| 3 Venv | `pip check` clean; installed versions match requirements | ✅ |
| v2.7.0 seed-length count | every seed ≥ 112 bits | ✅ |
| 5 Services stopped, **reboot test** | still disabled/inactive after reboot; no app connections | ✅ |
| 5 Audit baseline, backups, restore drill | revision `4fad9d362d0d`, 5 seats, key archive complete | ✅ |
| 5 Audit **`exact`** (pre-migration) | 1 nonempty chain, 1 protected ledger row | ✅ |
| 6 Migration (forward-only) | `4fad9d362d0d → e9eff14d6cae → b1b2b4599b87 → c4d8e2f6a1b3 → e6f0a4b8c2d5` | ✅ |
| 6 Grant | `credential_operations` to `cthapp` | ✅ |
| 7 Unit diff | `WorkingDirectory`, `Environment` (+origin), `ExecStart` only | ✅ |
| 7–8 Start, scheduler, readiness | active, `/health` ok, one lock owner, readiness passed, no origin warning in the service journal | ✅ |
| 8 Audit `extends` | 1 nonempty chain, 1 protected ledger row | ✅ |
| 8 Boot settings | restored to `enabled`/`enabled` | ✅ |

**Credential behaviour after upgrade (browser):** the TOTP-only teacher was gated to
the Security page; passkey enrollment (confirmed with a TOTP code) forced a new
sign-in; passkey-only sign-in released the gate; dashboard, roster and hall-pass
history matched the baseline; TOTP replacement through the `totp-replace` step-up
succeeded; the student view matched the baseline.

## 3. Leg B: RC direct fresh install

The same Droplet was rebuilt from a clean Ubuntu 22.04.5 image (new host key verified
in the console; firewall and DNS unchanged) and Parts 3–7 were repeated against the RC.

| Step | Evidence | Result |
|---|---|---|
| 3 Release | HEAD `021d625…`, clean tree | ✅ |
| 4 Manifest, runtime file | `600 root root`, all required settings | ✅ |
| 4.4 Certificate | publicly trusted, hostname matches, future expiry | ✅ |
| 4.5 Validator | `manifest and runtime file look valid`, clean tree | ✅ |
| 5.1–5.10 | all ten stages `ok`; PostgreSQL 14.24 still Ubuntu's candidate | ✅ |
| Database | revision `e6f0a4b8c2d5` from the fresh bundle | ✅ |
| Unit | `PASSKEY_EXPECTED_ORIGIN` on the `Environment=` line; no origin warning in the service journal | ✅ |
| 6.7 Health | readiness ok, `/health` ok, four services active | ✅ |
| 7.2–7.4 Backup and restore drill | revision `e6f0a4b8c2d5`, 5 seats (1 teacher, 3 claimed, 1 unclaimed), key archive complete | ✅ |
| Stopped recovery point, **reboot test** | disabled/inactive before and after reboot; no app connections | ✅ |
| Matched set | audit baseline, db dump and key archive from one stopped window; transfer exit 0 | ✅ |
| Audit **`exact`** (stopped) | 2 nonempty chains, 1 protected ledger row | ✅ |
| Restart | `enabled`/`enabled`, `active`/`active` | ✅ |
| Audit **`extends`** | 2 nonempty chains, 1 protected ledger row | ✅ |
| Readiness after restart | ok (after removing the stray file in D9) | ✅ |

**Browser matrix:**

| Case | Result |
|---|---|
| New teacher signup lands on the Security page ("Register a passkey to continue") | ✅ |
| **Gate bypass by direct URL** while noncompliant: `/admin/`, `/admin/students`, `/admin/hall-pass`, `/admin/payroll`, `/admin/banking`, `/admin/store` all returned to the Security page | ✅ |
| `/admin/account-delete` reachable while gated (allowlisted; not confirmed) | ✅ |
| Passkey enrollment, forced re-sign-in, dashboard reached | ✅ |
| TOTP replacement through passkey step-up; new code accepted, old code rejected | ✅ |
| Student claim; sign out and back in with saved credentials | ✅ |
| One manual credit per student, each recorded once in teacher history and student view | ✅ |
| Hall pass used and returned | ✅ |
| Teacher and student views after the recovery point and restart match the baseline | ✅ |

## 4. Findings

| # | Finding | Type | Disposition |
|---|---|---|---|
| D1 | `upgrades.md` step 7 ran `curl /health` immediately after `systemctl start`; gunicorn was not yet listening ("Connection refused"). | Handbook defect | Fixed in this change: curl retries connection refusals. |
| D2 | One-off `flask`/audit commands log `PASSKEY_EXPECTED_ORIGIN is missing`, because the origin lives only in the service unit. | Handbook clarity | Fixed in this change: noted as expected. |
| D3 | `/etc/cth/audit-baseline.expected.json` stays in `/etc/cth`, is swept into the next 7.3 key archive, and `set -C` blocks sending a newer baseline. | Handbook defect | Fixed in this change: remove the plaintext copy after verification. |
| D4 | Step 2 checks out `$new_tag`; an untagged rehearsal commit has none. | Handbook gap | Fixed in this change: rehearsal note to set `new_tag="$new_sha"`. |
| D5 | Step 7 nano edit: the origin first landed on its own line (caught in the diff). | Handbook clarity | Fixed in this change: the resulting line is shown. |
| D6 | The v2.7.0 grant was applied with a heredoc rather than a saved SQL file. | Rehearsal deviation | Equivalent; no change. |
| D7 | Homebrew `postgresql@14` on the operator's computer moved 14.24 → 14.25; bundles were generated on 14.24. | Toolchain note | No change; Part 7 requires major version 14 only. |
| D8 | The v2.5.0 → v2.6.0 hop skipped the pre-migration `exact` audit check and deferred the reboot test. | Rehearsal gap | Open for that path (see §6). Both steps passed on the RC hop and on leg B. |
| D9 | A Part 7 block meant for the operator's computer (adapted to a staging-specific backup folder that did not exist on the server) was pasted into the server terminal; its `cd` failed, so it left an empty `.partial` file in `/root/cth-installer`, and the next readiness check refused with `installer checkout must be clean`. The handbook's own block would instead write to `/root/cth-backups` on the server. | Operator slip, handbook clarity | Fixed in this change: Part 7 says to check the prompt first and what to do if the block ran on the server. |
| D10 | The student dashboard greeting uses the browser clock rather than the class time zone ("Good morning" at 2 PM class time). | Application defect (pre-existing) | Tracked separately; not a release blocker. |

## 5. Deviations from the handbook

- The RC is untagged, so step 2 checked out `$new_sha` (D4).
- The `credential_operations` grant used a heredoc (D6).
- Leg B added read-only checks outside the handbook: database revision, unit origin line,
  origin-warning count, and the direct-URL gate test.

## 6. What this does not establish

- It is one successful run on one provider and topology, not proof for every environment.
- v2.5.0 → v2.7.0 skipping v2.6.0 was not rehearsed.
- For v2.5.0 → v2.6.0, the pre-migration `exact` audit check and the reboot test were
  not run (D8).
- It is not evidence for v2.7.0 as tagged until the tag is confirmed to name this RC's
  migration chain and handbook.
