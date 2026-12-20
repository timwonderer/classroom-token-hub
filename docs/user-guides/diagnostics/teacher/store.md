---
title: Store and Redemptions Troubleshooting
description: Why store items, stock, or redemptions behave unexpectedly.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/transactions-banking
  - user-guides/diagnostics/teacher/rent-insurance
---

# Store and Redemptions Troubleshooting

## Students cannot see or buy an item

### Symptoms

- An item you created is not visible in the student store.
- Students see the item but the purchase button is disabled.

### What to check

**Item is inactive or delisted**

- **Check:** Look at the item status in Store Management.
- **Fix:** Items past their auto-delist date are hidden. Reactivate the item or change its end date.

**Inventory limits reached**

- **Check:** Check the remaining inventory or per-student limits.
- **Fix:** Increase the inventory quantity or the per-student purchase limit in the item settings.

## Redemptions are stuck

### Symptoms

- Purchases never show up for teacher approval.
- An item is purchased but never fully "redeemed".

### What to check

Check the item type before looking for an approval request.

- **Immediate** items are used at purchase.
- **Delayed** items enter the queue when the student requests use.
- **Hall Pass** purchases add to the pass balance.
- For a **Collective Goal**, check [goal progress and fulfillment](../../features/teacher/economy/store-bulk-goals.md).

## When to Contact Support

Report this issue if:

- An item is purchased successfully without a passphrase being provided.
- Inventory drops below zero into negative numbers.
