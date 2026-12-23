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

Protocol tracing (the DebugProtocol level) prints whole frames. The body of a ``credential.get`` response holds a
connection's fields, secret ones included, so it never belongs in a trace; nor does a field that carries a
credential anywhere in a frame: a login's ``auth``, the ``userToken`` it answers with, a task's ``token``, an API
key, a password or a secret. :func:`loggable` returns a copy of a frame with all of those withheld; the frame
itself is never changed. A ``credential.get`` response as text (not yet parsed, or a Python repr of one) is
withheld whole.
"""

import re
from typing import Any

#: What a withheld value reads as in a trace
WITHHELD = '<withheld>'

#: The field names whose value is a credential, lower case and without separators (``api_key_id`` is ``apikeyid``).
#: Kept in lockstep with ``SENSITIVE_PROTOCOL_KEYS`` in ``packages/client-typescript/src/client/core/TransportBase.ts``.
_CREDENTIAL_FIELDS = frozenset(
    {
        'auth',
        'authorization',
        'credential',
        'credentials',
        'secretfields',
        'verifier',
        'apikeyid',
        'keyid',
        'pat',
        'cookie',
        'accountkey',
        'sshkey',
        'sslkey',
        'serviceaccountkey',
        'serviceaccountjson',
        'credentialmap',
        'credentialvalue',
        'authheadervalue',
        'webhookheadervalue',
        'webhookurl',
    }
)

#: Canonical lower-case alphanumeric endings that identify credential-bearing fields such as ``apiKeySecret``,
#: ``readPassword``, ``x-api-key``, and ``sshPassphrase``. Kept in lockstep with ``SENSITIVE_PROTOCOL_SUFFIXES``
#: in ``packages/client-typescript/src/client/core/TransportBase.ts``.
_CREDENTIAL_SUFFIXES = (
    'token',
    'secret',
    'password',
    'passwd',
    'passphrase',
    'apikey',
    'accesskey',
    'secretkey',
    'privatekey',
    'bearer',
    'connectionstring',
)

#: What a field name is compared by: its letters and digits only
_NOT_ALPHANUMERIC = re.compile(r'[^a-z0-9]')


def _is_credential_field(name: Any) -> bool:
    """
    Whether a frame field of this name carries a credential, as the TypeScript SDK's trace decides it.

    Args:
        name: The field's name; a name that is not text carries none.

    Returns:
        True for a name in :data:`_CREDENTIAL_FIELDS`, or one ending with any entry in
        :data:`_CREDENTIAL_SUFFIXES`, case and separators aside.
    """
    # Only text names a field of a parsed frame
    if not isinstance(name, str):
        return False
    # Compared without case or separators, so apiKey, api_key and API-KEY are one name
    normal = _NOT_ALPHANUMERIC.sub('', name.lower())
    return normal in _CREDENTIAL_FIELDS or normal.endswith(_CREDENTIAL_SUFFIXES)


#: The command whose response body is a connection's fields
_CREDENTIAL_COMMAND = 'credential.get'

#: A credential.get response as text: its command and its type, in JSON's quoting or Python's
_CREDENTIAL_COMMAND_TEXT = re.compile(r"""["']command["']\s*:\s*["']credential\.get["']""")
_RESPONSE_TEXT = re.compile(r"""["']type["']\s*:\s*["']response["']""")


def loggable(message: Any) -> Any:
    """
    What a protocol trace prints of ``message``: a copy with every credential in it withheld.

    That is every ``credential.get`` response's body, and the value of every field whose name says it carries a
    credential (``auth``, ``userToken``, ``token``, ``apiKey`` ...), at any depth. A response nested in another
    frame (an event that carries one, text that quotes one) is withheld too.

    Args:
        message: A DAP frame as a dict, or its text.

    Returns:
        The redacted copy (a dict for a dict, text for text); anything else as it is.
    """
    if isinstance(message, (str, bytes)):
        text = message.decode('utf-8', 'replace') if isinstance(message, bytes) else message
        if _CREDENTIAL_COMMAND_TEXT.search(text) and _RESPONSE_TEXT.search(text):
            return f'{WITHHELD} (a credential.get response, {len(text)} characters)'
        return text
    return _withheld(message, 0)


#: How deep a frame is walked for a nested reply; anything deeper is withheld
MAX_DEPTH = 64


def _withheld(value: Any, depth: int) -> Any:
    """
    A copy of ``value`` with every credential in it withheld, to :data:`MAX_DEPTH`.

    Args:
        value: A frame, or a part of one.
        depth: How deep in the frame ``value`` sits; text below the top is checked as a quoted frame.

    Returns:
        The copy: a ``credential.get`` response's body and every credential field's value read :data:`WITHHELD`.
    """
    if isinstance(value, str):
        return loggable(value) if depth else value
    if isinstance(value, (bytes, bytearray)):
        return f'<{len(value)} bytes>'
    if isinstance(value, memoryview):
        return f'<{value.nbytes} bytes>'
    if not isinstance(value, (dict, list, tuple)):
        return value
    if depth >= MAX_DEPTH:
        return WITHHELD
    if isinstance(value, dict):
        if value.get('command') == _CREDENTIAL_COMMAND and value.get('type') == 'response' and 'body' in value:
            value = {**value, 'body': WITHHELD}
        # A credential field's value is withheld whole, whatever it holds; every other field is walked
        return {
            key: WITHHELD if _is_credential_field(key) else _withheld(item, depth + 1) for key, item in value.items()
        }
    return [_withheld(item, depth + 1) for item in value]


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
