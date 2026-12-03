# Dependency and host exposure triage — 2026-12-01

Baseline: `main` at `fe3873608`; production at `f4b1e3913`, checked over SSH at about 2026-12-02 05:40 UTC.
Production was only read: no installs, upgrades, restarts or configuration changes. Repository settings were read
through `gh api`; secrets were listed by name only. Advisory ranges come from the GitHub Advisory Database and
Chrome's release blog on the day of the check.

Each item separates two questions:

- **Affected:** is the installed version inside a vulnerable range?
- **Reachable:** does CTH run the vulnerable code with input someone could control?

"Unverified" means the evidence could not be read from here, not that the item is safe.

Authority: INV-CORE-000 §III.2, INV-ARC-005, SOP-SEC-001 and SOP-SEC-002. The one code change is the OIDC scope in
`deploy-status.yml` (§4.1), with its guard test.

## Summary

| # | Item | Affected | Reachable | Action |
|---|---|---|---|---|
| 4.1 | `id-token: write` granted to the whole status workflow | Yes | Yes, for code pushed to an in-repo branch (136 PR runs held it) | **Fixed here**, with a guard |
| 3.2 | Playwright 1.65.2's Chromium 159.0.8154.6 | Yes: built before the critical fixes in Chrome 158.0.8127.107 | Low in CI; real on the operator's computer, where the browser runs unsandboxed with credentials around it | Enable the sandbox; give the browser a minimal environment; move to the next Playwright release when it ships |
| 1.1 | pip 26.2.1's vendored certifi 2026.06.17 | Yes (GHSA-6q48-6c7w-9gw2, critical) | Yes, narrowly: pip loads the vendored bundle into its `truststore` context as well, so on Linux it trusts the emSign roots. Needs an on-path attacker holding a certificate from a compromised emSign intermediate | Upgrade pip to 26.3 in the production venv now, not at the next release |
| 5.7 | Ubuntu `redis-server` 6.0.16 (universe), the rate limiter | Yes: several post-2025 Redis advisories not patched | No remote path: loopback only, no SSRF to it found | Attach Ubuntu Pro (ESM), or move the limiter onto the 7.4 build |
| 4.2 | Repository-level SSH deploy keys and GCP identifiers | n/a | Readable by any in-repo branch's PR run; SSH needs Tailscale, which only `main` can use | Move to `production` environment secrets |
| 4.3 | Fork-PR approval: first-time contributors only | n/a | Approval policy, not a vulnerability | Consider "all outside collaborators" |
| X.1 | `easymde` from jsDelivr with no version and no SRI (production pages) | n/a | Yes: npm "latest" runs in teacher and student pages | Pin a version with SRI, or self-host |
| 1.3 | Self-hosting installs with Ubuntu's pip 22.0.2 | Yes: 7 pip advisories | Narrow: needs a malicious index response over TLS to pypi.org | Upgrade pip in the venv first; consider `--require-hashes` |
| 1.4 | urllib3 not pinned | No: 2.8.0 is fixed | — | Pin it so a fresh install cannot drift |
| 2.1 | Hugo 0.168.0 | Yes (GHSA-4whp, GHSA-r48v; moderate) | No: no `wrapperClass`, no vendored modules, trusted content | Upgrade to 0.170.0, verified compatible (§2.5) |
| 5.1 | Kernel 5.15.0-203 running; -204 installed | Unverified (what -204 fixes was not read) | — | Reboot; pending since 2026-11-20 |
| 5.2–5.6 | PostgreSQL 14.24, nginx 1.18.0-6ubuntu14.24, APT 2.4.15ubuntu0.1, needrestart 3.5-5ubuntu2.6, Tailscale 1.104.5 | No: current with the Ubuntu archive; no Tailscale advisory for 1.104 | — | Tailscale 1.104.7 at the next maintenance |

## 1. pip and certificate trust

| Environment | Python | pip | pip's own certifi / urllib3 | Runtime urllib3 / certifi |
|---|---|---|---|---|
| Production (`/root/classroom-economy/venv`) | 3.10.12 | 26.2.1 | 2026.06.17 / 2.7.0 | 2.8.0 / 2026.10.23 |
| Local dev (`.venv`) | 3.10.19 | 26.3 | 2026.10.23 / 2.8.0 | 2.8.0 / 2026.10.23 |
| Operator's backup venv | 3.14.8 | 26.2.1 | 2026.06.17 / 2.7.0 | — |
| CI | 3.10–3.13 (`actions/setup-python`) | Latest at run time where a step runs `pip install --upgrade pip`; otherwise the runner image's pip | Not pinned | Resolved at install |
| Self-hosting / staging | Ubuntu `python3.10` | 22.0.2+dfsg-1ubuntu0.7 (`python3-pip-whl`) | Debian-patched to `/etc/ssl/certs`; urllib3 1.26.8 | Resolved at install |

1. **Vendored CA bundle.** certifi before 2026.10.18 ships emSign roots whose intermediate keys were compromised
   (GHSA-6q48-6c7w-9gw2, critical). pip 26.2.1 vendors 2026.06.17, so it is **affected**; pip 26.3 vendors
   2026.10.23 and is fixed. **Reachable in production, narrowly.** An earlier draft of this report said it
   was not, on the reasoning that pip uses the system trust store; that was wrong.
   - pip 26.2.1 builds a `truststore` context unless `legacy-certs` is enabled
     (`pip/_internal/cli/index_command.py:98`), and Ubuntu's `ca-certificates` 20261130ubuntu0.22.04.1 holds no
     emSign certificate.
   - But pip's session still verifies with `verify=True`, so requests sets the connection's `ca_certs` to the
     vendored certifi bundle (`requests/adapters.py`, `cert_verify`), and urllib3 calls
     `context.load_verify_locations(ca_certs)` on that same context (`urllib3/util/ssl_.py`). On Linux,
     `truststore` verifies through OpenSSL with the context's store, so the vendored roots, emSign included, are
     trusted alongside the system's. Read from pip 26.3's source, whose code path is the same as 26.2.1's; not
     exercised on the droplet.
   - `REQUESTS_CA_BUNDLE`, `SSL_CERT_FILE`, `PIP_CERT` and every `pip.conf` are unset, which changes none of this.
   - Exploiting it needs a man-in-the-middle position on the droplet's path to `pypi.org` or
     `files.pythonhosted.org` and a certificate issued under a compromised emSign intermediate. pip runs there only
     during a release.
   The application's own certifi is 2026.10.23, which is fixed.
2. **pip advisories.** The newest pip advisory, GHSA-qwm4-qh6w-59xr, is fixed in 26.2.0, so 26.2.1 is clear. pip's
   vendored urllib3 2.7.0 is inside the ranges of GHSA-vxq7-64xx-v4gw, GHSA-8988-9cw3-xx77 and GHSA-gh4c-6fx4-qh6g
   (all fixed in 2.8.0). Each needs either an HTTPS proxy (none is configured) or a malicious server answering pip,
   which is pypi.org over verified TLS. Affected; not reachable.
3. **Self-hosting bootstrap.** `infra/self-hosting/host.py:283-285` creates the venv with `python3.10 -m venv` and
   then runs `pip --isolated install --index-url https://pypi.org/simple -r requirements.txt`, using Ubuntu's pip
   22.0.2 without upgrading it and without `--require-hashes`. Staging (`infra/staging/bootstrap.py`) runs the
   same installer.
   - The trust store is sound: Debian's patch points pip at `/etc/ssl/certs/ca-certificates.crt`.
   - pip 22.0.2 is affected by GHSA-4xh5-x5gv-qwph, GHSA-6vgw-5pg2-w6jp, GHSA-58qw-9mgm-455v,
     GHSA-jp4c-xjxw-mgf9, GHSA-wf93-45jw-7689, GHSA-qwm4-qh6w-59xr and the Mercurial one (GHSA-mq26-g339-26xf,
     which needs a `hg+` requirement CTH does not have). Each needs a malicious artifact or index response.
   - Without hashes, a compromised PyPI project could still add a new file to a pinned release and have it
     installed.
4. **urllib3** is not pinned in `requirements.txt`; it arrives through `requests==2.34.2`. Production has 2.8.0,
   which is clear of every listed advisory, but a fresh install takes whatever is current that day. CTH reaches
   urllib3 in two places:
   - the sysadmin-only Grafana proxy (`app/routes/system_admin.py:961`, `stream=True`, target `GRAFANA_URL`,
     default localhost);
   - the Passwordless API client (`app/utils/passwordless_client.py:145`, `:286`).
   Turnstile uses the standard library's `urllib`.
5. **Production releases.** `release-v2.yml:107` runs `pip install --requirement requirements.txt` in the existing
   venv and never upgrades pip, so production stays on pip 26.2.1 until someone upgrades it by hand.

## 2. Hugo

1. **Pinned version: 0.168.0 extended.** `docs-generator-proof/tools.lock.json` pins it by SHA-256, along with
   Hextra 0.13.0 and FlexSearch 0.8.143; `bootstrap.py` refuses a mismatch. Hextra is mounted from the verified
   tarball (`build.py:160`). Nothing is fetched through Hugo Modules, and there is no `_vendor` directory.
2. **Affected by two moderate advisories, both fixed in 0.170.0:**
   - GHSA-4whp-jx7j-xvrm: stored XSS through the highlight `wrapperClass` option;
   - GHSA-r48v-r4vw-h9v8: build-host file disclosure through vendored module metadata.
   **Not reachable:**
   - No document uses `wrapperClass`, and there is no vendored module metadata.
   - Content is the repository's own `docs/` tree. Goldmark's `unsafe: true` passes raw HTML through, so whoever
     can merge to `main` can already put script on the docs site.
3. **Who triggers builds.** `github-pages.yml` builds on `pull_request` (fork PRs included) with a read-only token
   and no secrets, and deploys only on push to `main` or a manual run; `id-token` is on the deploy job only.
   **No PR previews exist anywhere:** `docs-deploy.yml` is manual-only, and nothing uploads PR builds.
4. **Local builds.** `build.py` and `preview.py` run on the operator's computer. This session observed that the
   same computer has passwordless `ssh root@cth` (root on production) and an authenticated `gh` with push rights.
   DigitalOcean and Cloudflare credentials were not looked for: **owner to confirm.**
5. **Upgrade test to 0.170.0** (released 2026-11-13). Both downloads were verified against
   `hugo_0.170.0_checksums.txt`:
   - Linux: `hugo_extended_0.170.0_linux-amd64.tar.gz`, `0930754e…`.
   - macOS: the release no longer publishes an extended macOS package; the standard
     `hugo_0.170.0_darwin-universal.pkg` (`b9dfc437…`) builds the site.

   The macOS build: exit 0, no warnings, 242 files, the same count as 0.168.0. Against the 0.168.0 output:
   - every page names the new generator version;
   - five search-index entries now keep the text that follows a literal `<` (0.168.0 cut them short), which
     changes the search script's fingerprint, and so the `<script>` tag, on every page;
   - one page's meta tags escape `&` as `&amp;`.

   `check.py` gave identical output on both builds (exit 0, the same 16 existing source-heading warnings), and
   `test_proof.py` passed 15/15 on the 0.170.0 output. The upgrade means updating `tools.lock.json` (both URLs, and
   the macOS file name).

## 3. Playwright and Chromium

1. **Installed build.** `requirements.txt:34` pins `playwright==1.65.2`. The wheel's `browsers.json` installs
   Chromium and the headless shell at revision 1255: **Chrome for Testing 159.0.8154.6**, the first 159 beta, built
   2026-11-12.
   - Local `.venv` has 1.64.0 (Chromium 156.0.8078.4), drifted from the pin.
   - Production has the package (it is in `requirements.txt`) but no browser downloaded.
   - `pytest-playwright` is unpinned in `accessibility-gate.yml:68`.
2. **Security fixes.** **Affected.** Stable 158.0.8127.107 (2026-12-01) carries 229 security fixes, including
   critical ones reported up to 2026-11-25, for example:
   - CVE-2026-141722: use after free in Preload, reported 2026-11-25;
   - CVE-2026-141764: out-of-bounds read in Blink, reported 2026-11-24;
   - CVE-2026-141839: use after free in IndexedDB, reported 2026-11-23.

   A 2026-11-12 build cannot contain fixes reported after it. Beta is already at 159.0.8154.33.
3. **Privileged environment.**
   - Python Playwright passes the full process environment to the browser by default. Measured with a marker
     variable: every one of the 8 Chromium processes carried it, with or without the sandbox.
   - In CI the browser jobs hold only test keys and a read-only token, and no `id-token` (`accessibility-gate.yml`,
     `full-suite.yml`).
   - On the operator's computer, the same environment has the SSH agent socket, `gh` login and `.env`, and the
     disk holds keys to production.
4. **Sandboxing.** Playwright adds `--no-sandbox` unless `chromiumSandbox` is `true`. That is in its core bundle,
   in both 1.64 and 1.65.2, and no CTH test passes `chromium_sandbox`. **Every browser test runs unsandboxed.**
   - **macOS, with 1.65.2 and `chromium_sandbox=True`:** launch and page load worked, and no process carried
     `--no-sandbox` (browser, GPU, network service, renderer). By default, five processes carry it.
   - **Linux CI (`ubuntu-latest`, 24.04): unverified.** Ubuntu restricts unprivileged user namespaces through
     AppArmor, which the Chrome sandbox needs. Expect to need either an AppArmor profile or
     `kernel.apparmor_restrict_unprivileged_userns=0` on the runner.
5. **What the browser loads.** Tests open the app's own pages from a local server, but those pages fetch scripts
   from the internet: Turnstile (`challenges.cloudflare.com`, which cannot carry SRI), Passwordless 1.2.4 (with SRI)
   and jsDelivr assets. Tests block none of it. An exploit for the unsandboxed browser would have to come from one
   of those origins or from the app itself.

## 4. GitHub Actions

1. **`id-token: write` scope.** `deploy-status.yml` granted it to the whole workflow, which also runs on
   `pull_request`, so the `test` job could request a Google Cloud OIDC token while running the PR's code
   (`pip install -r requirements.txt`, `pytest`).
   - **Fixed here:** the workflow now grants `contents: read` and `packages: read`; only `deploy` (push to `main`
     or a manual run) holds `id-token: write`.
   - `github-pages.yml` already scoped it to `deploy`; no other workflow grants it.
   - **Guard:** `tests/guards/workflow_oidc_scope.py` and `tests/test_workflow_oidc_scope_guard.py` scan every
     workflow and are proven against eight near-miss violations (SOP-TEST-003 §IX.A). The suite fails twice on the
     old workflow and passes with the fix (73 passed, including `tests/test_status_deploy_workflow.py`); actionlint
     is clean.
   - Whether Google Cloud would have **accepted** a token from a PR run depends on the Workload Identity provider's
     attribute condition, which is not visible from GitHub: **owner to confirm.**
2. **Secrets and environments.**
   - `production` / `Production` allow only `main` and hold the Tailscale OAuth secret, host and `KNOWN_HOSTS`.
   - **Repository-level** secrets: `DO_DEPLOY_KEY`, `RELEASE_DEPLOY_KEY`, `DOCS_DEPLOY_KEY`,
     `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`.
   - A `pull_request` run from a branch in this repository reads its workflow file from that branch, and so could
     read repository secrets. Fork PRs get none.
   - The SSH keys reach production only over Tailscale, whose secret only `main` can use. A TCP connect from the
     operator's network to the droplet's public `:22` got no answer.
   - Moving the five secrets into `production` would close the gap.
3. **Repository settings** (`gh api`, read-only).
   - Public repository, forking allowed.
   - `allowed_actions: all`, SHA pinning not required by the repository; every `uses:` is pinned to a 40-character
     SHA anyway.
   - Default token read-only; workflows cannot approve PRs.
   - Fork-PR approval is required for **first-time contributors** only.
4. **History, not just the current branch.** All 182 `deploy-status` runs (2026-09-07 to 2026-11-30) came from this
   repository; none from a fork.
   - 136 were PR runs, from Dependabot and in-repo `codex/…`, `fix/…` and `consolidate/…` branches.
   - All 42 push runs and 3 of the 4 manual runs used commits that are ancestors of `main`.
   - The fourth manual run (36210668375, 2026-09-26) started from `codex/status-bursty-activity`. Its `deploy` job
     failed before any step: the environment's branch policy refused it.
5. **Untrusted PR code in jobs with credentials.**
   - No `pull_request_target` or `workflow_run` trigger, and no checkout of a PR head in a job that has secrets.
   - PR titles, bodies and branch names are never interpolated into `run:`; only `head.sha`, which is hex.
   - The PR-triggered `test` job ran PR code with `id-token`, which §4.1 fixes.

## 5. PostgreSQL and host

Read-only, Ubuntu 22.04.5 LTS. Unattended security upgrades are on: the package lists were refreshed 2026-11-30
and 2026-12-01, and the last run (2026-12-01 06:33) installed `ca-certificates`, `libevent` and `rsync`. None of
the packages below is listed as upgradable, so each matches the archive. Ubuntu Pro is **not attached**.

1. **Kernel:** running 5.15.0-203.213 (5.15.223). 5.15.0-204.214 was installed 2026-11-20, and
   `/var/run/reboot-required` has been set since then. Booted 2026-11-15.
2. **PostgreSQL:** 14.24 (`14.24-0ubuntu0.22.04.1`), `postgresql-common` 238. It listens on `127.0.0.1` and `::1`
   only (`listen_addresses = localhost`).
3. **nginx:** `1.18.0-6ubuntu14.24`.
4. **APT:** `2.4.15ubuntu0.1`.
5. **needrestart:** `3.5-5ubuntu2.6` (includes CVE-2026-124757).
6. **Tailscale:** 1.104.5 from `pkgs.tailscale.com`; 1.104.7 is available. No advisory in the database affects
   1.104.
7. **Redis.** Two servers:
   - **Student-setup store:** `/opt/cth-student-setup/redis-7.4.11/bin/redis-server`, started by
     `cth-student-setup.service` through the drop-in `binary.conf`.
     - **Provenance:** its `PROVENANCE` file names the official signed packages.redis.io jammy packages
       `6:7.4.11-1rl1~jammy1`, with the SHA-256 of both `.deb` files (#1788).
     - **Exposure:** Unix socket only; `User=redis`, `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`.
     - **Version:** upstream 7.4.12 (2026-10-26) fixes only a cluster-bus overflow in cluster mode, which this
       store does not use.
   - **Rate limiter:** Ubuntu's `redis-server` 5:6.0.16-1ubuntu1.2, from **universe**, on `127.0.0.1` and `::1`
     port 6379 (`protected-mode yes`, no password). The app uses it as `REDIS_URL=redis://localhost:6379`.
     - **Affected:** its changelog patches only CVE-2022-0543, CVE-2025-49844 and CVE-2026-81934. Later Redis
       advisories are not patched without Ubuntu Pro: the Lua integer overflow, out-of-bounds read and
       wrong-user issues, the HyperLogLog out-of-bounds write, and the RESTORE and unblock use-after-free.
     - **Not reachable remotely:** loopback only, and nothing in the app sends user-shaped Redis commands.
       The Grafana and Passwordless clients have fixed targets.
8. **Network and service account.**
   - `sshd` listens on all interfaces and UFW is inactive. The cloud firewall rule recorded in
     `PROD_AUDIT_2026-07-01.md` covers 80/443 only; port 22 did not answer from the operator's network. The full
     rule set is unverified.
   - The app service runs as `root` (`User=root`), which magnifies any code-execution flaw in it.

## X. Found along the way

1. **`easymde` is loaded unversioned and without SRI** (`cdn.jsdelivr.net/npm/easymde/dist/easymde.min.js` and
   `.css`) on `admin_edit_item.html`, `admin_process_claim.html`, `admin_store.html` and `student_submit_issue.html`.
   None of the 13 jsDelivr tags carries SRI. The CSP allows the whole `cdn.jsdelivr.net` origin
   (`app/__init__.py:1103`). Whatever npm next tags `latest` runs in teacher and student pages.
2. **Local Playwright drift:** `.venv` has 1.64.0 against the 1.65.2 pin.

## Recommended actions, in order

1. Merge the `deploy-status.yml` OIDC scope fix (this change). Confirm the Workload Identity provider's attribute
   condition requires `main` or the `production` environment.
2. Upgrade pip to 26.3 in the production venv before the next release runs `pip install` (§1.1).
3. Pin `easymde` to a version with SRI, or serve it from `static/`; add SRI to the other jsDelivr assets.
4. Run browser tests with `chromium_sandbox=True` and a minimal `env`, at least on the operator's computer. Test
   the sandbox on `ubuntu-latest` in CI. Move Playwright forward once a release ships a patched Chromium.
5. Reboot production into kernel 5.15.0-204 in a maintenance window.
6. Attach Ubuntu Pro (ESM) to the droplet, or point the rate limiter at the 7.4 Redis build.
7. Move `DO_DEPLOY_KEY`, `RELEASE_DEPLOY_KEY`, `DOCS_DEPLOY_KEY` and the two GCP identifiers into the
   `production` environment.
8. Have the self-hosting installer upgrade pip before installing. Pin `urllib3`.
9. Raise fork-PR approval to all outside collaborators.
10. Move Hugo to 0.170.0 (§2.5); upgrade Tailscale to 1.104.7.
