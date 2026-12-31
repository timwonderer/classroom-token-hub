---
title: "Upgrade your CTH"
category: self-hosting
description: Understand, rehearse and carry out a version change while preserving classroom data and a way back.
roles: [operator]
keywords: [self-hosting, upgrades, migrations, rollback, agents]
---

# Upgrade your CTH

An upgrade replaces the application while keeping your classes and their
records. Sometimes the new version also needs to rearrange the database.
That rearrangement is a **migration**. The tool CTH uses to track migrations
is called **Alembic**; you will see its name in commands and error messages.

You can learn these steps as you go, with an AI agent if you want. The aim is
to make each change small enough that you know what happened and can check it.

> [!NOTE]
> **Procedure status:** this walkthrough follows the current installer's paths,
> service definitions and database roles. The complete upgrade sequence below
> has not been rehearsed on a self-hosted reference server. Rehearse it with
> fictional data first and record the results. Successful project-hosted
> upgrades do not establish that this particular sequence has passed.

## Upgrading from Passwordless.dev to local passkeys

Use a maintenance window and verify that teachers and system administrators can sign
in with their committed authenticator codes. This release invalidates existing passkeys.
After upgrading, sign in with the authenticator code and enroll a passkey on the
Security page. Use the same HTTPS hostname and `PASSKEY_EXPECTED_ORIGIN`. Remove
`PASSWORDLESS_API_KEY`, `PASSWORDLESS_API_PUBLIC`, and `PASSWORDLESS_API_URL` from
the runtime configuration before the reference installer validates it.

Use the authorized backup and restore procedure. Full restores require passkey
re-enrollment. Ordinary restarts and upgrades after this cutover preserve the
current credential registry. The credential reset cannot be undone by starting the
old application against the migrated database.

The migration role alters the existing credential tables and clears the retired
authority while services are stopped. The runtime role uses the existing schema,
table, and sequence grants. No new runtime ownership or DDL grant is needed.
The self-hosted `cthowner` and `cthapp` split can use the existing migration and
runtime entry points. Install the updated backup helper and its restore SQL
together. Refresh the installed scheduled backup copy before its first
post-cutover backup. The PostgreSQL major upgrade remains a separate change
([#1773](https://github.com/timwonderer/classroom-token-hub/issues/1773)).

This cutover follows the upgrade path for existing installations. The current
[guided fresh-install suspension](before-you-begin.md) remains in force. The
reference installer still requires a fresh bundle matching a separately
qualified release. Verify teacher and sysadmin enrollment at the configured
HTTPS origin before reopening access.

## Know which path you are taking

This page covers an installation made with Parts 1–5: Ubuntu 22.04, Python
3.10, PostgreSQL 14, `/etc/cth/runtime.env`, and the `cth-web` service. If you
chose different names, substitute your recorded names throughout. Changing the
operating system or PostgreSQL major version is a separate migration project;
keep those unchanged during this application upgrade.

The initial installer is not an upgrade command. It remembers the original
release and refuses a different one. **Keep `/etc/cth/installation.json` and
`/var/lib/cth-installer` unchanged.** You will record the newer running version
separately rather than rewrite the history of the installation.

| Change | What you need to check |
| --- | --- |
| New application code, same database revision | New dependencies, changed settings, the service's version paths and browser behavior. |
| New code and a newer database revision | All of the above, plus migration order, database permissions and whether the old application can still use the changed database. |
| A failed upgrade | Whether the database changed and whether users or timed jobs have written new records since the change. These determine the way back. |

**Work here:** a root SSH terminal on the server, unless a section says
otherwise. Run each block separately; stop after an error. Variables in this
page disappear when you close the terminal. Re-establish and check them before
continuing in a new session.

## Release compatibility matrix

This table is the project's reference for which upgrades and code-only
rollbacks are known to work between releases. It starts at the oldest
supported release, which is this handbook's support boundary. That can be
older than the supported fresh-install release: recommending a newer release
for new installations does not retire older ones. It is not a
complete release history. Read it before choosing a target in step 1 and again
before choosing a way back in [If the upgrade fails](#if-the-upgrade-fails-choose-the-way-back).

The **Self-hosting** column is the release's support designation. It is
separate from whether the release is published (the State column) and from
which release the project recommends running (see
[which release this guide matches](before-you-begin.md#which-release-this-guide-matches)):

| Designation | Meaning |
| --- | --- |
| **Supported** | The handbook's documented fresh install and its upgrade from the previous supported release were rehearsed on a test server, and the entry links the record. |
| **Not yet validated** | The release is published and within support, but those rehearsals have not run. It can still be the recommended release. A release can become Supported later without a new version number. |

A designation records past checks. It does not change when a newer release
fixes a security problem: that is a recommendation about which release to run,
made separately.
| **Validation withdrawn** | The project no longer stands behind this handbook's install or upgrade steps for this release, because they were found to fail or to be unsafe; [Security notices](#security-notices) or the release's note says why. The release is still within support, and upgrading away from it stays documented. |

The designation describes the project's confidence in these instructions. It
does not limit which release you may run. If you can recover a failed upgrade
yourself, you may install any published release.

Each upgrade and rollback entry uses one of these statuses:

| Status | Meaning |
| --- | --- |
| **Supported** | Compatibility is established by evidence, which the entry links. |
| **Unverified** | Compatibility has not been established. This is not evidence that the path fails; it has not been shown to work. Rehearse it on a copy before relying on it. |
| **Unsupported** | Outside this handbook's documented support boundary. |
| **Prohibited** | A known security or data-integrity problem makes it unacceptable as a supported path. |
| **None** | No compatible target exists. |

A **code-only rollback** means returning the service to an earlier release's
code while keeping the upgraded database. It is possible only when the older
code works against the newer database. A schema migration that ran without
error does not show that, so these entries rely on recorded evidence, not on
the migration chain.

<!-- release-compatibility-matrix:start -->
| Release | State | Self-hosting | Direct upgrade from | Code-only rollback to | Alembic head | Recovery when code-only rollback is unavailable |
| --- | --- | --- | --- | --- | --- | --- |
| v2.5.0 | Released | **Supported**: fresh install rehearsed ([rehearsal record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/SELF_HOSTING_REHEARSAL_2026-11-29_021d625.md), leg A) | **Unsupported** releases before v2.5.0 (outside the support boundary; see below) | **Unsupported** releases before v2.5.0<br>**Prohibited** v2.2.1 and earlier (published security advisories; see below) | `a0faf8b2a35d` | Oldest supported release (ships a fresh-install bundle; new installations start from the supported fresh-install release instead). Restore a verified backup onto a replacement target ([recovery](recovery.md)). |
| v2.6.0 | Released | **Supported**: install v2.5.0 then upgrade, rehearsed ([rehearsal record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/SELF_HOSTING_REHEARSAL_2026-11-29_021d625.md), leg A; the `exact` audit check and reboot test were not run on this hop) | **Supported** v2.5.0 (project-hosted production upgrade, [release record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/DEPLOY_2026-11-25_6f0089f.md); this walkthrough, [rehearsal record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/SELF_HOSTING_REHEARSAL_2026-11-29_021d625.md)) | **None**: v2.5.0 code still maps `issues.eligible_for_reward`, which `4fad9d362d0d` removes ([release record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/DEPLOY_2026-11-25_6f0089f.md)) | `4fad9d362d0d` | Restore a verified pre-upgrade backup onto a replacement target, or apply a reviewed fix-forward. Downgrading `4fad9d362d0d` to `a0faf8b2a35d` and then returning to v2.5.0 code is defined but **Unverified** on this layout. |
| v2.7.0 | Released | **Supported**: rehearsed on release candidate `021d625`, not on the tag: fresh install and v2.6.0 → candidate upgrade ([rehearsal record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/SELF_HOSTING_REHEARSAL_2026-11-29_021d625.md), legs A and B), under the procedure before `SOP-TEST-004`. The tag `f4b1e39` adds documentation, including handbook corrections made after that rehearsal, and one test; those corrections were not rehearsed again | **Supported** v2.6.0 (project-hosted production upgrade, [release record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/DEPLOY_2026-11-30_f4b1e39.md))<br>**Unverified** v2.5.0, skipping v2.6.0 (no skipped-release run of the tagged release) | **None**: `e6f0a4b8c2d5` is forward-only | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target, or upgrade to a reviewed fixed release. See [Upgrading to v2.7.0](#upgrading-to-v270). |
| v2.7.1 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It fixes security problems in v2.7.0; see [Security notices](#security-notices) | **Unverified** v2.7.0 (security and bug-fix release published without the handbook's release rehearsals; no migration, so the database is unchanged) | **Prohibited** v2.7.0: class isolation is compromised in it; see [Security notices](#security-notices) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.7.2 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It fixes a problem in v2.5.0 to v2.7.1; see [Security notices](#security-notices) | **Unverified** v2.7.1 (bug-fix release published without the handbook's release rehearsals; no migration, so the database is unchanged) | **Prohibited** v2.7.1: class isolation is compromised in it; see [Security notices](#security-notices) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.7.3 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It fixes a security problem in v2.5.0 to v2.7.2; see [Security notices](#security-notices) | **Unverified** v2.7.2 (security release published without the handbook's release rehearsals; no migration, so the database is unchanged) | **Prohibited** v2.7.2: class isolation is compromised in it; see [Security notices](#security-notices) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.7.4 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run | **Unverified** v2.7.3 (no migration, so the database is unchanged; not rehearsed) | **Unverified** v2.7.3 (same Alembic head; not rehearsed) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.8.0 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run | **Unverified** v2.7.4 (no migration, so the database is unchanged; not rehearsed) | **Unverified** v2.7.4 (same Alembic head; not rehearsed) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.8.1 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run | **Unverified** v2.8.0 (no migration, so the database is unchanged; not rehearsed) | **Unverified** v2.8.0 (same Alembic head; not rehearsed) | `e6f0a4b8c2d5` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.9.0 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It resets every staff passkey; see [Upgrading from Passwordless.dev to local passkeys](#upgrading-from-passwordlessdev-to-local-passkeys) | **Unverified** v2.8.1 (not rehearsed on a self-hosted installation) | **None**: `fa23d9ce07a1` is forward-only | `fa23d9ce07a1` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.9.1 | Released | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It fixes a security problem in v2.5.0 to v2.9.0; see [Security notices](#security-notices) and [Upgrading to v2.9.1](#upgrading-to-v291) | **Unverified** v2.9.0 (not rehearsed on a self-hosted installation) | **None**: `b4d9e2f7a1c6` is forward-only | `b4d9e2f7a1c6` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
| v2.9.2 | Pending | **Not yet validated**: neither the fresh-install nor the upgrade rehearsal has run. It fixes security problems in v2.5.0 to v2.9.1; see [Security notices](#security-notices) and [Upgrading to v2.9.2](#upgrading-to-v292) | **Unverified** v2.9.1 (not rehearsed on a self-hosted installation) | **None**: `162fb79a0fc3` and `c3f8a1d6b920` are forward-only | `c3f8a1d6b920` | Restore a verified pre-upgrade backup onto a replacement target ([recovery](recovery.md)). |
<!-- release-compatibility-matrix:end -->

**Releases before v2.5.0** fall outside this handbook's documented upgrade
support boundary: no upgrade from them, and no rollback to them, is
documented or validated here. Two of them carry published security advisories
and are **Prohibited** as rollback targets:
[GHSA-5v6c-mw3v-fmf2](https://github.com/timwonderer/classroom-token-hub/security/advisories/GHSA-5v6c-mw3v-fmf2)
affects v2.0.0, and
[GHSA-7fxj-gpw3-23g3](https://github.com/timwonderer/classroom-token-hub/security/advisories/GHSA-7fxj-gpw3-23g3)
affects v2.2.1 and earlier. If you run one of those releases, move off it.

> [!IMPORTANT]
> **The v2.6.0 row has two kinds of evidence.** The project-hosted production
> deployment shows that v2.6.0 runs correctly after an upgrade from v2.5.0. A
> separate rehearsal on a server built with this handbook ran this page's
> sequence from v2.5.0 to v2.6.0, including the backup, restore drill and the
> audit `extends` check. On that hop it skipped the pre-migration `exact` check
> and deferred the reboot test, so those two steps are not validated for this
> path ([rehearsal record](https://github.com/timwonderer/classroom-token-hub/blob/main/docs/ops/audits/SELF_HOSTING_REHEARSAL_2026-11-29_021d625.md)).
> One successful run does not make every environment verified, and the
> procedure note at the top of this page still applies. The same record covers
> an untagged v2.7.0 release candidate; it is not evidence for the v2.7.0 row
> until that release is tagged.

> [!IMPORTANT]
> **This handbook informs your decisions; it does not govern your server.**
> The CTH project is responsible for the application it distributes: enforcing
> its architectural rules inside that application, describing its behavior
> accurately, providing validated installation, upgrade, rollback and recovery
> procedures, and communicating known security and data-integrity risks. It is
> not responsible for governing independently operated infrastructure. The
> identity management, backup retention, data governance and operational
> recovery policies of the official CTH-hosted service are not requirements on
> an independent installation. You are responsible for your infrastructure,
> your data governance and the legal obligations that apply to you, such as
> your school's or district's policies. This does not change how the
> application itself behaves. If you change its foundational behavior, you are
> maintaining a modified version of CTH, and this handbook and the matrix
> above no longer apply to your installation. Documented settings are operator
> choices; changes to code, migrations, supplied tools or safety checks are
> modifications. Published security advisories still describe risks in the
> release you started from.

A CI check (`scripts/check_release_compatibility_matrix.py`) keeps the
mechanical facts in this table aligned with the release tags, their Alembic
heads and the forward-only register. It cannot verify a compatibility claim;
those rest on the linked evidence.

## Security notices

A notice here applies whether or not the release that fixes the problem has
been validated for self-hosting. Each notice says who can reach the problem on
a self-hosted installation, what you can do before upgrading, and how much of
the upgrade has been rehearsed.

### v2.5.0 to v2.9.1: fixed in v2.9.2 (pending)

v2.9.2 fixes the problems in the table below. **It has not been published yet**;
this notice will say when it is. It has two forward-only database migrations: read
[Upgrading to v2.9.2](#upgrading-to-v292) first. **Its upgrade from v2.9.1 has
not been rehearsed with this handbook**, and neither has a fresh installation
followed by that upgrade.

| Problem in v2.5.0 to v2.9.1 | Who can cause it on your installation | What could happen | Until you upgrade |
| --- | --- | --- | --- |
| Deleting a class asked for the confirmation phrase only, not for proof that the teacher was present. | Anyone using a browser where a teacher is still signed in, and only for that teacher's classes. Students cannot. | A class and its student records could be deleted. Deletion cannot be undone. | Sign out on shared computers. Keep a verified backup. |
| The price checker on the rent, fine and Store item forms accepted the internal id of a class other than the one the teacher had open. | Anyone signed in as a teacher who sends a hand-made request and knows another class's internal id. The pages never show that id to other teachers. Students cannot. | The answer was worked out from the other class's pay settings, so it could reveal roughly what that class's students earn in a week. No student record or balance was returned, and nothing was changed. | Make sure only people you trust have teacher accounts or can reach `/admin/signup`. |

### v2.5.0 to v2.9.0: fixed in v2.9.1

[v2.9.1](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.9.1) fixes the problem in the table below. It has a forward-only database migration: read
[Upgrading to v2.9.1](#upgrading-to-v291) first. **Its upgrade from v2.9.0 has
not been rehearsed with this handbook**, and neither has a fresh installation
followed by that upgrade.

| Problem in v2.5.0 to v2.9.0 | Who can cause it on your installation | What could happen | Until you upgrade |
| --- | --- | --- | --- |
| The server did not check that an entry was one a teacher may reverse. It refused only certain kinds, such as rent payments and used items. | Anyone signed in as a teacher, and only in their own class, by sending a hand-made request instead of using the page. Students cannot, and no other class can be reached. | Entries the page never offers for reversal, such as interest, fees, insurance payouts and payroll, could be reversed. That changes the student's balance. Each reversal stays in the student's transaction history as its own entry. | Make sure only people you trust have teacher accounts or can reach `/admin/signup`. If you find a reversal that should not have happened, correct it with a manual payment or a fine. |

Upgrading does not undo reversals already made.

### v2.5.0 to v2.7.2: fixed in v2.7.3 (2026-12-11)

> [!CAUTION]
> **Security Advisory — Class Isolation Compromised**
>
> The class-isolation guarantee is compromised in the affected releases of
> Classroom Token Hub: v2.5.0, v2.6.0, v2.7.0, v2.7.1 and v2.7.2.
>
> We strongly advise downstream operators to immediately take affected
> installations offline and refrain from deploying or rolling back to affected
> releases.
>
> Classroom Token Hub respects the operational autonomy of downstream
> operators. However, continued operation of an affected release is contrary to
> upstream security guidance. Operators who elect to continue operating these
> releases do so at their own risk.
>
> Self-hosting installation instructions are temporarily suspended until an
> unaffected release has satisfied the applicable validation requirements.

[v2.7.3](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.7.3),
published on 2026-12-11, removes the defect described below. It has no
database migration. No validated, unaffected release exists yet.
**v2.7.3's upgrade from v2.7.2 has not been rehearsed with this handbook**, and
neither has a fresh installation followed by that upgrade. Take the backup in
step 5 and keep it until v2.7.3 has run correctly for a while. If the upgrade
fails, restoring that backup is the way back.

| Problem in v2.5.0 to v2.7.2 | Who can reach it on your installation | What could happen | If you keep running an affected release |
| --- | --- | --- | --- |
| Several rent and Interpretation reads stopped limiting themselves to the class being viewed. | Any teacher account whose class has rent turned on, by loading the Rent page; nothing unusual is needed. The affected rows arrive with the page: opening the Waivers tab is not needed. Interpretation is reached separately: any teacher whose class completes a payroll cycle, whether or not its rent is turned on, sees obligation observations that counted other classes. It matters only when the installation holds more than one class, including several classes of one teacher. | **Waiver History** on the Rent page carries the 100 most recent rent waivers from every class on the installation, of any age, including other teachers' classes. A row from another class shows its internal seat number, the bill's due date, when it was waived, and the note the waiving teacher typed. Student names from another class's roster are not shown, but a note appears as typed, including any name or identifying detail written into it. Interpretation's obligation observations count other classes' obligations in the same payroll cycle, as aggregate counts and outcome figures with no student names or waiver notes, and payroll completion stores those values; upgrading does not rewrite cycles stored before it. v2.7.4 withholds them only for cycles computed during the project's own hosted service's affected window, so on your installation read every cycle stored while an affected release ran with caution. No money, payment or waiver moves between classes. | Don't put names or other identifying details in rent waiver notes. If teachers you do not trust share the installation, keep it reachable only by trusted users until you upgrade. Read Interpretation's obligation figures for cycles completed before the upgrade with caution. |

v2.4.5 had the same problem. It is older than this handbook's supported
releases; see the note under the release compatibility matrix.

**Starting a new installation now.** Don't. The supported fresh-install
release, v2.7.0, is an affected release, and the installation instructions are
suspended until an unaffected release has been validated and declared the
supported fresh-install release.

### v2.5.0 to v2.7.1: fixed in v2.7.2 (2026-12-11)

v2.7.2 fixes the problem in the table below. **It was published on 2026-12-11:
[v2.7.2](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.7.2).** v2.7.2 is itself an affected release under the [class-isolation advisory](#v250-to-v272-fixed-in-v273-2026-12-11) above: do not deploy it; upgrade to v2.7.3 or later instead. It has no database migration.
**Its upgrade from v2.7.1 has not been rehearsed with this handbook yet**, and
neither has a fresh installation followed by that upgrade. Take the backup in
step 5 and keep it until v2.7.2 has run correctly for a while. If the upgrade
fails, restoring that backup is the way back.

| Problem in v2.5.0 to v2.7.1 | Who can cause it on your installation | What could happen | Until you upgrade |
| --- | --- | --- | --- |
| The installer requires exactly PostgreSQL 14.24. On 2026-12-07 Ubuntu replaced it with the 14.25 security update (USN-9533-1). | Nobody has to do anything: Ubuntu's own security update sets it off. | On a new server, `apply host` stops with `trusted APT candidate must be PostgreSQL 14.24`. On a running installation, once Ubuntu installs the update, `check host` and `check postgres` fail. Holding PostgreSQL at 14.24, or going back to it, to make those messages go away leaves the server without the 14.25 security fixes, including the `pg_restore` problem below. | Keep Ubuntu security updates on. Expect those two checks to fail until you upgrade, and don't hold back or downgrade PostgreSQL to pass them. Don't install PostgreSQL yourself to get past `apply host` ([Troubleshooting](troubleshooting.md#postgresql-package-version)). |

**Check `pg_restore` before any restore.** No release changes this
handbook's restore steps, so this applies whichever release you run. Before
PostgreSQL 14.25, `pg_restore` can run code from a crafted archive
(CVE-2026-116314). Recovery points are encrypted to your public key but not
signed, so anyone who can write to where you keep them can make one that
decrypts like a real one. [Recovery](recovery.md) runs `pg_restore` on the
server as `cthowner`, and Part 7's restore drill runs it on your own computer
as you. Before either, run `pg_restore --version` on the machine doing the
restore and continue only if it reports 14.25 or later, and keep your backup
storage writable only by you. v2.7.2 adds this version check to the project's
own backup tool, not to this handbook's procedures.

**Starting a new installation now.** Installation is suspended; see the [class-isolation advisory](#v250-to-v272-fixed-in-v273-2026-12-11) above. Don't downgrade PostgreSQL to get past the 14.24 requirement in any case.

### v2.7.0: fixed in v2.7.1 (2026-12-06)

v2.7.1 fixes the problems below. **It was published on 2026-12-06:
[v2.7.1](https://github.com/timwonderer/classroom-token-hub/releases/tag/v2.7.1).** v2.7.1 is itself an affected release under the [class-isolation advisory](#v250-to-v272-fixed-in-v273-2026-12-11) above: do not deploy it; upgrade to v2.7.3 or later instead. It has no database migration. **Its upgrade from v2.7.0 has
not been rehearsed with this handbook yet**, and neither has a fresh
installation followed by that upgrade. Take the backup in step 5 and
keep it until v2.7.1 has run correctly for a while. If the upgrade fails,
returning to v2.7.0 code is **Prohibited** under the [class-isolation advisory](#v250-to-v272-fixed-in-v273-2026-12-11) above; restoring the backup is the way back.

| Problem in v2.7.0 | Who can cause it on your installation | What could happen | Until you upgrade |
| --- | --- | --- | --- |
| Formatted text in store items, insurance policies and claim notes uses a version of the Markdown library that is very slow on some inputs (CVE-2019-25781). | Anyone who can sign in as a teacher. If people you don't know can reach `/admin/signup`, that includes anyone who signs up. | One crafted description can keep the server busy for minutes each time a page shows it, so the site slows down or stops answering. No data is read or changed. | Make sure only people you trust can reach `/admin/signup`, or keep the whole site out of reach of untrusted people (see below). |
| The text editor on some teacher and student pages is loaded from a public package server without a fixed version or an integrity check. | Whoever controls the newest release of the `easymde` package. No problem with that package is known. | If that package were ever replaced with harmful code, it would run in your users' browsers while they are signed in. | Nothing short of editing the templates. Upgrade instead. |
| The `cryptography` library ships an older copy of OpenSSL. | No way to reach the fixed OpenSSL problems is known: CTH uses this library only to encrypt stored names and authenticator secrets, and the problems concern network connections, very large inputs and features CTH does not use. | Nothing known. The update is precautionary. | Nothing needed. |

The other v2.7.1 changes affect the project's own servers and development
tools, not your installation, except one: the teacher's rent page in v2.7.0
gets slower as rent history grows. The [CHANGELOG](https://github.com/timwonderer/classroom-token-hub/blob/main/CHANGELOG.md)
lists everything.

**Starting a new installation now.** Installation is suspended; see the [class-isolation advisory](#v250-to-v272-fixed-in-v273-2026-12-11) above.

## Releases with extra upgrade requirements

Read this section only if you are **upgrading an existing installation**. A
fresh installation has no earlier deployment or classroom data to return to, so
none of the recovery below applies to it. If an installer stage fails, follow
that stage's guidance in [Part 5](part-5-install-stages.md): rerunning a failed
stage does not redo its work, and some failures leave state that means starting
again on a fresh server.

### Upgrading to v2.9.2

v2.9.2 contains two forward-only migrations (`162fb79a0fc3`, then `c3f8a1d6b920`).
Going back to v2.9.1 code afterwards is not a rollback. Take and verify the backup
in step 5; restoring it is the way back.

- **Class deletion now depends on temporary setup storage.** That is the
  memory-only Redis the handbook already sets up for student accounts
  (`STUDENT_SETUP_REDIS_URL`). While it is unreachable, class deletion is refused
  and nothing is deleted.
- **Teachers need their authenticator app to delete a class.** Tell them before
  you upgrade.
- **Grant the new tables** in step 6. v2.9.2 adds four tables for Jobs, a feature
  that is not available yet. Nothing in v2.9.2 writes to them, but the scheduled
  audit check reads them. This SQL has not been rehearsed with this handbook:

  ```sql
  BEGIN;
  GRANT SELECT, INSERT ON TABLE public.job_postings, public.job_contracts,
    public.job_contract_events, public.job_posting_releases TO cthapp;
  GRANT UPDATE ON TABLE public.job_postings TO cthapp;
  GRANT SELECT, USAGE ON SEQUENCE public.job_contracts_id_seq,
    public.job_contract_events_id_seq TO cthapp;
  COMMIT;
  ```

  The tables refuse changes to recorded rows, so the application needs no `DELETE`.
  The other migration adds columns to tables the application can already use.

### Upgrading to v2.9.1

v2.9.1 contains a forward-only migration (`b4d9e2f7a1c6`). Going back to v2.9.0
code afterwards is not a rollback. Take and verify the backup in step 5; restoring
it is the way back.

- **The migration can stop.** It records how each existing class goal ended. If a
  goal's history does not show that clearly, the upgrade stops, names the goal and
  changes nothing. Your database still matches v2.9.0, so you can keep running
  v2.9.0 while you ask for help in a
  [GitHub issue](https://github.com/timwonderer/classroom-token-hub/issues). Leave
  student and class names out of it. Do not use `flask db stamp` to get past it.
- **Grant the new table** in step 6:

  ```sql
  BEGIN;
  GRANT SELECT, INSERT ON TABLE public.collective_goal_events TO cthapp;
  GRANT SELECT, USAGE ON SEQUENCE public.collective_goal_events_id_seq TO cthapp;
  COMMIT;
  ```

  The table is append-only, so the application needs no `UPDATE` or `DELETE`.

### Upgrading to v2.7.0

v2.7.0 contains a forward-only migration (`e6f0a4b8c2d5`, listed in
`migrations/forward_only_register.txt`). Once it commits, the database cannot
be returned to the v2.6.0 shape, and **redeploying v2.6.0 is not a rollback**:
the old application is not compatible with the changed database. The
compatibility row of the table in
[If the upgrade fails](#if-the-upgrade-fails-choose-the-way-back) does not apply
to this release.

Before you start:

- **Take and verify a backup** in step 5, and test the restore. After the
  migration, the supported ways back are restoring that backup onto a
  replacement target ([replacement-server recovery](recovery.md)) or upgrading
  to a reviewed fixed release.
- **Configure passkeys.** Add `PASSKEY_EXPECTED_ORIGIN=https://<your hostname>`
  to the candidate unit in step 7, as step 2 describes. If the target release
  still uses Passwordless.dev, create a `totp-replace` authentication configuration
  in that application with user verification required and a token lifetime of
  120 seconds or less. Existing provider passkeys must match the hostname. For
  a target with local WebAuthn, follow the [local passkey cutover](#upgrading-from-passwordlessdev-to-local-passkeys).
- **Grant the new table** in step 6. v2.7.0 adds `credential_operations`, which
  has a UUID primary key and no sequence:

  ```sql
  BEGIN;
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.credential_operations TO cthapp;
  COMMIT;
  ```

- **Check authenticator seed lengths.** v2.7.0 upgrades `pyotp`, which refuses
  authenticator seeds shorter than 112 bits, so an account with one can no
  longer sign in with its authenticator code. CTH has always generated 160-bit
  seeds, so normally there are none. After step 1 has set `$old_sha`, confirm
  it with this aggregate count. It runs the **old** release against the live
  database, reads only each account's role and seed, and prints only counts.
  It was checked against v2.6.0 and the v2.7.0 code on main:

  ```bash
  systemd-run --wait --pipe --collect \
    -p User=cthapp -p Group=cthapp \
    -p "WorkingDirectory=/opt/cth/releases/$old_sha" \
    -p EnvironmentFile=/etc/cth/runtime.env \
    -p Environment=PYTHONDONTWRITEBYTECODE=1 \
    "/opt/cth/venvs/$old_sha/bin/python" - <<'PYTHON'
  from collections import Counter
  from sqlalchemy import text
  from app import create_app
  from app.extensions import db
  from app.utils.encryption import decrypt_totp
  counts = Counter()
  with create_app().app_context():
      rows = db.session.execute(text(
          "SELECT user_role, totp_secret_encrypted FROM users "
          "WHERE totp_secret_encrypted IS NOT NULL"))
      for role, enc in rows:
          try:
              bits = 5 * len(decrypt_totp(enc).strip().rstrip('='))
          except Exception:
              bits = 0
          counts[(str(role), 'ok' if bits >= 112 else 'below 112 bits')] += 1
  for key, n in sorted(counts.items()):
      print(*key, n)
  print('accounts checked:', sum(counts.values()))
  PYTHON
  ```

  If any line says `below 112 bits`, each of those accounts must be able to
  sign in with a passkey, then replace its authenticator on the Security page.
  A teacher with neither uses teacher account recovery.
- **Expect a sign-in requirement.** After the upgrade, every teacher and
  operator account must hold an authenticator seed of at least 112 bits and at
  least one passkey. An account that signs in without both reaches only its
  Security page, sign out and, for teachers, account deletion until it is
  complete. The page guides each person through it.

If you are skipping releases, upgrade straight to the target release in one
run. The migrations apply in order, and these requirements still apply.

## 1. Record what is running

Start with observation. These commands don't change CTH or show its keys:

```bash
systemctl show cth-web.service -p WorkingDirectory -p ExecStart -p FragmentPath -p DropInPaths
runuser -u cthapp -- psql -XAtw -h /var/run/postgresql -p 5432 -d cth_reference \
  -c 'SELECT version_num FROM public.alembic_version'
```

The working directory should be `/opt/cth/releases/` followed by a full
40-character SHA. Save that as **old SHA** and save the database revision.
`FragmentPath` should be `/etc/systemd/system/cth-web.service` and
`DropInPaths` should be empty. A **drop-in** is an extra file that can override
the main service definition; unexpected overrides need investigation before
editing the service.

Set these values to your actual old and chosen new release identifiers:

```bash
old_sha=REPLACE_WITH_OLD_40_CHARACTER_SHA
new_sha=REPLACE_WITH_NEW_40_CHARACTER_SHA
new_tag=vX.Y.Z
```

`old_sha` and `new_sha` identify code versions. They are not passwords. Never
use the word `main` here: it can point at different code tomorrow.

Project rehearsals sometimes test an untagged release candidate. It has no tag,
so set `new_tag="$new_sha"` instead; step 2's SHA check still applies. A
published release always uses its tag.

**Checkpoint:** you can name the old code version, its database revision and
the exact new published release. Your old release folder still exists.

## 2. Download the new version beside the old one

Download into a **new** folder. Keeping the old code and its Python libraries
is what makes an application-only rollback possible.

```bash
umask 022
test ! -e "/opt/cth/releases/$new_sha" &&
git clone --no-checkout https://github.com/timwonderer/classroom-token-hub.git "/opt/cth/releases/$new_sha" &&
git -C "/opt/cth/releases/$new_sha" checkout --detach "$new_tag" &&
test "$(git -C "/opt/cth/releases/$new_sha" rev-parse HEAD)" = "$new_sha" &&
git -C "/opt/cth/releases/$new_sha" rev-parse HEAD &&
git -C "/opt/cth/releases/$new_sha" status --porcelain --untracked-files=all
```

The `&&` between commands means “continue only if this succeeded.”
Check the `test` command succeeds before cloning. The SHA must equal
`new_sha`; the status command must print nothing. If the folder already
exists, inspect it rather than delete it or reuse a partially built version.

Read the release notes and compare these files:

```bash
git -C "/opt/cth/releases/$new_sha" diff "$old_sha" "$new_sha" -- \
  requirements.txt migrations/versions migrations/forward_only_register.txt \
  infra/self-hosting/templates/cth-web.service app/__init__.py
```

`diff` shows what changed. Look for new required settings, migration
instructions, changes to startup or service requirements, and newly created
tables or sequences. A **sequence** supplies record numbers in PostgreSQL;
a new one needs its own permission alongside the table it serves. A table
existing is not enough to prove the application can use it.

Releases from the passkey origin verification change onward add
`PASSKEY_EXPECTED_ORIGIN=https://<your hostname>` to the service template's
`Environment=` line. The installer derives it from your manifest hostname; it is
not a `runtime.env` setting, and the upgrade path carries it in the candidate
unit in step 7. Until it is set, passkey sign-in and enrollment are refused.

If the service template changed, compare each change with your installed
unit. Apply its reviewed requirements to the candidate service in step 7;
don't discard existing security settings to make the new version start.

**Agent prompt:**

```text
Help me prepare a CTH upgrade. Read docs/self-hosting/upgrades.md and the
old/new release notes and code at these full SHAs: [old] and [new]. Inspect
the intervening migrations, requirements, startup validation and service
template. Explain the required changes in ordinary language. List the old
and new database revisions, migration order, new settings by NAME ONLY,
new objects requiring permissions, and whether an application-only rollback
is compatible with the changed schema. Cite the actual files. Start
read-only; don't change the running service, database, keys, original
installation manifest or installer journal. Give me the next checkpoint.
```

## 3. Build the new Python environment

CTH's Python libraries live in a **virtual environment**, a folder belonging
to one release. This lets a new version have different libraries without
changing the old one.

The following matches the installer's division of work: the restricted
`cthapp` account installs libraries, then root protects the completed folder.
The destination must not exist. Run from `/`, which `cthapp` can enter:

```bash
cd /
test ! -e "/opt/cth/venvs/$new_sha" &&
install -d -m 0755 -o cthapp -g cthapp "/opt/cth/venvs/$new_sha" &&
runuser -u cthapp -- /usr/bin/python3.10 -m venv "/opt/cth/venvs/$new_sha" &&
runuser -u cthapp -- "/opt/cth/venvs/$new_sha/bin/python" -m pip --isolated install \
  --index-url https://pypi.org/simple --disable-pip-version-check --no-cache-dir \
  -r "/opt/cth/releases/$new_sha/requirements.txt"
```

Stop if a line fails. When installation succeeds:

```bash
chown -R root:root "/opt/cth/venvs/$new_sha"
runuser -u cthapp -- "/opt/cth/venvs/$new_sha/bin/python" -m pip --isolated check
runuser -u cthapp -- "/opt/cth/venvs/$new_sha/bin/gunicorn" --version
```

Expect `No broken requirements found` and a Gunicorn version. Gunicorn is the
program that runs CTH's Flask application. `pip check` checks relationships
between installed libraries; it does not prove every library named by CTH
is present at the requested version. Check those top-level requirements too:

```bash
runuser -u cthapp -- "/opt/cth/venvs/$new_sha/bin/python" - \
  "/opt/cth/releases/$new_sha/requirements.txt" <<'PYTHON'
import importlib.metadata as metadata
import sys
from pathlib import Path
from packaging.requirements import Requirement

for line in Path(sys.argv[1]).read_text().splitlines():
    line = line.split('#')[0].strip()
    if not line:
        continue
    requirement = Requirement(line)
    if requirement.marker is None or requirement.marker.evaluate():
        assert metadata.version(requirement.name) in requirement.specifier, \
            'An installed library does not match the release requirement'
print('All applicable release requirements are installed at matching versions')
PYTHON
```

This follows the current installer's check for its plain requirement lines.
If a later release switches to a different requirements-file format, use its
updated verification rather than removing lines to get past an error.
No service has switched versions yet. If installation failed, leave the old
service alone, inspect the first error and repair the new environment before
continuing.

## 4. Rehearse on a separate copy

Use a private practice server and the [replacement-server procedure](recovery.md)
to restore a practice installation at the **old** release. Use fictional
records and separate provider registrations. Keep your classroom server and
its DNS record unchanged. Stop the practice app before migration so it does
not run payroll while you are comparing records.

On that practice server, repeat steps 1–3, then steps 5–8 below. Write down:

- The before/after database revisions and whether the migration completed.
- The exact settings and permission changes needed, with no secret values.
- Whether both teacher and student sign-in, account claiming and a test
  payroll payment work after the switch.
- Whether the relevant balances and transaction history remain intact.
- Which recovery path you tried and whether it actually restored service.

Use the [release browser procedure](../STANDARD_OPERATING_PROCEDURES/DEPLOYMENT/SOP-DEP-001B_Release_Functional_Browser_Validation.md)
to choose checks for the features the release changes. Confirm the filename
and steps in your selected release if that procedure has moved.

**Checkpoint:** you have tried the version change and a way back on the same
layout before applying it to classroom records. A migration that succeeds as
`cthowner` still needs browser checks as the app's `cthapp` database role.

## 5. Open a maintenance window and take a fresh backup

Arrange a time when your teachers and students won't need the site. Use
[Cloudflare Access maintenance mode](part-7-keep-it-running.md#710-optional-maintenance-mode-with-cloudflare-access)
and verify that an unadmitted browser cannot get through. This keeps new web
requests out; it does not stop timed jobs.

Before stopping services, pause any automation that could restart or deploy
CTH: a scheduled deployment, a provider watchdog, or an agent with an active
restart task. `disable` removes normal boot startup; it does not block an
explicit `systemctl start` from another tool. Inspect your scheduled work and
suspend only the CTH restart/deployment jobs you identify. Record what you
paused so you can restore it after verification. Leave unrelated jobs alone.

On the server, create a private upgrade record and save the **actual boot
settings** before changing them. Boot settings determine whether a service
starts automatically after a reboot; they are separate from whether it is
running right now.

```bash
umask 077
cth_upgrade_record="/root/cth-upgrade-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 0700 "$cth_upgrade_record" &&
cp -p /etc/systemd/system/cth-web.service "$cth_upgrade_record/cth-web.service.before" &&
cp -p /etc/cth/runtime.env "$cth_upgrade_record/runtime.env.before" &&
systemctl show cth-web.service -p UnitFileState --value > "$cth_upgrade_record/cth-web.boot-before" &&
systemctl show cth-ingress.service -p UnitFileState --value > "$cth_upgrade_record/cth-ingress.boot-before"
```

Read those two saved settings:

```bash
cat "$cth_upgrade_record/cth-web.boot-before"
cat "$cth_upgrade_record/cth-ingress.boot-before"
```

The tutorial's normal profile has **`enabled`** for both. If either was
`disabled`, record that deliberate difference; do not later enable it just
because the example profile does. An unexpected value such as `masked`, or
a missing file, needs inspection before you proceed.

Now stop both services **and disable their boot startup**:

```bash
systemctl disable --now cth-ingress.service cth-web.service
systemctl is-enabled cth-ingress.service cth-web.service
systemctl is-active cth-ingress.service cth-web.service
```

Expect `disabled` twice, then `inactive` twice. Those query commands return a
nonzero status for disabled/inactive services; here those are the intended
results. If the connection drops or the server reboots during maintenance,
reconnect and run both queries again before resuming. Both services must
still be disabled and inactive. In your practice rehearsal, include a reboot
at this checkpoint and verify those results after reconnecting. Leave
PostgreSQL running. Check for unexpected application connections:

```bash
runuser -u postgres -- psql -XAtw -d cth_reference \
  -c "SELECT usename, state, count(*) FROM pg_stat_activity WHERE datname = current_database() AND usename IN ('cthapp','cthowner') GROUP BY usename, state"
```

With the app stopped and no other maintenance session connected, expect no
rows. Investigate remaining connections before migrating; don't terminate
unknown work automatically.

Before migrating, [capture the independent expected audit baseline](#save-the-expected-baseline-with-a-recovery-point)
from this stopped source. Keep writers stopped, take the matching backups,
then supply that saved baseline and run the `exact` audit check below
(or `initial` only for a saved empty initial audit state). Keep
the encrypted baseline with those recovery files.

On **your computer**, take both backups using [Part 7, sections 7.2–7.4](part-7-keep-it-running.md#72-back-up-the-database)
and verify the restore. Record the old SHA and revision with them.

Continue only when the current backup is usable, the two boot settings are
saved, restart automation is paused and both services remain stopped. A
backup from before a student or class deletion may contain records that
must stay deleted.

## 6. Check and, if necessary, migrate the database

### Prepare any new runtime settings first

Your **runtime file**, `/etc/cth/runtime.env`, holds the settings read when
CTH starts. If the release needs a new setting, add it before invoking its
Flask commands: those commands also load the application configuration.

Use the setting names and formats you identified in step 2. If none changed,
leave the file alone and still run the validation below. Otherwise open the
private file on the server:

```bash
nano /etc/cth/runtime.env
```

Add only the release's required lines, in `NAME=value` format. Save with
**Ctrl+O**, Enter; exit with **Ctrl+X**. For a provider secret, enter it directly
in this private editor. Don't put it in an agent prompt, command argument or
screenshot. Keep the five generated application keys unchanged. Your protected
copy at `$cth_upgrade_record/runtime.env.before` provides the original values
and the configuration return path; it is not a file to share.

Validate using the **new release's** parser, and privately compare the original
application keys with the new file. This prints no key values:

```bash
python3 -B - "$new_sha" "$cth_upgrade_record/runtime.env.before" <<'PYTHON'
import json, re, sys
from pathlib import Path
sha, before_path = sys.argv[1:]
assert re.fullmatch(r'[0-9a-f]{40}', sha), 'Use the full new SHA'
sys.path.insert(0, f'/opt/cth/releases/{sha}/infra/self-hosting')
import runtime
cfg = json.loads(Path('/etc/cth/installation.json').read_text())
cfg['release_sha'] = sha
runtime.trusted(cfg['runtime_env'], secret=True)
current = runtime.parse_env(Path(cfg['runtime_env']).read_text(), cfg)
before = dict(line.split('=', 1) for line in Path(before_path).read_text().splitlines()
              if line and not line.startswith('#'))
for name in ('SECRET_KEY', 'PEPPER_KEY', 'ENCRYPTION_KEY', 'AUDIT_HMAC_KEY',
             'CONFIGURATION_EXPORT_KEY'):
    assert before.get(name) == current.get(name) and current.get(name), \
        'A generated application key changed or is missing; preserve the original'
print('New release runtime format accepted; generated application keys unchanged')
PYTHON
```

**Checkpoint:** the new settings match the release's format and all five
application keys are unchanged. Format validation does not prove a new
provider credential works; the rehearsal's browser checks do that.

If the parser rejects a newly required setting as unknown, compare the new
release's runtime allowlist and its startup requirements. That is a release
configuration mismatch. Keep the app stopped while you resolve the specific
mismatch; don't disable validation, hide the setting in an extra `.env` file,
or modify the old installation record. The upgrade agent prompt in step 2
can produce a release-specific correction and its test.

### Compare the database revisions

The following commands use **systemd**, Ubuntu's service manager, to run
Flask's command-line tool with the private runtime settings. They don't print
the settings. They run as `cthowner`, the database structure owner, rather
than giving the web app permission to change tables.

The web log belongs to `cthapp`, so `cthowner` must use a separate private
log. `LogsDirectory` creates `/var/log/cth-migration` for the transient unit's
user; mode `0700` keeps it private. `/usr/bin/env LOG_FILE=...` changes the
value **inside that command**, after systemd has loaded the runtime file.
This preserves the web log's permissions and the saved runtime settings.
A systemd `Environment=LOG_FILE=...` property would not work here because
`EnvironmentFile` takes precedence over that property.

```bash
systemd-run --wait --pipe --collect \
  -p User=cthowner -p Group=cthowner \
  -p "WorkingDirectory=/opt/cth/releases/$new_sha" \
  -p EnvironmentFile=/etc/cth/runtime.env \
  -p Environment=PYTHONDONTWRITEBYTECODE=1 \
  -p LogsDirectory=cth-migration -p LogsDirectoryMode=0700 -p UMask=0077 \
  /usr/bin/env LOG_FILE=/var/log/cth-migration/app.log \
  "/opt/cth/venvs/$new_sha/bin/flask" --app app db current
```

Then run the same command with `db heads` in place of `db current`. `current`
is the database's revision; `heads` is the revision the new release expects.
There must be exactly one head. The current revision must be the recorded old
revision, and the new migration history must include a path from it.

If both revisions are identical, no database migration is needed. If they
differ and your rehearsal passed, run:

```bash
systemd-run --wait --pipe --collect \
  -p User=cthowner -p Group=cthowner \
  -p "WorkingDirectory=/opt/cth/releases/$new_sha" \
  -p EnvironmentFile=/etc/cth/runtime.env \
  -p Environment=PYTHONDONTWRITEBYTECODE=1 \
  -p LogsDirectory=cth-migration -p LogsDirectoryMode=0700 -p UMask=0077 \
  /usr/bin/env LOG_FILE=/var/log/cth-migration/app.log \
  "/opt/cth/venvs/$new_sha/bin/flask" --app app db upgrade
```

Run `db current` again. It must now equal the single new head. A failed
migration stays a failed migration until you inspect which transaction
committed. Don't run `flask db stamp` to change the revision label: that
changes the label without doing the work.

### Give the application permission to use new objects

The original installer granted permissions on the tables that existed then.
It does not automatically grant access to future tables. Use the exact SQL
prepared and checked in rehearsal, naming each new object explicitly.
For example, **only if the release actually adds these example objects**:

```sql
BEGIN;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.example_table TO cthapp;
GRANT SELECT, USAGE ON SEQUENCE public.example_table_id_seq TO cthapp;
COMMIT;
```

Do not run that example verbatim. A release may need different permissions,
particularly for an audit or policy table. `alembic_version` must remain
read-only to the app; `audit_events` must not gain app UPDATE or DELETE
permissions. Don't grant privileges to all future objects as a shortcut.

**If no new grants are needed, skip creating and executing a permissions
file.** This includes a no-migration release whose required objects and
permissions are unchanged. Record “no new grants required” with the checked
release comparison, then continue to step 7.

If new grants are needed, save the reviewed release-specific SQL in a private
root-owned file, then apply it as the structure owner:

```bash
runuser -u cthowner -- psql -Xw -v ON_ERROR_STOP=1 \
  -h /var/run/postgresql -p 5432 -d cth_reference < /root/cth-upgrade-permissions.sql
```

**Agent prompt for this checkpoint:**

```text
For the upgrade from [old SHA] to [new SHA], inspect only the intervening
migrations and their application callers. Produce exact SQL granting cthapp
the permissions each new table/sequence needs; explain each grant. Preserve
read-only alembic_version, append-only audit_events, and existing policy
protections. Identify renamed objects and data migrations too. Show how to
test the app role's permissions on an isolated restored database. Do not
apply the SQL to my live database until the rehearsal's results are recorded.
If no objects require new grants, show the evidence and say so.
```

## 7. Switch the service to the new code

Make a candidate copy, then change only its old SHA paths to the new ones:

```bash
mkdir -m 0700 "$cth_upgrade_record/candidate"
cp -p /etc/systemd/system/cth-web.service "$cth_upgrade_record/candidate/cth-web.service"
nano "$cth_upgrade_record/candidate/cth-web.service"
```

`nano` is a text editor. Change the release directory in `WorkingDirectory`,
and both SHA paths in `ExecStart`. If step 2 found the passkey origin missing,
add it to the existing `Environment=` line with a space, not as a new line.
With your hostname, the line reads:

```text
Environment=PYTHONDONTWRITEBYTECODE=1 PASSKEY_EXPECTED_ORIGIN=https://classroom.example.org
```

Save with **Ctrl+O**, Enter; exit with
**Ctrl+X**. If step 2 found service-template changes, include the reviewed
changes you already tested in rehearsal. Compare before installing:

```bash
diff -u "$cth_upgrade_record/cth-web.service.before" "$cth_upgrade_record/candidate/cth-web.service"
systemd-analyze verify "$cth_upgrade_record/candidate/cth-web.service"
```

`diff` returns status 1 when files differ; that is expected. Check the actual
changes. The candidate must keep the restricted account, environment-file
path, loopback bind, scheduler configuration and service hardening. The candidate keeps the real unit filename so systemd can validate it.
A verification error is a reason to fix the candidate before replacing the
installed file.

Install the verified candidate, reload the service definitions and start CTH:

```bash
install -m 0644 "$cth_upgrade_record/candidate/cth-web.service" /etc/systemd/system/cth-web.service &&
systemctl daemon-reload &&
systemctl start cth-web.service &&
systemctl status cth-web.service --no-pager &&
curl --fail --show-error --silent --retry 10 --retry-delay 2 --retry-connrefused http://127.0.0.1:8000/health
```

Expect `active (running)` and `ok`. The app takes a few seconds to start
listening, so the health check retries a refused connection for up to about
20 seconds before reporting a failure. Starting CTH also starts its scheduler;
the maintenance gate does not freeze timed work. Note the restart time.

If startup fails, inspect `journalctl -u cth-web.service -n 50 --no-pager`
privately. A `permission denied for table` points back to the reviewed grants;
a missing setting points back to release configuration. Preserve existing
keys when adding settings. Don't regenerate the runtime file.

## 8. Verify before reopening

Start the front end while the Cloudflare maintenance gate remains in place:

```bash
systemctl start cth-ingress.service
systemctl show cth-web.service -p WorkingDirectory -p ExecStart
```

Both paths must now name `new_sha`. Check the database revision, service
status and certificate as in Parts 6 and 7. Check the scheduler's current
startup messages:

```bash
journalctl -u cth-web.service -b --no-pager --reverse \
  --grep='Scheduler started in pid' -n 1
```

A matching line is useful evidence, but alone doesn't prove there is exactly
one current scheduler owner. To run the selected release's scheduler, local
HTTPS, storage and service-readiness checks without changing the original
installation record, use its internal check function with the new SHA held
only in memory:

```bash
python3 -B - "$new_sha" <<'PY'
import json, re, sys
from pathlib import Path
sha = sys.argv[1]
assert re.fullmatch(r'[0-9a-f]{40}', sha), 'Use the full new SHA'
sys.path.insert(0, f'/opt/cth/releases/{sha}/infra/self-hosting')
import runtime
cfg = json.loads(Path('/etc/cth/installation.json').read_text())
cfg['release_sha'] = sha
runtime.run('check', 'readiness', cfg)
print('New runtime readiness checks passed; original installer record unchanged')
PY
```

This uses an internal Python interface, not a new installer command. Compare
`runtime.py` in the selected release before using it if that interface has
changed. The initial installer `check services` compares against the original
unit byte for byte and will no longer describe this upgraded service; don't
edit its journal to remove that disagreement.

In an admitted browser, repeat teacher/student sign-in and the release's
chosen browser checks. Use a fictional practice class for test payments;
inspect real classroom history read-only. Compare recorded balances and
history, explaining changes due to timed jobs or the release itself. Verify
protected audit history with the `extends` phase of
[the complete-chain check below](#check-the-complete-audit-history), using the
baseline saved before migration.
An `ok` health response confirms a database connection, not financial correctness.

**Reopen only when** the running paths and database revision agree with the
plan, service and scheduler checks pass, expected browser behavior works,
and differences in records are understood. Only now restore the intended
boot startup settings recorded in step 5. Run these cases individually and
stop if either reports an unexpected or missing saved setting:

```bash
case "$(cat "$cth_upgrade_record/cth-web.boot-before")" in
  enabled) systemctl enable cth-web.service ;;
  disabled) systemctl disable cth-web.service ;;
  *) printf '%s\n' 'Inspect the saved web boot setting before proceeding' >&2; false ;;
esac
```

```bash
case "$(cat "$cth_upgrade_record/cth-ingress.boot-before")" in
  enabled) systemctl enable cth-ingress.service ;;
  disabled) systemctl disable cth-ingress.service ;;
  *) printf '%s\n' 'Inspect the saved ingress boot setting before proceeding' >&2; false ;;
esac
```

Check `systemctl is-enabled cth-web.service cth-ingress.service` against those
two saved values, and check that both services are currently active. Restoring
boot startup does not itself start a stopped service. Deliberately starting
`cth-web` starts its timed jobs, so repeat runtime and browser checks after
any intervening reboot or stop rather than assuming the earlier checks still
apply.

Restore the recorded restart/deployment automation only after it is configured
for the verified new version. Then remove maintenance mode and check from an
ordinary student session. Record the new SHA, revision, restart time, backup
filenames, boot settings, restored automation, changed settings by name,
checks and any remaining issue. Keep the old release and protected backup
until their retention decision.

## Check the complete audit history

CTH keeps a signed history of protected changes. Its **chain head** records
where a chain should end. Checking only the restored chains against their own
restored heads can miss an entire chain that disappeared with its head, or
history shortened consistently at both places. Recovery needs an
**independent expected baseline**: the scopes, event counts, sequence numbers
and head hashes recorded from the trusted source at that recovery point.

The baseline stays private and encrypted alongside your backups. It is not
sent to the project. Never create the expected baseline from the restored
copy you are trying to verify.

### Save the expected baseline with a recovery point

Do this while **all application writers are disabled and stopped**, before
taking the matching database backup in the same maintenance window. The
upgrade's step 5 and recovery's step 2 explain how to stop writers safely.
Keep them stopped until both capture and backup have succeeded; otherwise
those files may describe different moments. Pause other administrative
writes too. A live dump's ordinary table-count manifest does not contain
this independent audit baseline.

**Work here: your computer, Bash.** Replace the source IP and `age1…` recipient.
This reads the trusted source over SSH and encrypts the expected metadata
locally. It prints only the encrypted filename and size:

```bash
umask 077
set -o pipefail
set -o noclobber
mkdir -p "$HOME/cth-backups"
chmod 700 "$HOME/cth-backups"
cd "$HOME/cth-backups"
cth_audit_baseline="cth-audit-$(date -u +%Y%m%dT%H%M%SZ).json.age"
if ssh root@203.0.113.10 'cd / && runuser -u postgres -- psql -XqAtw -h /var/run/postgresql -p 5432 -d cth_reference -v ON_ERROR_STOP=1' <<'SQL' \
  | age -r age1… > "$cth_audit_baseline.partial"
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT jsonb_build_object(
  'format', 1,
  'alembic_revision', (SELECT version_num FROM public.alembic_version),
  'heads', COALESCE(jsonb_agg(jsonb_build_object(
    'chain_scope', chain_scope, 'event_count', event_count,
    'latest_sequence', latest_sequence, 'latest_hash', latest_hash
  ) ORDER BY chain_scope), '[]'::jsonb)
) FROM public.chain_heads;
COMMIT;
SQL
then
  mv "$cth_audit_baseline.partial" "$cth_audit_baseline"
  ls -lh "$cth_audit_baseline"
else
  echo 'Audit baseline capture failed; keep writers stopped and inspect the error.' >&2
  false
fi
```

A `.partial` file is not a completed baseline. After success, take the
matching database and key backups from Part 7 without restarting writers.
Record all three filenames, the source SHA and the recovery time together.
Keep the baseline off the server as well as on protected storage. If capture
or a dump fails, keep the source intact and repeat the matched set while it
is still stopped; don't label files from different points as one set.

### Supply the saved baseline for verification

**Work here: your computer, Bash.** Select the baseline paired with the
particular backup or pre-upgrade state, then send it to the server being
checked. During recovery, this is the **replacement's** IP. The file is
plaintext only inside the protected SSH stream and on that server:

```bash
set -o pipefail
cth_saved_audit="$HOME/cth-backups/cth-audit-REPLACE.json.age"
age -d -i "$HOME/cth-backup.agekey" "$cth_saved_audit" \
  | ssh root@203.0.113.20 \
    'umask 077; set -C; cat > /etc/cth/audit-baseline.expected.json'
```

Immediately run `echo $?`; it must be **0**. A failed transfer or decryption
can leave a partial file: do not use it as evidence. Inspect the cause before
retrying. The remote shell refuses to overwrite an existing expected file;
identify which recovery point it belongs to before replacing it. Never print
its contents into chat or a public report.

**Work here: server as root.** Choose the comparison you need:

| Phase | When to use it | What must match |
| --- | --- | --- |
| `exact` | Restored database **before any app or scheduler starts**, or the frozen source before an upgrade. | The recorded revision and exact set of scopes, counts, final sequences and hashes must match the saved baseline. |
| `initial` | A trusted recovery point explicitly recorded no audit heads, before any audited business activity. | Both saved and restored audit sets must be empty, with no ledger records or protected lineage references. This reports a matching initial state, not verified business-audit history. |
| `extends` | After the app starts and may append legitimate new events. | Every saved scope and its complete saved history must remain. The event at each saved final sequence must match its saved hash; the complete current chains must also verify. New events don't erase the saved expectations. |

Run `exact` first on a recovery target whose saved baseline has audit heads.
If the independently saved baseline explicitly contains `heads: []`, use the
separate `initial` path described below. A missing baseline is never an empty
baseline. A later `extends` pass does not replace the before-start check.
For an upgrade, verify `exact` (or `initial` for a recorded initial state)
before migration; check the new database revision separately in step 6.
If the source is lost and no trusted expected baseline survives, record
**audit completeness unverified** and keep the recovered service private
while locating the evidence. Don't substitute its own restored head values.

The command below uses the currently selected release and original audit key.
`LoadCredential` lets systemd supply the root-owned expected file privately
to this one command. Its separate private log also works on a replacement
where the web service has not yet created its own log directory. The
transaction is read-only and sees one consistent database view.

`--pipe` passes the Python block through standard input; `--wait` returns its
exit status. Paste the complete block including `PYTHON`; do not add `--pty`.
See the [systemd 249 command reference](https://www.freedesktop.org/software/systemd/man/249/systemd-run.html#--pipe).
Importing this release's Flask app does not start its scheduler.

First set the selected SHA and phase in this terminal:

```bash
cth_audit_sha=REPLACE_WITH_SELECTED_40_CHARACTER_SHA
cth_audit_phase=exact
```

Then run the verification command below. This separate block uses your
selected phase without resetting it, so you can rerun it after choosing
`extends`:

```bash
systemd-run --wait --pipe --collect \
  -p User=cthapp -p Group=cthapp \
  -p "WorkingDirectory=/opt/cth/releases/$cth_audit_sha" \
  -p EnvironmentFile=/etc/cth/runtime.env \
  -p Environment=PYTHONDONTWRITEBYTECODE=1 \
  -p LoadCredential=cth-audit-baseline:/etc/cth/audit-baseline.expected.json \
  -p LogsDirectory=cth-audit-check -p LogsDirectoryMode=0700 -p UMask=0077 \
  /usr/bin/env LOG_FILE=/var/log/cth-audit-check/app.log \
  "/opt/cth/venvs/$cth_audit_sha/bin/python" - "$cth_audit_phase" <<'PYTHON'
import json, os, sys
from pathlib import Path
from sqlalchemy import text
from app import create_app
from app.extensions import db
from app.models import AuditEvent, ChainHead, ClassEconomy, Transaction
from app.utils.audit_verifier import verify_chain, verify_row_lineage


def compare_expected_heads(expected, current, anchors, phase):
    assert phase in {'exact', 'extends', 'initial'}, 'Choose exact, extends or initial'
    saved = {row['chain_scope']: row for row in expected}
    actual = {row['chain_scope']: row for row in current}
    assert len(saved) == len(expected), 'Duplicate scopes in expected baseline'
    assert set(saved) <= set(actual), 'An expected audit chain is missing'
    if phase in {'exact', 'initial'}:
        assert saved == actual, 'Restored audit heads differ from expected baseline'
    for scope, row in saved.items():
        assert row['event_count'] == row['latest_sequence'] >= 0, 'Invalid expected count'
        assert actual[scope]['event_count'] >= row['event_count'], 'Audit history is shorter than expected'
        assert actual[scope]['latest_sequence'] >= row['latest_sequence'], 'Audit sequence is shorter than expected'
        assert anchors.get(scope) == row['latest_hash'], 'Saved audit head hash no longer matches'


def check_initial_state(expected, current, event_scopes, ledger_rows, lineage_refs):
    assert expected == [] and current == [] and not event_scopes, 'Audit state is not empty'
    assert ledger_rows == 0, 'Ledger records require the ordinary audit path'
    assert lineage_refs == 0, 'Protected lineage references require audit evidence'


phase = sys.argv[1]
baseline = json.loads((Path(os.environ['CREDENTIALS_DIRECTORY']) /
                       'cth-audit-baseline').read_text())
assert baseline['format'] == 1, 'Unknown expected-baseline format'
assert isinstance(baseline.get('heads'), list), 'Expected audit scopes are missing'
assert baseline['heads'] or phase in {'initial', 'extends'}, 'Saved empty state requires initial verification first'
app = create_app()
with app.app_context():
    db.session.execute(text(
        'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
    if phase in {'exact', 'initial'}:
        revision = db.session.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
        assert revision == baseline['alembic_revision'], 'Recovery-point revision differs'
    heads = ChainHead.query.all()
    current = [dict(chain_scope=h.chain_scope, event_count=h.event_count,
                    latest_sequence=h.latest_sequence, latest_hash=h.latest_hash)
               for h in heads]
    event_scopes = {scope for scope, in db.session.query(AuditEvent.chain_scope).distinct().all()}
    assert event_scopes <= {h.chain_scope for h in heads}, 'Events have a missing head'
    anchors = {}
    for saved in baseline['heads']:
        if saved['latest_sequence'] == 0:
            anchors[saved['chain_scope']] = 'genesis'
        else:
            event = AuditEvent.query.filter_by(chain_scope=saved['chain_scope'],
                sequence_number=saved['latest_sequence']).one_or_none()
            anchors[saved['chain_scope']] = event.event_hash if event else None
    compare_expected_heads(baseline['heads'], current, anchors, phase)
    nonempty = 0
    for head in heads:
        count = AuditEvent.query.filter_by(chain_scope=head.chain_scope).count()
        result = verify_chain(head.chain_scope, limit=count + 1)
        assert result.state == 'VERIFIED', 'Audit chain verification failed'
        assert result.event_count == count == head.event_count == head.latest_sequence, \
            'Audit count or final sequence differs'
        assert result.last_good_hash == head.latest_hash, 'Audit final hash differs'
        nonempty += bool(count)
    checked_rows = 0
    for classroom in ClassEconomy.query.all():
        row = Transaction.query.filter_by(class_id=classroom.class_id).filter(
            Transaction.lineage_event_id.isnot(None)).order_by(Transaction.id.desc()).first()
        if row is not None:
            result = verify_row_lineage('ledger_transaction', row.id, row)
            assert result.state == 'VERIFIED', 'Protected ledger row check failed'
            checked_rows += 1
    if phase == 'initial' or (phase == 'extends' and not baseline['heads'] and not current):
        lineage_refs = 0
        tables = db.session.execute(text("SELECT table_name FROM information_schema.columns "
            "WHERE table_schema='public' AND column_name='lineage_event_id'")).scalars().all()
        quote = db.engine.dialect.identifier_preparer.quote
        for table in tables:
            lineage_refs += db.session.execute(text(
                f'SELECT count(*) FROM public.{quote(table)} WHERE lineage_event_id IS NOT NULL')).scalar_one()
        check_initial_state(baseline['heads'], current, event_scopes,
                            Transaction.query.count(), lineage_refs)
        print('Saved empty initial audit state matched; no business-audit history was verified')
    else:
        assert nonempty > 0, 'No nonempty audit chain to verify; use initial only for a saved empty state'
        print(f'Expected-baseline comparison passed: {phase}')
        print(f'Complete nonempty chains checked: {nonempty}; protected ledger rows checked: {checked_rows} (0 means none were eligible)')
    db.session.rollback()
PYTHON
```

For a nonempty audit history, expect `Expected-baseline comparison passed:`
with the chosen phase and a positive nonempty-chain count, with no assertion
or command failure. On releases with passkeys, the output may also include a
`PASSKEY_EXPECTED_ORIGIN is missing` warning. That is expected for one-off
commands like this one: the origin is set only in the `cth-web` service unit,
and this check does not use passkeys.
The ledger spot-check may cover **zero rows** when no eligible protected
ledger row exists; that does not invalidate matching audit history. You do
not need to create a payment just to make a backup recoverable. This checks
all retained chains and up to one selected protected ledger row per class;
it doesn't verify every business record or every balance calculation.

**Initial-state recovery:** creating accounts and a class can legitimately
leave no audit chain in this release. If the trusted baseline captured that
state, set `cth_audit_phase=initial` and run the same command before starting
services. It checks the recorded revision, empty expected/current sets, zero
audit events, zero ledger records and zero non-null protected lineage links.
Expect `Saved empty initial audit state matched; no business-audit history
was verified`. Together with the ordinary restore, count, key and deletion
eligibility checks, this allows the restored site to proceed to browser
validation. Do not fabricate a payment or audit event to clear a check.
Any unexpected audit head, event, ledger record or protected lineage reference
stops this path; investigate the missing or wrong recovery evidence.

After startup, use `extends`. It verifies any new nonempty history. If both
the saved and current audit sets remain empty, it repeats the same guarded
initial-state checks and reports the limited result. During an upgrade, the
new schema revision is checked separately in step 6; the pre-upgrade baseline
still records the older revision. The initial-state result must not be
reported as a successful nonempty-chain or financial verification.
Explain new events using actual scheduler or browser activity. A retired
signature format or missing expected record is unresolved evidence, not a
reason to rewrite history. Preserve the original audit key, events and heads
on any failure.

When you have finished the checks for this recovery point, including
`extends` after startup, remove the plaintext expected file from the server:

```bash
rm -- /etc/cth/audit-baseline.expected.json
```

Your encrypted copy on your computer is the record to keep. Leaving the file in
`/etc/cth` would sweep it into your next key archive (Part 7.3) and would block
sending the next baseline, because the transfer refuses to overwrite it. See [audit lineage integrity](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md).

## If the upgrade fails: choose the way back

**Rollback** means returning to a working earlier state. It does not always
mean running the migrations backward.

| What happened | Your next action |
| --- | --- |
| New version never started and no database change committed | Restore the saved unit and start the old version. |
| Database changed but the old application is explicitly compatible with it (never true after a forward-only migration; see [Releases with extra upgrade requirements](#releases-with-extra-upgrade-requirements)) | Return the service to the old version; retain the changed database. Use the compatibility result from rehearsal. |
| Database changed incompatibly | Keep the site restricted. Use a verified eligible pre-upgrade backup on a replacement target, or a reviewed forward fix. |
| Users or scheduled jobs wrote new records after the upgrade | Identify those records before choosing a restore. A pre-upgrade backup omits them. |
| Whether the database changed is unclear | Inspect its revision and migration output while the app stays stopped. Don't guess based on the last line of output. |

For an application-only return, after confirming database compatibility:

```bash
systemctl disable --now cth-ingress.service cth-web.service &&
install -m 0600 "$cth_upgrade_record/runtime.env.before" /etc/cth/runtime.env &&
install -m 0644 "$cth_upgrade_record/cth-web.service.before" /etc/systemd/system/cth-web.service &&
systemctl daemon-reload &&
systemctl start cth-web.service &&
curl --fail --show-error --silent http://127.0.0.1:8000/health
```

Keep restart/deployment automation paused during this return. The explicit
`start` above starts the old version's scheduler too; note the time and check
any timed activity. The services remain disabled for boot startup while you
verify the old runtime and database together. Restart ingress, then repeat
readiness, audit and browser checks behind the gate.

Only after that deliberate return passes, follow step 8's boot-setting
restoration cases using the same saved settings. Restore automation for the
verified **old** version, then reopen. If verification fails, disable and stop
both services again; after any reboot, confirm disabled/inactive state before
resuming investigation. Restoring the files does not roll back a database
or recover a deleted key.

For a database return, follow [replacement-server recovery](recovery.md) using
the eligible backup and its matching old code and keys. Do not restore over
the only live database. Migrations listed in
`migrations/forward_only_register.txt` cannot be undone by a normal downgrade.
Even an apparently reversible migration needs a rehearsed explicit target
revision; this guide does not prescribe an automatic downgrade.

**Agent prompt after a failure:**

```text
My CTH upgrade stopped at [step]. The old SHA/revision were [values]; the new
SHA/revision were [values]. Here is the redacted error. First inspect the
running unit, service state and actual database revision read-only. Establish
whether a migration committed and whether web users or the scheduler wrote
records since restart. Compare the old app's schema compatibility. Give me
an application-only return, forward repair or isolated restore plan with
expected checks and possible data loss. Do not stamp a revision, rewrite
audit history, downgrade blindly, restore over live data or alter the original
installer journal. Explain what evidence remains missing.
```

**Back to:** [Part 7: Keep it running](part-7-keep-it-running.md#78-upgrading-cth-and-rolling-back)
