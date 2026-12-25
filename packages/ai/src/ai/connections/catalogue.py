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
The catalogue of credential types a connection can be of: each type's label, description and fields.

The engine is the one parser of a type (the types the registered nodes declare, through
``rocketlib.getCredentialTypes``); the catalogue is every type it parsed, as it resolved
it. The connection screens list it (the Agent Connections landing, Add Connection's service list, every
connection form), and the connection commands check a connection's fields against it.

A resolved type is its connection's form: its label, description and fields, the fields of each credential mode
under its ``credentialMode`` selector.
"""

import copy
from typing import Any, Dict, List, Mapping, Tuple


def catalogue_types() -> Dict[str, Mapping[str, Any]]:
    """
    Every credential type the engine parsed, as it resolved it, by name.

    Returns:
        ``{type: resolved type}``; empty in a process with no engine, so every connection command fails closed
        there.
    """
    from ai.credentials.credential_types import load_credential_types

    return {name: resolved for name, resolved in load_credential_types().items() if isinstance(resolved, Mapping)}


def type_fields(resolved: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    A type's fields as a form shows them: the engine's resolved property definitions, each with its ``name`` and ``path``.

    Args:
        resolved: The resolved type.

    Returns:
        A copy of each field definition (``secret: true`` on a secret one, ``required: true`` on a required one).
    """
    return [copy.deepcopy(dict(prop)) for prop in resolved.get('properties') or [] if isinstance(prop, Mapping)]


def leaf_fields(resolved: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """
    Every field of a type that holds a value: its top-level fields and each credential mode's own.

    Args:
        resolved: The resolved type.

    Returns:
        The field definitions, in the form's order (``credential_types.form_fields``), each with its ``path``.
    """
    from ai.credentials.credential_types import form_fields

    return [prop for prop, _mode in form_fields(resolved)]


def field_paths(resolved: Mapping[str, Any]) -> Tuple[Dict[str, bool], Dict[str, bool]]:
    """
    A type's plain and secret fields by path, each with whether it is required (a credential mode's field: in that mode).

    Args:
        resolved: The resolved type.

    Returns:
        ``(plain, secret)``: ``{path: required}`` for each.
    """
    plain: Dict[str, bool] = {}
    sealed: Dict[str, bool] = {}
    for prop in leaf_fields(resolved):
        path = prop.get('path')
        if isinstance(path, str) and path:
            (sealed if prop.get('secret') is True else plain)[path] = prop.get('required') is True
    return plain, sealed


#: The marker a type's field carries when it holds the connection's own CA (``caCertificate``, ``sslrootcert``)
CA_ROLE = 'ca'
#: The format marker a type's field carries when it holds a service URL or URI
URL_FORMAT = 'url'


def ca_field_paths(resolved: Mapping[str, Any]) -> List[str]:
    """
    A type's CA fields by path: the plain fields its form marks ``"role": "ca"``.

    Found by the marker, not by name, so a new CA field is checked by marking it, whatever it is called.

    Args:
        resolved: The resolved type.

    Returns:
        The paths, in the form's order.
    """
    return [
        prop['path']
        for prop in leaf_fields(resolved)
        if prop.get('role') == CA_ROLE and prop.get('secret') is not True and isinstance(prop.get('path'), str)
    ]


def url_field_paths(resolved: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """
    A type's URL fields by path: the plain and secret fields its form marks ``"format": "url"``, a credential
    mode's own among them (``<mode>.<name>``).

    Args:
        resolved: The resolved type.

    Returns:
        ``(plain, secret)`` lists of paths, each in the form's order.
    """
    plain: List[str] = []
    sealed: List[str] = []
    for prop in leaf_fields(resolved):
        path = prop.get('path')
        if prop.get('format') == URL_FORMAT and isinstance(path, str) and path:
            (sealed if prop.get('secret') is True else plain).append(path)
    return plain, sealed


def listing_entry(name: str, resolved: Mapping[str, Any]) -> Dict[str, Any]:
    """
    One type as the connection screens list it.

    Args:
        name: The type's name.
        resolved: The resolved type.

    Returns:
        ``{type, label, description, fields}``.
    """
    return {
        'type': name,
        'label': str(resolved.get('label') or name),
        'description': str(resolved.get('description') or ''),
        'fields': type_fields(resolved),
    }
