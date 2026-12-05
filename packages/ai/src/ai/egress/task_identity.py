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
The server's answers to the proxy's two questions (egress proxy plan §3).

:class:`TaskIdentity` is the real :class:`~ai.egress.identity.Identity` the
server's egress service runs, behind a ``CachedIdentity``:

- **Which engine is calling?** The engine's per-launch token, minted by the
  server at launch and written into the engine's task file. Only the token's
  SHA-256 digest is kept here, mapped to the engine's id, so nothing in the
  server's memory can be replayed as a token. Under spawn (the only runtime
  wired so far) every engine is a subprocess on the server's own machine, so a
  connection from any other address is refused whatever it presents.
- **What may its label reach?** The engine must hold the label's control right
  now (the server answers that through ``holds``), the request's binding must
  be an open request of that control on that engine (``binding``, R396: one
  engine may hold several controls, and node code serving one of them must not
  spend another's credential), and the account store must
  open the label's account of that type to that control. The store is
  :class:`KeyringAccountStore`: the label's account part is a node id, and the
  credential is the keyring row the control resolved for that node when it
  started (plan §4). With no keyring registered every label is refused. The
  grant holds only the scopes the node asked for that its connection allows
  (:func:`granted_scopes`).

The binding (R396). A request names the binding it is made for; the server
names the control that binding works for on the calling engine, and it must
be the label's. A node global's beginGlobal, and what it starts, names the
request that triggered it (the engine's data connection, ``trace_binding``);
the C++ engine makes a binding current on the thread where it dispatches the
binding's call (``Binder::callMethods``), and its S3 and Azure blob signers
and CONNECT tunnel name it.

A request's binding part is in one of three states
(``EngineRef.binding`` and ``EngineRef.hooked``, read by
``label.parse_binding`` on every lane):

- **A binding.** Checked, always: it must be a live request of the label's
  control on the calling engine. One that is not (another holder's, or one
  that ended on a shared engine) is refused 403 ``not_bound``. This is the
  one refusal the binding makes by default.
- **The explicit none** (``label.NO_BINDING``, ``-``, state
  :data:`STATE_NONE`). Every hook of the gateway (``self.server.http`` /
  ``async_http``, ``db_engine``, ``db_connect``, the gRPC hooks, the C++
  signers and tunnel, botocore once the gateway is installed) always names a
  binding part, this one when no request is current: hooked engine-level work,
  or a library's own thread the request's context does not reach.
- **No binding part at all** (state :data:`STATE_UNHOOKED`). The request was
  made without the hooks: node code (a customer's custom node) that built its
  own client from ``db_url()`` or handed ``Credential.headers()`` to an SDK
  as static headers.

The default policy (Status's widened ruling, 2026-12-04). The explicit none
and no part are both served on the hold alone, on any engine, shared
included: a library's background thread is a legitimate carrier that cannot
name a binding, and nobody can enumerate them all. On a private engine one
control holds, either is that control's engine-level work and is served as
such, uncounted. Anywhere else each is counted by ``(state, carrier,
engine)`` (:func:`unbound_accepted`) with one debug line naming only those
three, so the residual can be watched per type and per engine.

Two switches, both off by default (Rod's decisions, item 59: security
weighed against breaking a customer's custom node), turn the refusals on, on
an engine where engine-level work speaks for no one control (shared, or held
by more than one control): :data:`NONE_REFUSED` refuses the explicit none
(the strict rule R396 first shipped, 403 ``no_binding``) and
:data:`UNHOOKED_REFUSED` refuses no part (403 ``no_binding``, with words
naming the fix). A carrier in :data:`UNBOUND_CARRIERS` is served even with
them on. The marker is what keeps the two states apart, for the counters and
the switches.

Every ``no_binding`` and ``not_bound`` refusal is counted by ``(code,
carrier, engine)`` (:func:`binding_refusals`) with a debug line naming no
account, control or binding, so the gate and production can assert zero.

The trade-off. With the exemptions (the explicit none, the unhooked lane,
the signing lane ``identity.SIGNING_CARRIER``) R396 stops accidental and
cooperative misuse; node code that omits the binding part reaches the
hold-only path, so hostile code in the engine process is R304's to stop
(process isolation), not R396's.

What the binding does not close:

- A hostile node can read another live binding's ``correlationId`` inside its
  own engine process (every open pipe's caller is in that process's memory)
  and name it while that request is open on the engine. The binding narrows a
  stolen use to "while the other holder's request is open on this engine", the
  bar the R7 doors set; closing it is process isolation per holder, R304
  (Rod's).
- Some long-lived sessions are checked when they open, not at every use: a
  login lane session at its login, a handshake type's WebSocket at its
  handshake, a gRPC stream at its first headers. A frame type's WebSocket is
  stricter: every frame that carries a label asks for its grant afresh, so
  each is checked against the handshake's binding part (a binding that has
  ended by then is refused ``not_bound`` on a shared engine), and against the
  hold as it is then. What bounds them today: the login lane has no idle
  timeout for a session once it is proven; it ends when the driver closes it,
  or is cut by the control's release or an account change
  (``LoginLane.close_control``), the engine's exit (``close_engine``, as its
  token is revoked) or a keyring row change (``close_row``). A WebSocket ends
  with either side or the same cuts (``SocketCuts``). A gRPC stream ends with
  its call; its connection closes after ``grpc_relay.IDLE_TIMEOUT`` (300 s)
  with nothing read, and the same cuts reset its streams. Every one of them
  ends with the engine's exit.

Nothing here imports the task or database modules: the server hands in
``holds``, ``binding`` and the control's credentials, so the package stays standalone.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import re
import threading
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

from .credential_types import (
    REGION_FIELD,
    CredentialType,
    CredentialTypes,
    FieldMissing,
    allowed_scopes,
    basic_auth_problem,
    check_connection_origin,
    credential_types,
    held_fields,
    host_labels,
    one_of_problem,
    trimmed_placed_fields,
    trimmed_secrets,
)
from .identity import SIGNING_CARRIER, EngineRef, Grant, Identity, IdentityError, ticket
from .keyring import AccountRef, KeyringBackend, keyring_backend, secret_fields
from .label import Label
from .origins import effective_fields, origin_problem
from .rules import scopes_admit

_log = logging.getLogger(__name__)

#: How many times a lookup reads a row and its secret before giving up on a
#: row that keeps changing under it. One update during a read costs one more
#: read; one during every read is an edit in a loop, answered "try again".
_READS = 3

#: ``(engine_id, control_id) -> whether that engine holds that control now``.
Holds = Callable[[str, str], bool]

#: ``(engine_id, binding) -> the id of the control that binding works for on
#: that engine now`` (``=control/<hex>``), or None when the server can name
#: none (R396). ``binding`` is the request's ``correlationId``; ``''`` is
#: engine-level work, which the server names a control for only where one
#: control holds a private engine (``TaskEngine.binding_control_key``).
BindingOf = Callable[[str, str], Optional[str]]

#: The refusal of a hooked request that names the explicit none (``label.NO_BINDING``)
#: on an engine whose engine-level work speaks for no one control, while :data:`NONE_REFUSED` is on (R396).
NO_BINDING_REFUSAL = (
    'The request names no binding (no request was current where it was made), and on an engine that more than '
    'one control holds (or a shared engine) work outside a request speaks for none of them: a label is used only '
    'inside a request of its own control'
)

#: The refusal of a request whose binding is not one of the label's control on the calling engine (R396).
NOT_BOUND_REFUSAL = (
    "The request's binding is not an open request of the control its label names on the calling engine: "
    "a label is used only inside a request of its own control, never another holder's"
)

#: The refusal of an unhooked request while :data:`UNHOOKED_REFUSED` is on (R396).
UNHOOKED_REFUSAL = (
    'The request names no binding part (no x-rr-binding header, or no /<binding> in the login user), so it was '
    "not made through the gateway's hooked clients, and on an engine that more than one control holds (or a shared "
    'engine) such a request speaks for none of them. Build the client with the hooked clients, which name the '
    'binding of each request: self.server.http or self.server.async_http for HTTP, self.server.db_engine or '
    'self.server.db_connect for a database, not db_url() or credential().headers()'
)

#: The state of a request that names the explicit none (``label.NO_BINDING``): hooked, no request current.
STATE_NONE = 'none'

#: The state of a request that names no binding part at all: made without the hooks.
STATE_UNHOOKED = 'unhooked'

#: Whether a hooked request naming the explicit none is refused (403
#: ``no_binding``) on an engine where engine-level work speaks for no one
#: control: a shared engine, or one more than one control holds. The strict
#: rule R396 first shipped. Off: Rod's decisions, item 59, weighs security
#: against breaking a customer's node, and a library's background thread is a
#: legitimate carrier that cannot name a binding (nobody can enumerate them
#: all); such a request is served on its hold alone and counted
#: (:func:`unbound_accepted`). Hosted may turn it on once the counters show
#: nobody needs it. A carrier in :data:`UNBOUND_CARRIERS` is served either way.
NONE_REFUSED = False

#: Whether an unhooked request (one that names no binding part at all) is
#: refused (403 ``no_binding``, :data:`UNHOOKED_REFUSAL`) on an engine where
#: engine-level work speaks for no one control: a shared engine, or one more
#: than one control holds. Off: Rod's decisions, item 59, weighs security
#: against breaking a customer's custom node, which may build its own client
#: from ``db_url()`` or ``Credential.headers()`` and worked before R396; such
#: a request is served on its hold alone and counted. Hosted may turn it on
#: once the counters (:func:`unbound_accepted`) show nobody uses the unhooked
#: lanes. A carrier in :data:`UNBOUND_CARRIERS` is served either way, and on a
#: private engine one control holds an unhooked request is served as
#: engine-level work is.
UNHOOKED_REFUSED = False

#: The carriers that cannot name a binding (R396), by credential type, or by
#: lane for one that names none (``identity.CONNECT_CARRIER``), with why. With
#: both switches off (:data:`NONE_REFUSED`, :data:`UNHOOKED_REFUSED`) this
#: table changes nothing: every request that names no binding is served on
#: its hold alone. It is the list of carriers that stay served, and counted,
#: even when a switch is on. A request that names a binding is checked
#: whatever its carrier. Since R396 step 2, pymilvus names its binding per
#: call (piece i), a node global's beginGlobal names the request that
#: triggered it (piece ii), and the C++ S3 and Azure blob signers and CONNECT
#: tunnel read the binding the engine makes current where it dispatches a
#: binding's call (piece iii), so none of them is here.
UNBOUND_CARRIERS: Dict[str, str] = {
    SIGNING_CARRIER: (
        "A signing SDK carries the engine's token as its session token. botocore names its binding part through "
        'the engine-wide hook the node gateway installs (R401, aws_sdk.install_botocore_binding_hook), so its '
        'requests are hooked; the entry stays for a botocore session built before the gateway is installed and '
        "for other signing SDKs, which name none, and for botocore's work on a thread no request reaches "
        "(s3transfer's pool names the explicit none), and leaves when its counts show nobody uses it"
    ),
}

# How many requests that named no binding were served on their hold alone,
# and how many binding refusals were made (R396), since the process started;
# read with unbound_accepted() and binding_refusals()
_counts_lock = threading.Lock()
_unbound_accepted: Dict[Tuple[str, str, str], int] = {}
_binding_refusals: Dict[Tuple[str, str, str], int] = {}


def unbound_accepted() -> Dict[Tuple[str, str, str], int]:
    """
    How many requests that named no binding were served on their hold alone, by state, carrier and engine (R396).

    Each is a request on an engine where engine-level work speaks for no one
    control (shared, or held by more than one control) that names the
    explicit none (:data:`STATE_NONE`) or no binding part
    (:data:`STATE_UNHOOKED`). The residual, per type and per engine, that
    tells whether a switch (:data:`NONE_REFUSED`, :data:`UNHOOKED_REFUSED`)
    can be turned on.

    Returns:
        A copy of the counts, keyed ``(state, carrier, engine_id)``.
    """
    with _counts_lock:
        return dict(_unbound_accepted)


def binding_refusals() -> Dict[Tuple[str, str, str], int]:
    """
    How many requests the binding refused, by code, carrier and engine (R396).

    Each is a 403 ``not_bound`` (a binding that is not a live request of the
    label's control) or ``no_binding`` (a switch on). The gate and production
    can assert it stays empty.

    Returns:
        A copy of the counts, keyed ``(code, carrier, engine_id)``.
    """
    with _counts_lock:
        return dict(_binding_refusals)


#: The engine key an ended launch's counts are rolled up under (:func:`_roll_up`).
ENDED_ENGINES = 'ended'


def _roll_up(engine_id: str) -> None:
    """
    Fold an ended launch's counts into :data:`ENDED_ENGINES`, so the tables hold live engines only (R396).

    Called when the engine's token is revoked (:meth:`TaskIdentity.revoke`,
    the launch's end). The totals by state, carrier and code are kept, so a
    gate reading them after its engines ended still sees every one; only the
    per-engine split of an ended launch is given up. A request already past
    the token check when it was revoked may still count under the engine;
    the next revoke of it (none) leaves that one entry.

    Args:
        engine_id: The ended launch.
    """
    if engine_id == ENDED_ENGINES:
        return
    with _counts_lock:
        for table in (_unbound_accepted, _binding_refusals):
            for key in [key for key in table if key[2] == engine_id]:
                rolled = (key[0], key[1], ENDED_ENGINES)
                table[rolled] = table.get(rolled, 0) + table.pop(key)


def _count_unbound(state: str, carrier: str, engine_id: str) -> None:
    """
    Count one request served on its hold alone, with one debug line naming its state, carrier and engine.

    Args:
        state: :data:`STATE_NONE` or :data:`STATE_UNHOOKED`.
        carrier: The request's credential type, or its lane.
        engine_id: The calling engine launch.
    """
    key = (state, carrier, engine_id)
    with _counts_lock:
        count = _unbound_accepted.get(key, 0) + 1
        _unbound_accepted[key] = count
    # The state, the carrier and the engine only: never the label's account or control, a binding or a key
    _log.debug(
        'R396: a request (%s) of %s from engine %s served on its hold alone (%d so far)',
        state,
        carrier,
        engine_id,
        count,
    )


def _refuse(code: str, message: str, engine: EngineRef, count: bool) -> IdentityError:
    """
    The binding's refusal of one request, counted (when ``count``) with one debug line naming its code, carrier and engine.

    Args:
        code: ``not_bound`` or ``no_binding``.
        message: The refusal's sentence.
        engine: The calling engine, with its request's carrier.
        count: Count it: false on the grant's second check, after admits counted it.

    Returns:
        The error to raise.
    """
    if count:
        key = (code, engine.carrier, engine.engine_id)
        with _counts_lock:
            total = _binding_refusals.get(key, 0) + 1
            _binding_refusals[key] = total
        # The code, the carrier and the engine only: never the label's account or control, a binding or a key
        _log.debug(
            'R396: a request (%s) of %s from engine %s refused %s (%d so far)',
            'bound' if engine.binding else (STATE_NONE if engine.hooked else STATE_UNHOOKED),
            engine.carrier,
            engine.engine_id,
            code,
            total,
        )
    return IdentityError(403, code, message)


#: ``(control_id, node_id) -> (the row, the node's scope names, the node's
#: targets)`` the live control resolved for that node, or None when the
#: control is gone or the node has none. The names travel in the label; the
#: targets (collections read from its config) never do.
CredentialOf = Callable[[str, str], Optional[Tuple[AccountRef, Tuple[str, ...], Optional[Tuple[str, ...]]]]]


class AccountStore(Protocol):
    """Where the proxy finds the account a label names: the keyring (plan §4; :class:`KeyringAccountStore`)."""

    async def lookup(self, control_id: str, account: str, provider: str, scopes: Sequence[str] = ()) -> Optional[Grant]:
        """
        The grant for one account of one type, as one control resolves it.

        Args:
            control_id: The control the label names (``=control/<hex>``).
            account: The label's account part: the id of the node whose
                credential it names.
            provider: The credential type named in the request's path.
            scopes: The scope names the label asks for; none asks for the node's own.

        Returns:
            The grant, with the connection's fields, ``control_id`` the
            one asked for (the cache drops a control's grants by it) and
            ``row_id`` the keyring row it was read from (the cache drops a
            row's grants by it), or None when the control has no such account.

        Raises:
            IdentityError: 403 ``scope_not_granted`` when the label asks for
                more than the node declares or the connection allows.
        """
        ...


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
        asked: The scope names the label asks for; none asks for the node's own.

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
    # A URL that names no port goes to the type's own for its scheme
    # (defaultPort: Qdrant's 6333, Milvus's 19530 for http), else its scheme's.
    # A connection's customOrigin above wins over all of this; no type that
    # takes a defaultPort ("$url") takes one today
    if ctype.default_port:
        origin = with_default_port(origin, ctype)
    return origin


def with_default_port(origin: str, ctype: CredentialType) -> str:
    """
    An origin with the type's port for its scheme written in when it names none; one that names a port is kept.

    Args:
        origin: A checked connection origin (``check_connection_origin``): ``http(s)://host[:port][/base path]``.
        ctype: The connection's type (``defaultPort``).

    Returns:
        The origin, its scheme, host (an IPv6 address in brackets) and base
        path unchanged; as it is when it names a port, or the type sets none
        for its scheme.
    """
    parts = urlsplit(origin)
    port = ctype.default_port_for(parts.scheme)
    if parts.port is not None or port is None:
        return origin
    # The netloc as written: an IPv6 address keeps its brackets ([::1]), and a
    # checked origin holds no user information, so the port follows it directly.
    # An empty port (host:, which urlsplit reads as no port) loses its colon
    # first, so the default never makes host::6333
    netloc = parts.netloc[:-1] if parts.netloc.endswith(':') else parts.netloc
    return urlunsplit((parts.scheme, f'{netloc}:{port}', parts.path, parts.query, parts.fragment))


class KeyringAccountStore:
    """
    The real account store: a label's node, through the live control, to its keyring row and secret.

    A label names ``<control>~<node id>~<scopes>``. The control resolved one
    keyring row per node that has a credential when it started
    (``TaskControl.credentials``), with the node's scope names and targets;
    this store reads that entry through ``credential_of`` and decrypts the
    row's secret on the proxy's worker pool, never on its loop. It reads the
    registered keyring at every lookup, so a backend registered after the
    server started is the one used, and with none registered every label is
    refused.
    """

    def __init__(self, credential_of: CredentialOf, *, types: Optional[CredentialTypes] = None) -> None:
        """
        Args:
            credential_of: The live control's entry for a node. It runs on the
                proxy's loop, so it must not block and must be safe to call
                from the proxy's thread.
            types: The credential types; the engine's when None.
        """
        self._credential_of = credential_of
        self._types = types if types is not None else credential_types()

    async def lookup(self, control_id: str, account: str, provider: str, scopes: Sequence[str] = ()) -> Optional[Grant]:
        """
        The grant for one node's credential, as its control resolved it.

        Args:
            control_id: The control the label names (``=control/<hex>``).
            account: The label's account part: the node's id.
            provider: The credential type the request's path names.
            scopes: The scope names the label asks for; none asks for the node's own.

        Returns:
            The grant, or None when the control is gone, the node has no
            credential, the row is of another type, gone or inactive, the
            type is not one the proxy serves, or no keyring is registered.

        Raises:
            IdentityError: 503 ``keyring_unavailable`` when the keyring failed
                to answer, or the row changed during every read of it: not a
                refusal, so the engine may try again; 403
                ``scope_not_granted`` beyond what the node declares or the
                connection allows (:func:`granted_scopes`); 403
                ``unsupported_credential`` for a secret not in the keyring's
                form; 403 ``no_origin`` or ``bad_origin`` for a connection
                whose own origin (or host template's field) cannot be used;
                403 ``bad_region`` for a region its type does not offer;
                403 ``saved_origin`` for a
                row saved with an origin of its own that its type's fixed
                origin is not (:func:`~ai.egress.origins.origin_problem`).
        """
        # Step 1: the control's entry for that node, read where the server keeps it
        entry = self._credential_of(control_id, account)
        if entry is None:
            return None
        ref, names, targets = entry

        # Step 2: a key goes only to the type it is, and only to a type the
        # proxy serves; the label asks only for what the node declares. All
        # refused before anything is decrypted
        ctype = self._types.get(provider)
        if ref.provider != provider or ctype is None:
            return None
        _declared(scopes, names)

        # Steps 3 to 6: the row now, its secret, what it grants and its fields
        return await grant_for_row(
            ctype, ref.row_id, control_id=control_id, account=account, names=names, targets=targets, asked=scopes
        )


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

    The one way a row becomes a grant: a control's request (:meth:`TaskIdentity.lookup`)
    and a connection's Test (R344 group 4b, ``connection_test``) both build it
    here, so a Test's request is placed and signed exactly as a run's is.

    Args:
        ctype: The row's credential type, as the proxy serves it.
        row_id: The row.
        control_id: The control the grant is for (the label's; a Test's own marker).
        account: The label's account part (the node's id; a Test's own marker).
        names: The scope names the node declares; none for a Test.
        targets: The targets asked for: the node's, or the ones a Test is run for; None
            for a per-call node, granted every target its connection lists (:func:`granted_scopes`).
        asked: The scope names the label asks for; none asks for the node's own.

    Returns:
        The grant; None when no keyring is set, or the row is gone, inactive
        or of another type.

    Raises:
        IdentityError: 503 ``keyring_unavailable`` when the keyring cannot be
            read; 403 ``scope_not_granted``, ``saved_origin`` or
            ``unsupported_credential`` (as :meth:`TaskIdentity.lookup` names
            them; also a row holding none or two of its type's ``oneOf``
            groups, or a Basic user holding ``:``, each named, never quoted).
    """
    provider = ctype.name
    backend = keyring_backend()
    if backend is None:
        return None

    # The read's ticket, before the row is read: a row withdrawn while the
    # read is under way is then seen as forgotten after this grant, as for a
    # CachedIdentity lookup, so no token minted from its old secret is kept
    # (a Test's grant comes here directly; CodeRabbit on #3705)
    read = ticket()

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
    # its type's oneOf groups, and a Basic user and password that can be written (a row saved
    # before the rule, or written past the server, is refused here, never sent half)
    values = {**fields, **secrets}
    unwritable = basic_auth_problem(ctype, values)
    if unwritable is not None:
        raise IdentityError(403, 'unsupported_credential', unwritable[1])
    groups = one_of_problem(ctype, held_fields(values))
    if groups is not None:
        raise IdentityError(403, 'unsupported_credential', groups)

    # The row's id rides with the grant, so the row's deletion or change
    # finds what the proxy kept from it (CachedIdentity.forget_row)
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
        read=read,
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
    # back as 5432.0, a JSON number read as a float: whole ones only)
    not_address = IdentityError(403, 'bad_origin', f"The {ctype.name} connection's host and port are not an address")
    port = _whole_port(port_text)
    if port is None:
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


def _whole_port(text: str) -> Optional[int]:
    """
    A port written as text: a whole number from 1 to 65535 (``5432`` or ``5432.0``).

    Args:
        text: The text.

    Returns:
        The port; None for anything else.
    """
    try:
        port = int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        if not number.is_integer():
            return None
        port = int(number)
    return port if 1 <= port <= 65535 else None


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
    port = _whole_port(port_text) if port_text else default_port
    if not bare or port is None or _BAD_HOST.search(bare):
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
    """The real answers: engines by their per-launch token, labels by ``holds``, ``binding`` and the account store."""

    def __init__(
        self, *, holds: Holds, binding: Optional[BindingOf] = None, accounts: Optional[AccountStore] = None
    ) -> None:
        """
        Args:
            holds: Whether an engine holds a control now. It runs on the
                proxy's loop for every request with a label, so it must not
                block and must be safe to call from the proxy's thread.
            binding: The control a binding of an engine works for (R396), on
                the proxy's loop for every request with a label, under the
                same rules as ``holds``. The server always passes it; None
                checks no binding (a proxy whose engines each serve one
                control: the package's own tests).
            accounts: The account store, or None until the keyring exists.
        """
        self._holds = holds
        self._binding = binding
        self._accounts = accounts

        # Written from the server's thread, read on the proxy's loop. The two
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
            True when an earlier token was replaced (the caller must then drop
            the cache's recognition of it).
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
        Drop an engine's token; an engine with none is left as it is. Its binding counts roll up (:func:`_roll_up`).

        Args:
            engine_id: The engine's id.
        """
        with self._lock:
            digest = self._digest_of.pop(engine_id, None)
            if digest is not None:
                self._engine_of.pop(digest, None)
        _roll_up(engine_id)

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

    async def engine_matching(self, peer: Optional[str], check: Callable[[bytes], bool]) -> EngineRef:
        """
        Recognise the calling engine by a check of its stored digest, from this machine only.

        The login lane's MySQL proof: a ``caching_sha2_password`` scramble is
        made from SHA-256 of the password, which is exactly the digest kept
        here, so each engine's digest can be tested without the token. The
        digests are copied under the lock and tested outside it, so a login
        never stalls an engine's registration.

        Args:
            peer: The connection's address.
            check: Takes an engine's digest; True when the login was made from
                it. It must compare in constant time.

        Returns:
            The one engine whose digest passes.

        Raises:
            IdentityError: 401 when the connection is not from this machine, or
                no engine's digest passes, or more than one does.
        """
        # Step 1: under spawn every engine runs on this machine
        if not _is_loopback(peer):
            raise IdentityError(401, 'unknown_engine', 'The request does not come from this machine')

        # Step 2: a snapshot of the live digests, tested outside the lock
        with self._lock:
            live = list(self._digest_of.items())
        matched = [engine_id for engine_id, digest in live if check(digest)]

        # Step 3: exactly one: two digests passing one check would be a broken check
        if len(matched) != 1:
            raise IdentityError(401, 'unknown_engine', 'The login does not come from an engine of this server')
        return EngineRef(matched[0])

    async def admits(self, engine: EngineRef, label: Label) -> None:
        """
        Check that the engine holds the label's control now, inside a request of that control, with no account asked for.

        The CONNECT lane asks this for every labelled request, ``grant`` asks
        it first, and ``CachedIdentity`` asks it before every grant, a cached
        one included.

        The binding (R396): one engine may hold several controls (a shared
        engine on a published rung, a private one an owner's several controls
        share), and node code runs for one of them at a time, so holding the
        label's control is not enough. The request names the binding it is
        made for (``engine.binding``, the server-minted ``correlationId``),
        and the server names the control that binding works for on that
        engine: it must be the label's. No binding (``''``, engine-level
        work: a listener's own loop, a scan, a node global being built), and
        a binding not open there (ended, or never minted there), name the
        engine's one holder where one control holds a private engine, and no
        control anywhere else. A named binding that names no control there, or
        another's, is refused ``not_bound``. A request that names no binding
        there (the explicit none, or no binding part: ``engine.hooked``) is
        served on the hold alone and counted (:func:`unbound_accepted`),
        unless its state's switch (:data:`NONE_REFUSED`,
        :data:`UNHOOKED_REFUSED`) is on and its carrier is not in
        :data:`UNBOUND_CARRIERS`.

        Args:
            engine: The calling engine, with the binding its request names.
            label: The label the request carries.

        Raises:
            IdentityError: 403 ``not_held`` when the engine does not hold the
                label's control; 403 ``not_bound`` when the binding is not an
                open request of the label's control on that engine; 403
                ``no_binding`` only while a switch is on, for a request of
                that switch's state whose carrier is not exempt, on an engine
                whose work outside a request speaks for no one control.
        """
        # Counted unless the request is counted elsewhere: a request served on its hold
        # (EngineRef.counted) and a refusal (EngineRef.refusals_counted) apart
        self._admit(engine, label, count=engine.counted, count_refusal=engine.refusals_counted)

    def _admit(self, engine: EngineRef, label: Label, *, count: bool, count_refusal: Optional[bool] = None) -> None:
        """
        :meth:`admits`' checks; ``count`` and ``count_refusal`` say whether what it serves on the hold alone, or refuses, is counted.

        ``CachedIdentity`` asks :meth:`admits` before every grant, so a
        request is counted there once (served or refused); :meth:`grant`
        checks again on a cache miss without counting it twice. A waiter
        asking afresh (``EngineRef.recheck``) is not counted again when
        served on its hold, but a refusal then is a new one and counted.

        Args:
            engine: The calling engine, with the binding its request names and its carrier.
            label: The label the request carries.
            count: Count a request served on its hold alone.
            count_refusal: Count a binding refusal; ``count``'s value when None.

        Raises:
            IdentityError: As :meth:`admits` raises it.
        """
        refusal_counted = count if count_refusal is None else count_refusal

        # Step 1: the engine holds the label's control now
        if not self._holds(engine.engine_id, label.control_id):
            raise IdentityError(403, 'not_held', 'The calling engine does not hold the control its label names')

        # Step 2: the request is the label's control's own (R396), from the
        # server's record of the engine's bindings, never from the engine
        if self._binding is None:
            return
        if self._binding(engine.engine_id, engine.binding) == label.control_id:
            return
        if engine.binding:
            raise _refuse('not_bound', NOT_BOUND_REFUSAL, engine, refusal_counted)

        # Step 3: no binding, where engine-level work speaks for no one
        # control: the explicit none (a hook outside any request, a library's
        # own thread) or no binding part (node code that built its client
        # without the hooks). Served on the hold alone (step 1) and counted by
        # state, carrier and engine, unless the state's switch refuses it and
        # the carrier is not exempt. The switches are read here, as each
        # request is checked, so each is the module's value now
        if engine.hooked:
            state, refused, refusal = STATE_NONE, NONE_REFUSED, NO_BINDING_REFUSAL
        else:
            state, refused, refusal = STATE_UNHOOKED, UNHOOKED_REFUSED, UNHOOKED_REFUSAL
        if refused and engine.carrier not in UNBOUND_CARRIERS:
            raise _refuse('no_binding', refusal, engine, refusal_counted)
        if count:
            _count_unbound(state, engine.carrier, engine.engine_id)

    async def grant(self, engine: EngineRef, label: Label, provider: str) -> Grant:
        """
        Resolve a label for a calling engine.

        Args:
            engine: The calling engine.
            label: The label the request carries.
            provider: The provider named in the request's path.

        Returns:
            The grant.

        Raises:
            IdentityError: 403 ``not_held`` when the engine does not hold the
                label's control; 403 ``no_binding`` or ``not_bound`` when the
                request is not one of that control's (:meth:`admits`); 403
                ``no_account`` when there is no account
                store or it has no such account for the control; 403
                ``wrong_provider`` when the store's grant is for another
                provider; any refusal of the store's (``scope_not_granted``
                beyond what the node or its connection allows).
        """
        # Step 1: the engine must hold the label's control now, inside a request
        # of that control; the store is never asked about a control the engine
        # does not hold, nor for a request that is not that control's
        # (CachedIdentity counted an unbound carrier's request as it asked admits)
        self._admit(engine, label, count=False)

        # Step 2: the account, as the control resolves it, for the scopes the label asks for
        if self._accounts is None:
            raise IdentityError(403, 'no_account', 'This server has no account store, so no account can be used')
        granted = await self._accounts.lookup(label.control_id, label.account, provider, label.scopes)
        if granted is None:
            raise IdentityError(
                403, 'no_account', f'Node {label.account!r} has no {provider} credential open to this control'
            )

        # Step 3: a key goes only to the provider it belongs to
        if granted.provider != provider:
            raise IdentityError(
                403, 'wrong_provider', f'The credential of node {label.account!r} is not a {provider} one'
            )
        return granted
