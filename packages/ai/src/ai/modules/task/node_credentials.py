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
The server side of a node's credential fetch (``credential.get``).

A node asks for its connection once, when its IGlobal is built. The engine sends the request on its data
channel, naming the binding by its ``correlationId``, the node by its component id and the credential type the
node declares. The reply is ``{type, fields, scopes, name, level, segments}``: every field the connection holds,
secrets included, as stored; what it allows, by setting name (``ai.common.scopes``), which the node checks every
use against; its name; whose it is; and which of the node's scoped settings take one URL path segment. A
connection changed later reaches the node when its IGlobal is next built.

Nothing in the request is trusted for identity:

1. The binding is looked up in the server's own record of the engine that carried the request, so an id another
   engine holds, or one that has ended, names none. A request naming no binding is engine-level work (a
   self-driven source's IGlobals, a C++ node's endpoint), answered only on a private engine that holds exactly
   one control, as that control's own: an endpoint-level client runs on the control's own connection for every
   caller of that control.
2. The node is named by the engine's component id, which is its first starter's: a control that wrote other ids
   for the same shape is asked for the component at the same stack index, by the id its own pipeline wrote. The
   node must be in the control's pipeline, and its declaration (``when`` included) must name the type.
3. The row is the connection the node's name finds for the binding's caller: for the control's own caller (and
   work with no caller) the one the control's start found; for any other caller the control admits, the name the
   control's pipeline gives the node looked up again on that caller's own levels (their own, their home team's,
   their organization's), so a person is never handed another person's connection.
   That caller's connection is held to the checks the start made of the control's own: it is active, and it
   allows the value the node stores for each scoped setting. For a node that is not a platform node another caller
   is refused outright: such a node receives the key itself, and consent was judged at the start for the run's own
   person (or its publisher) alone. The refusal compares identities the control holds; it reads nothing.

A sign-in connection (``google``, ``microsoft``) is served its grant's access token alone, refreshed first when it
nears its expiry (``ai.credentials.signin``); a grant the provider refuses marks the connection ``auth_required``, the
fetch is refused ``sign_in_needed``, and the runs on that connection end in every server process.

A fetch that finds the control's own connection gone, inactive or of another type is refused ``unavailable``, and
the runs on that connection in this process end: every request they took would be refused the same way.

On the hosted server a database login type whose host is on a public address, or cannot be resolved, is served
``sslmode`` ``verify-full`` whatever the row says; one on a private address keeps the row's own mode. Each
served fetch is logged by its ids and type, never a value. Every refusal is fixed text that quotes no value. The
reply travels on the data channel only, and every secret it hands out is masked from then on wherever the
control's engines write text: their logs, traces, statuses, exit messages and the error text a caller receives
(``credential_scrub``).
"""

import asyncio
import ipaddress
import socket
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Mapping, Optional, Tuple, Union

from rocketlib import debug

from .credential_scrub import collect_forms, handed_forms, register_forms, user_values
from .engine_key import IndexMap
from .task_channel import ChannelRefused, ChannelReply, register_channel_command

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .task_control import TaskControl
    from .task_engine import TaskEngine

#: The command's name on the data channel
COMMAND = 'credential.get'

#: The connection field that says whether a two-login connection (``readUser``) may be handed its write login
MAY_WRITE = 'mayWrite'

#: The refusal for a caller with no usable connection for the node: the same whether or not the control's own
#: caller has one, so it says nothing about another person's rows
_NO_CONNECTION = ('unavailable', 'the node has no connection of this type in this run')

#: The refusal of another person's binding on a node that is not a platform node: such a node receives the key
#: itself, and only the run's own person (or its publisher, for a run with no person) was judged for consent
_NOT_YOURS_HERE = (
    'unavailable',
    'this agent cannot use your connections here: its node is not a platform node, and the run was not started by you',
)

#: How long, in seconds, the hosted TLS rule waits for a login's host names to resolve: every name is looked up
#: at once, and one with no answer by then is taken as public
_LOOKUP_TIMEOUT = 2.0

#: The name lookup, ``socket.getaddrinfo``'s shape: a stand-in in tests
_RESOLVER = socket.getaddrinfo

#: One resolved or literal address
_Address = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]


def _refused(code: str, sentence: str) -> ChannelRefused:
    """A refusal the node reads as ``credential.get: <code>: <sentence>``: fixed text, never a value."""
    return ChannelRefused(f'{COMMAND}: {code}: {sentence}')


def _control_of(task: 'TaskEngine', arguments: Mapping[str, Any]) -> Tuple['TaskControl', Optional['AccountInfo']]:
    """
    The control a fetch is answered for, and the binding's caller, from this engine's own binding record.

    Args:
        task: The engine the request came from.
        arguments: The request.

    Returns:
        ``(control, caller)``: the caller is None for a binding opened with no caller and for engine-level work.

    Raises:
        ChannelRefused: ``no_binding`` for a binding this engine does not hold, or engine-level work on an engine
            that is shared or holds more than one control.
    """
    correlation_id = arguments.get('correlationId')
    if correlation_id:
        control = task.binding_control(correlation_id)
        if control is None:
            raise _refused('no_binding', 'this request names no binding the server knows')
        return control, task.binding_caller(correlation_id)
    control = task.binding_control(None)
    if control is None:
        raise _refused('no_binding', 'this engine-level request belongs to no control the server can name')
    return control, None


def _author_node(task: 'TaskEngine', control: 'TaskControl', node_id: str) -> str:
    """
    The id the control's own pipeline gives the component the engine calls ``node_id``.

    An engine is built with its first starter's component ids and may be held by controls that wrote other ids
    for the same shape; the stack index is what they share (``TaskControl.engine_targets`` goes the other way).
    The control's declaration, the connection its start found and each node's connection name are all kept by the
    control's own ids, so the engine's id is translated before any of them is read.

    Args:
        task: The engine the request came from.
        control: The control the fetch is answered for.
        node_id: The component id the node sent: the engine's.

    Returns:
        The control's id for the same stack index; ``node_id`` itself where there is no stack to translate
        through (an engine that names components by id) and for an id that is no member of the engine's stack,
        as ``engine_targets`` keeps one: the control's own declaration check then answers for it.

    Raises:
        ChannelRefused: ``not_declared`` for a stack index the control's pipeline has no component at.
    """
    # The engine's own names; one with no canonical stack shares no index with a control, so the id stands
    engine_map = getattr(task, 'index_map', None)
    if not isinstance(engine_map, IndexMap) or not engine_map.engine_indexes:
        return node_id

    # The control's names for the pipeline this engine runs for it: a request still open on an engine the control
    # has moved off is named by the pipeline it opened under, whatever the control's new pipeline has at that index
    drained = next(
        (drain.index_map for drain in getattr(control, 'draining', None) or () if drain.engine is task), None
    )
    own = drained if drained is not None else getattr(control, 'index_map', None)
    if not isinstance(own, IndexMap):
        return node_id

    # Only a stack member has an index the two pipelines share; any other id is no node this engine built, and
    # is left to the control's own declaration check
    index = engine_map.to_index(node_id)
    if index is None or index >= engine_map.stacked:
        return node_id

    # The control's component at that index. A control with none there does not have the engine's shape: refused,
    # never read by the engine's id, which in the control's pipeline may name a different component
    author = own.to_id(index) if index < own.stacked else None
    if not author:
        raise _refused('not_declared', 'the node does not declare this credential type')
    return author


def _declaration(control: 'TaskControl', node_id: str, type_name: str) -> Tuple[Any, Mapping[str, Any]]:
    """
    The node's credential declaration and stored config, from the control's own pipeline.

    Args:
        control: The control the fetch is answered for.
        node_id: The node's id as the control's pipeline wrote it (:func:`_author_node`).
        type_name: The credential type the node asked for.

    Returns:
        ``(declaration, stored config)``.

    Raises:
        ChannelRefused: ``not_declared`` for a node not in the pipeline, or whose declaration (its ``when``
            included) does not name the type.
    """
    from .task_credentials import node_credential

    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])
    for component, stored in zip(components, control.config):
        if str(component.get('id') or '') != node_id:
            continue
        # The node's definition as the control resolved it at its start: this request resolved no node
        with control.own_nodes():
            decl = node_credential(str(component.get('provider') or ''), stored)
        if decl is None or decl.type != type_name:
            break
        return decl, stored
    raise _refused('not_declared', 'the node does not declare this credential type')


def _speaks_for_control(control: 'TaskControl', caller: Optional['AccountInfo']) -> bool:
    """
    Whether a fetch gets the connection the control's start found: no caller, or the control's own caller in its org.

    The same person acting in another org is another caller: the node's name is looked up on their levels in that
    org, which never reaches the run's org.
    """
    if caller is None:
        return True
    user_id = str(getattr(caller, 'userId', '') or '')
    organization = getattr(caller, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''
    return bool(user_id) and user_id == str(control.caller_id or '') and org_id == str(control.orgId or '')


def _platform_node(control: 'TaskControl', node_id: str) -> bool:
    """
    Whether a node of the control's own pipeline is a platform node (``connection_uses.is_platform_node``).

    Read from the pipeline the control holds in memory: nothing is looked up.

    Args:
        control: The control the fetch is answered for.
        node_id: The node's id as the control's pipeline wrote it.

    Returns:
        True for a component of that id whose provider is in the platform's namespace; False for any other.
    """
    from .connection_uses import is_platform_node

    for component in (control.pipeline or {}).get('components', []) or []:
        if isinstance(component, Mapping) and str(component.get('id') or '') == node_id:
            return is_platform_node(str(component.get('provider') or ''))
    return False


async def _callers_account(
    control: 'TaskControl', caller: 'AccountInfo', node_id: str, decl: Any, stored: Mapping[str, Any], scopes: Any
) -> Any:
    """
    The connection a start for this caller would find for the node: its name, looked up on the caller's own levels.

    The name is the one the control's own pipeline gives the node; the levels are the caller's own, their home team
    and their organization (``task_credentials.look_up``, the one rule), so the control caller's personal
    connection, and a team's the caller is not a home member of, are never reached, and a caller of another
    organization finds only their own organization's. The connection is held to the checks the run's start made of
    the control's own (``task_credentials.resolve_credentials``): it is active, is for the node's own value
    (``matches``), and allows the value the node stores for each scoped setting.

    Args:
        control: The control the fetch is answered for.
        caller: The binding's caller, who is not the control's own.
        node_id: The node's id.
        decl: The node's credential declaration.
        stored: The node's config as the pipeline stores it.
        scopes: The node's scoped values, as the run's start read them (``NodeCredential.scopes``): read from the
            ``.pipe`` alone, so the same for every caller.

    Returns:
        The connection (``keyring.AccountRef``).

    Raises:
        ChannelRefused: ``unavailable`` for a caller with no organization, and for any refusal of the lookup: the
            same text for each, so the refusal says nothing about what the caller holds.
    """
    from ai.account.models import home_team
    from ai.credentials.keyring import CredentialsError

    from .task_credentials import CredentialMissing, look_up, person_levels

    organization = getattr(caller, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''
    user_id = str(getattr(caller, 'userId', '') or '')
    if not org_id or not user_id:
        raise _refused(*_NO_CONNECTION)
    try:
        return await look_up(
            node_id, decl, stored, scopes, org_id=org_id, levels=person_levels(user_id, home_team(caller), org_id)
        )
    except (CredentialMissing, CredentialsError):
        raise _refused(*_NO_CONNECTION) from None


def _literal(host: str) -> Optional[_Address]:
    """``host`` as an address when it is one (an IPv6 zone dropped), else None: a name, to be looked up."""
    try:
        return ipaddress.ip_address(host.split('%', 1)[0])
    except ValueError:
        return None


def _lookups(hosts: List[Tuple[str, str]], timeout: float) -> List[Optional[List[_Address]]]:
    """
    Every host name's addresses, looked up at once, each in a worker of its own, all within ``timeout``.

    ``getaddrinfo`` takes no timeout, so a lookup still running at the deadline is left to its daemon worker and
    counted as no answer.

    Args:
        hosts: ``(name, port)`` pairs; the port is ``''`` where the connection names none.
        timeout: Seconds to wait for all of them together.

    Returns:
        For each host, in order, its addresses; None for one that did not resolve, in time or at all.
    """
    answers: List[Optional[List[_Address]]] = [None] * len(hosts)

    def look_up(index: int, name: str, port: str) -> None:
        try:
            infos = _RESOLVER(name, port or None, type=socket.SOCK_STREAM)
            addresses = [ipaddress.ip_address(str(info[4][0]).split('%', 1)[0]) for info in infos]
        except (OSError, UnicodeError, ValueError):
            return
        if addresses:
            answers[index] = addresses

    workers = []
    for index, (name, port) in enumerate(hosts):
        worker = threading.Thread(target=look_up, args=(index, name, port), name='credential-get-lookup', daemon=True)
        worker.start()
        workers.append(worker)
    deadline = time.monotonic() + timeout
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))
    # A worker still running has not answered: its slot is read as None, whatever it writes later
    return [None if worker.is_alive() else answers[index] for index, worker in enumerate(workers)]


def _reaches_a_public_address(fields: Mapping[str, Any]) -> bool:
    """
    Whether a database login's host field names a host on a public address, or one whose address is unknown.

    Every host the field names is read as the database nodes read it (``libpq_hosts``: a list of up to eight,
    each with its own port, an IPv6 address in brackets; MySQL and MariaDB name one). An address is judged by the
    login rule's own test (``TlsPolicy.mode_for`` on the hosted server). A literal address is not looked up; a
    name is, within :data:`_LOOKUP_TIMEOUT`. A field naming no host, or a name that does not resolve in time, is
    taken as public: the stricter mode.

    Args:
        fields: The row's fields: ``host`` and ``port``.

    Returns:
        True when any host is, or may be, on a public address.
    """
    from ai.common.database.tls import libpq_hosts
    from ai.credentials.login.lane import TlsPolicy

    split = libpq_hosts(str(fields.get('host') or ''), fields.get('port'))
    names = [name for name in split['host'].split(',') if name]
    if not names:
        return True
    ports = split['port'].split(',')
    addresses: List[Optional[List[_Address]]] = [None] * len(names)
    to_look_up = []
    for index, name in enumerate(names):
        literal = _literal(name)
        if literal is not None:
            addresses[index] = [literal]
        else:
            to_look_up.append(index)
    if to_look_up:
        answers = _lookups([(names[index], ports[index]) for index in to_look_up], _LOOKUP_TIMEOUT)
        for index, answer in zip(to_look_up, answers):
            addresses[index] = answer
    for answer in addresses:
        # No answer: taken as public. Otherwise the login rule's own test: with a mode that is never raised but
        # by a public address (prefer, no certificate), it answers verify-full exactly when one is public
        if answer is None or TlsPolicy.mode_for(answer, 'prefer', True) == 'verify-full':
            return True
    return False


def _revoked(task: 'TaskEngine', row_id: str, *, publish: bool) -> None:
    """
    A connection a fetch found gone, off or signed out: the runs on it end (``TaskServer.connection_changed``).

    Never raises: the fetch is refused either way, and a failure is logged by its type only.

    Args:
        task: The engine the fetch came from; its server ends this process's runs on the row.
        row_id: The keyring row.
        publish: Also tell every other server process (``TaskServer.publish_connection_changed``): for a change
            this fetch made itself, which no command announced.
    """
    server = getattr(task, '_server', None)
    try:
        server.connection_changed(row_id, revoked=True, may_see=lambda control: False)
        if publish:
            server.publish_connection_changed(row_id, revoked=True)
    except Exception as error:  # noqa: BLE001 - the fetch is refused whatever this reached
        debug(
            f'Task {getattr(task, "id", "?")}: the runs on a revoked connection were not reached: {type(error).__name__}'
        )


def _read_row(
    row_id: str, type_name: str, *, hosted: bool = False
) -> Optional[Tuple[Dict[str, Any], FrozenSet[str], Dict[str, Any]]]:
    """
    A keyring row's fields, its secret fields, and what it allows with its name and level: blocking, run off the loop.

    A form with a read-only login (``readUser``) serves its main login (``user``, ``password``) only when the
    connection's ``mayWrite`` field is true or the row holds no read-only user, whose reads then use the main
    login; the read-only login is always served, and so is ``mayWrite``, which the node reads before it writes.
    A row saved before its type had
    a ``url`` field holds its URL in the row's origin instead: it is served as ``url``. On the hosted server a
    login type's ``sslmode`` is served as ``verify-full`` whatever the row says when any host it names is on a
    public address, or cannot be resolved (:func:`_reaches_a_public_address`), as the hosted server's own
    database logins were made; a database on a private address keeps the row's own mode.

    Args:
        row_id: The keyring row.
        type_name: The credential type the node declares.
        hosted: True on the hosted server (``task_engine._is_saas_engine``).

    Returns:
        The fields by path (a credential mode's own under ``<mode>.<name>``; :func:`_answer` hands them to the node
        by short name), the names of those read from the row's sealed secret, and ``{scopes, name, level}``: what the row allows by setting name (plain JSON values), its name and whose it is; None when
        the row is gone, inactive, of another type, or its secret is not in the form every keyring keeps.

    Raises:
        CredentialsError: The keyring cannot be read now (its file or its key file); nothing is known of the row.
    """
    from ai.common.scopes import plain_map
    from ai.credentials.credential_types import LOGIN_TYPES, credential_types
    from ai.credentials.origins import effective_fields
    from ai.credentials.keyring import is_internal_type, keyring_backend, secret_fields

    # A row of the server's own internal type is never read for a node, whatever names it
    if is_internal_type(type_name):
        return None
    backend = keyring_backend()
    try:
        row = backend.get(row_id) if backend is not None else None
        if row is not None and is_internal_type(row.provider):
            return None
        sealed = backend.secret(row_id) if row is not None else None
    except KeyError:
        # A row gone or made inactive between the reads: no connection
        return None
    # A backend answers None for a row that is gone or no longer active; a row that still says it is not active
    # is refused here too
    if row is None or row.provider != type_name or getattr(row, 'status', 'active') != 'active':
        return None
    # Two reads, the row and then its secret: the keyring has no call returning both, so a change committed
    # between them can pair the row with the secret it was changed to (the next IGlobal build reads both again)
    secrets = secret_fields(sealed)
    if secrets is None:
        return None
    fields = {**row.fields, **secrets}
    ctype = credential_types().get(type_name)
    # A form with a read-only login (readUser) has two logins: the user and password log in to write, the read
    # ones to read. A connection holding a read-only login hands its main login only when its owner set "May
    # write"; one holding none hands its main login to read with, and the node writes only on "May write"
    holds_reader = bool(str(row.fields.get('readUser') or '').strip())
    if ctype is not None and 'readUser' in ctype.fields and holds_reader and row.fields.get(MAY_WRITE) is not True:
        for name in ('user', 'password'):
            fields.pop(name, None)
    # A database login on the hosted server to a public address (or one that cannot be resolved) is made over TLS
    # that checks the server's certificate and name, whatever mode the connection names (PostgreSQL and the MySQL
    # family read the same field); one to a private address keeps the connection's own. Off the hosted server
    # nothing is looked up
    if (
        hosted
        and ctype is not None
        and ctype.name in LOGIN_TYPES
        and 'sslmode' in ctype.fields
        and _reaches_a_public_address(fields)
    ):
        fields['sslmode'] = 'verify-full'
    # A row saved before its type had a URL field reads its saved origin as its URL: the one rule the
    # listing and the key-again guard read it by too (origins.effective_fields)
    legacy_url = effective_fields(ctype, row).get('url')
    if legacy_url and not str(fields.get('url') or '').strip():
        fields['url'] = legacy_url
    # What the connection allows, by setting name, its name and whose it is, as the row stores them now
    return (
        fields,
        frozenset(secrets),
        {'scopes': plain_map(row.scopes), 'name': str(row.name or ''), 'level': row.scope},
    )


async def _credential_get(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer one node's credential fetch: ``correlationId``, ``node`` and ``type`` in, ``{type, fields}`` out.

    Raises:
        ChannelRefused: Every refusal, as fixed text; anything unexpected is ``internal``.
    """
    try:
        return await _answer(task, arguments)
    except ChannelRefused:
        raise
    except Exception as e:
        # Only the type is logged, never the text, which could quote a value
        debug(f'Task {getattr(task, "id", "?")}: {COMMAND} failed: {type(e).__name__}')
        raise _refused('internal', 'the credential could not be read') from None


async def _report_refusal(
    task: 'TaskEngine',
    control: 'TaskControl',
    node_id: str,
    type_name: str,
    refusal: ChannelRefused,
    correlation_id: Any,
) -> None:
    """
    Record a credential refusal where the run is watched (status errors on private engines, output + run log).

    Best-effort: never alters the ``ChannelRefused`` raised to the node, never mutates a shared engine's status,
    and never leaks a refusal to another holder or to OPS.
    """
    if not callable(getattr(task, 'report_to_owner', None)):
        return
    try:
        reason = str(refusal)
        prefix = f'{COMMAND}: '
        if reason.startswith(prefix):
            reason = reason[len(prefix) :]
        message = f'Node "{node_id}" ({type_name}): {reason}'

        trace_id = ''
        if isinstance(correlation_id, str) and correlation_id:
            bindings = getattr(task, '_bindings', None)
            binding = bindings.get(correlation_id) if isinstance(bindings, dict) else None
            if (
                binding is not None
                and getattr(binding, 'trace_id', None) is not None
                and callable(getattr(task, 'trace_ref', None))
            ):
                trace_id = task.trace_ref(binding.trace_id)

        await task.report_to_owner(getattr(control, 'key', None), message, trace_id=trace_id)
    except Exception as e:
        debug(f'Task {getattr(task, "id", "?")}: {COMMAND} refusal report failed: {type(e).__name__}')


async def _answer(task: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
    """The steps of :func:`_credential_get`."""
    node_id, type_name = arguments.get('node'), arguments.get('type')
    if not isinstance(node_id, str) or not node_id or not isinstance(type_name, str) or not type_name:
        raise _refused('not_declared', 'the request names no node or no credential type')
    # The server's own internal type (an org's run-log key) is never a node's, whatever its services file declares:
    # refused before any control or row is read
    from ai.credentials.keyring import is_internal_type

    if is_internal_type(type_name):
        raise _refused('not_declared', 'the node does not declare this credential type')

    # Step 1: the binding's control and caller, from this engine's own record
    control, caller = _control_of(task, arguments)

    # Step 1b: the node by the id this control's pipeline wrote. The request names it by the engine's id, and
    # everything read below (the declaration, the start's connection, the node's connection name) is kept by the
    # control's own
    node_id = _author_node(task, control, node_id)

    try:
        # Step 2: the node's declaration, from the control's own pipeline
        decl, stored = _declaration(control, node_id, type_name)

        # Step 3: the row: the connection the control's start found for its own caller, the node's name looked up
        # again on any other caller's own levels
        entry = (control.credentials or {}).get(node_id)
        if entry is None or entry.account.provider != type_name:
            raise _refused(*_NO_CONNECTION)
        own = _speaks_for_control(control, caller)
        if not own and not _platform_node(control, node_id):
            raise _refused(*_NOT_YOURS_HERE)
        account = entry.account if own else await _callers_account(control, caller, node_id, decl, stored, entry.scopes)

        # Step 4: the row's fields as stored, read now; the hosted server's TLS rule for a login applied
        from .task_engine import _is_saas_engine

        # Another caller's own row is recorded on the control BEFORE the read, so a write of it that lands while the row
        # is read still reaches the IGlobal built here (TaskServer.connection_changed); a read that is then refused leaves
        # a record whose release does nothing. The control's own row is the one its start found, which that reaches
        # anyway.
        # A control that keeps no such record is served the same
        if not own and isinstance(getattr(control, 'caller_rows', None), set):
            control.caller_rows.add(account.row_id)
        # The engine keeps the row too, for the same reason and as early: its controls go when it stops, and one a
        # stop left running still holds the secret (TaskServer.connection_changed signals its stop again on a
        # revocation). A read that is then refused leaves a record whose revocation at most signals a stop again
        task.handed_rows.add(account.row_id)
        from ai.credentials.credentials_file import CredentialsError

        try:
            read = await asyncio.to_thread(_read_row, account.row_id, type_name, hosted=_is_saas_engine())
        except CredentialsError:
            # The keyring cannot be read now, which says nothing of the connection: this fetch alone is refused
            raise _refused('unavailable', 'the connection cannot be read now') from None
        if read is None:
            # The control's own connection is gone or off: every request it takes would be refused here, so the runs
            # on it end, as a write through the credentials command ends them (one this process never heard of)
            if own:
                _revoked(task, account.row_id, publish=False)
            raise _refused('unavailable', 'the connection is gone, inactive or of another type now')
        fields, secret_names, allowed = read

        # Step 4a: the connection's credential mode, before anything is done with its secret. A row of a type with
        # modes that states none of them (one saved before the type had modes) is served nothing: its owner saves it
        # again. A connection whose mode the node does not take is refused, as a start refuses it (look_up): the
        # control's own row may have changed its mode since the start found it
        from ai.credentials import signin
        from ai.credentials.credential_types import MODE_FIELD, credential_types, served_fields

        from .task_credentials import NO_MODE_TEXT

        ctype = credential_types().get(type_name)
        if ctype is not None and ctype.modes and fields.get(MODE_FIELD) not in ctype.modes:
            raise _refused('unavailable', f'the connection {NO_MODE_TEXT}')
        if decl.credential_modes and fields.get(MODE_FIELD) not in decl.credential_modes:
            raise _refused('connection_mismatch', 'the connection is in a credential mode the node does not take')

        # Step 4a1: a sign-in connection, one whose credential mode holds a grant (signin.grant_path): its grant
        # refreshed when its token nears its expiry, and served as its access part alone. A grant the provider refuses
        # leaves the connection needing a new sign-in
        grant_path = signin.grant_path(type_name, fields)
        if grant_path is not None:
            organization = (getattr(caller, 'organization', None) or {}) if not own else {}
            row_org = str(control.orgId or '') if own else str(organization.get('id') or '')
            try:
                fields = await asyncio.to_thread(signin.serve_grant, account.row_id, row_org, fields, grant_path)
            except signin.SignInNeeded:
                # The connection is signed out now, by this fetch: no command made the write, so this fetch tells
                # every server process, and the runs on it end
                _revoked(task, account.row_id, publish=True)
                raise _refused('sign_in_needed', 'the connection needs signing in again') from None
            except signin.SignInUnavailable:
                # The provider could not renew the grant now: the grant is kept and no other run ends, only this fetch
                # is refused
                raise _refused('unavailable', signin.UNREACHABLE) from None
    except ChannelRefused as refused:
        await _report_refusal(task, control, node_id, type_name, refused, arguments.get('correlationId'))
        raise

    # Step 4a2: the node reads every field by its short name: the mode, the fields every mode shares and its
    # own mode's; nothing the type does not declare
    fields = served_fields(ctype, fields)
    secret_names = frozenset(ctype.short.get(name, name) for name in secret_names) if ctype else secret_names

    # Precompute the scrub forms off the event loop before re-checking the binding, so no await sits between the
    # binding check and registration
    handed = [value for name, value in fields.items() if name in secret_names]
    forms = (
        await asyncio.to_thread(lambda: collect_forms(handed_forms(handed, user_values(fields, secret_names))))
        if handed
        else frozenset()
    )

    # Step 4b: the binding is still the control's, read again after the read above with no await before the
    # registration below: a control that ended meanwhile (its values already dropped) is handed nothing
    again, again_caller = _control_of(task, arguments)
    if again is not control or again_caller is not caller:
        raise _refused('no_binding', 'the run ended while the credential was read')

    # Step 4c: every secret handed out is masked in this control's logs, traces, statuses and errors from now on
    # (credential_scrub): each value, each member of a JSON one, each line of a multi-line one (a PEM key), and
    # each user-like plain field paired with each secret as an HTTP Basic pair, in every encoded form
    register_forms(control.key, forms)

    # Step 5: a record of what was served to whom, at the level the failure line uses: ids and the type only,
    # never a field's value nor the row's scopes
    who = 'control' if own else str(getattr(caller, 'userId', '') or '?')
    debug(
        f'Task {getattr(task, "id", "?")}: {COMMAND} served: control {getattr(control, "control_id", "?")}, '
        f'node {node_id}, caller {who}, row {account.row_id}, type {type_name}'
    )
    # What the connection allows, its name and whose it is: the node checks every value it uses against them
    # (rocketlib's Credential.require), and names the connection in its refusal
    # Which of its settings' values are one URL path segment, so its check holds them to that rule too
    segments = [scope.field for scope in decl.scopes if scope.segment]
    return ChannelReply(body={'type': type_name, 'fields': fields, **allowed, 'segments': segments})


register_channel_command(COMMAND, _credential_get)
