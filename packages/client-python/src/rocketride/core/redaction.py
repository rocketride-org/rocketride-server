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
What a protocol trace may print of a DAP frame.

Protocol tracing (the DebugProtocol level) prints whole frames. Two kinds of member never belong in a trace,
wherever they appear in a frame:

- a binding's ``fetchToken``, which proves a credential fetch comes from that binding;
- the body of a ``credential.get`` response, which holds a connection's fields, secret ones included.

:func:`loggable` returns a copy of a frame with those withheld; the frame itself is never changed. A frame
that is text (not yet parsed), and any text inside a frame, has every ``fetchToken`` value withheld by
pattern, in JSON's quoting and in Python's; a ``credential.get`` response as text is withheld whole. A frame
nested deeper than :data:`MAX_DEPTH` has the rest withheld, so a deep frame never fails the trace (or the
receive that traces it).
"""

import re
from typing import Any

#: What a withheld value reads as in a trace
WITHHELD = '<withheld>'

#: The member that proves a credential fetch's binding, wherever it appears in a frame
_TOKEN_KEY = 'fetchToken'

#: The command whose response body is a connection's fields
_CREDENTIAL_COMMAND = 'credential.get'

#: How deep a frame is walked; anything deeper is withheld
MAX_DEPTH = 64

#: A fetchToken's value in text: JSON's double quotes or a Python repr's single quotes
_TOKEN_TEXT = re.compile(r"""(["']fetchToken["']\s*:\s*)(["'])(?:\\.|(?!\2).)*\2""")

#: A credential.get response as text: its command and its type
_CREDENTIAL_COMMAND_TEXT = re.compile(r"""["']command["']\s*:\s*["']credential\.get["']""")
_RESPONSE_TEXT = re.compile(r"""["']type["']\s*:\s*["']response["']""")


def _text_without_tokens(text: str) -> str:
    """``text`` with every fetchToken value withheld, and a credential.get response's text withheld whole."""
    if _CREDENTIAL_COMMAND_TEXT.search(text) and _RESPONSE_TEXT.search(text):
        return f'{WITHHELD} (a credential.get response, {len(text)} characters)'
    if _TOKEN_KEY not in text:
        return text
    return _TOKEN_TEXT.sub(rf'\1"{WITHHELD}"', text)


def _without_tokens(value: Any, depth: int = 0) -> Any:
    """
    A copy of ``value`` with every ``fetchToken`` member's value withheld, to :data:`MAX_DEPTH`.

    Args:
        value: Part of a frame.
        depth: How deep ``value`` is.

    Returns:
        The copy: text with tokens withheld, anything past :data:`MAX_DEPTH` withheld, other scalars as they are.
    """
    if isinstance(value, str):
        return _text_without_tokens(value)
    if not isinstance(value, (dict, list, tuple)):
        return value
    if depth >= MAX_DEPTH:
        return WITHHELD
    if isinstance(value, dict):
        return {
            key: (WITHHELD if key == _TOKEN_KEY else _without_tokens(item, depth + 1)) for key, item in value.items()
        }
    return [_without_tokens(item, depth + 1) for item in value]


def loggable(message: Any) -> Any:
    """
    What a protocol trace prints of ``message``: a copy with every ``fetchToken`` and a ``credential.get`` response's body withheld.

    Args:
        message: A DAP frame as a dict, or its text.

    Returns:
        The redacted copy (a dict for a dict, text for text); anything else as it is.
    """
    if isinstance(message, (str, bytes)):
        text = message.decode('utf-8', 'replace') if isinstance(message, bytes) else message
        return _text_without_tokens(text)
    if not isinstance(message, (dict, list, tuple)):
        return message
    copy = _without_tokens(message)
    if isinstance(copy, dict) and copy.get('command') == _CREDENTIAL_COMMAND and copy.get('type') == 'response':
        if 'body' in copy:
            copy['body'] = WITHHELD
    return copy


def traced(prefix: str, message: Any) -> str:
    """
    The protocol trace line of one frame: ``prefix`` and :func:`loggable`'s copy, or the frame withheld whole.

    A failure to redact never fails the caller (a receive must not drop a client's message because its trace
    could not be written), and never prints the frame unredacted.

    Args:
        prefix: ``SEND``, ``RECV`` ...
        message: The frame.

    Returns:
        The line.
    """
    try:
        return f'{prefix}: {loggable(message)}'
    except Exception:
        return f'{prefix}: {WITHHELD} (the frame could not be redacted)'
