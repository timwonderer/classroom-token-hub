# Droplet-side release gate

Blocks `release-v2.yml`'s SSH calls to production unless the Cloudflare Access gate is actually
closed and a real, fresh, signed backup/restore evidence file exists — enforced by `sshd` itself, not
by anything in this repository. Background and rationale: `guarded-deploy.sh`'s header comment, and
`SOP-DEP-002` §VII.A. A second script, `guarded-ci.sh`, restricts the other production SSH key
(`DO_DEPLOY_KEY`) to the two unrelated operations it's actually used for — see its own header comment
and step 5 below for why that's part of the same gate, not a separate concern.

This exists because nothing on the GitHub side can be a real gate here: the repository has one
collaborator, and every session acting on the owner's behalf authenticates as that same account, with
a connector scope that cannot be narrowed further (confirmed 2026-10-29). A check that lives in
`release-v2.yml`, a repo secret, or a GitHub environment's required reviewers is editable or
satisfiable by the same identity it's meant to stop. A check enforced by `sshd` on the droplet, from a
file that `git reset --hard` never touches and that no PR can reach, is not.

**This gate needs its own SSH key, not the shared `DO_DEPLOY_KEY`.** `DO_DEPLOY_KEY` also
authenticates `login-notice.yml` and `tailscale-ssh-smoke-test.yml`, and `guarded-deploy.sh` only ever
recognizes `release-v2.yml`'s three exact command shapes — anything else is refused. Forcing
`guarded-deploy.sh` onto the existing `DO_DEPLOY_KEY` line would therefore also silently break those
two other workflows the moment it's installed. `release-v2.yml` was switched (alongside this install)
to a new, dedicated secret, `RELEASE_DEPLOY_KEY`.

**Restricting the new key is not enough on its own — `DO_DEPLOY_KEY` itself has to be restricted too.**
`DO_DEPLOY_KEY` is a repository secret: any workflow in this repository can use it, which means any
session able to edit a workflow (the same identity the whole gate exists to constrain, per the
background above) can point `release-v2.yml` back at `DO_DEPLOY_KEY`, or add a new workflow step that
uses it, and deploy with no gate at all — restricting only `RELEASE_DEPLOY_KEY` would leave that door
wide open. Before `DO_DEPLOY_KEY` had any forced command, this was already true of it in general: it
had unrestricted root access, not just access to the two things the workflows that use it actually
need. Step 6 below closes this by giving `DO_DEPLOY_KEY` its own forced command,
`guarded-ci.sh`, restricted to exactly the smoke test and the login-notice writes/clears — a deploy
attempt sent over this key is refused there regardless of which workflow sent it.

## One-time install, on the droplet, as root

1. **Signing key, generated on the Mac mini, never on the droplet:**

   ```bash
   ssh-keygen -t ed25519 -f ~/cth-backup/evidence_signing_key -C cth-release-evidence -N ''
   ```

   The private key stays at `~/cth-backup/evidence_signing_key` and is never copied anywhere, including
   off-host backup storage. Only `prerelease.sh evidence` (run by hand from the Mac mini) uses it.

2. **Allowed signers file.** The public key only exists on the Mac mini (from step 1); the
   `allowed_signers` file it builds is consumed on the droplet. These are two different machines —
   run each part where it's labeled, not both on the droplet.

   **On the Mac mini**, copy the `.pub` file up:

   ```bash
   scp ~/cth-backup/evidence_signing_key.pub root@cth:/tmp/evidence_signing_key.pub
   ```

   **On the droplet, as root**, build `allowed_signers` from the file you just copied up, then remove it:

   ```bash
   install -d -m 0700 /root/release-gate /root/release-gate/evidence
   printf 'cth-release-evidence namespaces="cth-release" %s\n' "$(cut -d' ' -f1-2 < /tmp/evidence_signing_key.pub)" \
     > /root/release-gate/allowed_signers
   chmod 600 /root/release-gate/allowed_signers
   rm -f /tmp/evidence_signing_key.pub
   ```

   Only the public key ever crosses the network; the private key in step 1 never leaves the Mac mini.

3. **Both gate scripts**, copied by hand — not deployed, not symlinked. Do **not** `git pull` or
   `git reset` the droplet's `/opt/classroom-economy` checkout to get these files: that checkout is
   production app code, pinned to the last deployed revision by the release SOP, and advancing it
   outside a real release is exactly the kind of unreviewed change this gate exists to prevent. These
   files were added after the droplet's current deployed revision, so they may not even be present
   there yet.

   **On the Mac mini**, from this repo (make sure it's on `main`, post-merge of the PRs that added
   these files), copy both scripts up:

   ```bash
   scp infra/release-gate/guarded-deploy.sh infra/release-gate/guarded-ci.sh root@cth:/tmp/
   ```

   **On the droplet, as root**, install both from the copies and remove the copies:

   ```bash
   install -d -m 0700 /root/release-gate
   install -m 0700 -o root -g root /tmp/guarded-deploy.sh /root/release-gate/guarded-deploy.sh
   install -m 0700 -o root -g root /tmp/guarded-ci.sh /root/release-gate/guarded-ci.sh
   rm -f /tmp/guarded-deploy.sh /tmp/guarded-ci.sh
   ```

   The `install -d` is harmless to repeat if step 2 already created the directory. Re-run this step
   whenever either script changes in the repository; nothing does it automatically, by design.

4. **A dedicated SSH key for `release-v2.yml`, generated on the Mac mini, never on the droplet** — this
   is a different key from the evidence signing key in step 1, and different again from the shared
   `DO_DEPLOY_KEY`:

   ```bash
   ssh-keygen -t ed25519 -f ~/cth-backup/release_deploy_key -C cth-release-deploy -N ''
   ```

   **In GitHub**, add the private key as a new repository secret named `RELEASE_DEPLOY_KEY` (Settings →
   Secrets and variables → Actions → New repository secret; paste the full contents of
   `~/cth-backup/release_deploy_key`). `release-v2.yml` already points at this secret name.

   **On the droplet, as root**, append the public half as a brand-new line in
   `/root/.ssh/authorized_keys` — do not touch the existing `DO_DEPLOY_KEY` line or any other line, and
   put the forced-command prefix on it from the start, since nothing else will ever use this key. The
   line is the prefix below, a single space, then the *entire, unmodified contents* of
   `~/cth-backup/release_deploy_key.pub` (which already starts with `ssh-ed25519` — don't type that
   token again or it will be duplicated). Easiest done by copying the `.pub` file to the droplet and
   building the line there in one command:

   Mac mini:
   ```bash
   scp ~/cth-backup/release_deploy_key.pub root@cth:/tmp/release_deploy_key.pub
   ```

   Droplet, as root (back up the file first):
   ```bash
   cp /root/.ssh/authorized_keys /root/.ssh/authorized_keys.bak
   sed -i -e '$a\' /root/.ssh/authorized_keys   # the file may lack a final newline; >> would join the new key onto the last line
   printf 'command="/root/release-gate/guarded-deploy.sh",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty %s\n' \
     "$(cat /tmp/release_deploy_key.pub)" >> /root/.ssh/authorized_keys
   rm -f /tmp/release_deploy_key.pub
   ```

   The resulting line looks like:

   ```text
   command="/root/release-gate/guarded-deploy.sh",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty ssh-ed25519 AAAA... cth-release-deploy
   ```

5. **Restrict the existing `DO_DEPLOY_KEY` line too, on the droplet, as root.** This is not optional —
   see "Restricting the new key is not enough on its own" above. Find `DO_DEPLOY_KEY`'s line in
   `/root/.ssh/authorized_keys` (the one key `login-notice.yml` and `tailscale-ssh-smoke-test.yml` use;
   back the file up first, e.g. `cp /root/.ssh/authorized_keys /root/.ssh/authorized_keys.bak`) and
   prefix that line with:

   ```text
   command="/root/release-gate/guarded-ci.sh",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty
   ```

   Keep everything after that prefix — key type, base64 blob, comment — exactly as it was. Don't touch
   the new `RELEASE_DEPLOY_KEY` line from step 4, or any other line.

6. **Verify before relying on either key.** From a shell that is NOT either key (your own login),
   confirm both lines look right and the rest of the file is unchanged, then:

   - Over the new `RELEASE_DEPLOY_KEY` (a manual `workflow_dispatch` of `release-v2.yml`, or `ssh -i
     ~/cth-backup/release_deploy_key root@cth '...'` with one of its three known commands): with no
     evidence uploaded yet and/or the gate open, any command should fail with `guarded-deploy: ...` on
     stderr. After a real `prerelease.sh backup && counts && restore && evidence <sha>` run with the
     gate closed, the same commands should succeed.
   - Over `DO_DEPLOY_KEY`: `login-notice.yml` and `tailscale-ssh-smoke-test.yml` should still work
     exactly as before (confirm with a real `workflow_dispatch` of each, or the equivalent `ssh`
     commands). A deploy-shaped command sent over this key — e.g. `ssh -i <DO_DEPLOY_KEY private key
     file> root@cth "RELEASE_REVISION='<40 hex chars>' bash -s"` — should fail with `guarded-ci: command
     does not match a known CI operation`, proving the loophole this closes is actually closed.

   Confirm all of this before the next scheduled release, not during one.

## Moving to the login notice with levels

The new login notice (`DOM-OPS-001` §Login Page Notice) is put in place beside the old one, confirmed there,
and only then cut over to. The two share nothing on the host:

| | Previous notice | Notice with levels |
|---|---|---|
| Workflow | `login-notice.yml` | `login-page-notice.yml` |
| Command | `NOTICE_PAYLOAD='<base64>' bash -s` | `LOGIN_NOTICE_PAYLOAD='<base64>' bash -s` |
| File in `instance/` | `login_notice.json` | `login_page_notice.json` |
| Shown by | releases up to v2.8.0 | later releases |

This does not wait for the service-account cutover. `guarded-ci.sh` asks systemd which directory
`classroom-economy` runs from and accepts only `/root/classroom-economy` or `/opt/classroom-economy`.

**1. Put it in place.** Merge the change. Production is unaffected: the old workflow, the installed script and
the running release are all still the old ones.

**2. Run the new gate beside the old.** Install `guarded-ci.sh` **alone**. Do not follow step 3 of the one-time
install: it also installs the repository's `guarded-deploy.sh`, which is the post-service-account copy and would
refuse every release. On the droplet, as root:

```bash
systemctl show -p WorkingDirectory --value classroom-economy
cp -p /root/release-gate/guarded-ci.sh /root/release-gate/guarded-ci.sh.bak
```

If the first command prints neither directory above, stop. Otherwise copy `infra/release-gate/guarded-ci.sh` up
from a checkout of merged `main` and install it:

```bash
install -m 0700 -o root -g root /tmp/guarded-ci.sh /root/release-gate/guarded-ci.sh && rm -f /tmp/guarded-ci.sh
sha256sum /root/release-gate/guarded-ci.sh
```

The digest must equal `shasum -a 256 infra/release-gate/guarded-ci.sh` in that checkout.

**3. Confirm, before any release.** The running release does not read the new file, so nobody sees these posts:

- `tailscale-ssh-smoke-test.yml` works, and `login-notice.yml` still posts and clears (a post is visible to users);
- `login-page-notice.yml` with `post` writes `login_page_notice.json` with the text given, and `clear` removes it;
- a post the contract refuses (for example a 121-character title, sent by hand over the key) fails with
  `guarded-ci: login notice ...` and leaves the current file untouched;
- a deploy-shaped command over this key is still refused (step 6).

If anything fails, reinstall the `.bak` copy. The old notice then works as it did before.

**4. Cut over.** Release a revision that contains the change. The login pages now read the new file, and an old
notice stops showing, so post its replacement with `login-page-notice.yml` before the release. Confirm it shows on
both login pages and clears. Rolling back to v2.8.0 brings the old notice back with no change to the gate.

**5. Retire the old notice.** Only once step 4 is confirmed, and in its own change: delete `login-notice.yml`,
remove the `NOTICE_PAYLOAD` operation from `guarded-ci.sh`, reinstall the script, and delete
`instance/login_notice.json`. After the service-account cutover, a change to the script follows the
artifact-update procedure below.

`tests/test_guarded_ci_login_notice.py` runs this script itself in CI. It does not prove what is installed on the
droplet; only the digest and step 3 do.

## Documentation publication (SOP-DEP-003)

A third key, `DOCS_DEPLOY_KEY`, lets `docs-deploy.yml` publish `docs/user-guides/` from a commit on main as
a separate documentation artifact, and nothing else. Its forced command, `guarded-docs.sh`, runs
`docs_publish.py`. Both files are installed root-owned beside `guarded-deploy.sh`, outside the checkout, for
the same reason. Each publication shares `deploy.lock` with `guarded-deploy.sh`, so a release and a
publication never interleave. Re-install `guarded-deploy.sh` from this repository as well: its copy now takes
that lock.

1. **Install the scripts** from a reviewed checkout on the Mac mini that contains them (main at or after
   #1870). Copy them rather than checking anything out on the droplet: its checkout stays at the deployed
   release, which may predate these files.

   ```bash
   scp infra/release-gate/guarded-docs.sh infra/release-gate/docs_publish.py infra/release-gate/guarded-deploy.sh root@cth:/tmp/
   ```

   Droplet, as root. The `diff` should show only the added `flock` lines in `do_deploy`:
   ```bash
   diff /root/release-gate/guarded-deploy.sh /tmp/guarded-deploy.sh
   install -o root -g root -m 0700 /tmp/guarded-docs.sh /tmp/docs_publish.py /tmp/guarded-deploy.sh /root/release-gate/
   rm -f /tmp/guarded-docs.sh /tmp/docs_publish.py /tmp/guarded-deploy.sh
   install -d -o root -g root -m 0755 /srv/cth-docs /srv/cth-docs/releases
   ```

2. **Create the key** on the Mac mini, add it to GitHub as the repository secret `DOCS_DEPLOY_KEY`, and
   append its forced-command line, exactly as for `RELEASE_DEPLOY_KEY` above:

   ```bash
   ssh-keygen -t ed25519 -f ~/cth-backup/docs_deploy_key -C cth-docs-deploy -N ''
   scp ~/cth-backup/docs_deploy_key.pub root@cth:/tmp/docs_deploy_key.pub
   ```

   Droplet, as root:
   ```bash
   cp /root/.ssh/authorized_keys /root/.ssh/authorized_keys.bak
   sed -i -e '$a\' /root/.ssh/authorized_keys   # the file may lack a final newline; >> would join the new key onto the last line
   printf 'command="/root/release-gate/guarded-docs.sh",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty %s\n' \
     "$(cat /tmp/docs_deploy_key.pub)" >> /root/.ssh/authorized_keys
   rm -f /tmp/docs_deploy_key.pub
   ```

   Check that each key is on its own line with its own forced command, then, from the Mac mini, that the key
   reaches the forced command (it prints `docs transport ready on …`):
   ```bash
   awk '{match($0,/command="[^"]*"/); print NR": "(RSTART?substr($0,RSTART,RLENGTH):"(no forced command)")"  "$NF}' /root/.ssh/authorized_keys
   ```
   ```bash
   ssh -i ~/cth-backup/docs_deploy_key -o IdentitiesOnly=yes root@cth transport-check
   ```

3. **First publication, in two passes.** Steps 1 and 2 can be done at any time; this step cannot. Start it
   only once the **deployed** application release reads `CTH_USER_GUIDES_DIR` (the first release after
   v2.6.0). An earlier release ignores the variable and keeps serving its bundled guides, yet the final check
   would still pass, because it reads the variable from the service's environment, not from what the app
   serves. A good moment is that release's maintenance window, before the gate reopens, so the restart below
   happens while the gate is closed. The application can only be pointed at `/srv/cth-docs/current` once it
   exists.
   1. Dispatch `docs-deploy.yml` with the deployed release's SHA. It publishes and switches `current`, then
      reports that the service does not serve the artifact yet. That report is expected on this pass only.
   2. Point the service at the artifact with a systemd drop-in, which a deploy's `git reset` cannot
      remove:

      ```bash
      systemctl edit classroom-economy   # add under [Service]:  Environment=CTH_USER_GUIDES_DIR=/srv/cth-docs/current/docs
      systemctl restart classroom-economy
      ```

   3. Dispatch `docs-deploy.yml` with the same SHA again. It reuses the artifact and now passes every check,
      including that the running service serves guides from `/srv/cth-docs/current/docs`.

To stop using the artifact, remove the drop-in and restart. The service then serves the guides in its checkout.

## Drift check (SPEC-OPS-008 B8 and B10)

`drift_check.py` checks the hand-installed state that the release path depends on, after the service-account
cutover. `guarded-deploy.sh` runs it twice on every release, and a failure stops the release:

- **`preflight <SHA>`**, before any root step (SOP-DEP-002 §VII.A step 3). B8: `classroom-economy.service` loads
  from exactly `/usr/local/lib/systemd/system/classroom-economy.service`, with no drop-in loaded or waiting on disk
  and nothing newer on disk than what systemd loaded. B10: every hand-installed artifact matches the owner-signed
  artifact manifest (digest, owner, mode, no extended ACL, no symlink) and the repository copy at the deployed
  revision, or an approved transition (below). Before git reads the checkout as root, `.git` must be root-owned,
  unwritable by others, free of symlinks, and its config must set nothing that runs a program or fetches (B9);
  git runs with every transport and lazy fetching disabled. It also names any artifact that `<SHA>` changes, when
  `<SHA>` is already in the checkout. `guarded-deploy.sh` runs it after its own trust checks.
- **`postflight <SHA>`**, after the restart (step 10). The checkout is at `<SHA>`; B8; B10 against `<SHA>`'s
  repository copies; the `cthapp` account (B1); the effective properties `systemctl show` reports (B1–B3, B5); and
  the identity, groups, capabilities and `NoNewPrivs` of every process in the service's cgroup (B4). A failure
  fails the release run, and Access stays closed.

The operator also runs the preflight by hand at step 3, before closing the gate:
`/usr/bin/python3 -I -B /root/release-gate/drift_check.py preflight <SHA>`.

Its output names paths, checks and results only. It never prints file content, an environment value or a
credential-derived digest. The artifact digests it prints are of reviewed repository files and units.

**Limits.** It runs on the same host, as root, as what it checks, and it establishes state only when it runs. The
systemd values it reads are confirmed by the staging rehearsal, not by the repository tests.

### One-time install, at the cutover

1. **Approver key, on the Mac mini.** A key used only to sign artifact manifests:

   ```bash
   ssh-keygen -t ed25519 -f ~/cth-backup/artifact_approver_key -C cth-artifact-approver -N ''
   scp ~/cth-backup/artifact_approver_key.pub root@cth:/tmp/artifact_approver_key.pub
   ```

   Droplet, as root:

   ```bash
   printf 'cth-artifact-approver namespaces="cth-artifacts" %s\n' "$(cut -d' ' -f1-2 < /tmp/artifact_approver_key.pub)" \
     > /root/release-gate/artifact_signers
   chmod 600 /root/release-gate/artifact_signers
   rm -f /tmp/artifact_approver_key.pub
   ```

2. **Install `drift_check.py`** with the other gate scripts (step 3 above), root-owned 0700:
   `install -m 0700 -o root -g root /tmp/drift_check.py /root/release-gate/drift_check.py`.

3. **Sign the first manifest** through the artifact-update procedure below, once every artifact is installed.

### Artifact-update procedure (SOP-DEP-002 §VII.D.4)

Every change to a hand-installed artifact (the production unit, a gate script, `drift_check.py` itself, or a root
fallback file) goes through these steps. A release that changes one fails its postflight until they are done.

1. **Install** each changed artifact from the repository at the merged SHA, with the owner and mode
   `drift_check.py` lists for it. If a unit file changed, run `systemctl daemon-reload` afterwards: B8 refuses a
   unit whose file on disk is newer than what systemd loaded (`NeedDaemonReload=yes`). The running service keeps
   its old settings until the release restarts it.
2. **Write the new manifest on the droplet:**
   `/usr/bin/python3 -I -B /root/release-gate/drift_check.py manifest <SHA>`. It writes
   `/root/release-gate/artifacts.manifest.new` and prints it.
3. **Verify off-host.** Copy the `.new` file to the Mac mini. In a clean checkout of this repository at `<SHA>`:
   `python3 -I -B infra/release-gate/drift_check.py verify-manifest --repo . artifacts.manifest.new`. Every
   repository-backed artifact must match. The rendered fallback unit is not in the repository: compare its digest
   with the file `cth_fallback.py render-unit` produced. For a change to `drift_check.py` or a gate script itself,
   this off-host check is the verification for that change, and the record says so.
4. **Sign off-host and install:**

   ```bash
   ssh-keygen -Y sign -f ~/cth-backup/artifact_approver_key -n cth-artifacts artifacts.manifest.new
   scp artifacts.manifest.new artifacts.manifest.new.sig root@cth:/tmp/
   ```

   Droplet, as root:

   ```bash
   install -m 0600 /tmp/artifacts.manifest.new /root/release-gate/artifacts.manifest
   install -m 0600 /tmp/artifacts.manifest.new.sig /root/release-gate/artifacts.manifest.sig
   rm -f /tmp/artifacts.manifest.new /tmp/artifacts.manifest.new.sig /root/release-gate/artifacts.manifest.new
   ```

5. **Check:** `drift_check.py preflight <SHA>` passes.

When the artifacts change with a release, do steps 1–4 before that release, at its SHA. The deployed checkout
is still at the previous release, so the preflight accepts an artifact that differs from it only when the release
is exactly the signed manifest's revision, and names it as an approved transition. The postflight then checks it
against the released SHA.

Any production configuration change made outside a release or this procedure is drift (§VII.D.4). It is recorded
and corrected before the next release.

## What's deliberately not in this repository

`/root/release-gate/guarded-deploy.sh` and `/root/release-gate/guarded-ci.sh` (the installed copies),
`/root/release-gate/allowed_signers`, `/root/release-gate/artifact_signers`, the signed artifact manifest,
`~/cth-backup/evidence_signing_key` and `~/cth-backup/artifact_approver_key` on the Mac mini, and
`~/cth-backup/release_deploy_key` (private half) on the Mac mini never appear in git — nor does the
`RELEASE_DEPLOY_KEY` secret value, which only GitHub and the Mac mini ever hold. The files in this repo
are the reviewable source for step 3 above, kept in sync by hand. If either drifts from what's actually
installed, the installed copy — not this file — is what's really protecting production; re-run step 3
after any change to either script.
