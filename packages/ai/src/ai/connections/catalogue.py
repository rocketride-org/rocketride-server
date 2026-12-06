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

The engine is the one parser of a type (``services.credentials.json`` and the types the registered nodes
declare, through ``rocketlib.getCredentialTypes``); the catalogue is every type it parsed, as it resolved
it. The connection screens list it (the Agent Connections landing, Add Connection's service list, every
connection form), and the connection commands check a connection's fields against it.

It reads nothing a type says about where its key goes or what a request may reach (``origin``, ``auth``,
``allow``, ``tls``, ``test``, ``defaultPort``, token flows): those are the egress proxy's, and a listing
built here names a type's fields, never where they are sent. So the catalogue does not depend on the proxy
serving a type, and keeps answering when the proxy's users'-credential code is removed.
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
    from ai.egress.credential_types import load_credential_types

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


def field_paths(resolved: Mapping[str, Any]) -> Tuple[Dict[str, bool], Dict[str, bool]]:
    """
    A type's plain and secret fields by path, each with whether it is required.

    Args:
        resolved: The resolved type.

    Returns:
        ``(plain, secret)``: ``{path: required}`` for each.
    """
    plain: Dict[str, bool] = {}
    sealed: Dict[str, bool] = {}
    for prop in type_fields(resolved):
        path = prop.get('path')
        if isinstance(path, str) and path:
            (sealed if prop.get('secret') is True else plain)[path] = prop.get('required') is True
    return plain, sealed


def listing_entry(name: str, resolved: Mapping[str, Any]) -> Dict[str, Any]:
    """
    One type as the connection screens list it.

    Args:
        name: The type's name.
        resolved: The resolved type.

    Returns:
        ``{type, label, description, fields}``, plus ``scopePatterns: true`` on a type whose scopes may be
        patterns (a storage type: ``*`` is every bucket in the account).
    """
    entry: Dict[str, Any] = {
        'type': name,
        'label': str(resolved.get('label') or name),
        'description': str(resolved.get('description') or ''),
        'fields': type_fields(resolved),
    }
    if resolved.get('scopePatterns') is True:
        entry['scopePatterns'] = True
    return entry
