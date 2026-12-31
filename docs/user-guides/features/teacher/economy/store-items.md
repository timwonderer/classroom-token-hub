---
title: Store Items
category: features
subcategory: teacher-economy
roles: [teacher]
description: Create, price, and retire store items — including bulk discounts, collective goals, and rent-linked items.
keywords: [store, items, pricing, tier, inventory, pack, bulk discount, collective goal, deactivate, delete, rent perk, CWI]
---

# Store Items

**Economy > Store** opens **Store Management**, a five-tab page. Two of those tabs belong to items: **Manage Items** is your catalogue, and **Add New Item** is the form that fills it.

An item is worth building carefully. Price is only one of its dials — item type decides whether a student gets the thing instantly or waits for you, and the discount and collective-goal settings change what a single purchase even means.

## Creating an item

Open the **Add New Item** tab. The form is five sections.

### Basic Information

| Field | What it does |
| --- | --- |
| **Item Name** | What students see in the store. Required. |
| **Price** | Required. Checked live against your Classroom Wage Index — see *Pricing against the CWI* below. |
| **Economic Role** | Choose **Necessity**, **Convenience**, or **Add-on** to describe the purchase. See [Store Pricing Strategy](store-pricing.md). |
| **Description** | Text shown on the item. |
| **Item Type** | Determines how the student uses the item. |
| **Long-Term Goal Item** | Excludes the item from CWI balance checks. |
| **Bypass CWI Warnings** | Suppresses CWI warnings and excludes the item from Economy Health. |

| Type | What happens when a student buys |
| --- | --- |
| **Immediate Use** | The item is used at purchase. The purchase appears in **Redemptions** for you to mark complete after delivery. |
| **Delayed Use** | The student can request to use the item later. Review the request in **Redemptions**. |
| **Collective Goal** | Students buy toward a shared target. Reaching the target does not automatically deliver the reward. |
| **Hall Pass** | Adds to the student's hall-pass balance. |
| **Privilege** | Grants the configured privilege. |

Check **Students may purchase this item directly** and **Essential: allow purchase when rent is overdue** separately from the economic role. The role alone does not grant access.

### Inventory & Limits

- **Inventory** — total redemptions available across everyone. Leave blank for unlimited.
- **Holding Limit per Student** — caps how many unused units of this item one student can hold at once, whether bought, granted by you or received with rent. Used, expired or revoked units don't count, so a student can buy again after using one. Leave blank for no limit.

### Bulk Discount Settings

Tick **Enable Bulk Discount**, then set **Minimum Quantity for Discount** and **Discount Percentage (%)**. Both are required once enabled; the percentage cannot exceed 100.

At or above the threshold the discount applies to the whole order, not only to the units past it. To sell a pack (say, three for a set price), set the discount at the pack size; each unit the student buys is still a separate item. See [Bulk Discounts and Collective Goals](store-bulk-goals.md).

Bulk discounts are available on **Delayed Use** and **Hall Pass** items only. Those types can hold several independent, unredeemed units. **Immediate Use** items are single-unit purchases, and a **Collective Goal** is a shared class pot rather than a student's multi-unit order.

### Collective Goal Settings

This setting only applies to Collective Goal items.

- **Fixed Number of Purchases** — you set **Target Number of Purchases**.
- **Whole Class Must Purchase (1 per person)** — *Every student in the class must purchase. The target dynamically updates based on class size.*

**Goal Expiration Date** is required for this item type. If the goal is not reached, the hourly expiry sweep deactivates the product, refunds every buyer their initial payment, and clears the live progress bar. The expired product remains in history but cannot be reactivated as the same goal; create a new goal if you want to try again.

### Advanced Settings

- **Start date (optional)** — when the item becomes available.
- **Auto-Delist Date** — the item is automatically hidden on this date.
- **Item Expiry in Days** — for delayed-use, privilege and hall-pass items, how many days from purchase the student has to use it: a whole number from 1 to 366. An item with any other value is not saved. At that moment the item can no longer be used, and a delayed-use or privilege item leaves the student's My Items. A redemption request the student sent before then still waits for your answer. Editing the item later does not change the expiry of items already bought. Leave it blank for an item that never expires.
- **Redemption Prompt** — optional text shown to students when they redeem a delayed-use item, so you collect what you need up front. Example: *Please describe when and where you'd like to use this item.*

Finish with **Save Item**.

## Reading the catalogue

**Manage Items** shows one card per item. Each card carries:

- Name, price, and item type
- **Active** or **Inactive**
- Economic role and a *n% off n+* badge where applicable
- **Inventory** and **Limit per student** (**Unlimited** / **None** when unset)
- **Active In** — the class badges, or **All Classes**
- For collective items: a per-class progress bar reading *count/target*, plus **Deadline** if one is set

Before you have created anything: *No store items yet. Use the Add New Item tab to get started.*

## Editing and deactivating

Use **Edit** to update an item or **Deactivate** to remove it from the student store.

**Deactivate** asks for confirmation and then *removes it from the student store but preserves purchase history.* It retires every version of the item for good — there is no way to bring that exact item back, so create a new item if you want to offer it again. It is the control to use for anything you want gone from the store; per-item hard deletion is not offered here. Delete the class join code instead for a full scoped cleanup.

## Rent-linked items

To give students an item when they pay rent, select **Students receive this item when they pay rent** on the item form. Enter the **Quantity granted per rent payment** when prompted. A privilege grants one benefit.

The store owns the item and its rent link. Changes to the rent-linked set apply to the next rent cycle. Students see granted items under **My Items**.

## Pricing against the CWI

Use the **Economic Role** reference range to review the price against your Classroom Wage Index. The role does not set the price or control access during overdue rent. See [Store Pricing Strategy](store-pricing.md).

## Important notes

**Rent-linked items are ordinary store items carrying a toggle.** They are built here, not in Rent Settings. Select the rent-link option on the item form; a change to the rent-linked set takes effect on the *next* rent cycle, so adding or removing one never disturbs a cycle already open.

> [!WARNING]
> **Meeting a collective goal is not automatic.** The deadline is enforced — the item stops selling once it passes — but reaching the target unlocks nothing on its own. A goal that lapses *unmet* refunds itself; a goal that was *reached* is yours to fulfil. Read [Bulk Discounts and Collective Goals](store-bulk-goals.md) before you build one.

Use **Delayed Use** with a **Redemption Prompt** for anything that costs you classroom time — seating changes, homework passes, music choice. The prompt collects the details when the student asks, instead of leaving you to chase them.

## Related guides

- [Bulk Discounts and Collective Goals](store-bulk-goals.md)
- [Store Pricing Strategy](store-pricing.md)
- [Store Redemptions](store-redemptions.md)
- [Economic Engine](economic-engine.md)
- [Store and Redemptions Troubleshooting](../../../diagnostics/teacher/store.md)
