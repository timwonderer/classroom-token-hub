# Scheduled backup install, 2026-12-01

Install record for `SOP-DB-005` §XII: scheduled, encrypted, verified recovery points of the production database,
taken from the operator's computer to an encrypted external drive. It names no class, seat or user.

## 1. Placement

| Item | Value |
|---|---|
| Computer | The operator's Mac mini, macOS (launchd) |
| Drive | `CTH-DR`, an APFS volume with FileVault encryption; unattended unlock (D3) not yet observed across a reboot; Spotlight indexing off; excluded from Time Machine |
| Points folder | `/Volumes/CTH-DR/cth-db-backups/production/`, inside `cth-db-backups/` (owned by the operator, mode 700) |
| Runner | `cth_backup_scheduled.py` and `cth_db_backup.py`, copied to `~/cth-backup/scheduled/bin/`, run by `~/cth-backup-venv` (Python 3.14.8, psycopg2 2.9.13) |
| Production role | `cth_backup_reader`: `LOGIN`, not superuser, member of `pg_read_all_data`, `default_transaction_read_only = on`. A write through the tunnel was refused ("cannot execute CREATE TABLE in a read-only transaction") |
| Recipients (D6) | Two: the owner's key (password manager) and one YubiKey (`age-plugin-yubikey`, slot 1, PIN once, touch always) |

## 2. First point

| Item | Value |
|---|---|
| Stem | `cth-db-20261202T045004Z-scheduled` |
| Restore check | 31,802 rows in 48 tables, every count matching the dump's own snapshot |
| Drive copy | Re-hashed to its manifest |
| Health afterwards | CURRENT |
| One copy (§VIII.1) | The run deleted the 2026-11-30 pre-release point; the drive point is the only copy |

Drive listing after the run:

```text
cth-db-20261202T045004Z-scheduled.dump.age        2612101 bytes
cth-db-20261202T045004Z-scheduled.manifest.json      1997 bytes
```

## 3. Restore drills (§X.4)

Both drills restored the drive point into a throwaway database at revision `e6f0a4b8c2d5`, matched its manifest,
and found no destroyed seat, class or user that the point would bring back. Each deleted its identity file.

| Identity | Result |
|---|---|
| Owner's key (password manager) | PASS, 2026-12-02 04:51 UTC |
| YubiKey | PASS, 2026-12-02 04:52 UTC |

## 4. Schedule

| Job | When |
|---|---|
| `com.classroomtokenhub.db-backup` | `backup` nightly at 03:15 |
| `com.classroomtokenhub.db-backup-check` | `check` hourly at :15, except 03:15. A run started through launchd passed |
| `pmset repeat wakeorpoweron MTWRFSU 03:10:00` | The computer wakes for the nightly run |

## 5. Replacement baseline, unprompted

The owner deleted one test seat after the first point. The next scheduled `check`, started by launchd at
2026-12-02 05:15 UTC with nobody triggering it, reported `protected destruction detected ({'seats': 1})`, took
`cth-db-20261202T051510Z-baseline` (31,790 rows in 48 tables, restored and its drive copy re-hashed), then deleted
the first point from the drive. Health CURRENT, one point on the drive and none on the computer. The seat was in a
backup for about 25 minutes after its deletion.

## 6. First nightly run, unattended

The computer woke at 03:10 local on its `pmset` schedule. The 03:15 `check` stood aside ("the nightly backup runs
this hour; nothing done") and `backup` took `cth-db-20261202T111514Z-scheduled` (31,799 rows in 48 tables, restored
and its drive copy verified), then deleted the §5 baseline from the drive. Health CURRENT, one point on the drive.
Every hourly `check` before and after it, through 12:15 UTC, found no protected destruction since the newest point.

## 7. Found during the install

- The volume's top folder is owned by `root`, so the first run could not create its folder and stopped before
  touching production. The operator created an owned folder; the README drive step now includes it.
- The old backup venv still linked into the checkout's previous location and could not run. It was rebuilt
  without any link into a checkout.
- `~/cth-backup/source_url` (the pre-release connection) and `~/cth-backup/evidence_signing_key` were lost while
  freeing disk space during the computer migration. Neither is needed by the scheduled backup. The next release
  needs both: the URL from the password manager, and either the key or a new one with its public half replacing
  the old one in the droplet's `allowed_signers` (`infra/release-gate/README.md`).
