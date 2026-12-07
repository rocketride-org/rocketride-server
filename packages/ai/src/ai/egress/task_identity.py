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
A keyring row as a node is handed it, and the engines this server launched.

- :func:`grant_for_row`: one keyring row as it is now: its fields and
  secrets, and the scopes and targets it allows of what a node asks for
  (:func:`granted_scopes`). The credential call (a node's
  ``self.server.credentials(type)``) answers with it.
- :func:`routed_origin`: where a row's requests go, as its type and fields
  name it (a converted store node's endpoint key is matched against it).
- :class:`TaskIdentity`: each engine launch's per-launch token, of which only
  the SHA-256 digest is kept, so nothing in the server's memory can be
  replayed as a token. Under spawn every engine is a subprocess on the
  server's own machine, so a connection from any other address is refused
  whatever it presents.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import threading
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

from .credential_types import (
    REGION_FIELD,
    CredentialType,
    FieldMissing,
    allowed_scopes,
    check_connection_origin,
    held_fields,
    host_labels,
    login_port,
    one_of_problem,
    trimmed_placed_fields,
    trimmed_secrets,
)
from .identity import EngineRef, Grant, Identity, IdentityError
from .keyring import AccountRef, KeyringBackend, keyring_backend, secret_fields
from .origins import effective_fields, origin_problem
from .rules import scopes_admit

_log = logging.getLogger(__name__)

#: How many times a lookup reads a row and its secret before giving up on a
#: row that keeps changing under it. One update during a read costs one more
#: read; one during every read is an edit in a loop, answered "try again".
_READS = 3


class _RowChanging(Exception):
    """The row changed during every read of it and its secret; the lookup answers 503, so the engine tries again."""


def _current(backend: KeyringBackend, row_id: str, provider: str) -> Optional[Tuple[AccountRef, str]]:
    """
    A row as it is now and its secret, of one revision: the blocking half of a lookup, run on the proxy's worker pool.

    The row is read again rather than trusted from the control: a row deleted,
    deactivated, moved to another type or narrowed in its scopes since the
    control started is used as it is now at the next request the cache does
    not answer.

    ``get`` and ``secret`` are two reads, and an update can commit between
    them: one that moves a row to a new origin with a new key would pair the
    old origin with the new key. So the row is read once more after its
    secret, and the pair is used only when the row is unchanged; otherwise
    all three are read again.

    Args:
        backend: The keyring.
        row_id: The row the control resolved.
        provider: The credential type the request names.

    Returns:
        ``(row, sealed secret)``: the secret as the keyring keeps it, a JSON
        object of the credential's secret fields. None when the row is gone,
        inactive or of another type.

    Raises:
        _RowChanging: The row changed during each of :data:`_READS` reads.
    """
    for _ in range(_READS):
        before = backend.get(row_id)
        if before is None or before.provider != provider:
            return None
        try:
            sealed = backend.secret(row_id)
        except KeyError:
            # Deleted between the two reads
            return None
        if backend.get(row_id) == before:
            return before, sealed
    raise _RowChanging()


def _declared(asked: Sequence[str], names: Sequence[str]) -> Tuple[str, ...]:
    """
    The scope names a label asks for, each one its node declares.

    Args:
        asked: The label's scope names; none asks for the node's own.
        names: The node's declared names.

    Returns:
        The names asked for, sorted.

    Raises:
        IdentityError: 403 ``scope_not_granted`` for a name the node does not declare.
    """
    asking = tuple(sorted(set(asked or names)))
    beyond = [name for name in asking if name not in names]
    if beyond:
        raise IdentityError(
            403, 'scope_not_granted', f'The label asks for {", ".join(beyond)}, which its node does not declare'
        )
    return asking


def granted_scopes(
    ctype: CredentialType,
    allowed: Iterable[str],
    names: Sequence[str],
    targets: Optional[Sequence[str]],
    asked: Sequence[str] = (),
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """
    What one request may use: what its node asked for, within what its connection allows (plan Appendix M.3.3).

    A label carries scope names only; a node's targets (its collections) are
    held here and become a rule's ``$scopes``. A connection of a type with
    no scopes allows nothing, so a node of such a type asks for nothing.

    Args:
        ctype: The connection's type.
        allowed: The connection's scopes, as the row holds them now.
        names: The scope names the node declares (fixed names and its map's).
        targets: The targets the node's config names; None for a per-call
            node, which is granted every target its connection lists (less
            the names it asks for): the owner's list, never a request's value.
        asked: The scope names the node asks for; none asks for its own.

    Returns:
        ``(names granted, targets granted)``: the names asked for, and the
        node's targets the connection allows. A target it does not allow is
        left out, so a request to it is refused by the type's rules.

    Raises:
        IdentityError: 403 ``scope_not_granted`` when the label asks for a
            name its node does not declare, or one its connection does not
            allow (the run's start refuses a node in that state first). The
            message names scope names, which travel in labels anyway, and
            never a target.
    """
    # Step 1: within what the node declares
    asking = _declared(asked, names)

    # Step 2: within what the connection allows
    allows = allowed_scopes(ctype, allowed)
    beyond = [name for name in asking if name not in allows]
    if beyond:
        raise IdentityError(403, 'scope_not_granted', f'The {ctype.name} connection does not allow {", ".join(beyond)}')
    if targets is None:
        return asking, tuple(sorted(scope for scope in allows if scope not in names))
    # A name its connection lists or a pattern of it names; a node's own
    # pattern (a converted pipe's path) only when the connection holds it or "*"
    patterns = ctype.scope_patterns
    return asking, tuple(target for target in targets if scopes_admit(allows, target, patterns=patterns))


def _plain_fields(fields: Mapping[str, Any]) -> Dict[str, str]:
    """
    A connection's plain fields as a placement's value or a type's ``$field`` origin names them: text and numbers.

    The row's own ``origin`` column is not one: a type's origin is fixed or
    one of its fields, so a connection's origin is the field its type names
    (a row saved before the types holds its origin there as
    :func:`~ai.egress.origins.effective_fields` reads it).

    Args:
        fields: The row's fields as its type reads them.

    Returns:
        The fields by short name; a flag as ``"true"`` or ``"false"`` (a
        store's ``verifyCertificate``, O7, which the relay reads); one that is
        no text, number or flag (a list, an object) is left out.
    """
    plain: Dict[str, str] = {}
    for name, value in fields.items():
        if isinstance(value, bool):
            plain[str(name)] = 'true' if value else 'false'
        elif isinstance(value, (str, int, float)):
            plain[str(name)] = str(value)
    return plain


def _row_fields(row: AccountRef, ctype: CredentialType) -> Dict[str, str]:
    """
    A row's plain fields as a request is placed from them: its type's reading, each placed single-line value trimmed.

    A value the type writes into a header or a URL (Hotdata's workspace, a
    connection's URL, a host template's labels) loses the whitespace around
    it, as a secret does (R376) and as each node stripped it before its
    conversion (``credential_types.trimmed_placed_fields``); the row is
    never written. The one reading for a grant and for where its requests
    go (:func:`grant_for_row`, :func:`routed_origin`), so the two agree.

    Args:
        row: The keyring row.
        ctype: Its credential type.

    Returns:
        The fields by short name, as :func:`_plain_fields` gives them.
    """
    return trimmed_placed_fields(ctype, _plain_fields(effective_fields(row, ctype)))


def _region_origin(ctype: CredentialType, fields: Mapping[str, str]) -> str:
    """
    Where a connection of a type with regions sends its requests: the origin of the region its ``region`` field names.

    Args:
        ctype: The connection's type, which has regions.
        fields: The connection's plain fields.

    Returns:
        The region's origin, its base path included; the first region's
        when the field is empty or missing.

    Raises:
        IdentityError: 403 ``bad_region`` for an id the type does not offer,
            naming the type, never the id.
    """
    region = ctype.region(fields.get(REGION_FIELD))
    if region is None:
        raise IdentityError(403, 'bad_region', f'The {ctype.name} connection names a region its type does not offer')
    return region.origin


def _template_origin(ctype: CredentialType, fields: Mapping[str, str]) -> str:
    """
    Where a connection of a type with a host template sends its requests: ``https://<its labels>.<suffix>``.

    Args:
        ctype: The connection's type, which has a host template.
        fields: The connection's plain fields.

    Returns:
        The origin. The suffix is always appended, so no value leaves the provider's domain.

    Raises:
        IdentityError: 403 ``no_origin`` when the field is empty and declares
            no default, ``bad_origin`` when it is not 1 to ``hostLabels``
            labels (``credential_types.host_labels``); each names the field,
            never what it holds.
    """
    template = ctype.host_template
    held = fields.get(template.field)
    value = held if held is not None and held.strip() else template.default
    if not value:
        raise IdentityError(
            403, 'no_origin', f'The {ctype.name} connection has no {template.field}, so there is nowhere to send it'
        )
    labels = host_labels(template, value)
    if labels is None:
        raise IdentityError(
            403,
            'bad_origin',
            f"The {ctype.name} connection's {template.field} is not 1 to {template.labels} host name labels",
        )
    return f'https://{labels}.{template.suffix}'


def _origin(ctype: CredentialType, fields: Mapping[str, str]) -> str:
    """
    Where a connection's requests go: its own (``customOrigin``), the type's fixed origin, its region's, its host template's, or the connection's field that holds one.

    Args:
        ctype: The connection's type.
        fields: The connection's plain fields.

    Returns:
        The origin.

    Raises:
        IdentityError: 403 ``no_origin`` when the field is empty or missing,
            ``bad_origin`` when it is not an http(s) URL; each names the field,
            never what it holds. ``bad_region`` for a region the type does
            not offer (:func:`_region_origin`); ``no_origin`` or
            ``bad_origin`` for a host template's field (:func:`_template_origin`).
    """
    if getattr(ctype, 'protocol', None):
        return _login_origin(ctype, fields)
    # A connection's own origin (customOrigin), when it names one, in place of the type's
    if ctype.custom_origin_field:
        held = fields.get(ctype.custom_origin_field)
        if isinstance(held, str) and held.strip():
            origin = check_connection_origin(held.strip())
            if origin is None:
                raise IdentityError(
                    403,
                    'bad_origin',
                    f"The {ctype.name} connection's {ctype.custom_origin_field} is not an http or https URL",
                )
            return origin
    if ctype.regions:
        return _region_origin(ctype, fields)
    if ctype.host_template is not None:
        return _template_origin(ctype, fields)
    if ctype.origin:
        return ctype.origin
    held = fields.get(ctype.origin_field)
    if not held:
        raise IdentityError(
            403, 'no_origin', f'The {ctype.name} connection has no {ctype.origin_field}, so there is nowhere to send it'
        )
    origin = check_connection_origin(held)
    if origin is None:
        raise IdentityError(
            403, 'bad_origin', f"The {ctype.name} connection's {ctype.origin_field} is not an http or https URL"
        )
    return origin


async def grant_for_row(
    ctype: CredentialType,
    row_id: str,
    *,
    control_id: str,
    account: str,
    names: Sequence[str] = (),
    targets: Optional[Sequence[str]] = (),
    asked: Sequence[str] = (),
) -> Optional[Grant]:
    """
    The grant one keyring row gives: the row as it is now, its secret, what it allows of what is asked, its fields.

    The one way a row becomes a grant: the credential call builds it here.

    Args:
        ctype: The row's credential type.
        row_id: The row.
        control_id: The control the grant is for.
        account: The node's id.
        names: The scope names the node declares.
        targets: The targets asked for: the node's; None
            for a per-call node, granted every target its connection lists (:func:`granted_scopes`).
        asked: The scope names the node asks for; none asks for its own.

    Returns:
        The grant; None when no keyring is set, or the row is gone, inactive
        or of another type.

    Raises:
        IdentityError: 503 ``keyring_unavailable`` when the keyring cannot be
            read; 403 ``scope_not_granted``, ``saved_origin`` or
            ``unsupported_credential`` (also a row holding none or two of its
            type's ``oneOf`` groups, named, never quoted).
    """
    provider = ctype.name
    backend = keyring_backend()
    if backend is None:
        return None

    # Step 3: the row as it is now and its secret, on the worker pool (the
    # proxy loop's default executor): a keyring read may block on a
    # database or a file. A failure is logged by its type alone, since a
    # message could quote what the backend was handling
    loop = asyncio.get_running_loop()
    try:
        found = await loop.run_in_executor(None, _current, backend, row_id, provider)
    except Exception as error:
        _log.warning('The keyring could not be read for a %s credential: %s', provider, type(error).__name__)
        raise IdentityError(503, 'keyring_unavailable', 'The keyring could not be read; try again') from None
    if found is None:
        return None
    row, sealed = found

    # Step 4: what the connection allows now, intersected with what was asked for
    granted, granted_targets = granted_scopes(ctype, row.scopes, names, targets, asked)

    # Step 5: a row saved with its own origin before the types existed
    # (R198): refused where its type's origin is fixed and another (unless
    # the connection names its own, customOrigin, which wins in _origin), read
    # into its type's origin field where that is empty, mapped to a region
    # or a host template's labels where it is one of them (ai.egress.origins)
    problem = origin_problem(row, ctype)
    if problem is not None:
        raise IdentityError(403, 'saved_origin', problem)

    # Step 6: its fields, secret and plain, as placements name them. No
    # refusal quotes the text or any member of it
    secrets = secret_fields(sealed)
    if secrets is None:
        raise IdentityError(
            403, 'unsupported_credential', f'The {provider} credential is not stored as the proxy reads it'
        )
    # Each single-line secret without the whitespace around it (R376), as a
    # save makes it now: a row saved before, its key pasted with a trailing
    # newline, is placed as its node placed it, with no migration; so is
    # each plain value the type writes into a header or a URL (_row_fields)
    secrets = trimmed_secrets(ctype, secrets)
    fields = _row_fields(row, ctype)

    # Step 7: what was checked as the row was saved, again on the row as it is: exactly one of
    # its type's oneOf groups (a row saved before the rule, or written past the server, is refused here)
    values = {**fields, **secrets}
    groups = one_of_problem(ctype, held_fields(values))
    if groups is not None:
        raise IdentityError(403, 'unsupported_credential', groups)

    return Grant(
        control_id,
        account,
        provider,
        _origin(ctype, fields),
        secrets,
        granted,
        fields,
        granted_targets,
        row_id=row_id,
        whole_list=targets is None,
    )


def routed_origin(row: AccountRef, ctype: CredentialType) -> Optional[str]:
    """
    Where the proxy sends a row's requests, as :func:`grant_for_row` decides it, or None when it would refuse the row.

    The row's fields as its type reads them (a saved origin read into an
    empty origin field, :func:`~ai.egress.origins.effective_fields`), then
    the type's own choice among them (a connection's ``customOrigin``, a
    region, a host template, a fixed origin, the origin field).

    Args:
        row: The keyring row (its non-secret fields and saved origin).
        ctype: Its credential type.

    Returns:
        The origin, or None when the proxy would refuse the row's origin
        (``saved_origin``, ``no_origin``, ``bad_origin``, ``bad_region``).
    """
    if origin_problem(row, ctype) is not None:
        return None
    try:
        return _origin(ctype, _row_fields(row, ctype))
    except IdentityError:
        return None


#: What a login origin's host may not hold: a scheme, a path, a query, a user part, a backslash, a
#: bracket, or anything outside printable ASCII (a space, a control, or a character such as a
#: fullwidth colon that the URL parser refuses); checked on the bare host, after an IPv6 literal's
#: own brackets are taken off
_BAD_HOST = re.compile(r'[/?#@\\\[\]]|[^\x21-\x7e]|^$')


def _login_origin(ctype: CredentialType, fields: Mapping[str, str]) -> str:
    """
    Where a login connection logs in: ``<protocol>://<host>:<port>`` from its host and port.

    The login lane's branch of :func:`_origin`: a login type's origin is an
    object of two values, each a field of the connection or a literal. A
    postgres connection's host may list several, comma-separated, each with
    its own ``:port`` or the port field's (libpq's host list, R121 item 10):
    the origin then names every host in order,
    ``postgres://db1:5432,db2:5433``, which grants, approvals and usage
    carry as they are. An approval keys on the connection and its scopes,
    never its hosts: the connection's owner edits them freely, one or many.

    Args:
        ctype: The connection's login type.
        fields: The connection's plain fields.

    Returns:
        The origin, each IPv6 host in brackets.

    Raises:
        IdentityError: 403 ``no_origin`` when the host or port is empty or
            missing, ``bad_origin`` when a host is no host name or address,
            a port is not 1 to 65535, a mysql or mariadb host holds several,
            or a list names more than :data:`MAX_LOGIN_HOSTS`; each names
            the field, never what it holds.
    """
    # Step 1: the two values, each rendered from the connection's fields
    where = ctype.login_origin
    try:
        host = where.host.render(fields.get).strip() if where is not None else ''
        port_text = where.port.render(fields.get).strip() if where is not None else ''
    except FieldMissing:
        host = port_text = ''
    if not host or not port_text:
        raise IdentityError(
            403, 'no_origin', f'The {ctype.name} connection has no host and port, so there is nowhere to log in'
        )

    # Step 2: the port field, a whole number in range (a number field may come
    # back as 5432.0, a JSON number read as a float: whole ones only), read as
    # a key guard compares it (login_port)
    not_address = IdentityError(403, 'bad_origin', f"The {ctype.name} connection's host and port are not an address")
    port = login_port(port_text)
    if not port:
        raise not_address

    # Step 3: the host, or a postgres connection's host list (as libpq reads
    # one): up to MAX_LOGIN_HOSTS, each with its own :port or the port field's
    items = [item.strip() for item in host.split(',')]
    if len(items) > 1 and ctype.protocol != 'postgres':
        raise IdentityError(
            403, 'bad_origin', f"The {ctype.name} connection's host holds several: a host list is PostgreSQL's only"
        )
    if len(items) > MAX_LOGIN_HOSTS:
        raise IdentityError(
            403, 'bad_origin', f"The {ctype.name} connection's host lists more than {MAX_LOGIN_HOSTS} hosts"
        )
    addresses = []
    for item in items:
        address = _login_address(item, port)
        if address is None:
            raise not_address
        addresses.append(address)
    return f'{ctype.protocol}://{",".join(addresses)}'


#: The most hosts a postgres connection's host list may name
MAX_LOGIN_HOSTS = 8


def _login_address(item: str, default_port: int) -> Optional[str]:
    """
    One host of a login connection as ``<host>:<port>``, an IPv6 host in brackets.

    Read as written: ``[v6]`` or ``[v6]:port``, ``host:port``, a bare IPv6
    literal (two colons or more, no port), or a host name or IPv4 address.

    Args:
        item: One host, trimmed.
        default_port: The port field's, for a host that names none.

    Returns:
        The address; None when it is no host name or address, or its port is not one.
    """
    port_text = ''
    if item.startswith('['):
        close = item.find(']')
        if close < 0:
            return None
        bare, rest = item[1:close], item[close + 1 :]
        if rest:
            if not rest.startswith(':'):
                return None
            port_text = rest[1:]
        ipv6 = True
    elif item.count(':') == 1:
        bare, port_text = item.split(':')
        ipv6 = False
    else:
        bare, ipv6 = item, ':' in item
    port = login_port(port_text) if port_text else default_port
    if not bare or not port or _BAD_HOST.search(bare):
        return None
    if ipv6:
        try:
            ipaddress.IPv6Address(bare)
        except ValueError:
            return None
        bare = f'[{bare}]'
    return f'{bare}:{port}'


def _digest(token: str) -> bytes:
    """
    The form a token is kept and looked up in.

    Args:
        token: The engine's per-launch token.

    Returns:
        Its SHA-256 digest.
    """
    return hashlib.sha256(token.encode('utf-8')).digest()


def _is_loopback(peer: Optional[str]) -> bool:
    """
    Whether a connection comes from this machine.

    Args:
        peer: The connection's address, or None when the listener could not tell.

    Returns:
        True for a loopback address, IPv4, IPv6 or IPv4-mapped IPv6.
    """
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(address, 'ipv4_mapped', None)
    return (mapped or address).is_loopback


class TaskIdentity(Identity):
    """The engines this server launched, each by its per-launch token: what the database doors' listener asks."""

    def __init__(self) -> None:
        """Hold no engine yet."""
        # Written from the server's thread, read on the listener's loop. The two
        # maps keep one live token per engine: digest -> engine, engine -> digest
        self._lock = threading.Lock()
        self._engine_of: Dict[bytes, str] = {}
        self._digest_of: Dict[str, bytes] = {}

    # ==== Engine tokens ===============================================================

    def register(self, engine_id: str, token: str) -> bool:
        """
        Make a token the engine's one live proof, replacing any earlier one.

        Args:
            engine_id: The engine's id.
            token: The token just minted for it.

        Returns:
            True when an earlier token was replaced.
        """
        digest = _digest(token)
        with self._lock:
            old = self._digest_of.pop(engine_id, None)
            if old is not None:
                self._engine_of.pop(old, None)
            self._engine_of[digest] = engine_id
            self._digest_of[engine_id] = digest
        return old is not None

    def revoke(self, engine_id: str) -> None:
        """
        Drop an engine's token; an engine with none is left as it is.

        Args:
            engine_id: The engine's id.
        """
        with self._lock:
            digest = self._digest_of.pop(engine_id, None)
            if digest is not None:
                self._engine_of.pop(digest, None)

    # ==== Identity ====================================================================

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        Recognise the calling engine by its token, from this machine only.

        Args:
            token: The engine's per-launch token, or None.
            peer: The connection's address.

        Returns:
            The engine.

        Raises:
            IdentityError: 401 when the connection is not from this machine, or
                the token is missing or not one this server issued.
        """
        # Step 1: under spawn every engine runs on this machine; a connection
        # from elsewhere is not one of ours, whatever it presents
        if not _is_loopback(peer):
            raise IdentityError(401, 'unknown_engine', 'The request does not come from this machine')

        # Step 2: the token, looked up by its digest. The dictionary compares
        # digests, never the token, and a caller cannot steer a digest's bytes,
        # so the lookup's timing tells it nothing about any token
        if not token:
            raise IdentityError(401, 'unknown_engine', 'The request carries no engine token')
        with self._lock:
            engine_id = self._engine_of.get(_digest(token))
        if engine_id is None:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef(engine_id)
