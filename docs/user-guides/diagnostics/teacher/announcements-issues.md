---
title: Announcements and Issues Troubleshooting
description: Why an announcement doesn't reach students, and how to work the student issue queue.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/onboarding
  - user-guides/diagnostics/teacher/students
---

# Announcements and Issues Troubleshooting

## Students do not see an announcement

### Symptoms

- Students report they cannot see an announcement on their dashboard.
- An announcement you created is missing from the student view.

### What to check

**Announcement is inactive or expired**

- **Check:** View the announcement list in the admin UI and check its status and expiration date.
- **Fix:** Edit the announcement to make it Active or extend the expiration date.

**Announcement belongs to another class**

- **Check:** Compare the active class with the student’s class.
- **Fix:** Switch to the intended class and create a new announcement. Existing announcements cannot be moved.

**Student in wrong class context**

- **Check:** Ask the student which class they have selected in their dashboard switcher.
- **Fix:** Instruct the student to switch to the correct class context.

## Issues are missing or cannot be submitted

### Symptoms

- Students cannot submit a bug report or issue.
- You do not see issues submitted by students in your queue.

### What to check

**The student is not using Help & Support**

- **Check:** Ask the student to open **Help & Support → Report an Issue**.
- **Fix:** Issue reporting is part of Help & Support and has no separate Economy Features switch. Confirm the student is signed in and has the intended class selected.

**Student looking at wrong class context**

- **Check:** Verify the student is in the correct class context when submitting the issue.
- **Fix:** Issues belong to the selected class. Ask the student to switch classes before submitting.

**Older issue is outside the displayed list**

- **Check:** Compare the submission time with the student’s recent issues.
- **Fix:** Check the teacher’s **Student Issues** tabs for the ticket. Students can open retained reports, including closed tickets, from **My Issues**. Closed tickets don't appear in any **Student Issues** tab, and **Teacher Final Review** lists only the 50 most recently updated tickets.

## When to Contact Support

Report this issue if:

- An active, unexpired announcement is missing for students in the same class.
- The issue submission form crashes with broken CSRF errors.
