---
title: Student Issues
category: features
subcategory: teacher-classroom
roles: [teacher]
description: Work the student issue queue — review a ticket, resolve or escalate it, and close it out.
keywords: [issues, tickets, disputes, escalate, compensating transaction, deny issue, close ticket]
---

# Student Issues

**Student Issues** lists reports from students. Open a ticket to review the report and the account snapshot from submission. Close the ticket after resolving or reviewing it.

## Opening the queue

1. In the teacher sidebar, open **Classroom**.
2. Select **Student Issues**. The number beside **Classroom** and **Student Issues** shows how many tickets need your attention in the selected class.

Three tabs sit across the top. **Pending Review** shows a count when tickets are waiting:

| Tab | What is in it |
| --- | --- |
| Pending Review | New tickets waiting for you |
| Teacher Final Review | Tickets awaiting your decision on a developer proposal or your final closure |
| Escalated to Developer | Tickets you sent onward |

Each card shows the student, the category, an excerpt of their explanation, the submission time, and — if the ticket points at a specific charge — the transaction number.

## Reading a ticket

Open any card. The detail page gives you:

- **Student's Explanation** and their **Expected Outcome**
- **Related Transaction** — the ID, amount, description, account type, and posting state when reported
- **System Context** — their checking, savings, and total balance *at the time of submission*, plus their five most recent transactions
- **Resolution Actions** — anything already done, and by whom
- **Status History** — every state change with a timestamp

## Resolving it

In the **Actions** panel, pick a **Resolution Action**:

| Action | When to use it |
| --- | --- |
| Reverse and remove item | Available only for the submitting student’s eligible Store purchase linked to the ticket. Returns the money and removes the purchased item or benefit in one action. |
| Manual Adjustment (I'll handle it) | Records your decision on the ticket. Use the authorized classroom tool separately for any permitted adjustment. |
| Deny Issue | The report does not hold up. A **Denial Reason** is required |

An eligible purchase must meet the current Store and Ledger rules. A purchase
that has already been reversed, an item that has been used or expired, or an
item with a pending request cannot be reversed from the ticket. For other
corrections, use the classroom tool that governs the original activity, when
that tool permits the correction. A manual credit is a separate transaction.
Resolving a ticket does not grant permission to change a balance or bypass the
rules of Banking, Store, Payroll, or another classroom feature.

Add **Notes** if useful, then select **Resolve Issue**.

The ticket moves to **Teacher Final Review**. It is not closed yet.

## Closing it

Open the ticket from the **Teacher Final Review** tab. Write an internal **Closure Summary**. Choose **Close without disclosure**, **Share developer resolution** when available, or **Share teacher explanation**. Select **Close Ticket** to finish. The student can open their retained ticket and read any resolution you shared.

## Escalating a technical problem

If it is a platform bug rather than a classroom dispute, select **Escalate to Developer**.

1. Choose an **Escalation Reason**: Suspected Bug, Data Integrity Issue, Cannot Resolve with Available Tools, System Error, Feature Request, or Other.
2. Add **Diagnostic Notes** — what you tried, what you saw. Students cannot talk to developers, so your description is the only account anyone gets.
3. Choose each optional category separately: **balances**, **the reported transaction**, **recent transactions**, **the student’s report**, and **the class name**. All boxes start unchecked. Each choice applies only to this ticket's saved information; it does not grant ongoing access to your class.

    Route diagnostics, the correlation pack, IP address, and browser details accompany the ticket without these optional selections.

4. Select **Escalate Issue**.

When a developer submits a proposal, review it before entering final review. If more investigation is needed, provide a reason and choose **Return to developer**. Once you accept the proposal and enter **Teacher Final Review**, finish classroom adjudication and close the ticket.

## Important notes

> [!IMPORTANT]
> **Resolving is not closing.** A resolved ticket sits in **Teacher Final Review** until you write a closure summary. Check that tab regularly or tickets pile up in a half-finished state.

**The balances shown are historical.** System Context is a snapshot from submission time, not a live reading. It is there so you can see what the student saw.

**Escalation is a last resort.** Escalate when you suspect a system bug or data integrity problem, or when you genuinely cannot fix it with the tools you have — not as a way to hand off a judgement call.

> [!IMPORTANT]
> **Written content is shared as provided.** Support receives your diagnostic note and any report or transaction text you explicitly choose to include. Student profile names and roster notes are not automatically attached.

**This is not a chat system.** The student files once; you respond by resolving, denying, or escalating. Students can read the explanation you explicitly share at closure. If you need a conversation, have it in class.

## Related guides

- [Report Issues (Student)](../../student/support/report-issues.md)
- [Announcements and Issues Troubleshooting](../../../diagnostics/teacher/announcements-issues.md)
