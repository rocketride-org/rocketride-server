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
What a credential fetch handed out, masked in a run's logs, traces and error text (credential call design §3).

Scrubbing protects against accidents (a node that logs its key, an SDK that puts it in an error), not a
hostile node, which can reverse, XOR or split a value. So it masks text the server writes or forwards as
logs, traces and errors, and never alters a node's output or data frames, where masking could corrupt
legitimate data that happens to equal a secret.

The registry is the server's one deliberate plaintext copy of what it handed out: held in memory only, per
server process and per control, never logged, and dropped when the control ends. A binding's values stay
until then, because its log lines can arrive after it closes. Each value is held in the forms it is likely
to appear in: as given, URL-encoded, base64 and JSON-escaped. A value shorter than
:data:`MIN_LENGTH` is not held: masking it would mask common text.
"""

import base64
import json
import threading
import urllib.parse
from typing import Any, Dict, Iterable, Mapping, Optional, Set

#: The shortest value masked; a shorter one would mask common text
MIN_LENGTH = 8

#: What a masked value reads as
MASK = '***'

#: The forms of each value handed out, per control
_values: Dict[str, Set[str]] = {}
_lock = threading.Lock()


def _forms(value: str) -> Set[str]:
    """
    The forms one value may appear in: as given, URL-encoded, base64 and JSON-escaped.

    Args:
        value: The value.

    Returns:
        Each distinct form at least :data:`MIN_LENGTH` long.
    """
    forms = {
        value,
        urllib.parse.quote(value, safe=''),
        base64.b64encode(value.encode('utf-8')).decode('ascii'),
        json.dumps(value)[1:-1],
    }
    return {form for form in forms if len(form) >= MIN_LENGTH}


def register_values(control_key: str, binding: str, values: Iterable[str]) -> None:
    """
    Hold the values a fetch handed out, so the control's logs, traces and errors mask them from now on.

    Args:
        control_key: The control the fetch was answered for.
        binding: The binding's ``correlationId`` (``''`` for engine-level work); kept for the control's life either way.
        values: The secret values handed out.
    """
    forms: Set[str] = set()
    for value in values:
        if isinstance(value, str) and len(value) >= MIN_LENGTH:
            forms |= _forms(value)
    if not forms:
        return
    with _lock:
        _values.setdefault(control_key, set()).update(forms)


def mask(text: str, control_key: Optional[str] = None) -> str:
    """
    ``text`` with every value handed out masked: the control's, or every control's when none is named.

    Longer forms are replaced first, so a value that contains another is masked whole.

    Args:
        text: A log line, a trace's text or an error's text.
        control_key: The control whose run the text belongs to; None for text no control is known for (the
            operations log), masked with every control's values.

    Returns:
        The text, each held value replaced by :data:`MASK`.
    """
    if not text or not _values:
        return text
    with _lock:
        if control_key is None:
            held = set().union(*_values.values()) if _values else set()
        else:
            held = set(_values.get(control_key, ()))
    for form in sorted(held, key=len, reverse=True):
        if form in text:
            text = text.replace(form, MASK)
    return text


#: The engine events that are logs, traces or errors, and so are masked; output, data and flow events never are
MASKED_EVENTS = frozenset(
    {
        'apaevt_status_message',
        'apaevt_status_info',
        'apaevt_status_warning',
        'apaevt_status_error',
        'apaevt_trace',
    }
)


def holds(control_key: str) -> bool:
    """Whether a control holds any value to mask: the cheap test before walking an event."""
    with _lock:
        return bool(_values.get(control_key))


def mask_value(value: Any, control_key: str) -> Any:
    """
    ``value`` with every text inside it masked (:func:`mask`): lists and mappings walked, a new copy returned.

    Args:
        value: An event's body, or any part of it.
        control_key: The control whose run it belongs to.

    Returns:
        The masked copy; the value itself when the control holds nothing.
    """
    if not holds(control_key):
        return value
    if isinstance(value, str):
        return mask(value, control_key)
    if isinstance(value, Mapping):
        return {key: mask_value(item, control_key) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_value(item, control_key) for item in value]
    return value


def release_control(control_key: str) -> None:
    """
    Drop a control's held values when the control ends.

    Args:
        control_key: The control's registry key.
    """
    with _lock:
        _values.pop(control_key, None)


def held_count(control_key: str) -> int:
    """How many forms a control holds, for tests (never the forms themselves)."""
    with _lock:
        return len(_values.get(control_key, ()))
