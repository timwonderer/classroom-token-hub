---
title: Interest and Payouts
category: features
subcategory: teacher-economy
roles: [teacher]
description: Set the APY, choose simple or compound growth, and understand why compounding and payout are two different settings.
keywords: [interest, savings, APY, simple, compound, compound frequency, payout frequency, economic engine]
---

# Interest and Payouts

Savings interest is the only way a student's money grows without them doing anything. It is what makes a savings account meaningfully different from a second pocket.

The controls live in the **Savings Interest** block on the **Settings** tab of **Economy > Banking**.

## The four controls

| Control | What it does |
| --- | --- |
| **Annual Percentage Yield (APY %)** | *Annual yield applied to savings balances. Set 0 to disable interest.* |
| **Interest Type** | **Simple** or **Compound**. *Compound interest also earns on interest that has built up but not been paid yet. Simple interest does not.* |
| **Compound Frequency** | **Daily**, **Weekly**, or **Monthly**. *How often compound interest is applied. Ignored for simple interest.* |
| **Payout Frequency** | **Weekly** or **Monthly**. *How often interest is paid into savings accounts.* |

Finish with **Save Banking Settings**.

## Compounding and payout

**Compound Frequency** controls when accrued interest begins earning interest. **Payout Frequency** controls when the student receives the deposit. You can compound daily and pay monthly.

Interest uses each day's ending savings balance and the annual rate divided by 365, including in leap years. The system adds daily accruals and rounds once at payout. Under **Simple**, only principal earns interest, including after earlier payouts.

Weekly payouts follow the class-local Monday–Sunday week. Monthly payouts follow the calendar month.

## Important notes

> [!IMPORTANT]
> **Rate changes are not retroactive.** *Saving creates a new economic-engine version.* A new rate, interest type or compounding setting counts from the day you save it; earlier days keep the old one, even if they have not been paid yet. A new payout frequency never changes a week or month that had already ended under the old one. Interest already paid stays paid. Setting the APY to 0 stops future interest only: interest already earned is still paid, and students keep full use of their savings.

**When interest is off, the Overview tab says so.** The **Current Savings Interest** card reads *Interest is off. Set a small APY in the Settings tab to reward saving.* That is the first thing to check if students report their savings are not growing.

Start low, compound monthly, pay out monthly. You can always raise the rate after watching a month of real balances. Lowering it later feels to students like a punishment, even though nothing was taken away.

## Related guides

- [Banking Settings](banking-settings.md)
- [Overdraft Rules](banking-overdraft.md)
- [Economic Engine](economic-engine.md)
