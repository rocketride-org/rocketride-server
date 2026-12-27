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
type's connection form, ``{type, label, description, properties}``.
``tests/rocketlib/test_credential_types.py`` checks it against the engine's
answer, so it cannot drift from the types the nodes declare. :func:`kind`
builds a type of the same shape for one test (with members an older engine
answered beside the form, which a type's reader ignores), :func:`login` a
database type, and :func:`moded` one whose connection logs in more than one
way, each way a credential mode under its ``credentialMode`` selector:
:func:`arangoish` (a Basic user or a JWT) and :func:`googleish` (a sign-in
or a service account's key).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

from ai.credentials.credential_types import CredentialTypes

#: The fixture: ``{type: resolved type}``, as the engine resolves the shared file.
FIXTURE = Path(__file__).with_name('credential_types.json')

#: The placement most types use.
BEARER = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]

#: The fields the tests' types hold that are secret; a token flow's secret
#: fields among them, as the shipped types declare them.
SECRET_FIELDS = frozenset(
    {'apikey', 'token', 'signing', 'password', 'readPassword', 'clientSecret', 'serviceAccountKey'}
)

#: The secret fields that keep their whitespace (``"trim": false``), as the shipped
#: database passwords declare it, which a login type's passwords must.
KEPT_FIELDS = frozenset({'password', 'readPassword'})

#: The fields the tests' types hold that are many lines (``"format": "textarea"``), as the shipped
#: types declare their PEM fields: each is kept exactly as given, never trimmed.
MULTILINE_FIELDS = frozenset({'sslrootcert', 'sslcert', 'sslkey', 'caCertificate'})

#: The fields that hold a connection's own CA, which the shipped types mark ``"role": "ca"``.
CA_FIELDS = frozenset({'sslrootcert', 'caCertificate'})

#: A login type's text fields, as the shared database fields name them ("May write" aside).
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
    **extra: Any,
) -> Dict[str, Any]:
    """
    A resolved type, as the engine hands one over.

    Args:
        auth: Where its credential goes.
        origin: Its origin: the connection's ``url`` by default.
        names: Its fields' short names.
        **extra: Its other members (``allow``, ``usage`` ...).
    """
    properties = [field(name) for name in names]
    return {'label': 'Test', 'properties': properties, 'origin': origin, 'auth': auth, **extra}


def bearer(origin: str = '$url', **extra: Any) -> Dict[str, Any]:
    """A type whose key is ``Authorization: Bearer $apikey``, its origin the connection's ``url`` by default."""
    names = extra.pop('names', None)
    if names is None:
        names = ('url', 'apikey') if isinstance(origin, str) and origin.startswith('$') else ('apikey',)
    return kind(BEARER, origin, names, **extra)


def login(protocol: str = 'postgres', **extra: Any) -> Dict[str, Any]:
    """
    A resolved login type, as the engine hands one over: the shared database fields and "May write".

    Args:
        protocol: The wire protocol it speaks.
        **extra: Members to set; one set to None is left out (``tiers=None``: no read tier).
    """
    schema: Dict[str, Any] = {
        'label': 'Database',
        'protocol': protocol,
        'properties': [field(name) for name in LOGIN_FIELDS] + [field('mayWrite', 'boolean')],
        'origin': {'host': '$host', 'port': '$port'},
        'auth': copy.deepcopy(LOGIN),
        'tiers': copy.deepcopy(READ_TIER),
    }
    schema.update(extra)
    return {key: value for key, value in schema.items() if value is not None}


#: The selector a form states its connection's credential mode in (``credential_types.MODE_FIELD``).
MODE_FIELD = 'credentialMode'


def mode_field(mode: str, name: str, kind: str = 'string', **extra: Any) -> Dict[str, Any]:
    """
    One field of a credential mode, as the engine expands a selector's branch: kept under ``<mode>.<name>``.

    Args:
        mode: The credential mode it belongs to.
        name: Its short name: what the node reads it by.
        kind: Its type.
        **extra: Members to set (``required=True``, ``default=...``).
    """
    expanded = field(name, kind)
    expanded['path'] = f'{mode}.{name}'
    expanded.update(extra)
    return expanded


def mode_selector(modes: Dict[str, List[Dict[str, Any]]], default: Any = None) -> Dict[str, Any]:
    """
    The ``credentialMode`` selector as the engine resolves it: each mode a branch holding its own fields.

    Args:
        modes: Each mode's fields, in order (:func:`mode_field`; a field every mode lists is the same
            expansion in each, its path its name).
        default: The mode the form shows first; None declares none.
    """
    selector: Dict[str, Any] = {
        'name': MODE_FIELD,
        'path': MODE_FIELD,
        'type': 'string',
        'title': 'Sign in with',
        'enum': {mode: {'title': f'The {mode} way in', 'properties': list(fields)} for mode, fields in modes.items()},
    }
    if default is not None:
        selector['default'] = default
    return selector


def moded(
    shared: Iterable[Dict[str, Any]],
    modes: Dict[str, List[Dict[str, Any]]],
    *,
    default: Any = None,
    after: Iterable[Dict[str, Any]] = (),
    **extra: Any,
) -> Dict[str, Any]:
    """
    A resolved type with credential modes: the fields every mode shares, the selector, then any field listed after it.

    Args:
        shared: The fields every mode shares, listed before the selector.
        modes: Each mode's own fields (:func:`mode_selector`).
        default: The selector's default mode; None declares none.
        after: Fields every mode shares, listed after the selector.
        **extra: Its other members (``label`` ...).
    """
    properties = [*shared, mode_selector(modes, default), *after]
    return {'label': 'Test', 'properties': properties, **extra}


def arangoish(*, default: Any = None, **extra: Any) -> Dict[str, Any]:
    """
    A type serving both of python-arango's ways in, a connection in one of them: a Basic user, or a JWT.

    Its server (``url``) every mode shares; the ``basic`` mode holds a user (required in it) and its
    password (secret, optional: python-arango's empty one), the ``jwt`` mode a token (secret, required in it).

    Args:
        default: The selector's default mode; None declares none, so a save stating no mode states none.
        **extra: Members to set.
    """
    return moded(
        [field('url')],
        {
            'basic': [mode_field('basic', 'user', required=True), mode_field('basic', 'password')],
            'jwt': [mode_field('jwt', 'token', required=True)],
        },
        default=default,
        **extra,
    )


def googleish(*, default: Any = None, **extra: Any) -> Dict[str, Any]:
    """
    A type whose connection signs in or holds a service account's key: Google's two ways in.

    The ``user`` mode holds the sign-in's grant (an ``oauth2`` field named ``grant``, secret, required in
    it), the ``serviceAccount`` mode a service account's key (secret, required in it, many lines). No
    field is shared.

    Args:
        default: The selector's default mode; None declares none.
        **extra: Members to set.
    """
    return moded(
        [],
        {
            'user': [mode_field('user', 'grant', 'oauth2', required=True, secret=True)],
            'serviceAccount': [
                mode_field('serviceAccount', 'serviceAccountKey', required=True, format='textarea'),
            ],
        },
        default=default,
        **extra,
    )
