---
title: Student Detail Page
category: features
subcategory: teacher-classroom
roles: [teacher]
description: Work one student's record — balances, transactions, items, attendance, payroll, hall passes — and hand out the codes they need to claim or recover their account.
keywords: [student detail, reverse transaction, hall pass adjustment, reset code, recovery, edit student, teacher notes, setup status, join code]
---

# Student Detail Page

Selecting a student from **Students** opens their detail page. Everything the app knows about that one student in this class is here, split across six tabs.

You can adjust the student’s hall-pass balance and review eligible purchases for reversal.

## Reading the header

Four cards run across the top:

| Card | What it shows |
| --- | --- |
| **Checking Balance** | Spendable balance. Turns red if negative |
| **Savings Balance** | Set-aside balance |
| **Total Earnings** | Everything this student has earned in this class |
| **Hall Passes** | Current pass balance |

If the student has anything covered by rent, an **Active Rent Privileges** panel sits under the cards. Green badges are items included in rent; blue badges are items they bought.

**Edit Student** is at the top right. **Back** returns you to the roster.

## Overview tab

**Student Information** lists Name, **Setup Status**, Insurance, and **Join Code(s)**.

**Setup Status** is the one to watch:

- **Complete** — the student has claimed the account and set their own credentials
- **Pending** — nobody has claimed it yet

Beside it, **Recent Attendance** shows the single most recent event: Last Activity, Status, Period, and a Reason when one was given. Before any activity it reads *No attendance records found.*

Two alert cards appear on this tab only when they apply.

**Account Recovery / Setup** (yellow) shows on any account still Pending. It gives you the student's **Name** and **Join Code(s)** to read out so they can claim.

**Generate reset code** appears under the student's information once their account is set up. It is a button of its own, separate from **Edit Student**, and issues a reset code immediately. If a code is already active it reads **Generate a new reset code**, and the new code replaces the old one.

**Account Recovery In Progress** (red) shows when you have issued a reset code. It displays the code in large monospace, the join code, and the exact time the code expires, with the instruction that the student goes to the login page and clicks **"I can't log into my account"**.

## Transactions tab

The tab label carries a count. The table shows **Date**, **Type**, **Account**, **Amount**, **Description**, **Status**, and **Actions**.

To reverse one entry:

1. Find the row.
2. Select **Reverse** in the **Actions** column.
3. For a manual payment, review the **Reverse manual payment** preview and select **Confirm correction**. For anything else, confirm at *Are you sure you want to reverse this transaction?*

A reversal adds a refund entry that cancels the original amount. The original stays in the history: a reversal is a correction on the record, not a deletion of it.

Reversing a store purchase also removes every item it paid for, including hall passes and collective-goal buy-ins. It all goes back together or not at all, so if any of those items was already used, expired or removed, the purchase can't be reversed; give a manual payment instead. Once a goal is met, it can only be reversed for the whole class, from the Store page.

**Reverse** appears only on unused delayed-use items and hall passes, contributions to an open goal, fines, and manual payments you entered. Everything else is final, including transfers between checking and savings. To correct payroll, invalidate the work interval on the **Attendance** tab.

## Items tab

Everything the student owns, with a status badge: **Purchased**, **Processing**, **Redeemed**, **Expired**, **Revoked**, **Used**, or **Approved**. Redemption itself is handled in [Store Redemptions](../economy/store-redemptions.md).

## Attendance tab

Expand work intervals to see the original scans and payroll evidence. Use **Older intervals** or **Newest intervals** to navigate. When available, **Invalidate work interval** opens a correction preview. Invalidation is permanent. See [Fix Attendance Errors](attendance-corrections.md).

## Payroll tab

Three counters — **Total Earnings**, **Payroll Deposits**, **Manual Credits** — over a **Recent Earnings** table of the last 20 entries with Date, Type, Amount, and Description.

## Rent tab

The tab appears when rent is turned on for the class. **Rent Information** describes one bill: the oldest one with anything still owed, or otherwise the current one.

| Row | What it shows |
| --- | --- |
| **Status** | **Due**, **Past due**, **Paid**, or **Waived** |
| **Due Date** | When this bill was due |
| **Amount Assessed** | The rent charged, plus any late fee already added to this bill |
| **Paid** | What the student has paid toward it |
| **Waived** | What a waiver forgave. Shows $0.00 when nothing was waived |
| **Remaining** | Amount Assessed, less Paid, less Waived |

A waiver forgives rent only. A late fee added before the waiver stays owed. See [Rent Waivers](../bills/rent-waivers.md).

## Settings tab

**Hall Pass Management**, showing the current balance and a form to change it:

1. Choose **Add Passes** or **Remove Passes**.
2. Enter a **Quantity** (minimum 1).
3. Select **Apply**.

Removing does not erase history. It records a reversal against passes the student has not used yet, so a pass already spent cannot be taken back.

## Editing the student

**Edit Student** opens a modal with:

- **First Name** — used during the account claim
- **Last Name** — stored encrypted
- **Teacher Notes** — for you; the student never sees them

Resetting a student's login is not part of this modal. Use **Generate reset code** on the Overview tab.

## Resetting a student's login

**Generate reset code** issues an 8-character reset code that expires in **10 minutes**. The code is flashed to you immediately and also appears in the red **Account Recovery In Progress** card on the Overview tab until it expires. It only works for a student whose account is set up; a Pending student claims their seat instead.

The student then goes to the login page, selects **"I can't log into my account"**, and enters that code. The code alone gets them in — they are not asked for their name or join code — and they go straight to choosing a new username, PIN, and passphrase.

## Important notes

**A reset is not a re-claim.** Resetting does not delete the account or return it to Pending. The student's balances, items, and history are untouched; only their login credentials are replaced.

> [!WARNING]
> **Reset codes expire in 10 minutes.** Issue one when the student is in front of you and ready to use it. If it lapses, select **Generate a new reset code** for a fresh one.

> [!CAUTION]
> **Reversals are final.** Check the student, purchase, and amount before confirming.

**Insurance status is derived from active coverage.** The page shows the current policy title for an active insurance entitlement and shows *None* when the student has no active coverage.

**Student login reset uses the reset code.** The student does not need to enter their roster name or join code for this step.

## Related guides

- [Student Management](students-overview.md)
- [Transactions](../economy/transactions.md)
- [Fix Attendance Errors](attendance-corrections.md)
- [Students and Join Codes Troubleshooting](../../../diagnostics/teacher/students.md)
