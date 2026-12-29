---
title: Insurance Policies
category: features
subcategory: teacher-bills
roles: [teacher]
description: Build an insurance policy, choose its type, group it into tiers, and understand why editing one publishes a new version rather than changing the old.
keywords: [insurance, policies, premium, versioning, immutable, tier group, transaction, productivity, non-monetary, hide, retire]
---

# Insurance Policies

A policy is a contract template. Students buy from it; what they buy is frozen at the moment of purchase. That is why the app never lets you change a policy in place — **every save creates a new version with a new identity**. Students already holding the old version finish their current period on it, then move to the new version at their next renewal.

**Bills > Insurance** lists what you have built. The list shows policies that are for sale and policies you have hidden; retired ones drop off it entirely.

## Creating a policy

1. Choose **New policy** on **Bills > Insurance**. You build the whole contract in one pass — there is no draft state.
2. Give it a **Policy Title** and an optional **Description**. Students see both.
3. Choose an **Insurance Type**. This decides which of the remaining fields you are asked for.
4. Set the **Premium** and a **Charge Frequency** of **Weekly** or **Monthly**.
5. Fill in the type-specific fields (see below).
6. Set the **Recurring billing** terms (see below).
7. Optionally put the policy in a tier group.
8. Choose **Create policy**.

## Choosing a type

Every type has a **Waiting Period (days)**. Transaction and Productivity policies also let you set **Percent of loss covered** and **Maximum Payout (in multiple of premium amount)**.

- **Transaction** — Set the **Weekly Claimable Transactions Limit** and **Transaction claimable window (days)**. The window sets the filing deadline after a purchase.
- **Productivity** — Set the **Weekly Claimable Dates Limit** for missed work.
- **Non-monetary** — Set the **Weekly Claimable Transactions Limit** for requests.

Rejected filings count toward the weekly limit. If you switch types, review the fields again before saving. Terms that no longer apply are left out.

## Recurring billing

Every policy bills a premium each period for as long as the student keeps it. Each student's periods start from the moment they bought: weekly is every 7 days from the purchase day, monthly is the same date each month (a date the month does not have, like the 31st, rolls forward to the 1st of the next month). Every period costs the premium the student bought at, however long the month.

| Field | What it does |
| --- | --- |
| **Bill ahead (days)** | How many days before each new period its premium is billed and automatically paid from the student's checking. At least 1, and less than a week for weekly or 28 days for monthly. |
| **If a premium goes unpaid** | **Keep billing; coverage pauses until every premium is paid**, or **Cancel coverage after a number of days unpaid**. |
| **Cancel after (days unpaid)** | Only for the cancel option. The count starts when the student's coverage first pauses and does not reset if they pay some of what they owe. It may be longer than one period. |

A premium the automatic payment could not cover stays owing, and the student can pay it from their policy page at any time. Until every premium that has come due is paid, their coverage is **paused**: claims are refused, and paying later restores coverage from that moment on, never for the time it was paused.

Under the cancel option, coverage that stays unpaid past the limit **expires** — it is not revoked. The student still owes the premiums for periods that had already started, and paying them afterwards does not bring the coverage back.

## Tier groups

Turn on **Part of a tier group** to offer students a choice of plans rather than a single product.

- A group holds up to three plans: **Basic**, **Mid**, and **Premium**.
- A student may hold only one plan per group.
- Each rank can be filled once. The **Tier** dropdown greys out ranks a group has already taken.

Pick an existing group from the dropdown or choose **＋ New group…** and name it.

## Editing a policy

Selecting a policy from the list opens the same form, prefilled, with the button relabelled **Save as new version**. That label is literal:

- A **new policy** is written, with its own identifier and your edited terms. It takes over the old one's place on the shelf — same state, and for a grouped policy the same rank.
- The **old policy is retired**. It stops being purchasable, but it stays readable, because it is still the contract for each holder's current period. At their next renewal, holders move to the new version; they see the change on their insurance page before it's billed and can cancel first.

Saving publishes the revision and retires the version it replaces together. Students only ever see one version of the product for sale.

Grouped policies edit exactly the same way. The original vacates its rank as the revision takes it, so there is nothing to retire by hand first.

## Withdrawing a policy

Each row carries **Hide** and **Retire**. Both stop new purchases. **Hide** leaves current holders' coverage renewing; **Retire** is permanent and their coverage ends when their current period does. [Insurance Coverage and Enrollment](insurance-enrollment.md) covers what those states mean for policyholders.

A hidden policy also carries **Put back on sale**. Hiding is not reversible in the literal sense — a policy row never changes back — so this writes a new policy carrying the hidden one's exact terms and retires the hidden one. The result is the product back on the shelf on the terms you hid it with. Retired policies have no such control; retiring is final.

## If billing was missed

If CTH did not bill a premium before its coverage period ended, nothing is charged on its own and coverage continues. Your dashboard shows **Missed insurance billing** for each plan, with every period, the price it had, the plan version and the number of students, until you decide. Make one choice per plan:

- **Retry billing** bills those premiums now, at the price each period had, and charges checking where the student can cover it. What is left stays owed.
- **Skip these periods** records that nothing is owed for them. It cannot be undone. Students see **Nothing owed (waived)** on their policy page.

If the page says renewal has not finished recording every missed period, or that the list changed since you loaded it, nothing was saved: reload and decide again. If renewal for a plan stopped because its history has a data error, the dashboard says so; nothing has been billed, ended or changed.

## Before you save

> [!WARNING]
> Saving an edit permanently closes the previous version to new buyers. Check the premium, waiting period, and unpaid-premium rule before confirming.

A seven-day wait on a Monday purchase ends the following Monday. A zero-day wait starts coverage at purchase. Switching tiers starts a new purchase and a new wait. Continuing under revised terms at renewal doesn’t restart the wait.

See [Insurance Coverage and Enrollment](insurance-enrollment.md) for when new terms apply and what happens to unpaid premiums.

## Related guides

- [Insurance Coverage and Enrollment](insurance-enrollment.md)
- [Insurance Claims](insurance-claims.md)
- [Rent and Insurance Troubleshooting](../../../diagnostics/teacher/rent-insurance.md)
