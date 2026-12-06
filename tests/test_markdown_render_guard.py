"""render_markdown() refuses to parse input that drives Python-Markdown superlinear.

CVE-2019-25781: Markdown 3.10.x takes quadratic time on unmatched "[" (20 KB
took about a minute), and runs of backticks are worse. The fix (3.11.4) needs
Python >= 3.11, so until then oversized input is rendered as escaped plain
text without reaching the parser. Store item, insurance policy and claim text
are all rendered through this filter on pages every class shares one worker for.
"""

import pytest
from markupsafe import Markup

import app.utils.helpers as helpers
from app.utils.helpers import (
    MARKDOWN_MAX_BACKTICKS,
    MARKDOWN_MAX_CHARS,
    MARKDOWN_MAX_OPEN_BRACKETS,
    render_markdown,
)


@pytest.fixture
def parser_forbidden(monkeypatch):
    def _refuse(*args, **kwargs):
        raise AssertionError("input over the limits reached the Markdown parser")

    monkeypatch.setattr(helpers.markdown, "Markdown", _refuse)


def test_markdown_render_guard_still_renders_ordinary_markdown():
    html = str(render_markdown("**Bold** and [a link](https://example.com)"))
    assert "<strong>Bold</strong>" in html
    assert '<a href="https://example.com">a link</a>' in html


@pytest.mark.parametrize(
    "payload",
    [
        "[" * (MARKDOWN_MAX_OPEN_BRACKETS + 1),
        "![" * (MARKDOWN_MAX_OPEN_BRACKETS + 1),
        "`" * (MARKDOWN_MAX_BACKTICKS + 1),
        "a" * (MARKDOWN_MAX_CHARS + 1),
        "[" * 20000,
    ],
    ids=["brackets", "image-brackets", "backticks", "length", "cve-sized"],
)
def test_CVE_2019_25781__oversized_input_never_reaches_the_parser(parser_forbidden, payload):
    html = render_markdown(payload)
    assert isinstance(html, Markup)
    assert str(html).startswith("<p>")


def test_markdown_render_guard_parses_input_at_the_limits():
    text = "**b** " + "[" * MARKDOWN_MAX_OPEN_BRACKETS + "`" * MARKDOWN_MAX_BACKTICKS
    html = str(render_markdown(text))
    assert "<strong>b</strong>" in html  # parsed, not the plain-text fallback


def test_markdown_render_guard_fallback_escapes_html_and_keeps_line_breaks(parser_forbidden):
    text = "<img src=x onerror=alert(1)>\nsecond line" + " " * MARKDOWN_MAX_CHARS
    html = str(render_markdown(text))
    assert "<img" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;<br>\nsecond line" in html


def test_markdown_render_guard_deep_nesting_falls_back_instead_of_raising():
    html = str(render_markdown("1. " * 666))  # 1998 chars, deeper than the parser recurses
    assert html.startswith("<p>1. 1. ")
