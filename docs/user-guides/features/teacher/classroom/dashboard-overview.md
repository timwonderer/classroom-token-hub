---
title: Teacher Dashboard Overview
category: features
subcategory: teacher-classroom
roles: [teacher]
description: Read the four dashboard stats, work the three approval queues, and understand the payroll estimate.
keywords: [dashboard, pending tasks, approvals, redemptions, hall passes, claims, next payroll, recent transactions, attendance log]
---

# Teacher Dashboard Overview

**Teacher Dashboard** brings pending redemptions, hall passes and insurance claims together for the selected class.

## Reading the four stats

| Card | What it shows |
| --- | --- |
| **Active Students** | Headcount for the selected class |
| **Total Economy Value** | *Sum of all student account balances* |
| **Pending Tasks** | Everything waiting on you, broken into badges: *N orders*, *N claims*, *N passes* |
| **Next Payroll** | The date, plus *Est: $N* and, when available, *Updated [timestamp]* |

**Next Payroll** estimates the cost using current settings and hours. Check **Updated** to see when it was calculated.

## Working the approval queues

**Pending Actions** appears only when something is actually pending. It carries a count in its heading and splits into three tabs, each badged with its own number.

**Redemptions** shows the student, the item, and — unlike the same queue on the Store page — the student's answer to the item's redemption prompt. Two controls per row: a red cancel icon labelled *Refund and remove*, and **Approve**.

**Hall Passes** shows the student, the pass reason, and the request time, with a **View** button that takes you to the hall pass page to act on it.

**Claims** shows the student, the claim description, the amount, and the filed date, with a **View** button through to insurance.

Each tab shows five at a time. Past that you get *Showing 5 of N pending [type]* and have to use the full page.

## Reading the activity panels

**Recent Transactions** lists Student, Action, and Amount — green for credits, red for debits — with **View All** through to the full ledger. Empty, it reads *No recent activity found.*

**Attendance Log** lists today's clock-ins and clock-outs with each student's status and period. Empty, it reads *No attendance logs today.*

## Setup banners

The legacy recovery and insurance-migration banners are not rendered on the v2 dashboard. Account recovery is worked from a student's own page — the **Overview** and **Edit Student** tabs of [Student Detail](student-detail.md) — and insurance configuration from [Insurance Policies](../bills/insurance-policies.md).

## Important notes

**Approve redemptions from here, not from the Store page.** This queue shows the student's answer to the redemption prompt. The identical queue on **Economy > Store** renders a dash in that column instead, so approving there means approving without reading what the student asked for.

> [!WARNING]
> **Rejecting a redemption is not a refund.** The confirmation reads *Are you sure you want to reject this redemption? The request will be removed and the student will keep the entitlement.* The student keeps the item and can request again. To take the money back instead, use *Refund and remove*.

**Pending Actions hides itself when empty.** An absent section means nothing is waiting, not that something failed to load.

## Related guides

- [Store Redemptions](../economy/store-redemptions.md)
- [Student Management Overview](students-overview.md)
- [Economic Engine](../economy/economic-engine.md)
