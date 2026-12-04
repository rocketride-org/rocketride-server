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
exactly as the engine hands it over (``rocketlib.getCredentialTypes``, the
shared ``services.credentials.json``): the 22 providers the proxy served
before the types existed, ported, and the types added since (``s3``,
``azure_blob``, ``microsoft``, and the three database login types ``postgres``,
``mysql``, ``mariadb``). It was written by the engine, and
``tests/rocketlib/test_credential_types.py`` checks it against the engine's
answer, so it cannot drift from the shared file. Outside the engine, tests
that need the engine's types patch ``load_credential_types`` to read it
(:func:`use_fixture_types`). :func:`kind` builds a type of the same shape for
one test, :func:`login` a login type (:func:`redis_login` a redis one),
:func:`arangoish` one with a Basic placement beside a bearer one, kept apart
by its ``oneOf``, and
:func:`connecting` one whose labelled tunnels reach its ``connect`` hosts only.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List
from urllib.parse import unquote

from ai.egress import credential_types as credential_types_module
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


def types_of(**schemas: Dict[str, Any]) -> CredentialTypes:
    """A table of the given types, every one of which must parse."""
    return CredentialTypes.from_mapping(schemas, strict=True)


def field(name: str, kind: str = 'string') -> Dict[str, Any]:
    """One expanded field, as the engine resolves a property definition: secret when its name is one, kept whitespace and all for a password."""
    expanded: Dict[str, Any] = {'name': name, 'path': name, 'type': kind, 'title': name}
    if name in SECRET_FIELDS:
        expanded['secret'] = True
    if name in KEPT_FIELDS:
        expanded['trim'] = False
    return expanded


#: A test's header naming the raw path its request stands for (:func:`raw_paths`).
RAW_PATH_HEADER = 'x-test-raw-path'


def raw_paths(app: Any) -> Any:
    """
    An ASGI app whose request's raw path is the one :data:`RAW_PATH_HEADER` names, when it is sent.

    httpx resolves a dot segment in any URL a test builds (``/b/a/../c`` is
    sent as ``/b/c``) and an SDK's own client may not, so a test of what the
    relay does with such a path names it in the header; the header itself is
    taken out before the app sees the request.

    Args:
        app: The relay's app.

    Returns:
        The app, wrapped.
    """
    marker = RAW_PATH_HEADER.encode('ascii')

    async def wrapped(scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get('type') in ('http', 'websocket'):
            headers = list(scope.get('headers') or [])
            raw = next((value for name, value in headers if name == marker), None)
            if raw is not None:
                scope = dict(
                    scope,
                    raw_path=raw,
                    path=unquote(raw.decode('latin-1')),
                    headers=[(name, value) for name, value in headers if name != marker],
                )
        await app(scope, receive, send)

    return wrapped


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


#: A redis login type's fields: its TLS is the boolean ``tls`` flag (rediss), never an sslmode.
REDIS_FIELDS = ('host', 'port', 'user', 'password', 'readUser', 'readPassword', 'tls', 'sslrootcert')


def redis_login(**extra: Any) -> Dict[str, Any]:
    """
    A resolved redis login type: :func:`login`'s, its ``tls`` a boolean flag and no ``sslmode``.

    Args:
        **extra: Members to set; one set to None is left out.
    """
    properties = [field(name, 'boolean' if name == 'tls' else 'string') for name in REDIS_FIELDS]
    return login('redis', **{'properties': properties + [scopes_field()], **extra})


#: Two regions, the first the default, each with a base path.
REGIONS = [
    {'id': 'china', 'label': 'China (mainland)', 'origin': 'https://cn.example.com/v2'},
    {'id': 'global', 'label': 'International', 'origin': 'https://api.example.com/v1'},
]


def region_field(regions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``region`` field the engine adds to a type with regions: their ids by label, the first the default."""
    options = [[region.get('id'), region.get('label')] for region in regions if isinstance(region, dict)]
    return {
        'name': 'region',
        'path': 'region',
        'type': 'string',
        'title': 'Region',
        'enum': options,
        'default': options[0][0] if options else '',
    }


def regional(regions: Any = None, **extra: Any) -> Dict[str, Any]:
    """
    A type with regions in place of its origin, as the engine resolves one: its key, and the region field the engine adds.

    Args:
        regions: Its regions; :data:`REGIONS` by default.
        **extra: Its other members.
    """
    regions = REGIONS if regions is None else regions
    schema = kind(BEARER, names=('apikey',), **extra)
    del schema['origin']
    schema['regions'] = regions
    schema['properties'].append(region_field(regions if isinstance(regions, list) else []))
    return schema


def templated(origin: str = 'https://$company.example.com', **extra: Any) -> Dict[str, Any]:
    """
    A type whose origin is a host template over its ``company`` field (a plain string defaulting to ``api``).

    Args:
        origin: The template.
        **extra: Its other members (``hostLabels`` ...).
    """
    schema = kind(BEARER, origin, names=('apikey',), **extra)
    schema['properties'].insert(0, {**field('company'), 'default': 'api'})
    return schema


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


#: The hosts a SharePoint-like type's labelled tunnels reach (R295): a tenant's two, by its own field.
SHAREPOINT_HOSTS = ['$tenant.sharepoint.com', '$tenant-my.sharepoint.com']


def connecting(connect: Any = None, **extra: Any) -> Dict[str, Any]:
    """
    A type whose labelled CONNECT tunnels reach its ``connect`` hosts only: its key, and a plain ``tenant`` field.

    Args:
        connect: Its ``connect``; :data:`SHAREPOINT_HOSTS` by default.
        **extra: Its other members.
    """
    schema = kind(BEARER, 'https://graph.microsoft.com', names=('apikey', 'tenant'), **extra)
    schema['connect'] = copy.deepcopy(SHAREPOINT_HOSTS if connect is None else connect)
    return schema


def use_fixture_types(monkeypatch: Any) -> CredentialTypes:
    """
    Make the engine's types the fixture's, for one test.

    Args:
        monkeypatch: The test's monkeypatch.

    Returns:
        The table ``credential_types()`` now answers.
    """
    schemas = fixture_schemas()
    monkeypatch.setattr(credential_types_module, 'load_credential_types', lambda: schemas)
    # The table is built once per process: this test's starts empty, and the one before it comes back after
    monkeypatch.setattr(credential_types_module, '_built', None)
    return credential_types_module.credential_types()
