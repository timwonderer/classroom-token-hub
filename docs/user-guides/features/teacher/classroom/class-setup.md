---
title: Class Setup and Join Codes
category: features
subcategory: teacher-classroom
roles: [teacher]
description: Create a class, choose its time zone, and share its join code with students.
keywords: [class setup, join code, create class, section, time zone, switch class]
---

# Class Setup and Join Codes

Each class you teach is its own economy. Balances, payroll settings, store items, rent, and attendance all belong to one class and never cross into another. If you teach four periods, you create four classes, each with its own join code.

You create your first class when you sign up. After that you add classes from the sidebar.

## Creating a class

1. In the teacher sidebar, select **Create New Class**.
2. Fill in the form:

    | Field | What to enter |
    | --- | --- |
    | Class Name | What you call the course — "Chemistry", "Math Period 3" |
    | Section | Optional label for your class |
    | Time Zone | The time zone the class actually meets in |
    | Your display name | Two boxes, one name. Whatever your students should see — "Ms." and "Ayala", or "Chief" and "Jones" |

3. Select **Create class**.

You land in the new class immediately, and the sidebar switches to it.

## Sharing the join code

Every class gets its own join code automatically.

1. In the teacher sidebar, open **Classroom**.
2. Select **Students**.
3. On the **Class Roster** tab, the join code is in the green card at the top. Select **Copy** to put it on your clipboard.

The card also shows whether every seat has been claimed, and a short set of instructions to read aloud to students:

1. Go to the student sign-in page.
2. Select **First Time? Set Up Account**.
3. Enter the join code, then the first and last name from your roster.

## Adding students to the roster

The join code alone does not let a student in — their name has to be on the roster first.

1. On the **Students** page, select the **Add Students** tab.
2. Paste from Excel or Google Sheets, or type into the grid. Two columns (First Name, Last Name) or three (First Name, Last Name, Notes) are accepted.
3. Select **Add Students**.

Each row becomes an unclaimed seat. When a student enters the join code and their name, they take that seat.

## Switching between classes

**Switch Class** is at the bottom of the teacher sidebar, above **Create New Class**. Pick a class and the page reloads into it. Every page you open afterward — payroll, store, attendance, banking — applies to the class you selected.

The choice sticks. It is saved to your account, not to the browser tab, so closing the app and signing back in later — on any device — puts you back in the class you were last working in. Creating a class also switches you into it.

Because the choice belongs to your account, switching in one tab or on another device also changes it for pages you already have open. If you then save, approve or preview something from a page showing the other class, nothing is changed and you see *This page is for a different class than the one now active. Switch back to the class the page was opened for, then reload. Nothing was changed.* The message appears at the top center of the page and stays until you close it. A page left open also shows a **This page is showing a different class** warning with the same advice. Switch back, reload the page, and try again. If you see *Reload the page and try again. Nothing was changed.*, reload and repeat the step.

If the switch fails, a yellow warning appears directly beneath the dropdown reading *Unable to switch classes right now* or *Network error while switching classes*, and you stay where you are. Nothing is half-applied; try again.

## The "Select a class to continue" screen

When you are signed in but no class is selected, for example right after you delete the class you were in, you get a page headed **Select a class to continue** instead of your dashboard.

Choose a class from the dropdown — each is listed as its name followed by its join code — and select **Continue**. Nothing in any class economy is affected. The page also has **Create a new class** and **Log out**.

## Renaming a class

**Class Name** and **Section** can both be changed later on **Class Tools > Customizations**. The time zone cannot — see below.

## Deleting a class

> [!CAUTION]
> Deleting a class is permanent. It removes the class's students, transactions, payroll and purchase history. A student who belongs to another class keeps their account; a student who exists only in this class is deleted. There is no undo, so save anything you need first.

You can delete only the class you are in, so switch to it first. Have your authenticator app ready.

1. Open **Class Tools > Delete Class** and read the warning.
2. Select **Delete** followed by the class name.
3. In **Confirm Deletion**, wait for the 30-second countdown.
4. Type the confirmation phrase shown on screen by hand.
5. Enter a current six-digit code in **Current authenticator code**.
6. Press and hold **Hold to Confirm** for 10 seconds. You can select **Cancel** before the hold completes.

If you have other classes, your teacher account stays and you land on **Select a class to continue**.

If it is your only class, deleting it deletes your teacher account too, and you are signed out. See [Account Deletion](../settings/account-deletion.md).

If you see *Class deletion did not complete. Review the confirmation and enter a fresh authenticator code.*, check the phrase and enter a new code. You can try a class or teacher account deletion up to three times an hour.

## Important notes

> [!WARNING]
> **The time zone is permanent.** It anchors when a payroll day starts, when rent comes due, and how attendance days are counted. You cannot change it after the class is created. If you pick the wrong one, create a new class.

> [!WARNING]
> Use distinct **Class Name** values such as “Chemistry P1” and “Chemistry P3” so you can tell classes apart in **Switch Class**.

**Names must match.** A student claiming a seat types the first and last name exactly as they appear on your roster. If a student cannot find their account, check the roster spelling before anything else.

Two students with the same name are fine. Each one gets a separate seat and a unique code for claiming it.

Your display name is set per class. Changing it in one class does not change it in another.

## Why it works this way

Students claim an existing seat using the class join code and roster name, then choose their own credentials. Each class has its own teacher, roster and economy.

## Related guides

- [Student Management Overview](students-overview.md)
- [Join or Add a Class (Student)](../../student/account/join-class.md)
