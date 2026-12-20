# Root fallback: unit, start gate, activation recorder and continuing check

Bounded emergency recovery to the preserved pre-cutover runtime, running as root, under `SOP-DEP-002`
§VII.D.5 as approved in governing text f2. Nothing here starts root fallback automatically. Automation only
**stops and masks** units: it never changes Cloudflare Access, holds no API credential, has no off-host part
and never powers anything off. Closing and reopening Access is always a manual operator action.

These files are the reviewable source. The installed copies are what protect production; re-install by hand
(through the artifact-update procedure, §VII.D.4) after any change here.

| File | Installed at | Role |
|---|---|---|
| `cth_fallback.py` | `/root/cth-fallback/bin/cth_fallback.py` (root, 0700) | start gate (`gate`), activation recorder (`record`), continuing check (`check`), deadline action (`expire`), operator procedures |
| `cth-root-fallback.service.in` | rendered to `/usr/local/lib/systemd/system/cth-root-fallback.service` (0644) | the fallback unit |
| `cth-fallback-deadline.timer`, `.service` | `/usr/local/lib/systemd/system/` | stops and masks at the deadline |
| `cth-fallback-recheck.timer`, `.service` | `/usr/local/lib/systemd/system/` | 5-minute continuing check |

## Limitations (stated as f2 states them)

- **Host-side enforcement only [OD-20].** The gate, recorder, timers and checks run on the same host as the root
  process they bound. A compromised root process can disable every one of them. Records never describe the
  deadline as independently enforced.
- **Periodic, not continuous.** The continuing check establishes integrity at each check (every 5 minutes and
  at every start), not between checks. Records never describe it as continuous.
- **Access is manual.** When enforcement stops the service, the service is unavailable because it was
  stopped, not because Access is closed. Records say so; the operator closes Access when available.
- **systemd behavior is READ, not EXEC, here.** The repository tests drive the scripts against shims for
  `systemctl`, `ssh-keygen`, `dpkg`, `dpkg-query`, `ldd`, `getfacl` and `psql`, with a fake clock. They do not
  show `ExecStartPre=`/`ExecStartPost=` ordering, masking a running unit, `daemon-reload` and `systemctl mask`
  issued from inside `ExecStartPost=`, the `Conflicts=` stop being ordered before the gate, timers surviving a
  reboot, or `systemctl show`'s exact `TimersCalendar=` rendering. Each is confirmed only by the staging
  failure injections of `SOP-DEP-002` §VII.D.1.8, recorded as EXEC evidence.
- **Standard-library bytecode written at run time is drift.** The root runtime can write a new `.pyc` under
  `/usr/lib/python3.X/__pycache__` if it imports a module that was never compiled there. The next continuing
  check then sees E1 drift and stops the runtime: this fails closed, but it would stop a healthy fallback. The
  staging rehearsal (§VII.D.1.8) should confirm that a full fallback run writes nothing there; if it does,
  that is an owner decision, not something to relax here.

## Layout on the host

Everything private is under `/root/cth-fallback/`, root-owned, directories 0700 and files 0600 (the gate
refuses otherwise). None of it ever goes into the repository, a pull request, CI output or a public record
(§VII.D.6.2), and it is destroyed at formal acceptance after its digests are recorded.

| Path | What |
|---|---|
| `allowed_signers` | the rollback approver's public key: `cth-fallback-approver namespaces="cth-fallback" ssh-ed25519 AAAA…` |
| `manifest`, `manifest.sig` | the fallback environment manifest (E1) and the approver's signature |
| `incident-open` | the cutover incident marker, exactly `incident=<ID>\n` |
| `inbox/` | where the approver places a signed authorization, extension, revocation or acceptance |
| `used/` | consumed authorizations, by nonce |
| `nonces.log` | every nonce the gate has accepted for checking (single use) |
| `state/anchor` | the anchor, written once by the recorder at the first activation, never changed |
| `state/deadline`, `state/gate-deadline` | the recorded deadline and the gate's deadline (two of the three layers) |
| `state/armed` | written once both timers were first armed |
| `state/active` | the authorization the running fallback was started under |
| `record.log` | the §IX.1 failure record: authorizations, starts, refusals, enforcement stops, mask changes, per-variable E3 results on failure |
| `evidence/` | the old unit, its drop-ins and the old release-gate copies (§VII.D.1.4), evidence only |

The third deadline layer is the timer itself: `/etc/systemd/system/cth-fallback-deadline.timer.d/deadline.conf`,
read back from systemd (`systemctl show -p TimersCalendar`).

## What each check does

**Start gate** (`ExecStartPre=`), refusing unless every one holds, in this order; a refusal masks the unit again:

1. the authorization in `inbox/` verifies with `ssh-keygen -Y verify` against the root-only `allowed_signers`,
   principal `cth-fallback-approver`, namespace `cth-fallback`, and is a version 1 `authorization`;
2. `machine_id` equals `/etc/machine-id`, `host_key_fingerprint` equals the ED25519 host key's SHA256
   fingerprint, `unit` is `cth-root-fallback.service`, `incident` is the open incident, the R finding has
   `r_attribution=established` and `no_veto` is the exact statement;
3. `not_after` is in the future;
4. the nonce is not in `nonces.log`; it is then appended (and the authorization moved to `used/`) before
   anything else runs, so a later refusal still uses it up;
5. E1–E3, executed now, produce the authorized eligibility digest, and E3 reports *match* for every variable;
6. E5: the incident is still open;
7. the authorization binds the recorded deadline (`none` before the first activation) and the governing
   (earliest) deadline across all three layers has not passed;

then the check-mode items that hold at a start: the hardened unit is masked and not running; the fallback unit
is the installed fragment, unmasked, with no drop-ins; and nothing else refers to it (below).

**Eligibility.** E1 regenerates the manifest and compares it byte for byte with the signed one. It covers every
directory, file and symlink under `/root/classroom-economy` (Git-ignored files, the venv, `.pth` files,
bytecode, `instance/`): type, owner, mode, extended ACL, size and content digest, symlink targets and resolved
paths (with the resolved file's metadata and digest when it is outside the tree). The runtime configuration
`/root/classroom-economy/.env` is covered by path, owner, mode and ACL only, never by size or digest. It
covers the interpreter's packages (the system `python3.X`, its standard library, and every shared library
`ldd` reports for the interpreter, `lib-dynload` and every extension module in the tree), the gate artifacts
(unit, timers, script, `allowed_signers`) and the gate tools' packages, each `dpkg --verify`'d with the version
recorded. Because `dpkg --verify` sees only files a package owns, it also inventories every directory, file and
symlink under the interpreter's standard-library directory (`/usr/lib/python3.X`, `__pycache__` included), so an
added `sitecustomize.py` or rewritten bytecode is drift. E2: `alembic_version` holds exactly one row, the cutover head recorded in the signed manifest. E3:
each required variable (`SECRET_KEY`, `DATABASE_URL`, `FLASK_ENV`, `ENCRYPTION_KEY`, `PEPPER_KEY`,
`AUDIT_HMAC_KEY`, `TURNSTILE_SECRET_KEY`, `TURNSTILE_SITE_KEY`) of the preserved runtime configuration is
compared in memory with `/opt/classroom-economy/.env`; output is only *match*, *mismatch* or *missing* per
name; a value whose meaning is uncertain (escapes, `${…}`, inline comments, duplicates) is a mismatch, never a
false match; then `SELECT 1` with the preserved `DATABASE_URL`, passed to `psql` only through its environment.
Eligibility digest: `sha256("cth-fallback-eligibility-v1\ne1=<E1 manifest digest>\ne2=<head>\n")`, nothing
credential-derived.

**Activation recorder** (`ExecStartPost=`). At the first activation of the incident it writes the anchor
(exclusive create, never replaced), then the recorded and gate deadlines (anchor + 24h), the timer drop-in,
`daemon-reload`, and `enable --now` of both timers; it writes `state/armed` once that is verified. If it
fails after the anchor, the anchor stands and the next authorized start completes the arming from the anchor.
On every activation it verifies both timers are loaded, active, enabled, from the installed fragment, and the
deadline timer holds exactly the recorded deadline, and that the two services they start are loaded from the
installed fragment with no drop-ins (the continuing check repeats this). Last, it masks the fallback unit again, so that while the
fallback runs both runtimes are masked and a reboot starts neither. Any failure fails the start.

**Continuing check** (every 5 minutes; nothing to do while the fallback is not running). The governing
deadline has not passed; both timers are armed with the recorded deadline; E1–E3 produce the authorized
digest; E5; the hardened unit is masked and not running; the fallback unit is masked; no activation path.
Any failure, error or missing tool: stop and mask, recorded as fallback enforcement.

**Activation paths.** `systemctl show` reverse dependencies of the fallback unit are empty (`WantedBy`,
`RequiredBy`, `RequisiteOf`, `BoundBy`, `UpheldBy`, `TriggeredBy`, `ConsistsOf`, `OnFailureOf`, `OnSuccessOf`,
`ReloadPropagatedFrom`), and no file, symlink or `.d` directory in any systemd unit directory or D-Bus
system-services directory names `cth-root-fallback`, other than the installed fragment and its `/dev/null` mask.

## Install (cutover, §VII.D.1.4–1.5)

1. **Approver key, on the Mac mini, never on the droplet.** Only the public half is copied up:
   ```bash
   ssh-keygen -t ed25519 -f ~/cth-backup/fallback_approver_key -C cth-fallback-approver -N ''
   scp ~/cth-backup/fallback_approver_key.pub root@cth:/tmp/fallback_approver_key.pub
   ```
2. **Private directory and preserved unit evidence, on the droplet, as root** (then `rm -f
   /tmp/fallback_approver_key.pub`). Copy the root unit before it leaves `/etc/systemd/system`: the hardened
   unit installs under `/usr/local/lib/systemd/system` and moves the old one to `/root/cth-rollback` (#1965). If
   it has already moved, copy it and its drop-ins from there instead:
   ```bash
   install -d -m 0700 /root/cth-fallback /root/cth-fallback/{bin,state,inbox,used,evidence}
   cp -a /etc/systemd/system/classroom-economy.service /root/cth-fallback/evidence/   # and every drop-in
   cp -a /etc/systemd/system/classroom-economy.service.d /root/cth-fallback/evidence/ 2>/dev/null || true
   cp -a /root/release-gate /root/cth-fallback/evidence/release-gate
   printf 'cth-fallback-approver namespaces="cth-fallback" %s\n' "$(cut -d' ' -f1-2 < /tmp/fallback_approver_key.pub)" \
     > /root/cth-fallback/allowed_signers && chmod 0600 /root/cth-fallback/allowed_signers
   ```
3. **Render the unit** from the preserved unit (copy `cth_fallback.py` and `cth-root-fallback.service.in` from
   the merged SHA into the same directory first; verify their digests off-host):
   ```bash
   python3 -I -B ./cth_fallback.py render-unit --tree /root/classroom-economy \
     --unit /root/cth-fallback/evidence/classroom-economy.service \
     [--dropin /root/cth-fallback/evidence/classroom-economy.service.d/<each>.conf ...] > /tmp/cth-root-fallback.service
   ```
   It accepts only `ExecStart=<tree>/venv/bin/gunicorn` with allowlisted options and `wsgi:app`,
   `WorkingDirectory=<tree>`, root, and allowlisted non-secret `Environment=` names; anything else refuses,
   naming the key or option and never a value. Review the rendered unit. If it refuses, stop: the preserved
   unit needs an owner decision, not a widened allowlist.
4. **Install, masked**, the unit, timers and script (§VII.D.1.5.5):
   ```bash
   install -m 0644 /tmp/cth-root-fallback.service /usr/local/lib/systemd/system/cth-root-fallback.service
   install -m 0644 cth-fallback-{deadline,recheck}.{timer,service} /usr/local/lib/systemd/system/
   install -m 0700 cth_fallback.py /root/cth-fallback/bin/cth_fallback.py
   systemctl daemon-reload && systemctl mask cth-root-fallback.service
   printf 'incident=%s\n' '<CUTOVER-INCIDENT-ID>' > /root/cth-fallback/incident-open && chmod 0600 /root/cth-fallback/incident-open
   ```
   The timers stay disabled until the recorder arms them.
5. **Manifest (E1).** With everything above installed (E1 covers the gate artifacts, so it cannot be final
   before they are), and the cutover head known:
   ```bash
   /usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py manifest --cutover-head <alembic head>
   ```
   Copy `/root/cth-fallback/manifest` to private off-host storage, sign it there, and install the signature:
   ```bash
   ssh-keygen -Y sign -f ~/cth-backup/fallback_approver_key -n cth-fallback manifest   # writes manifest.sig
   install -m 0600 manifest.sig /root/cth-fallback/manifest.sig
   ```
   Pre-cutover check: `dpkg --verify` of the interpreter and gate-tool packages must print nothing (a modified
   conffile in one of them also refuses), and no credential-bearing file (`.env.*`, `.git-credentials`,
   `.pgpass`, `.netrc`, URL credentials in `.git/config`) may remain in the preserved tree.

## Operator procedures

All as root on the droplet, after `F='/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py'` (quoted, so `$F` runs the tool).

### Authorize a start (§VII.D.5.7.3)

1. `$F eligibility` prints the E1 manifest digest, E2 head, E3 status per variable, the eligibility digest and
   the recorded deadline (`none` before the first activation). Get the machine-id and the host key fingerprint
   (`ssh-keygen -l -E sha256 -f /etc/ssh/ssh_host_ed25519_key.pub`) by hand; they are private.
2. Off-host, write and sign the authorization (fields exactly these, one `key=value` per line, ASCII, final
   newline) with `ssh-keygen -Y sign -f ~/cth-backup/fallback_approver_key -n cth-fallback authorization`:
   ```text
   type=authorization
   version=1
   machine_id=<32 hex>
   host_key_fingerprint=SHA256:<43 chars>
   unit=cth-root-fallback.service
   incident=<cutover incident ID>
   r_finding=<R finding ID>
   r_attribution=established
   no_veto=no vetoing finding is unresolved and no SOP-SEC-001 V.4 response is open
   eligibility_digest=<64 hex from step 1>
   deadline=<none, or the recorded deadline YYYY-MM-DDTHH:MM:SSZ>
   not_after=<YYYY-MM-DDTHH:MM:SSZ>
   nonce=<22-128 of A-Z a-z 0-9 _ ->
   ```
3. Install it and start:
   ```bash
   install -m 0600 authorization authorization.sig /root/cth-fallback/inbox/
   systemctl mask classroom-economy.service
   systemctl unmask cth-root-fallback.service
   systemctl start cth-root-fallback.service
   ```
   A refusal leaves the unit failed and masked; read `/root/cth-fallback/record.log` for which check. Every
   start, including after a crash or a reboot, needs a new authorization.

### Extend the deadline (§VII.D.5.9.4)

Requires continuing necessity, current eligibility (executed by the command), an identified restoration path
and a finite later deadline, signed off-host:
```text
type=extension
version=1
incident=<ID>
previous_deadline=<the recorded deadline>
new_deadline=<later, future time>
r_finding=<R finding ID>
r_attribution=established
no_veto=no vetoing finding is unresolved and no SOP-SEC-001 V.4 response is open
restoration_cause=<plain text>
restoration_correction=<plain text>
restoration_owner=<plain text>
```
```bash
install -m 0600 extension extension.sig /root/cth-fallback/inbox/ && $F extend /root/cth-fallback/inbox/extension
$F layers
```
It writes the recorded deadline, then the gate's deadline, then the timer (the only real-time layer, last),
stopping at the first failure, then reads every layer back. It takes effect only when all three read back the
new deadline; until then the earliest layer governs (`layers` prints it), and the continuing check forces an
exit while the timer and the recorded deadline disagree.

### Revoke, or stop immediately

```bash
$F revoke /root/cth-fallback/inbox/revocation          # signed: type=revocation, version=1, incident=, reason=
$F stop --class S|D|U|H|R                               # the approver's immediate stop (§VII.D.5.11.4)
```
Both stop and mask. Neither touches Access: close it manually.

### Formal acceptance (§VII.D.5.10.3)

With the fallback stopped and every acceptance condition recorded, sign off-host:
```text
type=acceptance
version=1
incident=<ID>
statement=baseline validated, production execution coverage, staging functional coverage, residue stated
```
```bash
$F accept /root/cth-fallback/inbox/acceptance
```
It removes the incident-open marker first (ending every eligibility), masks the fallback unit, disables both
timers, uninstalls the unit, timers and deadline drop-in, and prints the preserved tree's final manifest digest.
Record that digest, then, in the same procedure, destroy the preserved material and the private artifacts:
`rm -rf /root/classroom-economy /root/cth-fallback` (by hand, after checking the paths). The `/dev/null` mask
link stays.
