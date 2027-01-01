---
title: Customizing Rent Behaviors
category: features
subcategory: teacher-bills
roles: [teacher]
description: Grace periods, late penalties, bill preview, partial payment, and blocking purchases while a student is overdue.
keywords: [rent, grace period, late penalty, recurring penalty, bill preview, incremental payment, partial payment, prevent purchase]
---

# Customizing Rent Behaviors

Setting the rent amount decides what students owe. These settings decide how the system treats them around it — how long they have, what it costs to be late, what they can see coming, and what they lose while overdue.

Expand the relevant section on **Bills > Rent > Settings**. Forgiving a charge a student has already missed is a separate job with its own tab — see [Rent Waivers](rent-waivers.md).

## Grace periods and late penalties

Expand **Grace Period & Late Penalties** on the **Settings** tab.

| Field | What it does |
| --- | --- |
| **Grace Period (Days)** | *Days after the due date ends before late penalty applies* |
| **Late Penalty Amount ($)** | *Fee charged for late payments* |
| **Penalty Application** | **Apply Once Per Rent Period** or **Apply Recurring** |
| **Recurring Every (Days)** | *Days between recurring penalty charges* — appears only when the penalty is recurring |

These are your class's calendar days. The grace period counts from the end of the due date, so with 0 days the fee is added as soon as that date ends. It ends at midnight in your class's time zone, and a recurring penalty is charged then and again at midnight every *Recurring Every (Days)* days after, including on the night the clocks change.

## Student payment options

Expand **Student Payment Options**. Three switches, each independent.

- **Enable Bill Preview** — *Each rent bill goes out early, and students can pay it before its period starts.* Turning it on reveals **Preview Days Before Due**: how many days before the due date each bill goes out. With preview off, bills go out on the due date itself.
- **Allow Incremental Payment** — *Students can pay partial rent throughout the period before due date.*
- **Prevent Purchases When Rent Is Past Due** — From the end of the due date (class time) until the rent and any late fee are paid or waived, a direct purchase requires **Essential: allow purchase when rent is overdue** on the store item. Linking the item to rent alone doesn’t qualify it. Items students bought stay redeemable. The grace period doesn’t delay this; it delays only the late fee. Perks for paying rent are given only once the rent and any late fee are paid, from the end of the due date, and not after the next due date has ended. Whether or not this switch is on, rent perks a student holds end when the due date of any unpaid rent ends, a waiver does not bring them back, and none are given while any rent is past due; a redemption request already waiting for you stays open.

Paying early does not start a period early. Perks tied to rent change over when the paid period's due date ends: the previous period's perks last until then, and the new ones are given from then. A bill paid or waived while rent is turned off gives no new perks. A student who pays next period's bill during the preview is still billed for, and still owes, the current one. Students always see their oldest unpaid bill first.

## Important notes

> [!IMPORTANT]
> **A recurring penalty does not stop on its own.** It keeps applying every N days until the whole bill, rent and late fees, is paid, or the bill is waived. If a student has fallen far enough behind that the penalty is outrunning their income, [waiving the assessment](rent-waivers.md) is the only way to break the cycle.

**Grace delays only the late fee.** Unpaid rent is past due once the due date ends: the purchase restriction applies then. With a three-day grace period, the late fee is added at the end of the third day after the due date.

**Preview also decides when your changes land.** A policy is fixed to a period when that period's bills go out, so with a seven-day preview a change you save in the last seven days of a period starts one period later than you might expect. See [When a change takes effect](rent-settings.md#when-a-change-takes-effect).

Turn on bill preview before you turn on penalties. A student who has never seen a bill coming and then gets fined for missing it learns that the system is arbitrary, which is the opposite of the lesson.

## Related guides

- [Rent Settings](rent-settings.md)
- [Rent Waivers](rent-waivers.md)
- [Rent Itemization](rent-itemization.md)
- [Rent and Insurance Troubleshooting](../../../diagnostics/teacher/rent-insurance.md)
