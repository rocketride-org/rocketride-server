# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The credential types the egress tests run on.

``credential_types.json`` beside this module is ``{type: resolved type}``
exactly as the engine hands it over (``rocketlib.getCredentialTypes``): each
type's connection form, ``{type, label, description, properties, oneOf}``.
``tests/rocketlib/test_credential_types.py`` checks it against the engine's
answer, so it cannot drift from the types the nodes declare. :func:`kind`
builds a type of the same shape for one test (with members an older engine
answered beside the form, which a type's reader ignores), :func:`login` a
database type, and :func:`arangoish` one whose connection holds a user or a
token, kept apart by its ``oneOf``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

from ai.egress.credential_types import CredentialTypes

#: The fixture: ``{type: resolved type}``, as the engine resolves the shared file.
FIXTURE = Path(__file__).with_name('credential_types.json')

#: The placement most types use.
BEARER = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]

#: The fields the tests' types hold that are secret; a token flow's secret
#: fields among them, as the shipped types declare them (R318).
SECRET_FIELDS = frozenset(
    {'apikey', 'token', 'signing', 'password', 'readPassword', 'clientSecret', 'serviceAccountKey'}
)

#: The secret fields that keep their whitespace (``"trim": false``), as the shipped
#: database passwords declare it, which a login type's passwords must (R376).
KEPT_FIELDS = frozenset({'password', 'readPassword'})

#: The fields the tests' types hold that are many lines (``"format": "textarea"``), as the shipped
#: types declare their PEM fields: each is kept exactly as given, never trimmed.
MULTILINE_FIELDS = frozenset({'sslrootcert', 'sslcert', 'sslkey', 'caCertificate'})

#: The fields that hold a connection's own CA, which the shipped types mark ``"role": "ca"``.
CA_FIELDS = frozenset({'sslrootcert', 'caCertificate'})

#: A login type's fields, as the shared database fields name them (its scopes field aside).
LOGIN_FIELDS = ('host', 'port', 'user', 'password', 'readUser', 'readPassword', 'sslmode', 'sslrootcert')

#: The login placement every test login type uses.
LOGIN = [{'type': 'login', 'user': '$user', 'password': '$password'}]

#: The read tier every test login type uses.
READ_TIER = {'read': {'user': '$readUser', 'password': '$readPassword'}}


def fixture_schemas() -> Dict[str, Any]:
    """The fixture's types, read afresh."""
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def fixture_types() -> CredentialTypes:
    """The fixture's types, every one of which must parse."""
    return CredentialTypes.from_mapping(fixture_schemas(), strict=True)


def field(name: str, kind: str = 'string') -> Dict[str, Any]:
    """One expanded field, as the engine resolves a property definition: secret when its name is one, kept exactly for a password or a PEM field."""
    expanded: Dict[str, Any] = {'name': name, 'path': name, 'type': kind, 'title': name}
    if name in SECRET_FIELDS:
        expanded['secret'] = True
    if name in KEPT_FIELDS:
        expanded['trim'] = False
    if name in MULTILINE_FIELDS:
        expanded['format'] = 'textarea'
    if name in CA_FIELDS:
        expanded['role'] = 'ca'
    return expanded


def kind(
    auth: List[Dict[str, Any]],
    origin: str = '$url',
    names: Iterable[str] = ('url', 'apikey'),
    scoped: bool = False,
    **extra: Any,
) -> Dict[str, Any]:
    """
    A resolved type, as the engine hands one over.

    Args:
        auth: Where its credential goes.
        origin: Its origin: the connection's ``url`` by default.
        names: Its fields' short names.
        scoped: Whether it holds scopes (a field at ``scopes``).
        **extra: Its other members (``allow``, ``usage`` ...).
    """
    properties = [field(name) for name in names] + ([field('scopes', 'array')] if scoped else [])
    return {'label': 'Test', 'properties': properties, 'origin': origin, 'auth': auth, **extra}


def bearer(origin: str = '$url', **extra: Any) -> Dict[str, Any]:
    """A type whose key is ``Authorization: Bearer $apikey``, its origin the connection's ``url`` by default."""
    names = extra.pop('names', None)
    if names is None:
        names = ('url', 'apikey') if isinstance(origin, str) and origin.startswith('$') else ('apikey',)
    return kind(BEARER, origin, names, **extra)


def scopes_field() -> Dict[str, Any]:
    """A login type's ``scopes`` field, as the engine expands one: free text, its tiers and its databases."""
    item = {'name': 'scope', 'path': 'scopes[].scope', 'type': 'string', 'title': 'Access or database'}
    return {'name': 'scopes', 'path': 'scopes', 'type': 'array', 'title': 'Access and databases', 'item': item}


def login(protocol: str = 'postgres', **extra: Any) -> Dict[str, Any]:
    """
    A resolved login type, as the engine hands one over: the shared database fields and its scopes field.

    Args:
        protocol: The wire protocol it speaks.
        **extra: Members to set; one set to None is left out (``tiers=None``: no read tier).
    """
    schema: Dict[str, Any] = {
        'label': 'Database',
        'protocol': protocol,
        'properties': [field(name) for name in LOGIN_FIELDS] + [scopes_field()],
        'origin': {'host': '$host', 'port': '$port'},
        'auth': copy.deepcopy(LOGIN),
        'tiers': copy.deepcopy(READ_TIER),
    }
    schema.update(extra)
    return {key: value for key, value in schema.items() if value is not None}


#: The fields of a type serving python-arango's two ways in (graph_arango's, once converted):
#: its server, a Basic user and its password (secret), and a JWT (secret). The engine's test
#: "a basic placement and a oneOf are checked in the proxy's words" declares the same.
ARANGO_FIELDS = ('url', 'user', 'password', 'token')

#: python-arango's Basic mode (requests' HTTPBasicAuth): written when the connection holds a user.
ARANGO_BASIC = {
    'type': 'header',
    'name': 'authorization',
    'basic': {'user': '$user', 'password': '$password'},
    'optional': True,
}

#: python-arango's JWT mode: written when the connection holds a token.
ARANGO_BEARER = {'type': 'header', 'name': 'authorization', 'value': 'bearer $token', 'optional': True}


def arangoish(auth: Any = None, **extra: Any) -> Dict[str, Any]:
    """
    A type serving both of python-arango's ways in on one header, a connection holding one: ``oneOf`` user or token.

    Args:
        auth: Its placements; :data:`ARANGO_BASIC` and :data:`ARANGO_BEARER` by default.
        **extra: Members to set; one set to None is left out (``oneOf=None``: no oneOf).
    """
    placements = copy.deepcopy(auth if auth is not None else [ARANGO_BASIC, ARANGO_BEARER])
    schema = kind(placements, names=ARANGO_FIELDS, oneOf=[['user'], ['token']])
    schema.update(extra)
    return {key: value for key, value in schema.items() if value is not None}
