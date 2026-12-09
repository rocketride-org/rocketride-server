# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Credentials masked in a test's failure report (conftest's ``pytest_runtest_makereport``).

A failed assertion prints the values it compared and the arguments of the calls
inside it, so a live test's DSN reached a report with its password in it. Every
report of this suite goes through :func:`mask_credentials` first: the password
of a URL (``scheme://user:password@host``) and of a key/value DSN
(``password=...``) becomes ``***``; nothing else changes.
"""

import re
from typing import Any

#: A URL's password (``scheme://user:password@``) and a key/value DSN's (``password=...``, ``PWD=...``).
_CREDENTIALS = (
    (re.compile(r'(\b[a-z][a-z0-9+.-]*://[^\s/:@\'"]*:)[^\s@\'"/]+@', re.IGNORECASE), r'\1***@'),
    (re.compile(r'(\b(?:password|passwd|pwd)\s*=\s*)[^\s\'",;&)]+', re.IGNORECASE), r'\1***'),
)


def mask_credentials(text: str) -> str:
    """
    The text with every URL password and key/value DSN password replaced by ``***``.

    Args:
        text: Any text, a failure report's.

    Returns:
        The masked text (the same text when it holds none).
    """
    for pattern, replacement in _CREDENTIALS:
        text = pattern.sub(replacement, text)
    return text


def mask_report(report: Any) -> None:
    """
    Mask a test report in place: its failure text and its captured output sections.

    The failure is replaced by its masked text only when masking changed it, so
    a report with no credential keeps its own (structured) representation.

    Args:
        report: A ``pytest.TestReport``.
    """
    if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:
        # A skip's (path, line, reason): pytest's summary reads it as that tuple, so only its reason is masked
        path, line, reason = report.longrepr
        report.longrepr = (path, line, mask_credentials(str(reason)))
    elif report.longrepr is not None:
        text = str(report.longrepr)
        masked = mask_credentials(text)
        if masked != text:
            report.longrepr = masked
    report.sections = [(title, mask_credentials(content)) for title, content in report.sections]
