---
title: Hall Pass Troubleshooting
description: Why hall pass configuration, approvals, or pass balances behave unexpectedly.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/store
  - user-guides/diagnostics/teacher/attendance-payroll
---

# Hall Pass Troubleshooting

## Configure tab says it cannot load the class scope

### Symptoms

- The **Configure** tab shows **Class scope not found** or **Hall pass is disabled for this class**.
- Pass destinations and their controls do not load, so the configuration instructions are unavailable.

### What to check

**The active class context is unavailable**

- **Check:** Confirm a class is selected in the teacher sidebar, then reload Hall Pass Management and open **Configure**.
- **Fix:** If a class is selected and the message persists, do not attempt to configure passes. Report the class name and the exact message to support; this is an application configuration failure.

**Hall Pass is disabled for the class**

- **Check:** Open **Class Tools → Economy Features** and verify Hall Pass is enabled for the active class.
- **Fix:** Enable Hall Pass from **Class Tools → Economy Features**, then reload the Hall Pass Management page and open **Configure**. Until it is enabled, destination controls cannot be viewed.

## Passes cannot be approved

### Symptoms

- You cannot approve a student's hall pass request.
- The approve button is disabled or missing.

### What to check

**Hall pass feature disabled**

- **Check:** Verify Hall Pass is enabled in **Class Tools → Economy Features** for the class.
- **Fix:** Enable the feature to allow approvals.

**Pass is no longer pending**

- **Check:** Look at the pass status in the queue.
- **Fix:** Approved, rejected, or cancelled passes cannot be re-approved. The student must submit a new request.

**Insufficient passes available**

- **Check:** Check the student's remaining hall pass balance.
- **Fix:** Approval consumes one pass. If the balance is zero, review the student’s pass balance on their detail page before granting more.

## Hall pass tracking looks wrong

### Symptoms

- Passes are stuck in the queue.
- Pass deductions are incorrect.

### What to check

**Pass is still in Issued**

- **Check:** Ask whether the student has left class.
- **Fix:** Select **Left Class** when they leave. When they come back, use **Returned** in the **Out** tab. Approval alone does not start the clock.

**A pass deducted when you didn't expect it to**

- **Check:** Every destination configured on the **Configure** tab deducts one pass when you approve a request for it — there is no setting on that tab to exempt a destination, and no fixed list of destination names (like "Office" or "Summons") that are treated differently.
- **Fix:** This is expected: approving any pass deducts one from the student's balance, regardless of destination or reason. ("Done for the day" is not a hall pass destination at all — it ends the student's work session and never touches the pass balance.)

## When to Contact Support

Report this issue if:

- The public verification link fails to load after you generate it.
- Marking a pass left or returned repeatedly produces a server error.
