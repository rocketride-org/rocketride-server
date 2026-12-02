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
A keyring row's own origin, saved before credential types, read as its type reads origins now (R198).

A row saved before the types existed may carry an ``origin`` of its own: the
address a person typed for it. Routing no longer reads that column: a type's
origin is fixed (``https://api.openai.com``) or one of the connection's
fields (Qdrant's ``$url``). These two helpers read such a row at load, the
same way for the OSS keyring file and the SaaS store, so no stored row is
migrated:

- :func:`effective_fields`: for a type whose origin is a field, a row that
  holds no value in it takes its saved origin there, as if typed into it. A
  value in the field wins, and the saved origin is then ignored.
- :func:`origin_problem`: for a type with a fixed origin, a row saved with
  another address cannot be served (its key was given for that address, not
  the type's), so it is refused at lookup and listed with the reason, for the
  person to create it again. A saved origin that is the type's own, or none,
  is no problem.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Protocol, Tuple
from urllib.parse import urlsplit

from .credential_types import CredentialType

#: The port a URL names by its scheme alone.
_DEFAULT_PORTS = {'http': 80, 'https': 443}


class SavedRow(Protocol):
    """What these helpers read of a keyring row: ``AccountRef`` and ``StoredRow`` both are one."""

    @property
    def origin(self) -> str:
        """The origin the row was saved with, or ``''``."""
        ...

    @property
    def fields(self) -> Mapping[str, Any]:
        """Its non-secret fields."""
        ...


def _saved_origin(account: SavedRow) -> str:
    """The row's own origin, trimmed; ``''`` for none or one that is not text."""
    origin = getattr(account, 'origin', '')
    return origin.strip() if isinstance(origin, str) else ''


def _site(origin: str) -> Optional[Tuple[str, str, int]]:
    """
    An origin as ``(scheme, host, port)``, the port its scheme's when none is named, for comparing two.

    Args:
        origin: An origin or URL; its path, query and fragment are not read.

    Returns:
        The triple, lower case; None for text that is no http(s) URL with a host.
    """
    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        return None
    scheme = url.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not url.hostname:
        return None
    return scheme, url.hostname.lower(), _DEFAULT_PORTS[scheme] if port is None else port


def effective_fields(account: SavedRow, ctype: CredentialType) -> Mapping[str, Any]:
    """
    A row's fields as its type reads them, its saved origin in the type's origin field when that is empty.

    For a type whose origin is a field (``$url``), a row that holds no value
    there (missing, None or blank text) but was saved with an origin of its
    own takes that origin in the field. A value in the field wins, and the
    saved origin is ignored; a type with a fixed origin reads no field.

    Args:
        account: The row (``AccountRef``, or a ``StoredRow`` as ``list`` reads it).
        ctype: Its credential type.

    Returns:
        The fields as they are, or a new mapping with the origin field filled
        in; the row's own are never changed.
    """
    fields = account.fields or {}
    name = ctype.origin_field
    if not name:
        return fields
    held = fields.get(name)
    if held is not None and not (isinstance(held, str) and not held.strip()):
        return fields
    saved = _saved_origin(account)
    if not saved:
        return fields
    return {**fields, name: saved}


def origin_problem(account: SavedRow, ctype: CredentialType) -> Optional[str]:
    """
    Why a row cannot be served at its type's fixed origin, or None when it can.

    A type with a fixed origin sends every request there. A row saved with
    another origin of its own (compared as ``scheme://host[:port]``, the
    scheme's port when none is named) had its key given for that address, so
    it is refused rather than sent elsewhere. A saved origin that is the
    type's own, none at all, or a type whose origin is a field (read by
    :func:`effective_fields`) is no problem.

    Args:
        account: The row (``AccountRef``, or a ``StoredRow`` as ``list`` reads it).
        ctype: Its credential type.

    Returns:
        A sentence for the person, naming the type, never the address; None
        when the row is served as it is.
    """
    if not ctype.origin:
        return None
    saved = _saved_origin(account)
    if not saved:
        return None
    site = _site(saved)
    if site is not None and site == _site(ctype.origin):
        return None
    label = ctype.label or ctype.name
    return f'This connection was saved with its own address, which {label} connections no longer take: create it again'
