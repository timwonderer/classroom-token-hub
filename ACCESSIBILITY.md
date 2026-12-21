# Accessibility

Students should be able to tap in for class, check their pay, and question a charge without handing their account to someone else. Teachers should be able to take attendance, run payroll, and help students resolve mistakes. People with disabilities should be able to use Classroom Token Hub (CTH), read its guides, and contribute to the project.

> [!NOTE]
> If you need help now, email [support@classroomtokenhub.com](mailto:support@classroomtokenhub.com) if you can't sign in or use the [in-app reporting options](#reporting-accessibility-issues). You don't need a GitHub account.


## Priorities

Our goal is to meet the Web Content Accessibility Guidelines (WCAG) 2.1 Level AA. We haven't verified conformance across CTH.

- **Keyboard access.** You should be able to see where you are, reach each control, and return to your place after closing a dialog.
- **Screen reader access.** Headings should help you find the right section. Controls should tell you what they do and whether a section is open or closed.
- **Readable information.** You should be able to tell whether a payment went through without relying on color. An error should explain what happened and what you can do next.

### How we're building our manual testing process

CTH is a teacher-funded project. An independent conformance audit is beyond our current budget. Students and teachers should be able to expect at least the same level of accessibility from CTH as they would from a commercial platform with a much larger budget.

Pope Tech gave CTH temporary, free access to its Pro tools so we could learn from its AIM Score methodology, which pairs automated scans with guided manual checks. We're using that approach to develop our own repeatable manual accessibility tests for everyday classroom tasks.

For example, when a student reports a charge, can they use a keyboard to find the transaction, explain the problem, and submit the report? Can they tell with a screen reader whether it went through? Our goal is to document the steps, record where people get stuck, and repeat the same checks after a fix and when the page changes.

## Contributor expectations

For changes to pages, shared layouts, styles, or interactions, try the affected task using only a keyboard. Check labels, heading order, visible focus, contrast, and how errors and changes in status are communicated. If you change a shared control, check the student and teacher pages that use it.

Follow the [accessibility requirements](docs/INVARIANT/ARCHITECTURE/INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md) and run the [required checks](docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-002_Accessibility_Validation_And_PR_Gate.md). The [Accessibility Gate](.github/workflows/accessibility-gate.yml) checks templates and runs axe-core in Chromium. Each changed user-facing template needs coverage through an application page or a test that renders a representative example.

In the [pull request report](.github/PULL_REQUEST_TEMPLATE.md), describe the tasks and states checked, exact commands, results, barriers found, fixes, and remaining risks. Explain any blocked checks. Record accessibility findings and fixes in the [changelog](CHANGELOG.md) and confirm the update in your report.

## Reporting accessibility issues

- **Students** — In **Help & Support**, open **Report an Issue** and choose **Report General Issue**. Your teacher reviews it first and can send it to the developer. If the form itself gets in your way, tell your teacher directly.
- **Teachers** — For a problem you encounter, open **Support** and choose **Submit Ticket** after filling out the form. To pass along a student's existing report, use **Student Issues**.
- **Anyone** — Email [support@classroomtokenhub.com](mailto:support@classroomtokenhub.com) for help with the app, guides, or contributing.

Tell us what you were trying to do, what happened, and where you got stuck. A page title or URL without private details helps. If you know them, include your browser, operating system, and any assistive technology you used.

Screenshots and recordings are optional. You never need to disclose a disability. Leave out student names, class codes, passwords, and sign-in or recovery codes. Check images and links for private details before sharing.

### Severity

You don't need to choose a severity level. Tell us how the barrier affected you. For example, could you finish only with help, or did you miss the chance to tap in before class ended? If there's a deadline, include it.

### How we respond

If you filed your report in the app, check **My Issues** (students) or **My Tickets** (teachers) to confirm it was received and follow its status. If you reported by email, follow up in the same email thread. If a classroom task is time-sensitive, tell your teacher right away.

This project has a single human being behind the scene: a full-time high school science teacher. Replies and fixes can take time, and we can't promise a response date. You can ask for a workaround by email. If you try a fix and still get stuck, tell us which step still fails.

## Ownership and maintenance

The CTH maintainer reviews reports, coordinates fixes, and keeps this statement current. Review it whenever reporting options, testing coverage, or known limitations change. When maintainership changes, hand over outstanding reports and responsibility for this statement to the incoming maintainer.

## Supported environments

CTH runs in a web browser. Our automated tests use Playwright with Chromium on Linux. They check selected pages, including sign-in and support, and [test dialog behavior](tests/test_app_dialog_accessibility_browser.py) with Tab, Shift+Tab, Enter, and Escape.

These checks can't tell us what a screen reader actually announces. We haven't verified every task across desktop and mobile browsers, touch devices, screen readers, magnifiers, or voice control.

## Known limitations

- **Teacher sign-up.** You may first learn that you need a passkey when you reach **Security** after signing in. Have an authenticator app and a device or password manager that can save a passkey ready before you start. If scanning the QR code is difficult, enter the setup code shown below it in your authenticator app. [Follow the sign-up issue](https://github.com/timwonderer/classroom-token-hub/issues/1961).
- **Savings chart.** On **Finances**, the monthly figures for the 12-month projection are available to screen readers in the table called **Projected savings balance by month**. That table isn't visible on screen. If you need the numbers in a visible table, [contact support](mailto:support@classroomtokenhub.com).

## Feedback and improvements

For suggestions about this statement or how we test, [open a GitHub issue](https://github.com/timwonderer/classroom-token-hub/issues/new) or propose an edit in a pull request. GitHub issues are public. If a barrier is affecting you now, [report it directly](#reporting-accessibility-issues).

