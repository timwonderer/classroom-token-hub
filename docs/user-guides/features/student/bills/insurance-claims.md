---
title: Submit an Insurance Claim
category: features
subcategory: student-bills
roles: [student]
description: File a claim against coverage you hold, for either a purchase you lost money on or work time you lost, and read the refusal messages.
keywords: [insurance, claim, file a claim, payout, transaction, productivity, hours, allowance, reimbursement, rejected]
---

# Submit an Insurance Claim

A claim is how you ask for the money your policy promised. You file it, your teacher reviews it, and if they approve it the payout lands in checking.

Which form you get depends on the policy's type, and the two are quite different:

- **Transaction** policies claim against a **purchase you already made**.
- **Productivity** policies claim against **work time you lost**.

## Getting to the form

Open **Bills → Insurance**, find the policy on the **My coverage** tab, and press **File a claim**. While the waiting period runs, the button reads *Claims open [date]* instead. You can only claim against coverage you currently hold (except as described under **Losses during missed billing**) — if you cancelled it and your coverage has ended, the button is gone and going to the page directly says *You don't hold active coverage for that policy.*

Your premiums must be paid when you file, except for a loss during missed billing. If the card shows **Premium overdue**, your coverage is paused and the claim is refused — pay the premium from **View policy** first. Paying brings coverage back from that moment on, so it does not cover anything that happened while it was paused. See [Insurance Coverage](insurance-coverage.md#paying-premiums).

The top of the form restates the policy's terms so you can check them before filing: what percentage it reimburses, the *up to N× premium* period ceiling, and how many days you have to file.

## While renewal is catching up

If the app has not yet recorded your latest coverage period, the form is replaced by *Insurance renewal reconciliation is pending for this coverage.* Your claim has not been rejected and nothing has been decided, and it does not use your weekly allowance. File it once renewal has been processed.

## Losses during missed billing

If a premium was not billed before its period ended, you can still claim for a loss from that time, even if the coverage has since ended. Look under **Ended coverage you can still claim on** on the **My coverage** tab. The claim is judged by your coverage on the day of the loss and counts against that week's allowance and that period's payout limit. Claiming several days of lost time: days from different periods or weeks must be filed as separate claims. The filing window does not get longer; a late claim goes to your teacher to decide.

## Claiming against a purchase (Transaction policies)

1. Open the **Transaction being claimed** dropdown and pick the purchase. Entries read like *Nov 03 · $4.50 · Pencil*.
2. Under **What happened**, describe it. Up to 1000 characters.
3. Press **Submit claim**.

The dropdown only offers your recent **store purchases**. Store purchases are the only thing a Transaction policy can cover. It never lists rent, late fees or other bills, fines, insurance premiums, transfers between your own accounts, pay, refunds, or corrections your teacher made. If the purchase you want is not listed, it is not claimable.

## Claiming lost work time (Productivity policies)

The form shows a row of three fields under **Days you're claiming**:

| Field | What goes in it |
| --- | --- |
| **Date** | The day you lost. It will not accept a future date. |
| **Hours** | How much time you lost, in quarter-hour steps. |
| **What happened** | Your account of the lost time. |

Press **+ Add another day** to claim several days in one submission — each gets its own row. **Anything else (optional)** at the bottom is context for the whole claim, not for one day.

Then press **Submit claim**.

## After you file

You get *Insurance claim submitted.* and land back on the insurance page, where the claim appears on the **My claims** tab as **Waiting for review**. When your teacher decides, the status becomes **Approved** (with the amount paid to you) or **Rejected** (with your teacher's reason). The claim form for that policy also keeps its own **Your claims on this policy** table.

Approved payouts go to **checking**.

## If your claim is refused

The app refuses some claims before your teacher ever sees them. The message tells you which rule you hit:

| Message | What it means |
| --- | --- |
| *Source transaction happened before coverage started* | The purchase happened before your coverage started: before you bought the policy, or during its waiting period. Insurance never covers backwards. |
| *Claim allowance exhausted (N/M for this week)* | You have used the filing allowance for this week. |
| *No remaining period payout capacity* | Approved payouts have already hit the *up to N× premium* ceiling for this period. |
| *Date {date} is before coverage started* | Same rule as above, for a day of lost time. Days during the waiting period are not covered. |
| *Date {date} is in the future* | You can only claim days that have happened. |
| *Date allowance exhausted (N/M for this week)* | You have used the number of claimable dates allowed this week. |
| *Claimed hours for {date} exceed the remaining daily capacity after time worked* | You are claiming more hours than that day had left after the time you actually clocked. |

## Important notes

A purchase claim filed after the policy’s filing window is not refused. It goes to your teacher, who decides whether to approve it anyway. The window is on the policy card at the top of the form.

Rejected claims count toward your weekly filing allowance. Payout limits apply separately to each coverage period. Claims cannot cover events before coverage started or while it was paused.

## Related guides

- [Insurance Coverage](insurance-coverage.md)
- [Start and End Work](../work/start-end-work.md)
- [Troubleshooting Rent and Insurance](../../../diagnostics/student/rent-insurance.md)
