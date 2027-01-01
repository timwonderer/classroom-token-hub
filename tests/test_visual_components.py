"""SPEC-DES-001 §IX and §XI: shared components, and the colour pairs they rest on.

axe audits only the pages in its corpus, at rest. These tests read the tokens, so a
changed shade that drops an approved pair below WCAG AA fails in every role theme,
whether or not a page in the corpus happens to draw it.
"""

import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader
from werkzeug.datastructures import MultiDict
from wtforms import Form, StringField
from wtforms.validators import DataRequired

ROOT = Path(__file__).resolve().parents[1]
TOKENS = (ROOT / "static/css/tokens.css").read_text()
STYLE = (ROOT / "static/css/style.css").read_text()
TEMPLATES = ROOT / "templates"
ui = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True).get_template("macros/ui.html").module

THEMES = {"teacher": ":root", "student": "body.student-shell", "sysadmin": "body.sysadmin-shell"}
TEXT, NON_TEXT = 4.5, 3.0  # WCAG 2.1 SC 1.4.3 and SC 1.4.11

# (foreground, background, minimum). A ".class" is that utility's colour in style.css.
PAIRS = [
    ("--text-primary", "--surface", TEXT),
    ("--text-secondary", "--surface", TEXT),
    ("--text-secondary", "--neutral-100", TEXT),
    ("--text-muted", "--surface", TEXT),
    ("--accent-text-on-light", "--surface", TEXT),
    ("--accent-text-on-primary", "--primary", TEXT),
    ("--secondary-text", "--secondary", TEXT),
    ("--danger", "--surface", TEXT),
    ("--input-border", "--surface", NON_TEXT),
    ("--input-focus", "--surface", NON_TEXT),
    # Solid fills, as badges and card headers use them.
    *[("--text-inverse", f"--{tone}", TEXT) for tone in ("primary", "success", "danger", "info")],
    ("--neutral-900", "--warning", TEXT),
    ("--neutral-900", "--surface", TEXT),
    # Semantic text on each surface a stat or an icon disc puts it on.
    *[(f".text-{tone}", surface, TEXT)
      for tone in ("primary", "success", "danger", "info", "warning")
      for surface in ("--surface", "--neutral-100", f"--{tone}-subtle")],
]


def _declarations(css, selector):
    found = {}
    for block in re.findall(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]*)\}}", css):
        block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)
        found.update(re.findall(r"([\w-]+)\s*:\s*([^;]+?)\s*(?:!important)?\s*;", block))
    return found


def _rgb(value, tokens):
    value = value.strip()
    if ref := re.fullmatch(r"var\((--[\w-]+)\)", value):
        return _rgb(tokens[ref.group(1)], tokens)
    if mix := re.fullmatch(r"color-mix\(in srgb, (.+?) (\d+)%, #000\)", value):
        return [c * int(mix.group(2)) / 100 for c in _rgb(mix.group(1), tokens)]
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), f"cannot read colour {value!r}"
    return [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]


def _contrast(a, b):
    def luminance(rgb):
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def contrast_failures(tokens_css, style_css, theme):
    """Approved pairs below their minimum in one role theme. Pure over the two sheets."""
    tokens = {**_declarations(tokens_css, ":root"), **_declarations(tokens_css, THEMES[theme])}

    def colour(name):
        return _rgb(_declarations(style_css, name)["color"] if name[0] == "." else tokens[name], tokens)

    return [(fg, bg, round(ratio, 2)) for fg, bg, minimum in PAIRS
            if (ratio := _contrast(colour(fg), colour(bg))) < minimum]


@pytest.mark.parametrize("theme", THEMES)
def test_SPEC_DES_001_XI__approved_pairs_meet_aa(theme):
    assert contrast_failures(TOKENS, STYLE, theme) == []


@pytest.mark.parametrize("theme, old, new, pair", [
    # The shades these tokens held before v2.9: near misses, not caricatures.
    ("student", "--danger: #c03b3b", "--danger: #c44040", ("--danger-subtle")),
    ("teacher", "--input-border: #8e8e80", "--input-border: #d4d4c8", ("--surface")),
])
def test_contrast_check_reports_a_regressed_shade(theme, old, new, pair):
    regressed = re.sub(re.escape(old).replace(r":\ ", r":\s*"), new, TOKENS)
    assert regressed != TOKENS
    assert pair in {bg for _, bg, _ in contrast_failures(regressed, STYLE, theme)}


def test_theme_colour_matches_each_role_primary():
    macro = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True).get_template("macros/theme_color.html").module.theme_color
    for role, selector in THEMES.items():
        primary = _declarations(TOKENS, selector)["--primary"]
        assert f'content="{primary}"' in macro(role), role


# ── Status badges ──

def handwritten_statuses(source):
    """Badges in a template that spell out a status ui.status_badge owns. Pure over the text."""
    owned = {label.lower() for _, _, label in ui.STATUSES.values()}
    texts = re.findall(r'<span\b(?=[^>]*\sclass="(?:[^"]*\s)?badge[\s"])[^>]*>(?:\s*<span[^>]*>\w*</span>)?\s*([^<{]+?)\s*</span>', source)
    return [text for text in texts if text.lower() in owned]


def test_SPEC_DES_001_IX__statuses_come_from_the_shared_badge():
    offenders = {str(path.relative_to(ROOT)): found for path in TEMPLATES.rglob("*.html")
                 if (found := handwritten_statuses(path.read_text()))}
    assert offenders == {}


@pytest.mark.parametrize("markup", [
    '<span class="badge bg-secondary">Pending</span>',
    '<span\n  class="badge bg-success ms-2" id="x">\n  Active\n</span>',
    '<span class="badge bg-danger"><span class="material-symbols-outlined">cancel</span> Denied</span>',
    '<span class="ms-2 badge bg-success">Active</span>',
    '<span id="state" class="badge bg-success">Active</span>',
])
def test_handwritten_status_is_detected(markup):
    assert handwritten_statuses(markup)


def test_every_status_has_a_known_tone_and_alias_target():
    assert {tone for tone, _, _ in ui.STATUSES.values()} <= set(ui.TONES)
    assert set(ui.STATUS_ALIASES.values()) <= set(ui.STATUSES)
    assert not set(ui.STATUS_ALIASES) & set(ui.STATUSES)


def test_status_badge_reads_any_stored_spelling():
    assert ui.status_badge("PAST_DUE") == ui.status_badge("past due")
    assert "Escalated to Developer" in ui.status_badge("ESCALATED_TO_DEV")
    assert "bg-warning" in ui.status_badge("pending", "Waiting for review")


def test_unknown_status_is_neutral_and_escaped():
    badge = ui.status_badge("<b>odd_state</b>")
    assert "bg-light" in badge and "<b>" not in badge


# ── Field errors ──

class _NameForm(Form):
    name = StringField(validators=[DataRequired("Enter a name.")])


def test_invalid_field_is_linked_to_its_error():
    form = _NameForm(MultiDict())
    form.validate()
    control = ui.control(form.name, aria_describedby="name-help", rows=2)
    assert 'aria-describedby="name-help name-error"' in control
    assert 'aria-invalid="true"' in control and "is-invalid" in control and 'rows="2"' in control
    error = ui.field_errors(form.name)
    assert 'id="name-error"' in error and "Enter a name." in error


def test_valid_field_carries_no_error_state():
    form = _NameForm(MultiDict({"name": "Ada"}))
    assert form.validate()
    control = ui.control(form.name)
    assert 'class="form-control"' in control and "aria-" not in control
    assert ui.field_errors(form.name) == ""
