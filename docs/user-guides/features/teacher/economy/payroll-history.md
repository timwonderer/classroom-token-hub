---
title: Payroll History
category: features
subcategory: teacher-economy
roles: [teacher]
description: Read the History tab on Economy > Payroll — payment types, reversals, and where the date-filtered Detailed Payroll History page lives.
keywords: [payroll history, history tab, reversal, payroll event, manual credit, detailed payroll history, date filter]
---

# Payroll History

**Economy > Payroll** has four tabs — **Overview**, **History**, **Settings**, and **Manual Payments**. This guide covers **History**: the record of every payroll event in the active class.

"Payroll event" is broader than payday: manual credits land here too. Fines do not. A fine is a bank transaction, not a payroll event, so it appears in the student's transaction history instead (see [Manual Payments](manual-payments.md)).

## Reading the History tab

One row per event, newest first, with five columns: **Date**, **Type**, **Student**, **Amount**, and **Notes**.

**Type** identifies the payment:

| Type | What it is |
| --- | --- |
| **Payroll** | A payroll run |
| **Manual credit** | A one-time payment you made from **Manual Payments** |
| **Reversal** | A full reversal of a payment |
| **Correction** | A separately recorded payroll recovery |

**Amount** is green for money in, red for money out. Student names link to that student's detail page, so a row is a starting point rather than a dead end.

An empty tab reads *No payroll records found.*

## Reversing a manual payment

Select **Reverse** beside a manual payment you entered, review the preview, and confirm. The original payment stays in the history beside the reversal.

A payroll run has no **Reverse** button. If a student was paid for time that shouldn't count, invalidate that work interval on the **Attendance** tab of [Student Detail](../classroom/student-detail.md). The app takes back what the interval paid, up to what is left of that payment. If the payment was already fully taken back, nothing more is taken.

## Filtering by date range

The History tab has no date filters. Use **Detailed history and date filters** below the table to open **Detailed Payroll History**, which has **From** and **To** date boxes and a **Filter** button. Its table drops the **Type** column and shows **Class** instead, which is useful when you want a plain date-bounded list.

## Check a payment

Switch to the class you paid before looking up a student. Compare the deposit with their transaction history. A fine on the same day can lower their balance without changing their pay.

## Related guides

- [Run Payroll](payroll-run.md)
- [Payroll Settings](payroll-settings.md)
- [Attendance and Payroll Troubleshooting](../../../diagnostics/teacher/attendance-payroll.md)
