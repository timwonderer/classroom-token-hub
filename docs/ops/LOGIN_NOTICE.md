# Login Page Notice

One short notice shown above the sign-in form on the student (`/student/login`)
and teacher (`/admin/login`) login pages. It needs no deploy and no restart, and
it hides itself when it expires.

It is advisory: only people who open a login page see it, and nothing records who
saw it. It is not the maintenance gate (that is the Cloudflare Access gate) and is
visible only while the gate is open. Governing rules: `DOM-OPS-001` §Login Page
Notice; when to use it: `SOP-OPS-001` §VI.

## Post a notice

1. GitHub → **Actions** → **Login page notice (levels)** → **Run workflow** (branch `main`).
2. Set **action** to `post`.
3. **level**: the level fixes the label, icon and color; you choose nothing else.

   | Level | Shows as | Use for |
   |---|---|---|
   | Update | blue *info* card, "Update: …" | something changed or is new |
   | Reminder | steward-blue card, *notifications* icon, "Reminder: …" | something people already know about and should not forget |
   | Heads Up | gold *warning* card, "Heads up: …" | something coming that may affect people, such as scheduled maintenance |
   | Urgent | red *error* card, "Urgent: …" | something affecting people now, with what to do |

4. **title**: plain text, one line, up to 120 characters. Shown bold after the label,
   for example *Scheduled maintenance Saturday*.
5. **description**: plain text, up to 1000 characters. Say what is affected and what
   to do, for example: *Classroom Token Hub will be down Saturday, Oct 10, 8–10 PM
   Pacific. Balances and purchases are not affected.* No links, personal or class
   details, or requests to enter a password.
6. **expires_at**: when the notice should disappear, as `YYYY-MM-DD HH:MM`, for
   example `2026-10-10 22:00`.
7. **timezone**: the zone `expires_at` is written in (default `America/Los_Angeles`).

The run fails before touching production if a field is missing, too long, or not
plain text, or the time is malformed or already past. The host then checks the
whole notice again and refuses it (keeping the current one) if anything is outside
the contract, whatever the workflow accepted. Posting again replaces the current
notice.

## Clear a notice early

Run the same workflow with **action** set to `clear`.

## How it works

- `.github/workflows/login-page-notice.yml` (production environment) connects over
  Tailscale like the release workflow and sends the notice to the forced command
  on `DO_DEPLOY_KEY` (`infra/release-gate/guarded-ci.sh`), which validates it and
  writes `instance/login_page_notice.json` atomically:
  `{"level": "...", "title": "...", "description": "...", "expires_at": "<UTC>", "posted_at": "<UTC>"}`.
- `instance/` is gitignored and untouched by a release (`git reset --hard`,
  `git clean -fd docs/`), so a notice survives deploys.
- `app/utils/login_notice.py` reads the file only when a login page renders
  (`templates/macros/login_notice.html`). A missing, malformed, expired or
  out-of-contract file shows nothing; it never breaks sign-in.
  `LOGIN_NOTICE_PATH` overrides the path.
- The text is rendered escaped, as plain text.

## While the previous notice is still in place

The older **Login page notice** workflow (`login-notice.yml`) stays until this one is confirmed in
production, and each has its own command and file. Releases up to v2.8.0 show only the
older notice; later releases show only this one. The rollout steps are in `infra/release-gate/README.md`.
