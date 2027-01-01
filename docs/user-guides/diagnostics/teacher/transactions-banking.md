---
title: Transactions and Banking Troubleshooting
description: Why a transaction, adjustment, or interest posting looks wrong in the ledger.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/attendance-payroll
  - user-guides/diagnostics/teacher/store
---

# Transactions and Banking Troubleshooting

## Balances look wrong

### Symptoms

- A student reports having less or more money than expected.
- The class total net worth looks incorrect.

### What to check

**Wrong class context**

- **Check:** Confirm which class the student is actively viewing on their dashboard.
- **Fix:** Balances are isolated by class. A student might be looking at their Period 1 balance instead of Period 2.

**Reversed purchases**

- Find the original charge and the matching credit. Both stay in the history.
- Check the account and date filters if only one entry appears.
- If a reversal says something is wrong with the purchase's record on our side, nothing was changed; file a support ticket to escalate it to the developer.

## Students cannot transfer funds

### Symptoms

- Students cannot move money between Checking and Savings.
- The transfer button is greyed out or errors upon submission.

### What to check

**Wrong class selected**

- **Check:** Confirm the student is viewing the intended class.
- **Fix:** Switch to that class and try the transfer again. Banking is a core feature.

**Insufficient funds or wrong passphrase**

- **Check:** Ask the student if they see a specific error.
- **Fix:** Check the displayed error. Students need enough funds in the source account to transfer.

## When to Contact Support

Report this issue if:

- A confirmed purchase reversal has no matching credit after you clear the filters.
- Interest algorithms miscalculate payouts or post infinite loops.
