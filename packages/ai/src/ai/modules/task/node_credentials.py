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
The server side of a node's credential fetch (``credential.get``; credential call design §2).

The engine asks over its data channel for the credential of the node it is running, naming the binding by
its ``correlationId`` and the binding's fetch token (``fetch_token``), the node by its component id, the
credential type the engine checked against the node's own definition, and the scope names the node asks
for. Nothing in the request is trusted for identity:

1. The binding is the server's own record (``TaskEngine.binding_control``), and the fetch token must be the
   one this process stamped for that binding: a binding another caller holds on the same shared engine is
   refused as an unknown one. A request naming no binding is engine-level work (a listener, a scan),
   answered only on an engine that drives itself, as the control's own.
2. The node must be in the control's pipeline, and its declaration (``when`` included) must name the type.
   The engine sends the binding's id with every fetch made on a binding's pipe, so a fetch naming none comes
   from an endpoint (credential call §4.0).
3. The row is the one today's egress proxy serves (parity): the choice ladder's result for the control's one
   caller, recorded when the control started (``control.credentials``). Every control runs for exactly one
   caller (``TaskControl.caller_id``; on the team and org rungs the caller is part of the control's key), so the
   binding's caller (``binding_caller``) is that caller and is not read separately. The row is read as it is now with today's
   checks (``grant_for_row``: the row's revision, its scopes, a row saved with an origin of its own, its
   ``oneOf`` and Basic rules).
4. The fields: a login type's granted tier only (its user and password, never both tiers'); a type with a
   token flow, the minted access token in place of the secret it is minted from.

The answer also carries ``connection``: an opaque id of the row (:func:`connection_id`) a node may key a cache
of non-secret facts by. It is not a secret and is not masked.

The answer travels on the data channel only, never into the task file, the task's environment or a log.
Every refusal is fixed text that quotes no value, and every value handed out is registered for masking
(``credential_scrub``).
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

from rocketlib import debug

from .credential_scrub import handed_forms, register_values
from .fetch_token import FETCH_TOKEN_KEY, token_matches
from .task_channel import ChannelRefused, ChannelReply, register_channel_command

if TYPE_CHECKING:
    from .task_control import TaskControl
    from .task_engine import TaskEngine

#: The command's name on the data channel
COMMAND = 'credential.get'

#: Channel fetches one binding may make; the engine's per-binding memo answers repeats without asking
MAX_FETCHES_PER_BINDING = 100

#: Channel fetches one control's engine-level work (no binding) may make per minute
MAX_ENDPOINT_FETCHES_PER_MINUTE = 100

#: The login tiers a login type's scopes take (ai.egress.login.lane: write logs in as the connection's user,
#: read as its read-only user, never one for the other)
_WRITE, _READ = 'write', 'read'

#: The key connection ids are signed with: random per process, held in memory only, and not the fetch token's
_CONNECTION_KEY = secrets.token_bytes(32)

#: Fetches counted per binding, and engine-level fetches' times per control
_fetches: Dict[str, int] = defaultdict(int)
_endpoint_fetches: Dict[str, Deque[float]] = defaultdict(deque)


def _refused(code: str, sentence: str) -> ChannelRefused:
    """
    A refusal the node reads as ``credential.get: <code>: <sentence>``: fixed text, never a value.

    Args:
        code: The refusal's code (credential call design §1).
        sentence: What happened, for the node's author.

    Returns:
        The refusal to raise.
    """
    return ChannelRefused(f'{COMMAND}: {code}: {sentence}')


def _control_of(task: 'TaskEngine', arguments: Mapping[str, Any]) -> Tuple['TaskControl', str]:
    """
    The control a fetch is answered for, from the server's own record (design §2 step 1).

    Args:
        task: The engine the request came from.
        arguments: The request.

    Returns:
        ``(control, binding)``: the binding's control and its ``correlationId``; for engine-level work the
        engine's own control and ``''``.

    Raises:
        ChannelRefused: ``no_binding`` for a binding the server never minted or that has ended, a missing
            or wrong fetch token, engine-level work on an engine that does not drive itself, or no control
            the server can name.
    """
    correlation_id = arguments.get('correlationId')
    if correlation_id:
        # Step 1a: the binding's own token, checked before anything is looked up; a wrong or missing one
        # reads exactly as an unknown binding
        if not isinstance(correlation_id, str) or not token_matches(correlation_id, arguments.get(FETCH_TOKEN_KEY)):
            raise _refused('no_binding', 'this request names no binding the server knows')
        control = task.binding_control(correlation_id)
        if control is None:
            raise _refused('no_binding', 'this request names no binding the server knows')
        return control, correlation_id

    # Step 1b: engine-level work is a self-driven engine's only (a listener, a scan), as the doors rule it
    if not bool(getattr(task, 'self_driven', False)):
        raise _refused('no_binding', 'a credential is fetched inside a request, through its binding')
    control = task.binding_control(None)
    if control is None:
        raise _refused('no_binding', 'this engine-level request belongs to no control the server can name')
    return control, ''


def _count(control: 'TaskControl', binding: str) -> None:
    """
    Count one channel fetch against its binding's cap, or its control's per-minute cap for engine-level work.

    Args:
        control: The control the fetch is answered for.
        binding: The binding's ``correlationId``, or ``''`` for engine-level work.

    Raises:
        ChannelRefused: ``too_many`` past the cap.
    """
    if binding:
        _fetches[binding] += 1
        if _fetches[binding] > MAX_FETCHES_PER_BINDING:
            raise _refused('too_many', f'a binding fetches at most {MAX_FETCHES_PER_BINDING} credentials')
        return
    now = time.monotonic()
    times = _endpoint_fetches[control.key]
    while times and now - times[0] > 60:
        times.popleft()
    if len(times) >= MAX_ENDPOINT_FETCHES_PER_MINUTE:
        raise _refused(
            'too_many', f'engine-level work fetches at most {MAX_ENDPOINT_FETCHES_PER_MINUTE} credentials a minute'
        )
    times.append(now)


def _declaration(control: 'TaskControl', node_id: str, type_name: str) -> Any:
    """
    The node's credential declaration, from the control's own pipeline (design §2 step 2).

    Args:
        control: The control.
        node_id: The node's component id, as the engine named it.
        type_name: The type the engine checked.

    Returns:
        The declaration (``task_credentials.CredentialDecl``).

    Raises:
        ChannelRefused: ``not_declared`` for a node not in the pipeline, or whose declaration (its ``when``
            included) does not name the type.
    """
    from .task_credentials import node_credential

    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])
    for component, stored in zip(components, control.config):
        if str(component.get('id') or '') != node_id:
            continue
        decl = node_credential(str(component.get('provider') or ''), stored)
        if decl is None or decl.type != type_name:
            break
        return decl
    raise _refused('not_declared', 'the node does not declare this credential type')


def _login_fields(ctype: Any, grant: Any) -> Dict[str, str]:
    """
    A login type's fields for its granted tier only: one user and its password, never both tiers' (design §2 step 4).

    The tier is chosen as the egress proxy's login lane chooses it: ``write`` when the grant holds it (the
    connection's user), else ``read`` (its read-only user), never one for the other (R75). The fields of
    both tiers' users and passwords are left out, and the chosen tier's are given as ``user`` and
    ``password``.

    Args:
        ctype: The login type.
        grant: The grant.

    Returns:
        The connection's other fields, plus ``user``, ``password`` and ``tier``.

    Raises:
        ChannelRefused: ``scope_not_granted`` when neither tier is granted; ``unavailable`` when the tier has no user.
    """
    if _WRITE in grant.scopes:
        tier, auth = _WRITE, ctype.login
    elif _READ in grant.scopes:
        tier, auth = _READ, getattr(ctype, 'read_tier', None)
    else:
        raise _refused('scope_not_granted', 'the grant holds neither read nor write')

    def value_of(name: str) -> Optional[str]:
        return grant.value(name)

    user = auth.user.render(value_of) if auth is not None else ''
    password = auth.password.render(value_of) if auth is not None else ''
    if not user:
        what = 'read-only user' if tier == _READ else 'user'
        raise _refused('unavailable', f'the connection has no {what}')

    # Every field either tier's user or password names is left out; the chosen ones ride as user/password
    tiers = [t for t in (ctype.login, getattr(ctype, 'read_tier', None)) if t is not None]
    named = {name for t in tiers for template in (t.user, t.password) for name in template.names}
    fields = {name: value for name, value in {**grant.fields, **grant.secrets}.items() if name not in named}
    fields.update({'user': user, 'password': password, 'tier': tier})
    return fields


async def _minted_fields(ctype: Any, grant: Any) -> Dict[str, str]:
    """
    A type with a token flow: its plain fields and the minted token, never the secret it is minted from (D49).

    Args:
        ctype: The type, whose ``token_flow`` is set.
        grant: The grant.

    Returns:
        The fields.

    Raises:
        ChannelRefused: ``token_failed`` when no token could be minted.
    """
    from ai.egress.flows import FlowError

    from .credential_mint import handler_flow, mint_client

    # The handler's own instance of the flow: the proxy's runs on the proxy's loop (credential_mint)
    flow = handler_flow(ctype.token_flow)
    try:
        minted = await flow.fields(grant, mint_client())
    except FlowError as e:
        # The flow's sentence names no secret (FlowError's contract); its own code says which failure
        raise _refused('token_failed', f'{e} ({e.code})') from None
    fields = {name: value for name, value in {**grant.fields, **grant.secrets}.items() if name not in flow.secret}
    fields.update(minted)
    return fields


async def _credential_get(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer one node's credential fetch (design §2).

    Args:
        task: The engine the request came from.
        arguments: ``correlationId``, ``fetchToken``, ``node``, ``type``, ``scopes``.
        data: Not used.

    Returns:
        ``{type, fields, targets, expires}``.

    Raises:
        ChannelRefused: Every refusal, as fixed text (design §1's codes).
    """
    try:
        return await _answer(task, arguments)
    except ChannelRefused:
        raise
    except Exception as e:
        # task_channel logs an unexpected exception's repr: only the type is logged, never its text
        debug(f'Task {getattr(task, "id", "?")}: {COMMAND} failed: {type(e).__name__}')
        raise _refused('internal', 'the credential could not be read') from None


async def _answer(task: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
    """The steps of :func:`_credential_get`, which turns anything unexpected into a fixed refusal."""
    from ai.egress.credential_types import credential_types
    from ai.egress.identity import IdentityError
    from ai.egress.task_identity import _declared, grant_for_row

    node_id, type_name, scopes = arguments.get('node'), arguments.get('type'), arguments.get('scopes') or []
    if not isinstance(node_id, str) or not node_id or not isinstance(type_name, str) or not type_name:
        raise _refused('not_declared', 'the request names no node or no credential type')
    if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
        raise _refused('scope_not_granted', 'scopes is a list of scope names')

    # Step 1: the binding and its control, from the server's own record
    control, binding = _control_of(task, arguments)
    _count(control, binding)

    # Step 2: the node's declaration, from the control's own pipeline
    _declaration(control, node_id, type_name)

    # Step 3: the row today's proxy serves: the control's start-time ladder result for its one caller
    entry = control.credentials.get(node_id)
    ctype = credential_types().get(type_name)
    if entry is None or ctype is None or entry.account.provider != type_name:
        raise _refused('unavailable', 'the node has no connection of this type in this run')

    # Step 4: the row as it is now, with today's checks; refused before anything is decrypted where the
    # names go beyond what the node declares
    names = entry.scopes.names
    targets: Optional[Sequence[str]] = None if entry.scopes.per_call else entry.scopes.targets
    try:
        _declared(scopes, names)
        grant = await grant_for_row(
            ctype,
            entry.account.row_id,
            control_id=control.key,
            account=node_id,
            names=names,
            targets=targets,
            asked=scopes,
        )
    except IdentityError as e:
        # The proxy's own code and sentence, which quote no value (task_identity's refusals)
        code = getattr(e, 'code', '') or 'unavailable'
        raise _refused(code, str(e.args[-1]) if e.args else 'refused') from None
    if grant is None:
        raise _refused('unavailable', 'the connection is gone, inactive or of another type now')

    # Step 5: the fields: a login type's tier, a flow's token, or the connection's own
    if getattr(ctype, 'protocol', None):
        fields = _login_fields(ctype, grant)
    elif getattr(ctype, 'token_flow', None) is not None:
        fields = await _minted_fields(ctype, grant)
    else:
        fields = {**grant.fields, **grant.secrets}

    # Step 5b: the binding is still the control's, read again after the awaits above with none before the
    # registration below: a control that ended meanwhile (its values dropped) is handed nothing
    again, _binding = _control_of(task, arguments)
    if again is not control:
        raise _refused('no_binding', 'the run ended while the credential was read')

    # Step 6: every secret handed out is masked in this control's logs, traces and errors from now on: each
    # value, each line of a multi-line one (a login's PEM client key, sslkey), and each plain field paired with
    # each secret as an HTTP Basic header's base64 of user:password
    secret_names = set(grant.secrets) | {'password', 'accessToken'}
    handed = [value for name, value in fields.items() if name in secret_names]
    plain = [value for name, value in fields.items() if name not in secret_names]
    register_values(control.key, binding, handed_forms(handed, plain))

    connection = connection_id(grant.row_id, grant.provider, grant.origin, grant.fields)
    body = {'type': type_name, 'fields': fields, 'targets': list(grant.targets), 'connection': connection}
    return ChannelReply(body={**body, 'expires': None})


def connection_id(row_id: str, provider: str, origin: str, fields: Mapping[str, str]) -> str:
    """
    The opaque id of one keyring row, as a fetch's reply carries it (``connection``; credential call §1).

    The same for every fetch of the row in this server process, which outlives every engine and IGlobal it
    starts; different for two rows even on one host; new when the row's origin or plain fields change. Only
    non-secret members go in, and none is readable from the id: the raw row id stays on the server. The
    node's granted scopes do not go in, so two nodes reading one row get one id.

    Args:
        row_id: The keyring row.
        provider: Its credential type.
        origin: The upstream origin the row serves.
        fields: Its plain fields by short name (never its secret ones).

    Returns:
        The HMAC-SHA256 under this process's connection key, URL-safe base64 without padding (43 characters).
    """
    message = json.dumps([row_id, provider, origin, dict(fields)], sort_keys=True, separators=(',', ':'))
    digest = hmac.new(_CONNECTION_KEY, message.encode('utf-8'), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')


async def release_binding(task: 'TaskEngine', correlation_id: str) -> None:
    """
    Forget a binding's fetch count when the binding ends.

    Args:
        task: The engine (unused; the doors' release takes the same arguments).
        correlation_id: The binding.
    """
    _fetches.pop(correlation_id, None)


def release_control(control_key: str) -> None:
    """
    Forget a control's engine-level fetch times when the control ends.

    Args:
        control_key: The control's registry key.
    """
    _endpoint_fetches.pop(control_key, None)


def counts() -> List[Tuple[str, int]]:
    """The live per-binding fetch counts, for tests."""
    return sorted(_fetches.items())


register_channel_command(COMMAND, _credential_get)
