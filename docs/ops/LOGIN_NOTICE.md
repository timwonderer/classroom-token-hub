# Login Page Notices

Two independent notices can show above the sign-in form on the student
(`/student/login`) and teacher (`/admin/login`) login pages: the **maintenance
notice** and one **general operational notice**. Neither needs a deploy or a
restart, and each hides itself when it expires. Posting or clearing one never
changes the other.

They are advisory: only people who open a login page see them, and nothing
records who saw them. Governing rules: `DOM-OPS-001` §In-Application Operational
Notices; when to use them: `SOP-OPS-001` §VI.

## Post a maintenance notice

1. GitHub → **Actions** → **Login page notice** → **Run workflow** (branch `main`).
2. Set **action** to `post`.
3. **message**: plain-language text, up to 1000 characters. Say what is affected
   and what to do, for example: *Classroom Token Hub will be down for maintenance
   Saturday, Oct 10, 8–10 PM Pacific. Balances and purchases are not affected.*
4. **expires_at**: when the notice should disappear, as `YYYY-MM-DD HH:MM`, for
   example `2026-10-10 22:00`. Usually the end of the maintenance window.
5. **timezone**: the zone `expires_at` is written in (default `America/Los_Angeles`).

The run fails before touching production if the message is empty, the time is
malformed, or it is already in the past. Posting again replaces the current notice.

## Post a general operational notice

1. GitHub → **Actions** → **Operational notice** → **Run workflow** (branch `main`).
2. Set **action** to `post`.
3. **level**: the level fixes the label, icon and color; you choose nothing else.

   | Level | Shows as | Use for |
   |---|---|---|
   | Update | blue *info* card, "Update: …" | something changed or is new |
   | Reminder | steward-blue card, *notifications* icon, "Reminder: …" | something people already know about and should not forget |
   | Heads Up | gold *warning* card, "Heads up: …" | something coming that may affect people |
   | Urgent | red *error* card, "Urgent: …" | something affecting people now, with what to do |

4. **title**: plain text, one line, up to 120 characters. Shown bold after the label.
5. **description**: plain text, up to 1000 characters. Say what is affected and what
   to do. No links, personal or class details, or requests to enter a password.
6. **expires_at** and **timezone**: as for the maintenance notice.

The host refuses the notice (and keeps the current one) if any field is outside
the contract, whatever the workflow accepted. Posting again replaces the current
general notice.

## Clear a notice early

Run the same workflow (**Login page notice** or **Operational notice**) with
**action** set to `clear`. It clears only that workflow's notice.

## How it works

- `.github/workflows/login-notice.yml` (production environment) connects over
  Tailscale like the release workflow and writes
  `~/classroom-economy/instance/login_notice.json` atomically:
  `{"message": "...", "expires_at": "<UTC ISO 8601>", "posted_at": "..."}`.
- `instance/` is gitignored and untouched by a release (`git reset --hard`,
  `git clean -fd docs/`), so a notice survives deploys.
- `app/utils/login_notice.py` reads the file only when a login page renders
  (`templates/macros/login_notice.html`). A missing, malformed or expired file
  shows nothing; it never breaks sign-in. `LOGIN_NOTICE_PATH` overrides the path.
- The text is rendered escaped, as plain text.
- `.github/workflows/operational-notice.yml` writes
  `instance/operational_notice.json` the same way:
  `{"level": "...", "title": "...", "description": "...", "expires_at": "...", "posted_at": "..."}`.
  The forced command on the production key (`infra/release-gate/guarded-ci.sh`)
  checks that whole contract itself before writing; the reader checks it again
  and shows nothing if it fails. `OPERATIONAL_NOTICE_PATH` in the app config
  overrides the path (tests use it).
- The general notice needs the `guarded-ci.sh` that knows its command shape to be
  installed on the host. That happens only with the service-account cutover
  (`infra/release-gate/README.md`). Until then the run fails at **Write notice
  on production** and nothing changes; do not dispatch it.
