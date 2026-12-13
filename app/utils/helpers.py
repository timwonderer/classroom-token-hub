"""
Common utility functions for Classroom Economy application.

This module provides reusable helper functions for:
- Date/time formatting (ISO-8601 with UTC)
- URL safety validation for redirects
- Markdown to HTML conversion with sanitization
- Documentation URL routing for in-app and external docs surfaces
"""

from datetime import timezone
from urllib.parse import urlparse, urljoin, urlunparse
import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from flask import request, current_app, g, session, render_template, url_for, has_request_context
# TODO: [DEPENDABOT PR #463] MarkupSafe 3.x introduces breaking changes:
# - soft_str and soft_unicode removed (deprecated since 2.0)
# - Markup.striptags() behavior may differ
# - Review Jinja2 compatibility before upgrading from 2.1.5 to 3.0.3
from markupsafe import Markup, escape
import markdown
import bleach


_DOCS_ROUTE_MAP_PATH = Path(__file__).resolve().parent / "docs_route_map.json"


def _load_external_docs_route_map():
    """Load the map of renamed developer-doc paths the technical site serves."""
    try:
        return json.loads(_DOCS_ROUTE_MAP_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        return {}


EXTERNAL_DOCS_ROUTE_MAP = _load_external_docs_route_map()


def render_template_with_fallback(template_name, **context):
    """
    Renders a template with static_url helper available.

    Note: Mobile-specific templates have been removed. The responsive design
    now uses CSS media queries and adaptive layouts instead.
    """
    # Ensure static_url helper is always available even if Jinja globals/context processors are missing
    static_url_func = current_app.jinja_env.globals.get('static_url')

    if not static_url_func:
        current_app.logger.warning("static_url missing from Jinja globals; using fallback with cache-busting")

        def _fallback_static_url(filename: str):
            if not filename:
                return url_for('static', filename=filename)

            file_path = os.path.join(current_app.static_folder, filename)
            try:
                version = int(os.stat(file_path).st_mtime)
                return url_for('static', filename=filename, v=version)
            except (OSError, TypeError) as exc:
                current_app.logger.debug(f"Could not add cache buster for {filename}: {exc}")
                return url_for('static', filename=filename)

        static_url_func = _fallback_static_url

    context.setdefault('static_url', static_url_func)
    context.setdefault('docs_url_for', docs_url_for)

    return render_template(template_name, **context)


def has_internal_docs_session():
    """Return True when docs should stay inside the Flask app shell."""
    from app.auth import get_current_seat, get_current_user

    return bool(
        get_current_seat() is not None
        or get_current_user() is not None
        or getattr(getattr(g, 'canonical_context', None), 'actor_role', None) == 'sysadmin'
    )


def get_external_docs_base_url():
    """Return a normalized external docs origin/path or None if unset/invalid."""
    base_url = (current_app.config.get("EXTERNAL_DOCS_BASE_URL") or "").strip()
    if not base_url:
        return None

    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        current_app.logger.warning("Ignoring invalid EXTERNAL_DOCS_BASE_URL: %r", base_url)
        return None

    return base_url.rstrip("/")


# The in-app site owns exactly one tree: docs/user-guides, the help centre for
# teachers and students. Technical documentation is published separately. This
# boundary is decided here rather than by docs_route_map.json: that map
# once listed `user-guides` as migrated, and honouring it would redirect the
# working in-app help centre off the application the moment an external docs
# base URL is configured.
USER_GUIDES_DIR = "user-guides"

# Endpoints of the in-app help centre itself. They are pages, not documents, so
# they are never forwarded to the technical site.
APP_OWNED_DOCS_ROUTES = frozenset({"search"})


def is_user_guide_doc_path(doc_path=None):
    """True for the help-centre tree the application itself serves."""
    normalized = (doc_path or "").strip().strip("/")
    if not normalized:
        return False
    return normalized.partition("#")[0].strip("/").split("/", 1)[0] == USER_GUIDES_DIR


def get_external_docs_target(doc_path=None):
    """Return an external docs target path for a migrated route, or None."""
    raw_doc_path = (doc_path or "").strip()
    if not raw_doc_path:
        return ""

    base_path = raw_doc_path.partition("#")[0].strip("/")
    return EXTERNAL_DOCS_ROUTE_MAP.get(base_path)


def docs_url_for(doc_path=None, prefer_external=None):
    """
    Build a docs URL that can target either the in-app Flask docs renderer
    or the external technical docs site.
    """
    raw_doc_path = (doc_path or "").strip()
    base_path, _, anchor = raw_doc_path.partition("#")
    normalized_doc_path = base_path.strip("/")
    normalized_anchor = f"#{anchor}" if anchor else ""

    if prefer_external is None:
        # Help-centre links stay in the app; it serves that tree itself.
        prefer_external = not is_user_guide_doc_path(normalized_doc_path)

    external_base = get_external_docs_base_url()
    external_target = get_external_docs_target(normalized_doc_path)
    if external_target is None and not is_user_guide_doc_path(normalized_doc_path):
        # Unmapped and developer-facing. The technical site publishes the docs/
        # tree at its own repository-relative paths, so the deep link survives
        # unchanged; docs_route_map.json only has to carry the exceptions, which are
        # the paths that were renamed on the way over.
        external_target = normalized_doc_path
    if prefer_external and external_base and external_target is not None:
        normalized_target = external_target.strip("/")
        if normalized_target:
            return f"{external_base}/{normalized_target}{normalized_anchor}"
        return f"{external_base}/{normalized_anchor}".rstrip("/")

    if normalized_doc_path:
        return f"{url_for('docs.view_doc', doc_path=normalized_doc_path)}{normalized_anchor}"
    return url_for("docs.index")


def should_redirect_public_docs(doc_path=None):
    """Return True when docs traffic belongs to the external technical site.

    The help centre and its index always stay in the application, whatever the
    route map says. Everything else is developer-facing and belongs to the
    technical site.
    """
    normalized = (doc_path or "").strip().strip("/")
    if not normalized or is_user_guide_doc_path(normalized):
        return False
    if normalized in APP_OWNED_DOCS_ROUTES:
        return False
    return bool(get_external_docs_base_url())


def is_safe_url(target, host_url=None):
    """
    Ensure a redirect URL is safe by checking if it's on the same domain.
    
    Args:
        target: The URL to validate
        host_url: Optional host URL to validate against. If not provided, uses request.host_url
    """
    # Allow empty targets
    if not target:
        return True
    # Browsers normalize backslashes to forward slashes, so "/\evil.com" is a
    # protocol-relative URL to them while urlparse reads it as a local path.
    target = target.replace('\\', '/')
    # Any leading-slash run is protocol-relative to a browser. urljoin collapses
    # three-or-more slashes into a local path, so it would report "///evil.example"
    # as same-origin while the Location header still navigates off-site.
    if target.startswith('//'):
        return False
    # Use provided host_url or fall back to request.host_url
    if host_url is None:
        host_url = request.host_url
    ref_url = urlparse(host_url)
    test_url = urlparse(urljoin(host_url, target))
    return test_url.scheme in ('http', 'https') and ref_url.netloc == test_url.netloc


def safe_redirect_target(target, fallback):
    """
    Resolve a user-supplied redirect target to a same-origin relative URL.

    Returns ``fallback`` unless ``target`` is a root-relative in-app path. Any
    absolute URL, protocol-relative URL, or scheme-bearing target is rejected
    rather than sanitized, so an attacker-controlled ``?next=`` can never send
    an authenticated user off-origin.

    Args:
        target: The untrusted redirect target (e.g. ``request.args.get("next")``)
        fallback: Trusted URL to use when ``target`` is absent or unsafe
    """
    if not target:
        return fallback
    # Normalize before parsing: browsers treat "/\evil.com" as protocol-relative.
    candidate = target.replace('\\', '/')
    # Reject any leading-slash run outright rather than letting urlparse collapse
    # "///evil.example" down to a path that only looks local.
    if candidate.startswith('//'):
        return fallback
    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc:
        return fallback
    if not parsed.path.startswith('/'):
        return fallback
    return urlunparse(('', '', parsed.path, parsed.params, parsed.query, parsed.fragment))


# Python-Markdown 3.10.x is superlinear on some inputs (CVE-2019-25781: unmatched
# "["; runs of backticks are worse) and the 3.11.4 fix needs Python >= 3.11.
# Text beyond these limits is shown as plain text instead of being parsed.
# shortcut: heuristic caps, not a parser fix; drop them once on Markdown >= 3.11.4.
MARKDOWN_MAX_CHARS = 2000
MARKDOWN_MAX_OPEN_BRACKETS = 100
MARKDOWN_MAX_BACKTICKS = 50


def _render_plain_text(text):
    return Markup('<p>') + escape(text).replace('\n', Markup('<br>\n')) + Markup('</p>')


def render_markdown(text):
    """
    Convert Markdown text to sanitized HTML.

    Text over the MARKDOWN_MAX_* limits, or nested deeper than the parser can
    recurse, is rendered as escaped plain text so one stored field cannot tie
    up a worker.

    Supports GitHub Flavored Markdown features including:
    - Headers, bold, italic, strikethrough
    - Lists (ordered and unordered)
    - Links and images
    - Code blocks and inline code
    - Tables
    - Blockquotes

    Args:
        text: Markdown formatted text string

    Returns:
        Markup object containing sanitized HTML (safe for rendering in templates)
    """
    if not text:
        return Markup('')
    if (
        len(text) > MARKDOWN_MAX_CHARS
        or text.count('[') > MARKDOWN_MAX_OPEN_BRACKETS
        or text.count('`') > MARKDOWN_MAX_BACKTICKS
    ):
        return _render_plain_text(text)

    # Configure markdown with GitHub Flavored Markdown extensions
    md = markdown.Markdown(extensions=[
        'extra',          # Tables, fenced code blocks, footnotes, abbreviations, attr_list, def_list
        'nl2br',          # Convert newlines to <br> tags
        'sane_lists',     # Better list handling
        'codehilite',     # Code syntax highlighting
        'tables',         # GitHub-style tables (redundant with extra, but explicit)
    ])

    # Convert markdown to HTML
    try:
        html = md.convert(text)
    except RecursionError:
        return _render_plain_text(text)

    # Define allowed HTML tags and attributes for sanitization
    allowed_tags = [
        'p', 'br', 'span', 'div',                          # Basic text
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6',               # Headers
        'strong', 'em', 'u', 's', 'del', 'code', 'pre',   # Formatting
        'ul', 'ol', 'li',                                  # Lists
        'a',                                               # Links
        'img',                                             # Images
        'table', 'thead', 'tbody', 'tr', 'th', 'td',      # Tables
        'blockquote',                                      # Quotes
        'hr',                                              # Horizontal rule
    ]

    allowed_attributes = {
        'a': ['href', 'title', 'rel'],
        'img': ['src', 'alt', 'title', 'width', 'height'],
        'code': ['class'],  # For syntax highlighting
        'pre': ['class'],   # For code blocks
        'th': ['align'],    # For table alignment
        'td': ['align'],    # For table alignment
    }

    allowed_protocols = ['http', 'https', 'mailto']

    # Sanitize HTML to prevent XSS attacks
    cleaner = bleach.Cleaner(
        tags=allowed_tags,
        attributes=allowed_attributes,
        protocols=allowed_protocols,
        strip=True,
        strip_comments=True,
    )
    sanitized_html = cleaner.clean(html)

    # Return as Markup so Jinja2 doesn't double-escape it
    return Markup(sanitized_html)


def generate_anonymous_code(user_identifier: str) -> str:
    """Return an HMAC-based anonymous code for the given user identifier."""

    secret = current_app.config.get("USER_REPORT_SECRET") or current_app.config.get("SECRET_KEY")
    if not secret:
        raise RuntimeError("USER_REPORT_SECRET or SECRET_KEY must be configured for anonymous reporting")

    secret_bytes = secret if isinstance(secret, (bytes, bytearray)) else str(secret).encode()
    return hmac.new(secret_bytes, user_identifier.encode(), hashlib.sha256).hexdigest()


def sanitize_for_log(value) -> str:
    """A request-derived value, safe to interpolate into a log line.

    CodeQL's py/log-injection flags any ``request.*``-derived value reaching
    a logger call unescaped (wsgi.py's error handlers, app/__init__.py's
    Cloudflare-IP-mismatch warning): a value carrying CR/LF can forge
    additional, fake-looking log lines (log forging), and other control
    characters can corrupt a log viewer's rendering. Replacing CR, LF, and
    other C0/C1 control characters with their ``\\xNN`` escape keeps the
    original value fully visible for debugging while making it physically
    impossible for it to introduce a line break or terminal escape sequence
    into the log stream.
    """
    text = value if isinstance(value, str) else str(value)
    # Explicit CR/LF replacements expose the log boundary to static analysis.
    text = text.replace("\r", "\\x0d").replace("\n", "\\x0a")
    return "".join(
        c if c.isprintable() else f"\\x{ord(c):02x}" for c in text
    )


def loggable_route() -> str:
    """The request's route, safe to write to a log or a trace row.

    The registered pattern (``/admin/students/<int:seat_id>``), never the raw
    path or URL: path segments and query values can carry a student's name, an
    internal id or anything a caller typed (INV-ARC-005 §V, DOM-OPS-001 §7). A
    request that matched no route has no pattern and is logged as
    ``<unmatched>``.
    """
    if not has_request_context():
        return "-"
    rule = request.url_rule
    return rule.rule if rule is not None and rule.rule else "<unmatched>"


_RANDOM_CORRELATION_ID = re.compile(r"corr_[0-9a-f]{32}")
_TOKEN_LABEL = re.compile(r"[A-Za-z]+(?=[_:-]|$)(?:[_-][A-Za-z]+(?=[_:-]|$))*")


def loggable_token(value) -> str:
    """An idempotency key or correlation id in the form that may leave the database.

    A composed token such as ``prod_attendance:<class_id>:...`` carries the
    internal identities it was built from (DOM-OPS-001 §7). Only a randomly
    generated correlation id leaves verbatim; any other keeps its leading word
    label and a fingerprint of the whole value, which still matches the stored one.
    """
    if not value:
        return "NONE"
    text = str(value)
    if _RANDOM_CORRELATION_ID.fullmatch(text):
        return text
    label = _TOKEN_LABEL.match(text)
    return f"{label.group(0) if label else ''}#{hashlib.sha256(text.encode()).hexdigest()[:12]}"
