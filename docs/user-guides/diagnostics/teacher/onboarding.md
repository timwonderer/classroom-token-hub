---
title: Onboarding and Economy Features Troubleshooting
description: Why a feature is missing or a class isn't set up the way you expect.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/students
  - user-guides/diagnostics/teacher/attendance-payroll
---

# Onboarding and Economy Features Troubleshooting

## Feature is missing for students

### Symptoms

- Students cannot see a specific feature (like Store or Rent) in their navigation menu.
- The feature pages do not load for students or show an access error.

### What to check

**Feature disabled in settings**

- **Check:** Open **Class Tools → Economy Features** for the specific class period.
- **Fix:** Turn the feature on for the selected class. Pricing features require payroll and Economic Engine setup first.

**Student in wrong class context**

- **Check:** Ask the student which class is currently selected in their dashboard switcher.
- **Fix:** Students must be in the correct class context to see features that are enabled for that specific period but disabled for another.

## Getting started widget is gone

### Symptoms

- The setup checklist widget is no longer visible on the dashboard.

### What to check

**Widget was dismissed**

- **Check:** The widget disappears automatically after you dismiss it or complete all tasks.
- **Fix:** You can show it again from **Customizations** under **Class Tools**, using **Show Getting Started Widget**.

## When to Contact Support

Report this issue if:

- A disabled feature still appears and is functional for students (this indicates a settings sync bug).
- The settings page fails to save with a database error.
