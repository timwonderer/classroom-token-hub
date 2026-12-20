---
title: Troubleshooting Login and Setup
description: Why sign-in fails, which credential goes where, and what to check before asking for help.
category: diagnostics
roles: [student]
related:
  - user-guides/diagnostics/student/classes
  - user-guides/diagnostics/student/support
---

# Troubleshooting Login and Setup

## If you cannot log in

- Are you using the exact username assigned during setup? (No nicknames).
- Are you entering your passphrase, not your PIN? Sign-in uses your passphrase.
- Did you complete setup in this order? Claim account -> create username -> set PIN/passphrase.
- Did the CAPTCHA (Turnstile) load and verify before login?
- Are you trying to use a join code to log in? Join codes are only for claiming or adding classes, not logging in.
- Are you typing your passphrase exactly? It is case-sensitive, and the spaces between words count.

## What to expect

- You are asked to log in again about 10 minutes after you logged in, even while you were using the app. Student sign-ins last 10 minutes from login, however active you are.
- You are asked to finish setup if your claimed seat does not have active login credentials yet.
- Login is temporarily blocked after too many attempts (rate limit).
- You see **I need a student account** on the sign-in page. That is where you claim the roster seat your teacher created.

## When to report an issue

If you've checked everything above and the problem is still occurring, tell your teacher in person. **Help & Support** only opens after you sign in, so you can't use it while you're locked out.

- Tell them the error text and whether you used your saved username. Do not share your passphrase or PIN.
- Tell them whether the CAPTCHA widget appeared and was checked.
- Tell them whether you completed the setup flow before logging in.
- Once you can sign in, use **Help & Support → Report an Issue** for other problems.
