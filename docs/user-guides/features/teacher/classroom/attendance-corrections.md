---
title: Fix Attendance Errors
category: features
subcategory: teacher-classroom
roles: [teacher]
description: Find attendance mistakes in the log and correct a student's work status from the roster.
keywords: [attendance, corrections, tap errors, start work, break]
---

# Fix Attendance Errors

Attendance is a stream of events. Each time a student starts work or goes on break, the app records one event with a timestamp. Payroll pays for the time between a **Start Work** event and the **Break** event that follows it, so a student who forgets to tap is either underpaid or left clocked in all afternoon.

Use the attendance log to find a discrepancy, then review the student’s completed work interval on their detail page.

- **Classroom > Attendance** shows the history.
- **Classroom > Students** opens the roster. Select a student and open **Attendance** to inspect completed intervals.

## Finding the problem

1. In the teacher sidebar, open **Classroom**.
2. Select **Attendance**.
3. Use the filter row to narrow the history:

    | Filter | What it does |
    | --- | --- |
    | Status | Limits to **Start Work (Active)** or **Break (Inactive)** events |
    | Start Date | Earliest date to include |
    | End Date | Latest date to include |

4. Select **Apply**. The circular arrow beside it clears the filters and reloads the full history.

The cards above the table summarize what you are looking at: total records, how many were Start Work, how many were Break, and the range showing. Each row lists the student, class, period, timestamp, status, and reason.

Read the rows for one student in order. A healthy day alternates Start Work, Break, Start Work, Break. Two Start Work events in a row with no Break between them means the student never tapped out.

## Correcting a completed interval

1. Open **Classroom > Students** and select the student.
2. Open **Attendance** and expand the completed interval. Review its original records and payment evidence.
3. If **Invalidate work interval** is available, select it.
4. Choose the reason and review the consequence in **Review correction**. Select **Refresh preview** if needed.
5. Select **Confirm correction** only if the interval should be permanently invalidated.

A paid interval may require payment recovery. Review the preview before confirming. Open intervals cannot be invalidated.

## Change a student’s current status

Use **Students > Bulk Actions > Start Work** or **Break** to record a new event now. This leaves past events unchanged.

## Related guides

- [Attendance and Approvals](attendance-approvals.md)
- [Student Management Overview](students-overview.md)
- [Run Payroll](../economy/payroll-run.md)
- [Attendance and Payroll Troubleshooting](../../../diagnostics/teacher/attendance-payroll.md)
