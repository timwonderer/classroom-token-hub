---
title: Login and Account Security Troubleshooting
description: Resolving teacher sign-in, two-factor, and registration problems.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/onboarding
---

# Login and Account Security Troubleshooting

## Cannot log in

### Symptoms

- Login fails with an "Invalid credentials" error.
- TOTP codes are rejected.
- You are locked out of the system.

### What to check

**Incorrect credentials**

- **Check:** Ensure you are using the correct username and current authenticator code, or the correct registered passkey.
- **Fix:** Double-check spelling, try a fresh authenticator code, or use a registered passkey if one is available.

**Unsynchronized TOTP clock**

- **Check:** Compare the time on your authenticator device with the actual time.
- **Fix:** Time drift breaks TOTP. Sync the clock in your authenticator app settings (e.g., Google Authenticator -> Settings -> Time correction for codes).

**Rate limiting active**

- **Check:** Did you fail login multiple times in a row?
- **Fix:** Too many attempts trigger a short rate limit. Wait 5-10 minutes before trying again. Submitting the same authenticator code twice within two minutes is also refused, so wait for your app to show a new code.

## Signed out after an hour

### Symptoms

- You are sent back to the sign-in page in the middle of your work.
- A form you submit reports that your session has expired.

### Cause

A teacher sign-in lasts **60 minutes from the moment you sign in**. Activity does not extend it, so it ends on time even while you are working. Selecting **Sign Out** ends it immediately, on the server as well as in your browser.

### Fix

Sign in again. Anything you had not saved before the hour ended is not kept, so re-enter it. For long sessions of setup work, save as you go.

## Cannot sign up

### Symptoms

- The registration form rejects your submission.
- The signup form returns to an earlier step.

### What to check

**Signup session expired**

- **Check:** Did you leave the signup page open for more than 30 minutes?
- **Fix:** Restart signup with your class details and username. The signup session has a fixed 30-minute limit.

**Authenticator setup not completed**

- **Check:** Confirm you scanned the current QR code and entered a fresh code from the same authenticator app.
- **Fix:** Enter a fresh code from the current QR setup. Restart signup if the session expired.

## When to Contact Support

Report this issue if:

- You lose access to your authenticator app and have not registered a passkey. Use the student-assisted teacher recovery flow when available.
- The passkey prompt repeatedly fails on an authorized device.
