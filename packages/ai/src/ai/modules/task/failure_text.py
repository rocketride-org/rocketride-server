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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
A node's failure as a person is shown it: the node's own words, never where in the server's code it was raised.

The engine reports a node's exception as ``<kind>: <words> at (<file>:<line>)``: the kind of error (``Exception``
for any Python exception), the exception's own text, and the source file and line it was raised at. Wrapped again
each time it crosses the engine, it can nest. A Python traceback can also reach a failure's text. A node that
refuses for its connection (``rocketlib.CredentialRefused``) raises with the sentence meant for the person, so its
words are that sentence; any other exception's words are its own text, as the node wrote it.

:func:`person_text` keeps the words and drops the rest: the kind, every location, every traceback line and every
source path with a line number. Text that is not in those forms (a refusal the server wrote, a database's own
error) is returned as it is. The full text is the server log's alone: the caller logs it before it hands the
person's text on.
"""

import re
from typing import Any

#: What a failure reads when nothing of its own words is left once its source locations are dropped
UNEXPECTED = 'The node failed unexpectedly'

#: The engine's form of a failure: ``<kind>: <words> at (<file>:<line>)``, the location at its very end
_ENGINE_FORM = re.compile(r'^(?P<kind>[A-Za-z_][A-Za-z0-9_]*): (?P<words>.*) at \([^()\r\n]*:-?\d+\)\s*$', re.DOTALL)

#: A location the engine wrote anywhere in a text: `` at (<file>:<line>)``
_LOCATION = re.compile(r' at \([^()\r\n]*:-?\d+\)')

#: The first line of a Python traceback
_TRACEBACK = 'Traceback (most recent call last):'

#: A traceback's frame line: ``File "<path>", line <n>, in <function>``
_FRAME = re.compile(r'File "[^"\r\n]*", line \d+(?:, in [^\r\n]*)?')

#: A source file named by its path, with or without a line: ``C:\...\x.py:388``, ``/srv/x.py``. The path starts a
#: word (never inside an address such as ``https://host/x.c``) and its extension is whole (``.csv`` is no ``.c``)
_SOURCE_PATH = re.compile(
    r'(?<![\w:/.\\])(?:[A-Za-z]:)?[\\/][^\s"\'()<>|]*\.(?:py|pyc|pyx|cpp|hpp|cc|c|h)(?!\w)(?::\d+)?'
)


def _last_exception_line(text: str) -> str:
    """The exception line a traceback ends with (``<kind>: <words>``), or ``text`` when it holds no traceback."""
    head, marker, tail = text.partition(_TRACEBACK)
    if not marker:
        return text
    # Its last line that is not a frame or a source line: the exception itself; the text before the traceback is
    # kept when the traceback says nothing more
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    for line in reversed(lines):
        if not _FRAME.search(line) and not line.startswith(('^', '~')):
            return line
    return head


def person_text(text: Any) -> Any:
    """
    A failure's text as a person is shown it: its words, with no kind, location, traceback or source path.

    Args:
        text: The failure's text as the engine wrote it (masked already).

    Returns:
        The words; :data:`UNEXPECTED` when nothing else is left. A value that is not text, or empty text, is
        returned as it is.
    """
    if not isinstance(text, str) or not text.strip():
        return text

    # Step 1: a traceback is read as the exception it ends with
    said = _last_exception_line(text)

    # Step 2: the engine's wrapping, as often as it was wrapped: the words inside it
    while True:
        match = _ENGINE_FORM.match(said.strip())
        if match is None:
            break
        said = match.group('words')

    # Step 3: a location or a source path left anywhere goes, and the spaces it leaves with it; text with none of
    # them keeps its own lines and spacing
    dropped = _SOURCE_PATH.sub('', _FRAME.sub('', _LOCATION.sub('', said)))
    if dropped != said:
        said = ' '.join(dropped.split())
    said = said.strip()
    return said or UNEXPECTED
