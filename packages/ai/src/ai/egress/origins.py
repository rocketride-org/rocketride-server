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
  is no problem, nor is any on a row that names its own origin in its type's
  ``customOrigin`` field (its requests go there).

A type with regions, or a host template, reads a row saved before it the
same way (R269), when the row holds no value in the field it reads:

- Regions: a saved origin maps to the region it matches, first by
  ``(scheme, host, port)``, then by the longest region path that prefixes
  the saved path. Two equally good take the first of them, on the saved
  site, logged once per row and type. A saved origin on no region's site, or
  on the site of several none of whose paths prefixes it, is a problem, but
  for a bare origin of a host its type split into regions by path after rows
  were saved on it (zai's ``https://api.z.ai`` and
  ``https://open.bigmodel.cn``), which takes the region it reached then (their
  general APIs, ``global`` and ``china``). A row with no saved origin takes
  the default.
- A host template: a saved origin on the template's suffix
  (``https://acme.pipedrive.com``) gives its labels to the field, when they
  are 1 to ``hostLabels`` valid labels; one anywhere else is a problem. A row
  with no saved origin takes the field's default.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Mapping, Optional, Protocol, Set, Tuple
from urllib.parse import urlsplit

from .credential_types import REGION_FIELD, CredentialType, Region, check_connection_origin, host_labels

_log = logging.getLogger(__name__)

#: The port a URL names by its scheme alone.
_DEFAULT_PORTS = {'http': 80, 'https': 443}

#: The ``(row, type)`` pairs whose saved origin two regions matched equally, each logged once.
_AMBIGUOUS: Set[Tuple[str, str]] = set()
_AMBIGUOUS_LOCK = threading.Lock()

#: The region a row saved with a bare origin (no path) reaches, on a host its type
#: later split into several regions by path, per type and site. zai's origin was the
#: bare https://api.z.ai, with its API path in its clientBase, until that path moved
#: into its regions and each host gained a GLM Coding Plan region (84c099fafe): a row
#: saved then with no region and its host's bare origin (the keyring's ``origin``,
#: which credentials create and update took until #3595) reached that host's general
#: API. Only a region the type still declares is taken; any other bare origin on a
#: host of several regions stays a problem, as R269 has it.
_BARE_ORIGIN_REGIONS: Mapping[str, Mapping[Tuple[str, str, int], str]] = {
    'zai': {('https', 'api.z.ai', 443): 'global', ('https', 'open.bigmodel.cn', 443): 'china'},
}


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


def _blank(value: Any) -> bool:
    """Whether a field holds no value: missing, None or blank text."""
    return value is None or (isinstance(value, str) and not value.strip())


def _path_under(path: str, base: str) -> int:
    """
    How long a region's base path is when it prefixes a saved path, by whole segments.

    Args:
        path: The saved origin's path, without a trailing ``/``.
        base: The region's base path, without a trailing ``/``.

    Returns:
        The base path's length; -1 when it does not prefix the path.
    """
    return len(base) if path == base or path.startswith(base + '/') else -1


def _saved_region(account: SavedRow, ctype: CredentialType) -> Optional[Region]:
    """
    The region a row's saved origin matches, for a type with regions.

    Args:
        account: The row.
        ctype: Its type, which has regions.

    Returns:
        The one region on the saved origin's ``(scheme, host, port)``; of
        several there, the one whose base path is the longest prefix of the
        saved path; of several equally long, the first of those (in the
        type's order), logged once per row and type. None when none is on
        its site, or several are and none of their base paths prefixes the
        saved path, but for a bare origin listed in ``_BARE_ORIGIN_REGIONS``
        (zai's hosts, saved before their API path moved into the regions),
        which takes the region listed: never a region on another site.
    """
    # Step 1: the regions on the saved origin's site
    saved = _saved_origin(account)
    site = _site(saved)
    on_site = [region for region in ctype.regions if site is not None and _site(region.origin) == site]
    if len(on_site) <= 1:
        return on_site[0] if on_site else None

    # Step 2: of those, the longest base path that prefixes the saved path;
    # none that prefixes it maps to none of them, but for a bare origin the
    # type's host had before its regions split it (_BARE_ORIGIN_REGIONS)
    path = urlsplit(saved).path.rstrip('/')
    scored = [(_path_under(path, urlsplit(region.origin).path.rstrip('/')), region) for region in on_site]
    best = max(score for score, _ in scored)
    if best < 0:
        named = _BARE_ORIGIN_REGIONS.get(ctype.name, {}).get(site) if not path and site is not None else None
        return next((region for region in on_site if region.id == named), None)
    tied = [region for score, region in scored if score == best]
    if len(tied) == 1:
        return tied[0]

    # Step 3: two equally good: the first of them, on the saved site, said
    # once per row; the row's id and type, never its secret
    row_id = str(getattr(account, 'row_id', None) or getattr(account, 'id', '') or '')
    with _AMBIGUOUS_LOCK:
        first = (row_id, ctype.name) not in _AMBIGUOUS
        _AMBIGUOUS.add((row_id, ctype.name))
    if first:
        _log.warning(
            'The %s connection %s was saved with an address two of its regions match equally: it takes the first of them, %s',
            ctype.name,
            row_id,
            tied[0].id,
        )
    return tied[0]


def _saved_labels(account: SavedRow, ctype: CredentialType) -> Optional[str]:
    """
    The labels a row's saved origin holds before its type's host template suffix.

    Args:
        account: The row.
        ctype: Its type, which has a host template.

    Returns:
        The labels, when the saved origin is ``https`` on port 443 and its
        host is 1 to ``hostLabels`` valid labels before ``.<suffix>``; None otherwise.
    """
    template = ctype.host_template
    site = _site(_saved_origin(account))
    if site is None or site[0] != 'https' or site[2] != _DEFAULT_PORTS['https']:
        return None
    host = site[1][:-1] if site[1].endswith('.') else site[1]
    suffix = '.' + template.suffix
    return host_labels(template, host[: -len(suffix)]) if host.endswith(suffix) else None


def effective_fields(account: SavedRow, ctype: CredentialType) -> Mapping[str, Any]:
    """
    A row's fields as its type reads them, its saved origin in the type's origin field when that is empty.

    For a type whose origin is a field (``$url``), a row that holds no value
    there (missing, None or blank text) but was saved with an origin of its
    own takes that origin in the field. A value in the field wins, and the
    saved origin is ignored; a type with a fixed origin reads no field. A
    type with regions takes the region the saved origin maps to in its
    ``region`` field, and one with a host template the labels it holds on
    the suffix in the template's field, when they map.

    Args:
        account: The row (``AccountRef``, or a ``StoredRow`` as ``list`` reads it).
        ctype: Its credential type.

    Returns:
        The fields as they are, or a new mapping with the origin field filled
        in; the row's own are never changed.
    """
    fields = account.fields or {}

    # A type with regions or a host template: the field it reads, from a saved origin that maps to it
    if ctype.regions or ctype.host_template is not None:
        name = REGION_FIELD if ctype.regions else ctype.host_template.field
        if not _blank(fields.get(name)) or not _saved_origin(account):
            return fields
        mapped = _saved_region(account, ctype) if ctype.regions else _saved_labels(account, ctype)
        if mapped is None:
            return fields
        return {**fields, name: mapped.id if isinstance(mapped, Region) else mapped}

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

    A type with a fixed origin sends a request there unless the connection
    names its own (``customOrigin``): a row whose field for it holds an
    http(s) URL (``check_connection_origin``) sends its requests to that URL,
    so its saved origin is never read and is no problem. Otherwise a row
    saved with another origin of its own (compared as
    ``scheme://host[:port]``, the scheme's port when none is named) had its
    key given for that address, so it is refused rather than sent elsewhere.
    A saved origin that is the type's own, none at all, or a type whose
    origin is a field (read by :func:`effective_fields`) is no problem. For
    a type with regions or a host template, a row holding nothing in the
    field it reads has a problem when its saved origin maps to no region, or
    to no labels on the suffix.

    Args:
        account: The row (``AccountRef``, or a ``StoredRow`` as ``list`` reads it).
        ctype: Its credential type.

    Returns:
        A sentence for the person, naming the type, never the address; None
        when the row is served as it is.
    """
    label = ctype.label or ctype.name
    problem = (
        f'This connection was saved with its own address, which {label} connections no longer take: create it again'
    )

    # A connection's own origin (customOrigin), a URL the type's check takes:
    # its requests go there (task_identity._origin), never to the saved origin
    if ctype.custom_origin_field:
        custom = (account.fields or {}).get(ctype.custom_origin_field)
        if isinstance(custom, str) and custom.strip() and check_connection_origin(custom.strip()) is not None:
            return None

    # A type with regions or a host template: a saved origin, with nothing in
    # the field it reads, that maps to no region or no labels on its suffix
    if ctype.regions or ctype.host_template is not None:
        held = (account.fields or {}).get(REGION_FIELD if ctype.regions else ctype.host_template.field)
        if not _blank(held) or not _saved_origin(account):
            return None
        mapped = _saved_region(account, ctype) if ctype.regions else _saved_labels(account, ctype)
        return problem if mapped is None else None

    if not ctype.origin:
        return None
    saved = _saved_origin(account)
    if not saved:
        return None
    site = _site(saved)
    if site is not None and site == _site(ctype.origin):
        return None
    return problem
