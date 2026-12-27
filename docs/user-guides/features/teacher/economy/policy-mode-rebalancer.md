---
title: Economic Policy and Rebalancing
category: features
subcategory: teacher-economy
roles: [teacher]
description: Choose an economic policy mode, review the recommended rebalance, and schedule or apply the changes.
keywords: [economic policy, rebalance, policy mode, tight, comfortable, cwi, economy health, effective date, scheduled]
---

# Economic Policy and Rebalancing

The **Economic Policy** card sits on the Economic Engine page, below the CWI card. It sets the recommended share of weekly earnings for fixed costs and other economic settings.

Every pricing recommendation on the page — rent range, insurance premium range, fine range, store role ranges, minimum weekly savings — uses your CWI. Policy mode changes the rent, insurance, fine and savings guidance. Store role ranges stay the same across modes. It does not change any price by itself.

The **Economy Pricing Rebalance Preview** is the second half: it lists the prices that fall outside the new policy's recommended ranges and offers to update the ones it can change for you — rent, the rent late penalty, and store item prices. Insurance premiums are listed for review only; you change those on the Insurance page.

## Choosing a policy mode

1. In the teacher sidebar, open **Economy** and select **Economic Engine**.
2. Scroll to the **Economic Policy** card. Three modes are shown side by side:

    - **Tight** — Less surplus and more budgeting pressure.
    - **Default** — The standard baseline.
    - **Comfortable** — More room for savings and spending.

    The current mode is selected and outlined.

3. Select the mode you want and choose **Save Policy Mode**.

The card header carries a badge — **Pricing Aligned**, **Pricing slightly off**, or **Pricing Significantly Off** — telling you how well your current settings match the active policy. Below the mode tiles, one small card per category (rent, insurance, store, and so on) repeats that judgement with a count of checker notes.

After you save, the page reopens with the rebalance review already showing.

## Reviewing the recommended rebalance

You can also reach this at any time with **Review Recommended Rebalance**, next to the save button. The button only appears once payroll is configured.

The **Economy Pricing Rebalance Preview** table has four columns:

| Column | What it shows |
| --- | --- |
| Select | A checkbox for each change the rebalance can make. Nothing is checked for you |
| Feature | The setting, with a link to its own settings page |
| Current | What it is set to now |
| Recommended range / action | The range the active policy suggests, and what to set it to |

Only prices outside their recommended range appear. A row can be:

- **Rent** and **Rent: Late penalty**
- **Store:** one row for each store item whose price is out of range
- **Insurance:** shown as **Review only**, with no checkbox. The rebalance never changes an insurance premium, because the premium is part of the coverage students bought. Change it on the **Insurance** page if you want to.

If you turned on **Bypass CWI Warnings** for rent or a store item, its row still shows the recommended range but is marked **Review only**, so the rebalance can't change a price you set on purpose.

For each row you check, choose **Set midpoint** to use the middle of the recommended range, or **Custom** to enter any amount inside it. Rows you leave unchecked stay as they are. If every price already matches the policy closely enough, no table appears — you get a green message saying no changes are recommended.

## When it takes effect

You don't pick a date. Each change takes effect the one way it can:

- **Rent and the rent late penalty** are saved now and start with the first rent bill that has not been sent yet. Bills students already have keep their amounts.
- **Store prices** have no cycle to wait for, so they change as soon as you apply. A purchase students already made keeps the price they paid.

Select **Apply Selected Rebalance** to commit, or **Cancel** to leave everything alone.

## Important notes

> [!IMPORTANT]
> **Nothing is retroactive.** A policy change updates the recommendation profile and, if you rebalance, your forward-looking settings. It never rewrites past payroll, rent charges, or ledger entries.

**A scheduled rebalance is already saved.** A rent change is saved right away with the date it starts, and the Economic Engine shows an **Economy Update Scheduled** badge with that date. Nothing else has to happen for it to start: the next rent bill is simply sent with the new amount.

**Changing the policy mode does not undo a scheduled rebalance.** The new rent is already saved in your rent settings. To change it before it starts, save the amount you want on the **Rent** settings page.

Not sure which mode to pick? Stay on **Default**, watch the Economic Balance alerts and the savings figure for a week or two, then move tighter or more comfortable based on what you actually see students able to afford.

Insurance premiums, and any setting the rebalance does not list, are edited on their own settings pages. The recommended ranges on the Economic Engine tell you what to aim for; the rebalance does not change them for you.

## Related guides

- [Economic Engine](economic-engine.md)
- [Payroll Settings](payroll-settings.md)
- [Classroom Economy Guide](../../../economy_guide.md)
