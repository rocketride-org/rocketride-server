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
that is text (not yet parsed) has every ``fetchToken`` value withheld by pattern.
"""

import re
from typing import Any

#: What a withheld value reads as in a trace
WITHHELD = '<withheld>'

#: The member that proves a credential fetch's binding, wherever it appears in a frame
_TOKEN_KEY = 'fetchToken'

#: The command whose response body is a connection's fields
_CREDENTIAL_COMMAND = 'credential.get'

#: A fetchToken's value in JSON text
_TOKEN_TEXT = re.compile(r'("fetchToken"\s*:\s*)"[^"]*"')


def _without_tokens(value: Any) -> Any:
    """
    A copy of ``value`` with every ``fetchToken`` member's value withheld, at any depth.

    Args:
        value: Part of a frame.

    Returns:
        The copy; scalars as they are.
    """
    if isinstance(value, dict):
        return {key: (WITHHELD if key == _TOKEN_KEY else _without_tokens(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_tokens(item) for item in value]
    return value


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
        return _TOKEN_TEXT.sub(rf'\1"{WITHHELD}"', text)
    if not isinstance(message, dict):
        return message
    copy = _without_tokens(message)
    if copy.get('command') == _CREDENTIAL_COMMAND and copy.get('type') == 'response' and 'body' in copy:
        copy['body'] = WITHHELD
    return copy
