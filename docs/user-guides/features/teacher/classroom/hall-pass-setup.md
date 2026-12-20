---
title: Hall Pass Configuration
category: features
subcategory: teacher-classroom
roles: [teacher]
description: How to configure hall-pass destinations and their limits.
keywords: [hall pass setup, pass types, queue limit, destinations, bathroom, configuration]
---

# Hall Pass Configuration

**Classroom → Hall Pass → Configure** opens the **Hall Pass Configuration** tab, where you set your destinations and their limits.

Use this page to configure the destinations and limits students can request in your class.

## What your class actually uses

The saved destinations and their queue limits are the options students see and the destinations the approval queue on the [Hall Pass](hall-pass.md) page works against. New classes start with the built-in destinations; edit the list here when your class uses different destinations or limits.

## Reading the page

**How It Works** explains the destination limit and its read-only total:

| Control | What it is meant to do |
| --- | --- |
| **Students Out At Once** | Maximum number of students who may be out for that destination. A value of `0` blocks the destination. |
| **Total Students Out At Once** | Read-only sum of the destination limits; it is a planning summary, not a separate setting. |

Enable or disable the Hall Pass feature from **Class Tools → Economy Features**. The **Configure** tab only controls destinations and their limits.

## The Pass Types card

The card lists your destinations, each with a name, a red delete button, and its **Students Out At Once** limit.

The list opens with the saved destinations for the active class. If none have been configured, it starts with the built-in defaults.

**Add New Pass Type** opens a modal asking for a **Pass Type Name** and a **Students Out At Once** limit. If the limit is left blank, it defaults to `10`. The modal rejects a blank name, a duplicate name, and any negative number.

Adding or removing a destination changes only what is on screen; the page reminds you with *Pass type added. Don't forget to save!*

## Total Limits

**Total Limits** shows **Total Students Out At Once**. It is read-only and adds the individual destination limits.

## Saving

Choose **Save Configuration** to apply your changes to the selected class. **Reset to Saved** discards unsaved changes.

Saving with an empty list is refused with *Please add at least one pass type.* Saving with destinations listed reports *Configuration saved successfully!*.

## How limits affect approval

Students choose enabled destinations in **Choose Break Type**. When a destination fills up, another student must return before a place opens.

Approval checks count every pass approved today that has not been returned. That includes students who were approved but have not left yet. A destination blocks further approvals when its **Students Out At Once** limit is reached. Across the class, approvals are blocked when the count reaches the smaller of **Out Limit** (above the tabs) and the sum of destination limits. For example, an Out Limit of 10 and destination limits totaling 6 block further approvals when 6 passes are approved and not yet returned. With a limit of 1, an approved pass fills the place even before the student leaves.

## Related guides

- [Hall Pass](hall-pass.md)
- [Hall Pass Troubleshooting](../../../diagnostics/teacher/hall-pass.md)
- [Hall Passes (Student)](../../student/work/hall-passes.md)
