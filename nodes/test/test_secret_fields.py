# =============================================================================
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
# =============================================================================

"""
Every field that holds a credential is marked secret (D28).

The engine registers a node's or a connection type's field for encryption only
when its definition says ``"secret": true`` (engLib services.cpp, where a leaf's
path joins ``secureParameters``): a saved pipe then carries the value in its
encrypted block, never in its text. A field without the flag is saved in plain
text. The property-model conversion (72e1cd6218) dropped develop's
``"secure": true`` from ``gcp.serviceAccountKey``, so tool_vertex_search saved
a Google service-account key in plain text, and ``google.serviceKey`` (the
Google Workspace nodes' key file) was never marked.

This test reads every ``services*.json`` under the nodes tree as text (the
engine is not needed) and fails on a string or upload field whose name ends in a
credential word (key, secret, token, password, credentials, ...), or a field
whose type is itself a credential (an ``oauth2`` sign-in, whose value is the
account's access and refresh token JSON), without ``"secret": true``, unless
the allow list below names it with its reason. An
allow-list entry that is marked, or gone, fails too, so the list only shrinks.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, Iterator, Tuple

import pytest

# ==== Constants ==================================================================

#: The nodes' source tree.
NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: The field types whose value IS a credential, whatever the field is named: an ``oauth2`` field holds the
#: account's grant (the access and refresh token JSON the Google and Microsoft nodes read), and a field of
#: an auth type (``login``) holds a login.
_CREDENTIAL_TYPES = frozenset({'oauth2', 'login', 'auth'})

#: The field types that hold a value as text, where a credential can sit (a number or a boolean holds none).
_VALUE_TYPES = frozenset({'string', 'upload', 'password', 'text'}) | _CREDENTIAL_TYPES

#: A field name's last segment that names a credential, in any case.
_CREDENTIAL_NAME = re.compile(
    r'(key|secret|token|password|passwd|passphrase|credential|bearer)s?$',
    re.IGNORECASE,
)

#: Each credential-named field that is NOT a credential: its file (under ``NODES``), its name, and why.
ALLOWED: Dict[Tuple[str, str], str] = {
    # The NAME of a Luxor secret; the value stays in Luxor, which adds it outside the VM
    ('tool_tenki/services.json', 'tenki.git_auth_secret'): 'the name of a Luxor secret, never its value',
}


# ==== Reading the services files ===================================================


def _without_comments(text: str) -> str:
    """
    A services file's text as JSON: its ``//`` and ``/* */`` comments and trailing commas removed.

    Args:
        text: The file as written.

    Returns:
        Text ``json.loads`` reads; a comment marker inside a string is kept.
    """
    out = []
    i, n, in_string = 0, len(text), False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            in_string = c != '"'
        elif c == '"':
            in_string = True
            out.append(c)
        elif text.startswith('//', i):
            while i < n and text[i] != '\n':
                i += 1
            continue
        elif text.startswith('/*', i):
            i = text.index('*/', i) + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r',(\s*[}\]])', r'\1', ''.join(out))


def _definitions() -> Iterator[Tuple[str, str, dict]]:
    """
    Every field definition in every services file: its file (under ``NODES``), its name and its definition.

    A definition is a map entry whose value is an object with a ``type`` that holds a value as text
    (``_VALUE_TYPES``), wherever it sits (``propertyDefinitions``, a nested group, a credential type's fields).

    Yields:
        ``(file, name, definition)``.
    """
    for path in sorted(NODES.rglob('services*.json')):
        relative = path.relative_to(NODES).as_posix()
        document = json.loads(_without_comments(path.read_text(encoding='utf-8')))

        def walk(node):
            if isinstance(node, dict):
                for name, value in node.items():
                    if isinstance(value, dict) and value.get('type') in _VALUE_TYPES:
                        yield relative, name, value
                    yield from walk(value)
            elif isinstance(node, list):
                for item in node:
                    yield from walk(item)

        yield from walk(document)


def _credential_named() -> Dict[Tuple[str, str], bool]:
    """
    The fields that hold a credential, each with whether it is secret.

    A field holds one when its name's last segment names a credential (``_CREDENTIAL_NAME``) or its type is
    a credential (``_CREDENTIAL_TYPES``: an ``oauth2`` grant, a login).

    Returns:
        ``{(file, name): marked}``.
    """
    return {
        (file, name): definition.get('secret') is True
        for file, name, definition in _definitions()
        if _CREDENTIAL_NAME.search(name.split('.')[-1]) or definition.get('type') in _CREDENTIAL_TYPES
    }


# ==== Tests =====================================================================


def test_the_files_are_read():
    """The walk reaches the services files and the definitions the rest of the test depends on."""
    found = _credential_named()
    assert ('core/services.credentials.json', 'credential.apikey') in found
    assert ('core/services.common.gcp.json', 'gcp.serviceAccountKey') in found


def test_every_credential_named_field_is_secret():
    """A field whose name says credential is marked secret, or the allow list says why it holds none."""
    unmarked = sorted(
        f'{file}: {name}'
        for (file, name), marked in _credential_named().items()
        if not marked and (file, name) not in ALLOWED
    )
    assert unmarked == [], (
        'These fields would be saved in a pipe in plain text: mark each "secret": true, or, if it holds no '
        f'credential, add it to ALLOWED with the reason: {unmarked}'
    )


def test_the_allow_list_is_current():
    """Each allowed field still exists and is still unmarked: an entry that no longer applies is removed."""
    found = _credential_named()
    stale = sorted(f'{file}: {name}' for file, name in ALLOWED if found.get((file, name)) is not False)
    assert stale == [], f'Remove these from ALLOWED: {stale}'


@pytest.mark.parametrize(
    ('file', 'name'),
    [
        # tool_vertex_search's service-account key (72e1cd6218 dropped develop's "secure": true)
        ('core/services.common.gcp.json', 'gcp.serviceAccountKey'),
        # The Google Workspace nodes' service-account key file
        ('core/services.common.google.json', 'google.serviceKey'),
        # The Google and Microsoft sign-ins: the account's access and refresh token JSON
        ('core/services.common.google.json', 'google.userAuth'),
        ('core/services.common.microsoft.json', 'microsoft.userAuth'),
    ],
)
def test_the_service_account_keys_and_sign_ins_are_secret(file, name):
    """The key files and the sign-in grants this change marks: each is saved in the pipe's encrypted block."""
    assert _credential_named()[(file, name)] is True
