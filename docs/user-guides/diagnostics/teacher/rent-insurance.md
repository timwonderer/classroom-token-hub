---
title: Rent and Insurance Troubleshooting
description: Why rent bills, waivers, late fees, or insurance policies behave unexpectedly.
category: diagnostics
subcategory: teacher
roles: [teacher]
related:
  - user-guides/diagnostics/teacher/store
  - user-guides/diagnostics/teacher/transactions-banking
---

# Rent and Insurance Troubleshooting

## Rent is not showing for students

### Symptoms

- Students cannot see their impending rent charges.
- The rent payment button is missing or disabled.

### What to check

**Rent feature disabled**

- **Check:** Verify Rent is enabled in **Class Tools → Economy Features** for the class period.
- **Fix:** Enable the feature.

**Rent cycle has not started**

- **Check:** Check the rent due date and preview window in Rent Settings.
- **Fix:** Rent does not appear until the preview window begins. Adjust the due date or preview window length if necessary.

**Student in wrong class context**

- **Check:** Verify the student's dashboard class switcher.
- **Fix:** Rent is billed per class. Ask the student to switch to the correct class.

## A rent change has not taken effect

### Symptoms

- You saved new rent terms but students are still billed the old amount.

### What to check

**The period was already billed**

- **Check:** Look for the *These rent terms start [date]* notice on the Rent page.
- **Fix:** Nothing to fix. Terms are fixed to a period when its bills go out. With bill preview on, a change saved during the preview window starts one period later. See [When a change takes effect](../../features/teacher/bills/rent-settings.md#when-a-change-takes-effect).

## Rent payments look wrong

### Symptoms

- Students cannot make partial payments.
- Late penalties are not applied.
- Students can make store purchases while late on rent.

### What to check

**Incremental payments disabled**

- **Check:** Look at your Rent Settings configuration.
- **Fix:** Incremental payments only work when explicitly enabled in settings; otherwise, rent must be paid in full.

**Grace period active**

- **Check:** Check the late penalty grace period setting.
- **Fix:** Late penalties only apply *after* the grace period ends, not immediately on the due day. The grace period counts from the end of the due date.

**Purchase prevention disabled**

- **Check:** Check the "Prevent purchases when late" setting.
- **Fix:** Review the class’s overdue-purchase restriction. When it applies, only products explicitly permitted with overdue obligations can be bought. A rent link alone does not authorize a purchase.

## Insurance enrollments or claims fail

### Symptoms

- Students cannot buy a policy or submit a claim.

### What to check

**Waiting periods or claim limits**

- **Check:** Review the policy tier requirements.
- **Fix:** Claims are blocked before coverage start dates (waiting periods), or when max claims per period are reached.

**Policy exclusivity**

- **Check:** See if the student is already enrolled in a different tier.
- **Fix:** One policy per tier is enforced when tiers are configured.

**Past due premium**

- **Check:** Ask the student whether their coverage card reads **Past due, pay now**.
- **Fix:** Their automatic premium payment failed and coverage is paused. They pay it from **View policy** on that card; claims work again from the moment they pay. Claims about things that happened while coverage was paused stay uncovered.

## When to Contact Support

Report this issue if:

- The system charges widespread duplicate late fees to the same student.
- Claims process but the reimbursement logic fails to trigger.
