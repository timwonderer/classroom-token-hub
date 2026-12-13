# SPEC-OPS-007: HTTP Error Communication

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SPEC-OPS-007 | 1.0 | 2026-12-09 | None (new) | Normative |

---

## I. Purpose

Define what the application communicates when a request cannot proceed normally. For each status it fixes the
approved content, the actions and their order, the outcome notice, the support reference, the status link and
the protocol headers. It also states what an error response must never convey. An error response reduces
uncertainty without inventing certainty.

## II. Scope

1. Applies to every HTTP 4xx and 5xx response the application generates, whatever produces it: a registered
   error handler, a blueprint handler, a decorator, or route-local code.
2. Full-page HTML is presented per `SPEC-DES-002`. JSON and plain-text bodies follow §XII.
3. Includes the intentional 418.
4. Governs application-generated responses only. Responses generated in front of the application (a reverse
   proxy, an edge gateway or an infrastructure maintenance page) are outside this specification, because the
   application cannot render them. Their presentation is an infrastructure concern.
5. Does not govern recording (`SPEC-OPS-003`), diagnostics (`SPEC-OPS-004`), redirects, or flash messages on
   successful responses.

## III. Authority Level

Normative (Tier 2). It operationalizes `DOM-OPS-001`'s authority over how the system communicates its status to
external actors, and binds through `DOM-OPS-001`'s incorporation. It is subordinate to `INV-CORE-000`,
`INV-ARC-004`, `INV-ARC-005`, `INV-ARC-006`, `INV-ARC-007`, `INV-ARC-020`, `INV-ARC-022` and `DOM-OPS-001`. It
establishes no domain truth.

## IV. Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-004_CROSS_TENANT_ISOLATION.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-005_NO_PII_LEAKAGE_IN_EXECUTION_LAYER.md` (no PII in request context or logs)
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-006_COMMAND_BOUNDARY_FOR_MUTATION.md` (mutation boundary)
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-007_GET_MUST_BE_PURE.md` (GET purity)
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-020_ACCESSIBILITY_REQUIREMENTS_AND_TEMPLATE_CONTRACT.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-022_REQUEST_CONTEXT_AND_PAGE_RENDERING.md`
- `docs/DOMAIN/DOM-OPS-001_OPERATIONS_DOMAIN.md`
- `docs/SPEC/SPEC-DES-002_HTTP_ERROR_PAGE_PRESENTATION.md`
- `docs/SPEC/SPEC-OPS-003_APPLICATION_OBSERVABILITY_CONTRACT.md`
- `docs/SPEC/SPEC-OPS-004_SYSTEM_ADMINISTRATION_CONSOLE.md`
- `docs/SPEC/SPEC-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_CODE_CONTRACT.md` §V (lookup and disclosure)
- `docs/REFERENCE/REF-TERM-002_USER_VOCABULARY.md` (informative; user-facing vocabulary)
- `docs/SPEC/SPEC-OPS-006_PUBLIC_REQUEST_MONITORING.md` (the public monitor's classification of statuses)

---

## V. Canonical Content by Status

Each row is one entry in the status registry. The same entry supplies the HTML page (`SPEC-DES-002`), the JSON
body (§XII.2) and the plain-text body (§XII.3). The wording here is the approved wording.

### V.1 Dedicated statuses

**Title** is the heading of the explanation card. **Body** is its text. **Guidance** is the "What can you do?"
list, in order. Actions are defined in §VII.

| Status | Reason phrase | Title | Body | Guidance, in order |
|---|---|---|---|---|
| 400 | Bad Request | Request could not be processed | The server could not process the request. | Check the information you entered, if applicable. · Return to a known page and start again. |
| 401 | Unauthorized | Authentication required | You need to sign in to continue. | Sign in using your student or teacher account. · If you were previously signed in, you may need to sign in again. |
| 403 | Forbidden | Permission required | You do not have permission to access this page. | Return to a page you have access to. · If you believe you should have access, contact your teacher or the instance operator, as appropriate. |
| 404 | Not Found | Page unavailable | The requested page could not be found. | Check the address if you entered it manually. · The page may no longer be available. · Return to a known page. |
| 405 | Method Not Allowed | Action not supported | The requested action is not supported at this address. | Return to a known page. · Use the available controls to perform your intended action. |
| 418 | I'm a Teapot | BREW is not defined | This server is a teapot, so it will not brew coffee. | Admire the short and stout teapot. · 418 comes from RFC 2324, a 1998 April Fools' RFC. · Perhaps you would like a cup of Darjeeling? · Looking for coffee? Not here! · Visiting this page changes nothing (conditional, §IX.4). |
| 429 | Too Many Requests | Request limit reached | Too many requests have been made in a short time. | Wait before trying again. · Avoid repeatedly refreshing the page or submitting the same request. |
| 500 | Internal Server Error | Something went wrong | An unexpected error occurred while processing your request. | Return to a known page. · Check the service status if available. · Provide the support reference if you need assistance. |
| 502 | Bad Gateway | Service communication problem | The server received an invalid response from another service. | Try again later. · Check the service status if available. · Provide the support reference if you need assistance. |
| 503 | Service Unavailable | Temporarily unavailable | The server is temporarily unable to process your request. | Wait before trying again. · Check the service status if available. · Provide the support reference if you need assistance. |
| 504 | Gateway Timeout | Request timed out | Another service did not respond in time. | Return to a known page. · Check the service status if available. · Provide the support reference if you need assistance. |

### V.2 Generic statuses

The generic page uses the canonical reason phrase as its title and the status code in the header.

| Class | Alert level | Body | Guidance, in order |
|---|---|---|---|
| Other 4xx | info | The request could not be completed. | Return to a known page and use the available navigation options. |
| Other 5xx | danger | The server could not complete your request. | Return to a known page. · Check the service status if available. · Provide the support reference when seeking assistance, if one is available. |

### V.3 Conditional component: wait time

Shown on 429 and 503 only when a `Retry-After` value is established for this response (§XIII.2). The sentence
reads "Please wait at least {n} seconds before making another request.", with {n} taken from that value's delay-seconds form. An HTTP-date value establishes no wait time, so the component is omitted.
Otherwise the component is omitted and the generic guidance "Wait before trying again." applies. The application
never shows a wait time that is not taken from `Retry-After`.

### V.4 Metadata that may supplement a page

Only the following governed items may vary what a page shows. Each is a fact, not a cause.

| Metadata | Governed by | When it appears |
|---|---|---|
| Outcome notice (§VI) | §IX | a non-safe request failed |
| Support reference (§VIII) | `INV-OPS-004`; §VIII | the status row says so and a request identifier exists |
| Wait time (§V.3) | §XIII.2 | 429 and 503, when `Retry-After` is established |
| Role for the safe-destination link (§VII.1) | the decoded session cookie, read only | every page; the link target and its label only |
| Status link (§VII.4) | instance configuration | 5xx rows, when valid |
| 418 reassurance "Visiting this page changes nothing." (§IX.4) | §IX.4 | a 418 response to a safe-method request only |

No other input changes what a page shows. A request header, query, cookie value or form field never selects a
row, a title, a body, a level, an icon or wording, except that the decoded cookie's role selects the
safe-destination link target and label (§VII.1). The `Accept` header selects only the representation (§XII.1).

### V.5 Required content

On every page: the status code, the heading, the card title, the body, the safe destination (§VII.1), and the
page `<title>`, and the guidance from §V.1 or §V.2, except items marked conditional, which appear only when their condition in §V.4 or §IX holds. Where they apply, the status-specific components are also required: the 401 sign-in choices (§VII.3), the 418 external link (§VII.5), the status link on a 5xx page when it is valid (§VII.4), and Try again when §VII.2 applies. Anything else is conditional and appears only under §V.4.

---

## VI. Outcome Notice

1. The notice "Did it go through?" appears only when **both**:
   1. the request method is not safe (not GET, HEAD or OPTIONS), **and**
   2. the request failed.
2. Its text is: "This action may or may not have been completed. Check the relevant page before attempting the
   action again."
3. The notice is derived from the execution outcome (§IX). It is never derived from the status.
4. Until a FEAT contract reports a finer outcome, every failed non-safe request is Unknown and shows the notice.

---

## VII. Actions and Recovery

### VII.1 Safe destination

Every page offers the safe destination first.

1. If the decoded session cookie carries a valid role (`student`, `admin` or `sysadmin`): a link labelled
   "Go to your dashboard", to that role's dashboard.
2. Otherwise, for visitors without a recognized role: a link labelled "Go to the home page", to the public home
   page at `/`.

The role is read from the decoded cookie without database access or validation. The link authorizes nothing.
Every destination enforces its own authentication, and every destination is a GET with no side effect
(`INV-ARC-007`).

### VII.2 Try again

1. Offered only when the failed request was a GET. It re-issues that same GET. A link or a form cannot issue HEAD or OPTIONS, so no retry is offered for them, and the page is complete without scripts.
2. Never offered for a failed non-safe request, and never as a GET of the failed request's URL.
3. Never auto-refreshes. The page does not reload itself.
4. Offered on 429 and on the 5xx statuses in §V.1 when the failed request was a GET. Not offered on 400, 401, 403, 404,
   405 or 418.
5. Not offered when the failed GET carried a query string. A link that re-issues it would have to carry the query, which
   §X.2 and §X.5 forbid in every representation.
6. Not offered when the requested path carries a token or other credential. The route definition marks such routes, and
   §X.1 forbids tokens in every representation.

### VII.3 Sign-in choices

Offered on 401 only, in addition to the safe destination: "Student sign in" and "Teacher sign in". Both are always
shown. The choice does not depend on the session cookie, which is not validated.

### VII.4 Status link

1. Offered only on 5xx responses, and only when the instance has a valid configured status URL (§XIII.6).
2. Labelled "Check service status". It is a text link, not a button.
3. An absent or invalid configuration gives no link and one startup warning, never a fallback URL.

### VII.5 External link (418)

The 418 page additionally shows the fixed external link "Read RFC 2324", after the safe destination. Apart from the configured status link on 5xx pages (§VII.4), it is the only external link on an error page. It carries `rel="noopener"`.

### VII.6 Order

1. Safe destination (§VII.1).
2. The condition-specific action: Try again (§VII.2), or the sign-in choices (§VII.3).
3. Status link (§VII.4), or the external link on 418 (§VII.5).

---

## VIII. Reference

1. A support reference appears on every 5xx response when one is available, under the heading "Getting help".
   It applies to 500, 502, 503, 504 and the generic 5xx page.
2. "Available" means the request has an identifier the application generated at its entry point (`INV-OPS-004`).
   When no identifier exists, no reference is shown.
3. The reference is an opaque 32-character lowercase hexadecimal value. A caller-supplied identifier
   (`X-Request-Id`, `X-Correlation-Id`) is never shown, adopted or persisted as the request's identity.
4. No separate error identifier is created.

---

## IX. Outcome

1. The outcome is derived only from execution facts and the owning execution contract. The categories are: Not
   applicable, Rejected before execution, Confirmed unsuccessful, Confirmed successful, and Unknown.
2. No HTTP status establishes an outcome. A 400, 401, 403, 404 or 429 on a POST is Unknown until a contract
   establishes otherwise.
3. Handlers and templates never query domain state to reconstruct an outcome, and never claim that an account,
   balance, transaction, attendance record or class is unchanged unless an execution contract supports that claim.
4. The 418 statement "Visiting this page changes nothing." is permitted only on a 418 response to a safe-method request: the `/teapot` page and its sysadmin diagnostic probe at `/sysadmin/test-errors/418`. Both are GET requests, so under §IX.1 their outcome is Not applicable. The statement appears on no other response.

---

## X. What an Error Response Must Not Convey

In every representation, and in every log record the response causes (`SPEC-OPS-003` §VIII.A):

1. Raw exception messages or descriptions (`str(e)`, `abort()` descriptions), stack traces, exception class names,
   SQL or database internals, filesystem paths, credentials, tokens, configuration values (except the validated status URL under §VII.4 and §XIII.6), secrets, or personal
   data (`INV-ARC-005`).
2. **Request URLs or paths.** No error response displays the requested URL or path, whatever its query string,
   except as the Try again link's own navigation target under §VII.2. That target never carries a query string,
   which §VII.2.5 excludes from Try again entirely, nor a path that carries a token or credential (§VII.2.6).
3. **Protected resource existence.**
   1. A protected resource's existence is disclosed only where the governing authority establishes that it is
      visible to the actor (`SPEC-SEC-001` §V).
   2. A failed lookup of a protected resource and an unauthorized request for an existing one produce the same
      response: the dedicated 404 response in §V.1 (or a status this specification elsewhere designates for that
      purpose), with the same body, headers, and every other characteristic the application controls.
   3. A 403 is used only where the refusal itself may lawfully be disclosed. A refusal that depends on a
      protected resource uses the indistinguishable response in item 2.
4. Internal identifiers, other than the support reference in §VIII.
5. Explanations other than the approved wording in §V. In JSON, a producer's vetted `message` under §XII.2 is the one permitted exception. Exception text, `abort()` descriptions, paths (except the Try again link path under §X.2), query values and caller-controlled content are never permitted in any
representation. Plain-text bodies use the §V wording only.
6. Any claim about an account, balance, transaction, record or class that no execution contract establishes
   (§IX.3). The single exception is the 418 statement in §IX.4.

---

## XI. Diagnostics

The target is a sysadmin probe at `/sysadmin/test-errors/<code>` for every dedicated status in §V.1 (`SPEC-OPS-004` §6.6). At the date of this version, probes exist for 400, 401, 403, 404, 500 and 503 only; the probes for 405, 418, 429, 502 and 504 are pending implementation. When implemented, probes never call the rate limiter, and the 429 probe is exempt, so it consumes no rate-limit budget.

---

## XII. Representations

### XII.1 Resolution

One resolver chooses the representation for every error response:

1. A path under `/api/` is answered with JSON.
2. Otherwise JSON is used only when `Accept` names `application/json` explicitly with q > 0, and with a q value
   strictly greater than any explicitly named `text/html`. Wildcards never count as a JSON preference. An absent,
   wildcard-only, tied or unparsable `Accept` header yields HTML.
3. The representation never changes the status. A response is never turned into 2xx or 3xx.

### XII.2 JSON body

The existing shape is kept:

```json
{"status": "error", "error": "<code>", "message": "<explanation>"}
```

1. `status` is the string `"error"`. It is not numeric. Existing consumers compare it with `"success"` and `"error"`.
2. `message` is the producer's own vetted literal where the producer has one. Where it has none, it is the card body
   from §V for the status.
3. `error` keeps its current value for each producer until that producer's consumers are migrated. No producer
   changes its `error` value until the browser code reads `message` for display.
4. Additive fields are permitted only where a producer adopts the registry: `reference` (when §VIII applies),
   `actions`, and `outcome`.
5. A producer's `message` is one of:
   1. a literal sentence from a vetted set, owned by the producing code and reviewed with it; or
   2. the registry body in §V, when the producer has no sentence of its own.
   It is never exception text, `str(e)`, an `abort()` description, a stack trace, a path, a query value, a request
   or caller-supplied value, or any value built by formatting user data. The existing pattern
   `roster_action_message` (`app/feats/identity_feat.py`) is the precedent.

### XII.3 Plain-text body

The status line `<code> <reason phrase>`, then the card body from §V. The body contains no reference unless §VIII
applies, and no URL except the safe destination as an absolute path without a host.

### XII.4 Protocol headers

1. `Allow` on 405, from the exception.
2. `Retry-After` on 429 and 503 whenever the limiter or the application knows the reset time. It is shown in HTML
   and JSON alike.
3. No `WWW-Authenticate` on 401 (owner ruling H-1). This is a bounded, documented deviation from RFC 9110 §15.5.2 for
   cookie-session responses. No document, test or response claims RFC 9110 conformance for it. Any other 401 without
   a challenge is a defect.
4. 401 is returned for programmatic requests without a valid session and for failed credential submissions. Browser navigation to a protected page without a valid session is redirected to the role's sign-in page. A background request outside `/api/` (`Sec-Fetch-Mode` present and not `navigate`, a JSON body, or `X-Requested-With: XMLHttpRequest`, as `_is_background_request` in `app/auth.py` defines it) that has no valid session is answered 401 in JSON, even when its `Accept` is a wildcard. This exception covers authentication failures only. Every other error on such a request follows §XII.1, and an authentication failure is never redirected to an HTML sign-in page (owner ruling H-1; archived decision package Part E §X.5.2).
5. A refusal of scope (a valid session asking for a class or role it may not use) is never 401.

### XII.5 Fallback

When a page cannot render, the response is the plain-text body of §XII.3 with the same status and headers. The body
comes from a literal set in the error module. It is not computed from the registry, and it contains no exception
detail.

---

## XIII. Operational Accuracy

A response never:

1. says an error was recorded, logged or reported unless that happened in this request;
2. gives a recovery estimate the system cannot support, including a wait time not taken from `Retry-After`;
3. says a service, class or account is unavailable when one operation or capability was refused;
4. implies that this instance's status represents another instance;
5. presents an expected denial (`SPEC-OPS-003` §VI) as an infrastructure failure.
6. **Status URL.** The status link target is the operator-configured `STATUS_PAGE_URL` of this instance. No
   request-controlled input (header, query, cookie or form field) can supply or change it. The value must be an
   absolute `https` URL with a host, with no userinfo and no whitespace or control characters. IP literals,
   `localhost`, private-network and internal hostnames, ports, paths, queries and fragments are allowed. An invalid
   or absent value gives no link and one startup warning.

An intentional 418 degrades no health check, monitor or alert (`SPEC-OPS-006`); ordinary access logging still applies.

---

## XIV. Rendering Resilience and Transaction Ownership

1. An error response does not require the infrastructure whose failure may have caused it. Error rendering performs
   no database query, class-context resolution, session restoration, domain query or external call, and no
   application context processor runs for it. Reading the already-decoded session cookie for the role (§VII.1) is
   not restoration.
2. Already-established request facts (the request identifier, status, method, outcome) are used only where lawful and
   necessary.
3. Error handlers own no transaction. They commit nothing, roll back nothing they did not open, and establish no
   business outcome. Rendering mutates nothing (`INV-ARC-006` §V, `INV-ARC-007` §V).
4. No authority-sensitive operation is added to render an error.

---

## XV. Recording

The record of each error response follows `SPEC-OPS-003`. It carries the request identifier, the status, the route
pattern or `<unmatched>`, and the outcome. It never carries the URL, exception text or caller-supplied values. The
recording step reads the facts that produced the response and never affects the response.

---

## XVI. Amendment

### Revision History

**v1.0 (2026-12-09).** Initial version, consolidated from the owner's review of the HTTP error-page decision
package (D1–D7, D7c) and its D3 presentation review. Owner decisions recorded in this version: wait time shown only
from an established `Retry-After`; the public home page as the safe destination for visitors without a recognized
role; the generic 4xx and 5xx wording in §V.2; and the scope of this specification to application-generated
responses. Registered in `SOP-DOC-001`, and incorporated into `DOM-OPS-001` §1 and §0 in the same change.

Changes to this specification require a version increment, an updated effective date, the supersession entry, and
registration in `SOP-DOC-001`. Changes that alter incorporation also update the incorporating document.
