"""Detection of browser launches that bypass the sandboxed launcher.

`tests/helpers/browser.py` is the one place tests start a browser: sandboxed and with a minimal
environment. Any other `<browser type>.launch(...)`, `launch_persistent_context(...)` or
`connect...(...)` call in test code would start one with Playwright's defaults, `--no-sandbox` and the
whole process environment.

Factored out of the test so it can be fed a synthetic violation (SOP-TEST-003 §IX.A).
"""

from __future__ import annotations

import re

LAUNCHER = "tests/helpers/browser.py"
_LAUNCH = re.compile(r"\.(chromium|firefox|webkit)\s*\.\s*(launch|launch_persistent_context|connect|connect_over_cdp)\s*\(")


def unsafe_launches(path: str, text: str) -> list[int]:
    """Line numbers of browser launches in `path` that do not go through the launcher."""
    if path == LAUNCHER:
        return []
    return [text.count("\n", 0, m.start()) + 1 for m in _LAUNCH.finditer(text)]
