---
title: Attendance and Payroll Troubleshooting
description: Why attendance records or payroll runs produce unexpected hours and amounts.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/students
  - user-guides/diagnostics/teacher/transactions-banking
---

# Attendance and Payroll Troubleshooting

## Payroll does not run or looks wrong

### Symptoms

- A scheduled or manual payroll run produces no transactions.
- Students receive incorrect amounts when payroll is run.

### What to check

**Class, payroll, or attendance settings are incorrect**

- **Check:** Payroll is always on. Verify the student is in the intended class, then check payroll settings and attendance records for the affected period.
- **Fix:** Select the intended class and review Payroll Settings before the next run. Attendance history cannot be edited. If an earlier run paid the wrong amount, contact Support with the student, class, payment date, and expected amount. Do not edit attendance or rerun payroll solely to correct that payment.

**No attendance activity**

- **Check:** Look at the attendance log for the period. Are there complete tap events?
- **Fix:** Students must have valid Start Work and Break Done events for payroll to calculate time worked.

**Incorrect pay rates**

- **Check:** Go to Payroll Settings and verify the set pay rates.
- **Fix:** Review the class’s **Payroll > Settings** and the rate effective when each work interval closed. A later rate does not reprice a completed payment.

## Attendance history looks wrong

### Symptoms

- Students dispute their recorded hours.
- Tap events seem to be missing or duplicated.

### What to check

**Missing tap-out events**

- **Check:** Check the attendance log for unpaired "Start Work" events.
- **Fix:** Review the interval on the student’s **Attendance** tab. For a completed interval, use **Invalidate work interval** if available and review the correction preview.
- **Fix (interval still open):** Open intervals cannot be invalidated. To end the student’s current work status, select the student and use **Students > Bulk Actions > Break**. This records a new Break event at the current time. It doesn’t correct the earlier time. If the pay that results is still wrong, contact Support with the student, class, date and expected amount.

**Confusion from hall passes**

- **Check:** Look for Hall Pass actions interspersed with regular attendance.
- **Fix:** Hall pass actions automatically create tap-out and tap-in entries to pause payroll during the pass. This is intended behavior.

**Wrong class context**

- **Check:** Verify the student's class context when they tapped in.
- **Fix:** Join codes isolate attendance by period. A student must be in the correct class on their dashboard.

## When to Contact Support

Report this issue if:

- Payroll runs create duplicate transactions for the same time period.
- The attendance log becomes corrupted or unreadable.
