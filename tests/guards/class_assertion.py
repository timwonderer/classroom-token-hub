"""Detection of non-safe teacher requests that escape the intended-class requirement (DOM-IDEN-006 §X.A).

Three pure detectors, factored out so each can be fed a synthetic violation (SOP-TEST-003 §IX.A):

- `route_violations`: a URL rule with a non-safe method that is not exactly one of
  teacher-gated, student-gated, sysadmin-gated or a pinned unauthenticated endpoint;
- `form_violations`: a teacher POST form that does not render `{{ intended_class_input }}`;
- `fetch_violations`: a teacher script that sends a non-safe request around `AppCore.csrfFetch`,
  which is what adds the header.
"""

from __future__ import annotations

import re

from tests.guards.csrf_fetch_detector import _FETCH_CALL, _call_arguments

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_GATES = ("teacher_gated", "student_gated", "admits_only_system_admin")


def route_violations(url_map, view_functions, unauthenticated):
    """Endpoints, from every rule whatever its blueprint, whose authority is absent or doubled."""
    found = set()
    for rule in url_map.iter_rules():
        if not set(rule.methods) - SAFE_METHODS:
            continue
        view = view_functions[rule.endpoint]
        holds = [gate for gate in _GATES if getattr(view, gate, False)]
        # A signed-in view with no role gate (class selection, sign-out) states that itself.
        declared_alone = not holds and bool(getattr(view, "outside_class_scope", None))
        if len(holds) + declared_alone + (rule.endpoint in unauthenticated) != 1:
            found.add(rule.endpoint)
    return sorted(found)


def declarations(view_functions):
    return {
        endpoint: view.outside_class_scope
        for endpoint, view in view_functions.items()
        if getattr(view, "outside_class_scope", None)
    }


# Jinja and HTML comments, so a commented-out field does not count.
_COMMENTS = re.compile(r"\{#.*?#\}|<!--.*?-->", re.DOTALL)
_FORM_OPEN = re.compile(r"<form\b")
_POST = re.compile(r"""\bmethod\s*=\s*['"]?(post|put|patch|delete)\b""", re.IGNORECASE)
_ACTION = re.compile(r"""\baction\s*=\s*"([^"]*)\"""")
_URL_FOR = re.compile(r"""url_for\(\s*['"]([\w.]+)['"]""")
_FIELD = re.compile(r"\{\{\s*intended_class_input\s*\}\}")
_TEMPLATE_REF = re.compile(r"""\{%-?\s*(?:include|import|from)\s+['"]([^'"]+)['"]""")
_TEACHER_LAYOUT = "layout_admin.html"


def teacher_templates(sources):
    """`layout_admin.html`, everything extending it (at any depth), and everything they include."""
    found = {_TEACHER_LAYOUT}
    grew = True
    while grew:
        before = len(found)
        for name, source in sources.items():
            parent = re.search(r"""\{%-?\s*extends\s+['"]([^'"]+)['"]""", source)
            if parent and parent.group(1) in found:
                found.add(name)
            if name in found:
                found.update(ref for ref in _TEMPLATE_REF.findall(source) if ref in sources)
        grew = len(found) > before
    return found


def form_violations(source, exempt_endpoints):
    """Line numbers of POST forms without the field. A form is exempt only by where it posts."""
    text = _COMMENTS.sub(lambda m: "\n" * m.group(0).count("\n"), source)
    found = []
    for start, tag_end in _form_tags(text):
        tag = text[start:tag_end]
        if not _POST.search(tag):
            continue
        action = _ACTION.search(tag)
        targets = _URL_FOR.findall(action.group(1)) if action else []
        if targets and all(target in exempt_endpoints for target in targets):
            continue
        end = text.find("</form>", tag_end)
        if not _FIELD.search(text[tag_end: end if end >= 0 else len(text)]):
            found.append(text.count("\n", 0, start) + 1)
    return found


def _form_tags(text):
    """(start, end) of each `<form ...>` tag; a `>` inside a Jinja expression or statement does not end it."""
    for opening in _FORM_OPEN.finditer(text):
        i = opening.end()
        while i < len(text) and text[i] != ">":
            closer = {"{{": "}}", "{%": "%}"}.get(text[i:i + 2])
            if closer:
                close = text.find(closer, i + 2)
                i = len(text) if close < 0 else close + 2
            else:
                i += 1
        if i < len(text):
            yield opening.start(), i + 1


_OTHER_SENDERS = re.compile(r"\bnew\s+XMLHttpRequest\b|\bsendBeacon\b|\$\.(?:ajax|post)\b|\bhx-(?:post|put|patch|delete)\b")


def fetch_violations(source):
    """Line numbers of requests that may be non-safe and do not go through `csrfFetch`."""
    found = [source.count("\n", 0, m.start()) + 1 for m in _OTHER_SENDERS.finditer(source)]
    # `window.fetch(` is the same bare call.
    text = re.sub(r"\bwindow\.fetch\b", "       fetch", source)
    for call in _FETCH_CALL.finditer(text):
        args = _call_arguments(text, call.end() - 1)
        if args is None or not _surely_safe(args):
            found.append(text.count("\n", 0, call.start()) + 1)
    return sorted(found)


def _surely_safe(args):
    """True only when the arguments show a safe method: none given, or a safe literal."""
    options = _second_argument(args)
    if options is None:
        return True
    if not options.startswith("{") or "..." in options:
        return False
    methods = list(re.finditer(r"""\bmethod\b\s*(?::\s*(?:['"](\w+)['"])?)?""", options))
    if not methods:
        return True
    # One `method`, at the top level of the options: a nested or repeated one is ambiguous.
    method = methods[0]
    top_level = options.count("{", 0, method.start()) - options.count("}", 0, method.start()) == 1
    return len(methods) == 1 and top_level and (method.group(1) or "").upper() in SAFE_METHODS


def _second_argument(args):
    depth, quote, i = 0, None, 0
    while i < len(args):
        ch = args[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            return args[i + 1:].strip() or None
        i += 1
    return None
