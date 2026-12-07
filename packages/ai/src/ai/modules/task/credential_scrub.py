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
server process and per control, never logged. A binding's values stay until the control ends, because its
log lines can arrive after it closes; and a control's values stay after it ends while an engine it held may
still print them (its IGlobals' teardown, the engine's exit message): each engine pins the controls it holds
(:func:`pin`) and lets go when that output is over (:func:`unpin`). Each value is held in the forms it is likely
to appear in: as given, URL-encoded, base64 and JSON-escaped. A value shorter than
:data:`MIN_LENGTH` is not held: masking it would mask common text.
"""

import base64
import json
import re
import threading
import urllib.parse
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

#: The shortest value masked; a shorter one would mask common text
MIN_LENGTH = 8

#: The shortest line of a multi-line secret held on its own (a PEM body line is 64 characters): engine output
#: arrives a line per event, so such a value is never whole in one string
MIN_LINE_LENGTH = 16

#: The longest plain field paired with a secret as an HTTP Basic user
MAX_BASIC_USER = 256

#: What a masked value reads as
MASK = '***'

#: The forms of each value handed out, per control, and the same forms longest first (built at each registration,
#: so no event sorts them)
_values: Dict[str, Set[str]] = {}
_ordered: Dict[str, Tuple[str, ...]] = {}
_lock = threading.Lock()

#: The engines each control held whose output may still quote its values, and the controls that ended meanwhile
_pins: Dict[str, Set[str]] = {}
_retired: Set[str] = set()

#: The engine events whose text is a log, a trace, an error or a status shown as text, and the members of each that
#: hold it. Output data (the pipeline's data frames, node-to-UI messages) is never masked, and neither is
#: ``apaevt_status_info``: its values are consumed by what reads them (a port, an address), not shown, and masking
#: could change them. Engine output text (stdout, stderr, tracebacks), status text, the object being processed,
#: a download's name, the nodes' notes and exit messages are shown, and are masked
TEXT_MEMBERS: Dict[str, Tuple[str, ...]] = {
    'apaevt_status_message': ('message',),
    'apaevt_status_warning': ('message',),
    'apaevt_status_error': ('message',),
    'apaevt_status_object': ('object',),
    'apaevt_status_download': ('info',),
    'apaevt_status_user': ('notes',),
    'apaevt_trace': ('trace',),
    'apaevt_exit': ('message',),
    'output': ('output',),
}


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


def basic_form(user: Optional[str], password: Optional[str]) -> Optional[str]:
    """
    How a user and password appear in an HTTP Basic header: base64 of ``user:password``.

    Args:
        user: The user, or None.
        password: The password, or None.

    Returns:
        The encoded pair, or None when either is missing.
    """
    if not isinstance(user, str) or not user or not isinstance(password, str) or not password:
        return None
    return base64.b64encode(f'{user}:{password}'.encode('utf-8')).decode('ascii')


def lines_of(value: str) -> List[str]:
    """
    The lines of a multi-line secret worth holding on their own: a PEM key's body lines, a JSON key's lines.

    Lines are split at real line breaks and at JSON-escaped ones (``\\n``, a key quoted inside JSON). A line
    shorter than :data:`MIN_LINE_LENGTH` is left out, and so is a PEM armour line (``-----BEGIN ...``), which is
    the same in every key.

    Args:
        value: A secret value.

    Returns:
        The lines; none for a one-line value.
    """
    if '\n' not in value and '\\n' not in value:
        return []
    lines = (line.strip() for line in re.split(r'\r?\n|\\r?\\n', value))
    return [line for line in lines if len(line) >= MIN_LINE_LENGTH and not line.startswith('-----')]


def handed_forms(secrets: Iterable[str], plain: Iterable[str]) -> List[str]:
    """
    Everything one fetch's secrets may appear as in a log: each secret, each line of a multi-line one, and the HTTP
    Basic form of each plain field paired with each one-line secret (a client may send any two of a connection's
    fields as ``user:password``).

    Args:
        secrets: The secret values handed out.
        plain: The other field values handed out (users, client ids, hosts).

    Returns:
        The values to register (:func:`register_values` keeps the long-enough ones and their encodings).
    """
    secrets = [value for value in secrets if isinstance(value, str) and value]
    users = {
        value
        for value in plain
        if isinstance(value, str) and value and '\n' not in value and len(value) <= MAX_BASIC_USER
    }
    forms: List[str] = list(secrets)
    for secret in secrets:
        lines = lines_of(secret)
        forms.extend(lines)
        if not lines:
            forms.extend(basic_form(user, secret) for user in users if user != secret)
    return [form for form in forms if form]


def register_values(control_key: str, binding: str, values: Iterable[str]) -> None:
    """
    Hold the values a fetch handed out, so the logs, traces and errors of the control's engine mask them from now on.

    Args:
        control_key: The control the fetch was answered for.
        binding: The binding's ``correlationId`` (``''`` for engine-level work); kept for the control's life either way.
        values: The secret values handed out (and any encoded form, such as :func:`basic_form`'s).
    """
    forms: Set[str] = set()
    for value in values:
        if isinstance(value, str) and len(value) >= MIN_LENGTH:
            forms |= _forms(value)
    if not forms:
        return
    with _lock:
        held = _values.setdefault(control_key, set())
        held |= forms
        _ordered[control_key] = tuple(sorted(held, key=len, reverse=True))


def _keys(control_keys: Iterable[str]) -> Tuple[str, ...]:
    """The control keys as a tuple; one key given as text is that one key, never its characters."""
    return (control_keys,) if isinstance(control_keys, str) else tuple(control_keys)


def _forms_of(control_keys: Iterable[str]) -> List[str]:
    """The held forms of the named controls, longest first."""
    control_keys = _keys(control_keys)
    with _lock:
        chosen = [form for key in control_keys for form in _ordered.get(key, ())]
    return sorted(set(chosen), key=len, reverse=True) if len(chosen) > 1 else chosen


def mask(text: str, control_keys: Iterable[str]) -> str:
    """
    ``text`` with every value handed out for the named controls masked; longer forms first.

    Args:
        text: A log line, a trace's text or an error's text.
        control_keys: The controls whose runs the text may belong to: the controls the engine that wrote it holds.
            Never every control on the server, so no control's values are tried against another's text.

    Returns:
        The text, each held value replaced by :data:`MASK`.
    """
    if not isinstance(text, str) or not text:
        return text
    for form in _forms_of(control_keys):
        if form in text:
            text = text.replace(form, MASK)
    return text


def mask_strings(value: Any, control_keys: Iterable[str]) -> Any:
    """
    ``value`` with every text value inside it masked (:func:`mask`): mappings' values and lists walked, keys untouched.

    Args:
        value: A text-bearing member of an event (a trace's payload, a status's info).
        control_keys: As :func:`mask`.

    Returns:
        The masked copy; numbers, flags and bytes as they are.
    """
    keys = _keys(control_keys)
    if not any(key in _ordered for key in keys):
        return value
    if isinstance(value, str):
        return mask(value, keys)
    if isinstance(value, Mapping):
        return {name: mask_strings(item, keys) for name, item in value.items()}
    if isinstance(value, list):
        return [mask_strings(item, keys) for item in value]
    return value


def mask_event(event_type: str, body: Any, control_keys: Iterable[str]) -> None:
    """
    Mask, in place, the text members of an engine event that is a log, a trace or an error (:data:`TEXT_MEMBERS`).

    Called where the server first reads an engine's event, before anything stores, rebuilds or forwards it, so its
    status, run log, watchers and operations stream all see the masked text. Identity members (ids, keys, counters)
    are never touched.

    Args:
        event_type: The event's name.
        body: The event's body, changed in place.
        control_keys: The controls the engine holds.
    """
    members = TEXT_MEMBERS.get(event_type)
    if not members or not isinstance(body, dict):
        return
    keys = _keys(control_keys)
    if not any(key in _ordered for key in keys):
        return
    for member in members:
        if member in body:
            body[member] = mask_strings(body[member], keys)


def _drop(control_key: str) -> None:
    """Forget a control's values; the caller holds the lock."""
    _values.pop(control_key, None)
    _ordered.pop(control_key, None)
    _retired.discard(control_key)


def pin(control_key: str, engine: str) -> None:
    """
    Keep a control's values while ``engine`` may print them, even after the control ends.

    Args:
        control_key: The control's registry key.
        engine: The engine holding it (its task id).
    """
    with _lock:
        _pins.setdefault(control_key, set()).add(engine)


def unpin(control_key: str, engine: str) -> None:
    """
    ``engine`` prints nothing more of the control's: its values go if the control has ended and no engine pins it.

    Args:
        control_key: The control's registry key.
        engine: The engine letting go (its task id).
    """
    with _lock:
        engines = _pins.get(control_key)
        if engines is not None:
            engines.discard(engine)
            if not engines:
                del _pins[control_key]
        if control_key in _retired and control_key not in _pins:
            _drop(control_key)


def release_control(control_key: str) -> None:
    """
    The control ended: drop its values now, or once the last engine that pins it lets go (:func:`unpin`).

    Args:
        control_key: The control's registry key.
    """
    with _lock:
        if _pins.get(control_key):
            _retired.add(control_key)
        else:
            _drop(control_key)


def held_count(control_key: str) -> int:
    """How many forms a control holds, for tests (never the forms themselves)."""
    with _lock:
        return len(_values.get(control_key, ()))
