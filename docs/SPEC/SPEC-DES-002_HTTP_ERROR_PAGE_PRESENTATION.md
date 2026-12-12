# SPEC-DES-002: HTTP Error Page Presentation

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SPEC-DES-002 | 1.0 | 2026-12-09 | None (new) | Normative |

---

## I. Purpose

Define how every full-page HTML error response the application generates looks and is built: layout,
typography, colour, icons, alert level, component order, and the rules that apply when assets are
unavailable. The page presents an HTTP response that has already been determined. It does not explain
causes, interpret domain state, or choose among variants. What the page says and which actions it offers
are set by `SPEC-OPS-007`.

## II. Scope

1. Applies to every full-page HTML error response the application generates, for the statuses in §VI and
   the generic fallback in §VI.2. This includes the 418 page and its Easter-egg content.
2. Governs application-generated responses only. Error responses generated in front of the application
   (a reverse proxy, an edge gateway, or an infrastructure maintenance page) are outside this
   specification. Their presentation is an infrastructure concern and is not produced by the application's
   templates.
3. Does not apply to JSON or plain-text bodies (`SPEC-OPS-007` §XII), to in-page validation messages, or to
   responses that are not errors.

## III. Authority Level

Normative (Tier 2). It operationalizes `INV-ARC-020` for HTTP error pages and binds through
`INV-ARC-020` §IV and §VII. It applies `SPEC-DES-001`'s token architecture and shared-surface rule and
must not weaken them. Where it and `INV-ARC-020` conflict, `INV-ARC-020` governs.

## IV. Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md` (§V.8 template purity is INV-ARC-022; this section is INV-ARC-020's incorporated contract)
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-022_REQUEST_CONTEXT_AND_PAGE_RENDERING.md` (§V.8 template purity; §VII)
- `docs/SPEC/SPEC-DES-001_DESIGN_SYSTEM_AND_VISUAL_IDENTITY.md`
- `docs/SPEC/SPEC-OPS-007_HTTP_ERROR_COMMUNICATION.md`
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-002_Accessibility_Validation_And_PR_Gate.md` (render fixtures)
- `docs/STANDARD_OPERATING_PROCEDURES/TESTING/SOP-TEST-003_Test_Creation.md` (§IX.A mutation proofs)

---

## V. Page Structure

Every error page, dedicated or generic, has this structure in this order:

1. **Shell.** `<html lang="en">`. `<title>` "`<code>` – `<heading>`". `<body class="error-page">` with no
   role class (§VIII.1). One `<main id="main-content" aria-labelledby="error-heading">`.
2. **Header band.** The Material Symbol icon, then the status code and the heading as one
   `<h1 id="error-heading">`. The code and the heading are two `<span>` elements, shown on two lines.
   The icon is `aria-hidden="true"`, except on 404 (§VI.1 and §X.3).
3. **Explanation card.** One shared `alert_card` at the level in §VI, with `heading_tag="h2"`. Its title and
   body come from `SPEC-OPS-007` §V.
4. **Outcome notice.** Only when `SPEC-OPS-007` §VI applies. A shared component with an `h2` heading
   "Did it go through?".
5. **Reference.** Only when `SPEC-OPS-007` §VIII applies. A shared component with an `h2` heading
   "Getting help", containing the reference.
6. **Guidance.** An `h2` "What can you do?" followed by a native `<ul>`. Present on every page.
7. **Actions.** A `<nav aria-label="Next steps">` holding the actions in the order `SPEC-OPS-007` §VII gives.

A section with nothing to show is omitted entirely. It is never rendered empty, as a placeholder, or as
"none".

## VI. Canonical Presentation by Status

### VI.1 Dedicated statuses

Icon and alert level are fixed by status. Titles, bodies, guidance and actions are defined in
`SPEC-OPS-007` §V.

| Status | Reason phrase | Material Symbol | Alert level | Header icon |
|---|---|---|---|---|
| 400 | Bad Request | `warning` | warning | decorative |
| 401 | Unauthorized | `lock_person` | warning | decorative |
| 403 | Forbidden | `block` | info | decorative |
| 404 | Not Found | `search_off` | info | the only content of a link to `/teapot`; the link carries the accessible name (§X.3) |
| 405 | Method Not Allowed | `block` | warning | decorative |
| 418 | I'm a Teapot | `emoji_food_beverage` | info | decorative |
| 429 | Too Many Requests | `hourglass_top` | warning | decorative |
| 500 | Internal Server Error | `error` | danger | decorative |
| 502 | Bad Gateway | `cloud_off` | danger | decorative |
| 503 | Service Unavailable | `construction` | danger | decorative |
| 504 | Gateway Timeout | `timer_off` | danger | decorative |

The 502 and 504 pages are rendered only for responses the application itself generates (§II.2).

### VI.2 Generic statuses

Any other full-page error uses the generic page with the status code and reason phrase the execution layer
determined.

| Class | Material Symbol | Alert level |
|---|---|---|
| Other 4xx | `help` | info |
| Other 5xx | `error` | danger |

Status-specific headers are kept (for example `Allow` on 405). The generic page is the same template as
the dedicated pages (§IX.1).

### VI.3 Material Symbols verification

The Material Symbols Outlined font is self-hosted at `static/fonts/material-symbols-outlined.woff2` and
loaded by `static/css/fonts.css`. Every name in §VI.1 and §VI.2 was checked against that font's GSUB
ligature table on 2026-12-09, and each resolves to its own glyph. Two names were rejected:

- `error_outline` resolves to the `error` glyph, so it is not a distinct icon. §VI.2 uses `error` for other
  5xx and `help` for other 4xx.
- `report_problem` resolves to `warning`, so it is not used.

Names used by existing templates are `warning`, `lock_person`, `search_off`, `emoji_food_beverage`,
`hourglass_top` and `error`. The names `block`, `cloud_off`, `construction`, `timer_off`, `help` and
`coffee` are verified in the font but not yet used by any template. Use of an icon not present in the
table above requires amending this specification.

## VII. Visual Properties

Every value is a token from `static/css/tokens.css` or a structural value that `SPEC-DES-001` permits. No
literal colour appears in any error template.

| Element | Property | Value |
|---|---|---|
| Page | background | `--surface` |
| Page | font family | `--font-family` |
| Page | padding | `--space-8`; `--space-6` at `--breakpoint-md` |
| Card | max-width | 900px (structural); width 100% |
| Card | background, shadow, overflow | `--surface`, `--shadow-lg`, hidden |
| Header band | background | `--primary` of the default `:root` theme (§VIII.1) |
| Header band | text colour | `--text-inverse` |
| Header band | padding and alignment | `--space-8`, centred |
| Header icon | size | `--icon-2xl` (3rem), applied with the `.icon-2xl` class |
| Header icon | colour | `--text-inverse` |
| Status code | size, weight, line height | `--text-6xl`, `--weight-normal`, `--leading-tight` |
| Heading (meaning) | size, weight, opacity | `--text-3xl`, `--weight-normal`, full opacity |
| Explanation card | alert level | §VI |
| Card title | size and weight | the shared `alert_card` title style |
| Body text | size and leading | `--text-base`, `--leading-normal` |
| Section headings (`h2`) | size, weight, margin | `--text-xl`, `--weight-semibold`, `--space-4` below |
| Guidance list | markers, item padding | native markers; `--space-2` vertical |
| Support reference | label and value | label `--text-sm`, `--text-muted`; value `--text-base` in `--font-data` |
| Actions row | display, gap, wrap | flex, `--space-4`, wrap, centred |
| Actions row | narrow screens | a single column at `--breakpoint-md` |
| Primary action | class | `.btn` primary |
| Secondary action | class | `.btn-outline-secondary` |
| Status link and external link | style | text link; `--text-inverse` on the band, `--accent-text-on-light` on the card |
| Focus | outline | the existing `:focus-visible` rule; every control shows it |
| Motion | transitions and timers | none (§IX.5) |

The 768px breakpoint is written as the literal value of `--breakpoint-md`, because CSS custom properties
cannot appear inside `@media` conditions. A test asserts that the literal equals the token.

### VII.1 Contrast

`--text-inverse` on `--primary` meets WCAG 2.1 AA for body and heading text. The status heading is at full
opacity. Any opacity on error text is removed from the existing stylesheet and is not reintroduced.

## VIII. Theme

### VIII.1 Default theme for every error page

Every error page renders with the default `:root` theme in `tokens.css`. The `<body>` carries no role class
for any session or role. A role-specific theme is never applied to an error page.

The safe-destination link (`SPEC-OPS-007` §VII.1) still depends on the decoded session role, which chooses
the link target. The colour is fixed. The template never branches on role for styling (`SPEC-DES-001` §V.2).

## IX. Template and Rendering Rules

1. **One template.** `templates/error.html` renders every full-page error from a registry row of
   `SPEC-OPS-007` §V, with the icon and alert level from §VI. There are no per-status templates.
   Status-specific needs are fields of the row: the 401 sign-in choices, the 404 `/teapot` link, and the 418
   external link.
2. **Inputs only.** The template reads only the row, the metadata named in `SPEC-OPS-007` §V.4, and
   `url_for` and `static_url`. It reads no session value, current user, context value, feature setting,
   domain row or request object, and calls no service (`INV-ARC-022` §V.8).
3. **No context processors.** Error responses are rendered without application context processors, so no
   processor query runs during error rendering (`SPEC-OPS-007` §XIV).
4. **No inline styling.** The template has no `<style>` block and no inline `style` attribute carrying a static
   value (`SPEC-DES-001` §IX). All error styling sits once under `body.error-page` in the Error Pages section
   of `static/css/style.css`.
5. **No motion or timers.** Nothing on the page moves, changes, reloads or navigates on a timer.
6. **No accessibility repair in script.** Every attribute that accessibility depends on is in the
   server-rendered markup.
7. **No history navigation.** The page has no `history.back()` action.

### IX.1 Generic page

`error.html` renders the generic row of `SPEC-OPS-007` §V.2 and the icon from §VI.2. It is the same template
as the dedicated pages.

### IX.2 Assets unavailable

- **Stylesheet unavailable.** The page still renders as a document: headings, text, lists and links are in
  the markup. The band loses its colour, and the links stay usable.
- **Font unavailable.** The system stack in `--font-family` takes over. No layout depends on font metrics.
- **Icon font unavailable.** Icons are `aria-hidden`, so no information is lost. The 404 link keeps its
  accessible name because the name is on the link.
- **Scripts disabled or failed.** Every section and action works. No error template loads a script.
- **Database unavailable.** No query runs, so the page is unaffected.

## X. Accessibility

1. One `h1` per page. Section headings are `h2`. No heading level is skipped (`INV-ARC-020` §VI, §IX).
2. Icons are decorative unless an icon is the only content of a link. A link whose only content is an icon
   carries the accessible name.
3. The 404 link to `/teapot` has the accessible name "I'm a teapot (HTTP 418) page". It is reachable in
   normal tab order and shows a visible focus indicator.
4. Contrast meets WCAG 2.1 AA in the default theme (§VII.1).
5. Severity is never conveyed by colour or icon alone. The heading and explanation state it in words.

## XI. Validation

Each item is proved by a test. Structural guards ship with a mutation proof (`SOP-TEST-003` §IX.A).

| Boundary | Proof |
|---|---|
| Structure | render each dedicated status and the generic page; one `h1`; heading order; section order; omitted sections absent |
| Computed properties | `getComputedStyle` for each row of §VII resolves to the named token; the breakpoint literal equals `--breakpoint-md` |
| Theme | no role class on any error body; the default `:root` tokens are in use |
| Contrast | WCAG 2.1 AA for `--text-inverse` on `--primary`, and for `--accent-text-on-light` on `--surface` |
| Responsive | at 320px, 375px, 768px and 1280px: no horizontal scroll; actions stack at the breakpoint |
| Accessibility | axe gate on every template state; the 404 link is keyboard reachable with its accessible name |
| Resilience | with the database unreachable, with an aborted transaction, and with scripts disabled: the page renders and issues zero SQL statements |
| Structural guards | the error template contains no `<style>`, no `history.back`, no role branch, and no reference to `session`, `current_user`, `g.` or a domain object |
| Assets | the page remains readable with the stylesheet, fonts and icon font removed |
| Icons | every icon name in §VI resolves in the self-hosted font (§VI.3) |

## XII. Amendment

### Revision History

**v1.0 (2026-12-09).** Initial version, consolidated from the owner's review of the HTTP error-page
decision package (D1–D7, D7c) and its D3 presentation review. Registered in `SOP-DOC-001`, and incorporated
into `INV-ARC-020` §IV and §VII, `SPEC-DES-001` §IX, and `SPEC-OPS-004` §6.6 in the same change.

Changes to this specification require a version increment, an updated effective date, the supersession
entry, and an update to `INV-ARC-020`'s incorporation reference when the change alters incorporation.
Registration follows `SOP-DOC-001`.
