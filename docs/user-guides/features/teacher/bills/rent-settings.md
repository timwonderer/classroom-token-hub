---
title: Rent Settings
category: features
subcategory: teacher-bills
roles: [teacher]
description: Set the rent amount, choose how often it comes due, pick the first due date, and read who is current and who is behind.
keywords: [rent, amount, frequency, custom period, due date, day of month, roster, behind on rent, CWI]
---

# Rent Settings

**Bills > Rent** opens **Rent Management**, a three-tab page:

- **Overview** — what rent is currently set to, and which students are current or behind
- **Settings** — the five collapsible sections where you configure everything
- **Waivers** — forgiving a specific unpaid assessment

This guide covers the Overview tab and the first two Settings sections: how much rent is, how often it comes due, and when the first one lands. Grace periods, penalties, and student payment options are in [Customizing Rent Behaviors](rent-behaviors.md); reviewing rent-linked store items is in [Rent Itemization](rent-itemization.md).

## Reading the Overview tab

Two cards head the tab: **Current on Rent** and **Behind on Rent**, each a headcount.

**Current Rent Configuration** below them is read-only — it reflects what you saved, not somewhere to edit. When a rent change you saved has not started yet, this card is titled **Saved Rent Configuration** instead, and a notice above it tells you which terms students are on in the meantime (see [When a change takes effect](#when-a-change-takes-effect)):

| Field | What it shows |
| --- | --- |
| **Rent Amount** | The amount with its frequency suffix — *per day*, *per week*, *per month*, or *every X [unit]* |
| **Late Penalty** | The amount, plus *once per period* or *every X days* |
| **Grace Period** | Days |
| **First Due Date** | A date, or *Day X of each month* |
| **Current Rent Period** | The period in effect now, from its first day to its last covered day, or *Not active yet* |
| **Next Due Date** | The last day to pay before the next period starts, or *Not scheduled yet* |

Badges beneath show which behaviours are on: **Bill Preview** (with its day count), **Incremental Payment**, **Prevent Purchase When Late**, and **Total Students**. Green means on, grey means off.

**Student Roster** splits the class into a green **Current** section and a red **Behind** section. Behind rows read *Behind by X cycle* or *Behind by X cycles* — cycles, not days, so a student two periods in arrears is visibly worse off than one who is a day late. With no students it reads *No students in class yet.*

## When a change takes effect

**A rent change never applies to a period students have already been billed for.** Once a period's bills have gone out, its terms are fixed: you cannot raise rent, shorten a grace period, or change a due date on a bill students already hold.

When rent is running and you save a change to its terms, the page asks *When would you like this to take effect?* and shows two dates:

- **Apply on [next charge date]** is the first charge that has not been billed yet.
- **Apply on [following charge date]** leaves that charge as it is and starts with the one after.

A bill goes out on its preview day even if you have not looked at it, so a change saved after that day starts with the following bill. For example, with rent due on the 20th and a 14-day preview, the April 20 bill goes out on April 6. A change saved on April 15 offers May 20 or June 20.

Amount, frequency, due dates, grace period, late penalty, bill preview and partial payment are terms. The **Prevent Purchase When Late** and **Bypass CWI Warnings** switches apply as soon as you save, without asking. Before the first bill has gone out, a change applies as soon as you save it.

You will see this in three places:

- **When you save**, the confirmation names the date your new terms start and the terms students stay on until then. Students see the current rent, the new rent and its start date on their **Rent** page.
- **On the Overview tab**, a notice reads *These rent terms start [date]* for as long as the change is waiting, and the configuration card is retitled **Saved Rent Configuration** so it is clear you are looking at terms that are not yet in force. The notice says whether a period is *already underway* or the next period *has already been billed*.
- **On the Settings tab**, the same notice sits above the form.

The notice states the amount students are actually being billed right now, so you can always tell the two apart. Once the first period under the new terms begins, the notice disappears and the card goes back to reading **Current Rent Configuration**.

If rent billing has been stopped for the class, the notice says so instead: your saved terms are recorded but nothing is scheduled to pick them up until billing resumes.

This is the same rule that governs rent-linked store items. It exists so that a change of mind cannot land on students retroactively.

## Turning rent off

Turning rent off in your class features stops **new** rent. It never erases what students already owe:

- Bills for a period that has not started, that a student has paid **nothing** toward, are cancelled. The student owes nothing for that period.
- A student who has paid **anything** toward a future period keeps it: that period happens for them, perks included, and any remainder stays owed.
- Rent already owed stays owed. Students keep their **Rent** page, can still pay, and late fees keep accruing under the terms each bill was issued with.
- No new periods are scheduled while rent is off, and paying off the last bill does not turn rent back on. When you turn rent back on, billing resumes from the next period.

## Setting the amount and frequency

Open the **Settings** tab and expand **Rent Amount & Frequency**.

- **Rent Amount ($)** — *How much students pay per rent period*
- **Payment Frequency** — **Per Week**, **Per Month (30 days)**, or **Custom**. Rent cannot be charged every day; a custom period must be at least two days

Choosing **Custom** reveals two more fields: **Custom Period Value** (*Number of time units*) and **Custom Period Unit** (**Days** / **Weeks** / **Months**). The section header then carries a **Custom** badge so you can see at a glance that this class is not on a standard cycle.

**Bypass CWI Warnings** sits at the bottom of this section: *Suppress live CWI warnings for rent and hide rent notes from Economy Health for this class.*

## Setting when rent comes due

Expand **Due Date Settings**.

- **First Rent Due Date** — *When the first rent payment is due (subsequent payments calculated from this)*
- **Due Day of Month (for monthly frequency)** — *Day of month rent is due (1-31, only used for monthly frequency)*

These two are not alternatives. The first due date anchors the whole schedule for every frequency. The day-of-month field only does anything when frequency is monthly, and it is what keeps rent landing on the 1st rather than drifting by 30-day steps.

Once a value is set, the section header shows an **Active** badge.

## Saving

**Save Settings** at the bottom of the tab commits every section at once, not just the one you expanded.

## Pricing rent against the economy

Rent is checked live against your Classroom Wage Index. When payroll is configured, the page shows a recommended range based on expected weekly hours — rent that consumes most of a student's earnings leaves nothing for the store, and rent that costs less than a snack teaches nothing.

If payroll is not configured yet, a **Payroll Configuration Warning** banner appears at the top of the Settings tab explaining what is missing.

## Important notes

> [!IMPORTANT]
> **Set payroll before you set rent.** Rent is priced as a share of what students earn. Without payroll configured there is no wage index to price against, and the page will tell you so.

**The Overview tab is a mirror, not a control panel.** Every value there comes from the Settings tab. If a figure looks wrong, fix it in Settings and save — there is nothing to click on Overview.

Pick a **First Rent Due Date** a week or two after you launch the economy. Students need at least one payroll run in the bank before the first bill arrives, or rent begins as a debt rather than a decision.

## Related guides

- [Customizing Rent Behaviors](rent-behaviors.md)
- [Rent Itemization](rent-itemization.md)
- [Economic Engine](../economy/economic-engine.md)
