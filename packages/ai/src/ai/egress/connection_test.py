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
A connection's Test (R344 group 4b): the one request its type declares, sent on demand through the relay.

A person asks for it (Settings' test, or for a node's own targets); validation
and save never run it. The request is the type's ``test`` (or, for a
connection whose scope is a pattern or every target, its ``testList``),
checked at load to be one the type's own rules permit. It goes through the
same relay an engine's request does, in process: an HTTP test through
:func:`~ai.egress.http_relay.create_http_app` with the service's own upstream
client, a gRPC test through a :class:`~ai.egress.grpc_relay.GrpcRelay` made
as the service's is, on a loopback port of its own for the one call. The
relay holds one grant: a saved connection's from its keyring row
(:func:`row_grants`, through :func:`~ai.egress.task_identity.grant_for_row`,
the code that builds a run's grant), and a connection not saved yet from
what its form holds (a ``grant_for`` of the caller's, never written to the
keyring). The rules, the placement, the signing and the destination check
all run as for an engine.

A login type (a database: postgres, mysql, mariadb) takes no ``test``
member: its Test is the protocol's own (:func:`_run_login_test`, postgres
item 14 and the old database nodes' save-time probe). For each database
the connection lists it logs in through the login lane's own code, exactly
as a run: the run's decision first (``LoginLane.admit``: a database the
connection does not allow, or a tier its scopes do not, is refused with no
login), then ``upstream_for`` and ``open``, the lane's TLS policy, the
database's own login (its key derived in the lane's one pool, under the
lane's gate for a Test's logins) and a host list walked as the terminator
walks it. It logs in as the connection's user and, when it has one, its
read-only user (each reported apart), and runs ``SELECT 1``;
on Postgres also :data:`PGVECTOR_CHECK` (the ``vector`` type the login
sees is the vector extension's), reporting whether pgvector is
installed. A database fails for lacking pgvector only when the Test runs
for a node that needs it (``needs``). The answer names the lane's fixed
words and SQLSTATEs, never the database's own message.

Bounded: :data:`TEST_TIMEOUT` seconds per request (a database's login: a
run's own login budget for each tier's walk of its hosts, each address its
connect timeout or what is left), at most :data:`TEST_MAX_TARGETS` targets
and :data:`TEST_TOTAL` seconds in all, none retried. The answer names, per target, whether it passed, the status, the
provider's own error code (``x-ms-error-code``, S3's ``<Code>``, a gRPC
status's name, Milvus's status code) or the proxy's refusal code, and a
sentence; never a body, a header's value, a provider's message, a signature
or a secret.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import grpc
import httpx

from .credential_types import CredentialType, CredentialTypes, TypeTest
from .grpc_relay import GrpcRelay
from .http_relay import REFUSAL_HEADER, Meter, TlsClients, Traffic, create_http_app
from .identity import EngineRef, Grant, Identity, IdentityError
from .label import Label
from .login import mysql as mysql_login
from .login import postgres as postgres_login
from .login.lane import LOGIN_TIERS, READ_SCOPE, WRITE_SCOPE, LoginLane, LoginRefused, login_budget
from .task_identity import grant_for_row

#: The grant one test request is sent on: ``grant_for(target)`` for the target it is run for (None: an
#: unscoped test's one request), and ``grant_for(database, tier)`` for a login Test's one tier.
GrantFor = Callable[..., Awaitable[Optional[Grant]]]

#: A gRPC relay made as the service's own is, for a Test's identity, types and meter.
GrpcRelayFor = Callable[[Identity, CredentialTypes, Meter], GrpcRelay]

#: Seconds one test request may take, the whole of it.
TEST_TIMEOUT = 10.0

#: The most targets one Test is run for, and the seconds all of them may take.
TEST_MAX_TARGETS = 10
TEST_TOTAL = 30.0

#: The control and node a Test's grant and label name: no run's, so nothing is booked on one.
TEST_CONTROL = '0' * 32
TEST_CONTROL_ID = f'=control/{TEST_CONTROL}'
TEST_ACCOUNT = 'connection-test'

#: The engine a Test's request names: no engine's. Its token is drawn fresh for each Test
#: (:func:`run_connection_test`), so no other process reaches a gRPC Test's loopback listener.
_TEST_ENGINE = 'connection-test'

#: pgvector's presence, as a node's unqualified ``vector`` resolves: the type the login sees by that name
#: (42704 when its search_path holds none, at parse) must be the vector extension's own. An application's
#: type of that name is no pgvector: it fails with the same 42704, through a name no schema holds
PGVECTOR_CHECK = (
    b"SELECT CASE WHEN 'vector'::pg_catalog.regtype = ("
    b'SELECT t.oid FROM pg_catalog.pg_type t JOIN pg_catalog.pg_extension e ON e.extnamespace = t.typnamespace '
    b"WHERE e.extname = 'vector' AND t.typname = 'vector') "
    b"THEN NULL ELSE 'pg_catalog.vector_of_no_pgvector'::pg_catalog.text::pg_catalog.regtype END"
)

#: The statements a login Test runs in each database, by protocol: a query; on Postgres, pgvector's presence.
_LOGIN_STATEMENTS = {
    'postgres': (b'SELECT 1', PGVECTOR_CHECK),
    'mysql': (b'SELECT 1',),
    'mariadb': (b'SELECT 1',),
}

#: Each protocol's login budget, a run's (its terminator's LOGIN_TIMEOUT): a Test's walk of one tier has
#: as long, within TEST_TOTAL, so it reaches every host a run's login would
_LOGIN_BUDGETS = {
    'postgres': postgres_login.LOGIN_TIMEOUT,
    'mysql': mysql_login.LOGIN_TIMEOUT,
    'mariadb': mysql_login.LOGIN_TIMEOUT,
}

#: Each protocol's probe: logs in as a run does and runs the statements (``login.postgres.probe``, ``login.mysql.probe``).
_LOGIN_PROBES = {'postgres': postgres_login.probe, 'mysql': mysql_login.probe, 'mariadb': mysql_login.probe}

#: The SQLSTATE :data:`PGVECTOR_CHECK` fails with where the login sees no pgvector type: pgvector is not installed,
#: is in a schema off the login's search_path (a node's unqualified ``vector`` fails the same way), or another
#: type of that name comes first. Any other SQLSTATE says the check did not finish, nothing of pgvector.
UNDEFINED_OBJECT = '42704'

#: What a node declares it needs of its database, which a Test then fails a database for lacking.
NEED_PGVECTOR = 'pgvector'

#: How much of a provider's error body is read for its code (never returned).
_CODE_BYTES = 4096

#: S3's error code in its XML body.
_S3_CODE = re.compile(rb'<Code>([A-Za-z0-9._-]{1,64})</Code>')

#: An Azure error code as x-ms-error-code names one (``ContainerNotFound``): any other header text is not returned.
_AZURE_CODE = re.compile(r'[A-Za-z][A-Za-z0-9]{0,63}')


class _OneGrant:
    """The relay's identity for a Test: its own engine, known by the Test's own token, and the one grant it is sent on."""

    def __init__(self, grant: Grant, token: str) -> None:
        self._grant = grant
        self._token = token

    async def engine_for(self, token: str, peer: Optional[str]) -> EngineRef:
        if not secrets.compare_digest(str(token or ''), self._token):
            raise IdentityError(401, 'unknown_engine', 'The request names no engine the proxy knows')
        return EngineRef(_TEST_ENGINE)

    async def grant(self, engine: EngineRef, label: Label, name: str) -> Optional[Grant]:
        return self._grant if name == self._grant.provider else None


def _result(scope: Optional[str], **fields: Any) -> Dict[str, Any]:
    """One target's answer; ``scope`` only for a scoped test."""
    return {**({'scope': scope} if scope is not None else {}), **fields}


async def _send(
    ctype: CredentialType,
    test: TypeTest,
    grant: Grant,
    scope: Optional[str],
    client: httpx.AsyncClient,
    tls_clients: Optional[TlsClients],
    audit: Callable[[str], None],
    token: str,
) -> Dict[str, Any]:
    """Send one test request through the relay app; its answer, read for its status and code only."""

    def meter(_grant: Grant, traffic: Traffic) -> None:
        # The run's audit line, marked as a connection test; nothing is booked on a control
        audit(f'connection test: {traffic.audit()}')

    # The listener's own TLS clients: a connection's CA, or its check off, is honoured as for a run
    app = create_http_app(
        identity=_OneGrant(grant, token),
        types=CredentialTypes([ctype]),
        client=client,
        meter=meter,
        tls_clients=tls_clients,
    )
    headers = {
        'x-rr-credential': str(Label(TEST_CONTROL, TEST_ACCOUNT)),
        'x-rr-engine': token,
        **dict(test.headers),
    }
    if test.content_type:
        headers['content-type'] = test.content_type
    path = f'/h/{ctype.name}{test.target(scope or "")}'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://connection-test') as relay:
        response = await relay.request(test.method, path, headers=headers, content=test.body or None)
        body = response.content[:_CODE_BYTES]
    status = response.status_code

    # The proxy's own refusal: its code and sentence, which name no secret. A HEAD's
    # answer has no body, so they come from the header the relay writes them in too
    if response.headers.get('x-rr-proxy') == 'refused':
        refusal, _, message = response.headers.get(REFUSAL_HEADER, '').partition(': ')
        try:
            parsed = json.loads(body)
            refusal = str(parsed.get('error') or refusal)
            message = str(parsed.get('message') or message)
        except (ValueError, AttributeError):
            pass
        return _result(
            scope, ok=False, status=status, refusal=refusal or 'refused', message=message or f'HTTP {status}'
        )

    # The provider's answer: its own error code when it gave one, never its body
    passed = status in test.expect if test.expect else 200 <= status < 300
    code = response.headers.get('x-ms-error-code', '')
    if not _AZURE_CODE.fullmatch(code):
        code = ''
    if not code:
        found = _S3_CODE.search(body)
        code = found.group(1).decode('ascii') if found else ''
    message = f'HTTP {status}' + (f', {code}' if code else '')
    return _result(scope, ok=passed, status=status, **({'code': code} if code else {}), message=message)


def _varint(data: bytes, at: int) -> Tuple[int, int]:
    """A protobuf varint at ``at``: its value and where the next field starts. ValueError past the end."""
    value = shift = 0
    while True:
        if at >= len(data) or shift > 63:
            raise ValueError('truncated varint')
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, at


def _fields(data: bytes) -> Dict[int, List[Tuple[int, Any]]]:
    """Every occurrence of each field of a protobuf message, in order: ``(wire type, value)``; a varint's number, else bytes."""
    found: Dict[int, List[Tuple[int, Any]]] = {}
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, at = _varint(data, at)
        elif wire == 2:
            size, at = _varint(data, at)
            if at + size > len(data):
                raise ValueError('truncated field')
            value, at = data[at : at + size], at + size
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            if at + size > len(data):
                raise ValueError('truncated field')
            value, at = data[at : at + size], at + size
        else:
            raise ValueError('unsupported wire type')
        found.setdefault(number, []).append((wire, value))
    return found


def _status_problem(response: bytes) -> Optional[str]:
    """
    What a ``statusField`` answer's first field says went wrong (Milvus's ``common.Status``), or None for success.

    The status is field 1, a message whose field 1 is the old error code and
    field 3 the new one; absent, each is 0, success. Read as protobuf merges
    a message: every copy of the embedded status merged (their bytes in
    order), and of each code the last value written. A field of another wire
    type than declared is no such message, never a pass. Its reason (field
    2) is the provider's own text and is never read.
    """
    declared = 'an answer that is not the declared message'
    try:
        copies = _fields(response).get(1, [])
        if any(wire != 2 for wire, _ in copies):
            return declared
        status = _fields(b''.join(value for _, value in copies))
    except ValueError:
        return declared
    codes = []
    for number in (1, 3):
        written = status.get(number, [])
        if any(wire != 0 for wire, _ in written):
            return declared
        codes.append(written[-1][1] if written else 0)
    error_code, code = codes
    if error_code or code:
        return f'status code {code or error_code}'
    return None


def _call_grpc(port: int, test: TypeTest, timeout: float, token: str) -> Tuple[Optional[grpc.StatusCode], bytes]:
    """The one unary call, made with grpcio's blocking API on a worker thread: its status (None: OK) and answer."""
    metadata = (('x-rr-credential', str(Label(TEST_CONTROL, TEST_ACCOUNT))), ('x-rr-engine', token))
    # never the environment's proxy: the relay is this process's own loopback port
    with grpc.insecure_channel(f'127.0.0.1:{port}', options=[('grpc.enable_http_proxy', 0)]) as channel:
        try:
            return None, channel.unary_unary(test.grpc)(test.request, metadata=metadata, timeout=timeout)
        except grpc.RpcError as error:
            return error.code(), b''


async def _send_grpc(
    ctype: CredentialType,
    test: TypeTest,
    grant: Grant,
    relay_for: GrpcRelayFor,
    audit: Callable[[str], None],
    deadline: float,
    token: str,
    linger: Optional[Callable[['asyncio.Future[Any]'], None]] = None,
) -> Dict[str, Any]:
    """
    Make the one gRPC call through a relay holding the Test's grant alone; its answer, read for its status only.

    The call's deadline is :data:`TEST_TIMEOUT` or what is left of the
    Test's, whichever is sooner, measured as the worker starts it; the wait
    for the worker is bounded by the Test's deadline as well, so a call
    queued behind other work on the pool never runs the Test past it
    (``asyncio.TimeoutError``, reported as timed out).
    """
    reached: List[Traffic] = []
    loop = asyncio.get_running_loop()

    def meter(_grant: Grant, traffic: Traffic) -> None:
        # Called only for a stream sent upstream: none means the proxy answered itself
        reached.append(traffic)
        audit(f'connection test: {traffic.audit()}')

    def call(port: int) -> Tuple[Optional[grpc.StatusCode], bytes]:
        left = min(TEST_TIMEOUT, deadline - loop.time())
        if left <= 0:
            return grpc.StatusCode.DEADLINE_EXCEEDED, b''
        return _call_grpc(port, test, left, token)

    relay = relay_for(_OneGrant(grant, token), CredentialTypes([ctype]), meter)
    server = await asyncio.start_server(relay.handle, '127.0.0.1', 0)
    worker: Optional['asyncio.Future[Tuple[Optional[grpc.StatusCode], bytes]]'] = None
    try:
        port = server.sockets[0].getsockname()[1]
        worker = loop.run_in_executor(None, call, port)
        # Shielded: a wait that times out, or a Test cancelled, leaves the thread to end on
        # its own deadline, and hands it to the caller, who holds the Test's guard until then
        status, response = await asyncio.wait_for(asyncio.shield(worker), timeout=max(0.0, deadline - loop.time()))
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if worker is not None and not worker.done() and linger is not None:
            linger(worker)
        raise
    finally:
        server.close()
        for conn in list(relay.connections):
            conn.abort()
        await server.wait_closed()

    if status is grpc.StatusCode.DEADLINE_EXCEEDED:
        return _result(None, ok=False, code='timed_out', message='The provider did not answer in time')
    if status is not None and not reached:
        # The proxy's own refusal: its status names why (no label, the rules, an unreachable store)
        return _result(None, ok=False, refusal=status.name, message=f'The proxy answered {status.name}')
    if status is not None:
        return _result(None, ok=False, code=status.name, message=f'gRPC {status.name}')
    problem = _status_problem(response) if test.status_field else None
    if problem is not None:
        return _result(None, ok=False, code='status_field', message=f'gRPC OK, but {problem}')
    return _result(None, ok=True, message='gRPC OK')


async def _run_login_test(
    ctype: CredentialType,
    targets: Sequence[str],
    *,
    grant_for: GrantFor,
    lane: Optional[LoginLane],
    needs: Sequence[str],
    audit: Callable[[str], None],
) -> Dict[str, Any]:
    """
    A login type's Test: each listed database logged in to as a run would, as each tier, and ``SELECT 1`` run.

    Args:
        ctype: The login type.
        targets: The databases to test (tier names are left out), first :data:`TEST_MAX_TARGETS`.
        grant_for: The grant for each database (:func:`row_grants`, or a form's).
        lane: The service's login lane; None where it runs none.
        needs: What the node the Test runs for needs of its database
            (:data:`NEED_PGVECTOR`); none for a connection's own Test.
        audit: Where each login's audit line goes.

    Returns:
        As :func:`run_connection_test`: one result per database and tier,
        ``{scope, tier, ok, refusal?, code?, pgvector?, message}``.
    """
    protocol = getattr(ctype, 'protocol', '')
    probe = _LOGIN_PROBES.get(protocol)
    if probe is None:
        return {
            'ok': False,
            'available': False,
            'message': f'A {protocol} connection cannot be tested yet',
            'results': [],
        }
    if lane is None:
        return {
            'ok': False,
            'available': False,
            'message': 'This egress proxy runs no login lane, so a database connection cannot be tested here',
            'results': [],
        }
    wanted = [target for target in targets if isinstance(target, str) and target and target not in LOGIN_TIERS]
    databases = wanted[:TEST_MAX_TARGETS]
    if not databases:
        return {
            'ok': False,
            'available': True,
            'message': f'The {ctype.name} connection lists no database to test: list one',
            'results': [],
        }

    loop = asyncio.get_running_loop()
    deadline = loop.time() + TEST_TOTAL
    results: List[Dict[str, Any]] = []
    for database in databases:
        # The connection's user, and its read-only user when it has one: each
        # reported apart, each only where a run could take it
        tiers = [tier for tier in (WRITE_SCOPE, READ_SCOPE) if tier == WRITE_SCOPE or ctype.read_tier is not None]
        refused_tiers: List[str] = []
        for tier in tiers:
            remaining = deadline - loop.time()
            if remaining <= 0:
                results.append(
                    _result(
                        database, tier=tier, ok=False, code='timed_out', message='The Test ran out of time before this'
                    )
                )
                continue
            # The grant for this database and tier, as a run's label asks for one tier
            try:
                grant = await asyncio.wait_for(grant_for(database, tier), timeout=remaining)
            except asyncio.TimeoutError:
                results.append(
                    _result(
                        database,
                        tier=tier,
                        ok=False,
                        code='timed_out',
                        message='The connection could not be read in time',
                    )
                )
                continue
            except IdentityError as error:
                if error.code == 'scope_not_granted':
                    # B2: a tier the connection's scopes do not allow: no login, reported once below
                    refused_tiers.append(tier)
                    continue
                results.append(_result(database, tier=tier, ok=False, refusal=error.code, message=str(error)))
                continue
            if grant is None:
                return {
                    'ok': False,
                    'available': True,
                    'message': 'The connection is gone or disabled',
                    'results': results,
                }
            tried: List[Tuple[str, Optional[str]]] = []
            # How far the login got: sent to wait for a place under the lane's gate, then holding one (its dials)
            queued = False
            placed: List[bool] = []
            # The statements that finished, as each does: only Postgres runs one past SELECT 1 (the
            # optional pgvector check) that the Test's time may cut off with the login's verdict in
            ran: Optional[List[Optional[str]]] = [] if protocol == 'postgres' else None
            try:
                # B1: the run's own decision (a database the connection does not allow: refused, no login)
                taken = lane.admit(grant, database)
                # Where the login goes, within what is left of the Test (the grant's lookup spent some of it)
                upstream = await asyncio.wait_for(
                    lane.upstream_for(ctype, grant, protocol, database, taken), timeout=max(0.0, deadline - loop.time())
                )
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                # A1: the run's own login budget, within what is left of the Test's;
                # each address waits its own bound or what is left of this
                budget = min(_LOGIN_BUDGETS[protocol], remaining)
                queued = True
                with login_budget(budget):
                    states = await asyncio.wait_for(
                        _gated_probe(lane, probe, upstream, _LOGIN_STATEMENTS[protocol], tried, placed, ran),
                        timeout=budget,
                    )
            except LoginRefused as refused:
                # a connection with no read-only user has no such tier to test, unless
                # its scopes allow no write login: then no run could log in at all
                if tier == READ_SCOPE and refused.code == 'no_read_user' and WRITE_SCOPE not in refused_tiers:
                    continue
                results.append(
                    _result(
                        database,
                        tier=tier,
                        ok=False,
                        refusal=refused.code,
                        message=refused.message + _skipped_words(tried),
                    )
                )
                audit(f'connection test: {protocol} {database} as {tier}: {refused.code}')
                continue
            except asyncio.TimeoutError:
                if not (placed and ran):
                    # Only a login that held its place and dialled says the database was slow: one
                    # still waiting for a place (other Tests held them all) never reached it
                    if placed:
                        late = 'The database did not answer in time'
                    elif queued:
                        late = 'The Test ran out of time waiting for a place to log in'
                    else:
                        late = 'The Test ran out of time before this'
                    results.append(
                        _result(database, tier=tier, ok=False, code='timed_out', message=late + _skipped_words(tried))
                    )
                    continue
                # Logged in and SELECT 1 answered; only the pgvector check was cut off: the login's
                # verdict stands, and that check said nothing (one state short, read by _login_result)
                states = list(ran or ())
            answered = next((where for where, why in tried if why is None), None) if upstream.alternates else None
            row = _login_result(database, tier, protocol, states, needs, answered=answered)
            row['message'] += _skipped_words(tried)
            results.append(row)
            audit(f'connection test: {protocol} {database} as {tier}: {"ok" if results[-1]["ok"] else "failed"}')
        if refused_tiers and len(refused_tiers) == len(tiers):
            # Neither tier: a run's login would be refused, so the Test fails as it would
            results.append(
                _result(
                    database,
                    ok=False,
                    refusal='no_scope',
                    message='The connection allows neither write nor read logins',
                )
            )
        else:
            for tier in refused_tiers:
                # A tier the connection does not allow is no failure of the database: it is not tested
                who = 'Read-only' if tier == READ_SCOPE else 'Write'
                results.append(
                    _result(
                        database,
                        tier=tier,
                        ok=True,
                        code='tier_not_allowed',
                        message=f"{who} logins are not allowed by the connection's scopes: not tested",
                    )
                )

    passed = bool(results) and all(result['ok'] for result in results)
    answer: Dict[str, Any] = {
        'ok': passed,
        'available': True,
        'message': 'passed' if passed else 'failed: ' + '; '.join(r['message'] for r in results if not r['ok']),
        'results': results,
    }
    if wanted[TEST_MAX_TARGETS:]:
        answer['untested'] = wanted[TEST_MAX_TARGETS:]
    return answer


async def _gated_probe(
    lane: LoginLane,
    probe: Callable[..., Awaitable[List[Optional[str]]]],
    upstream: Any,
    statements: Sequence[bytes],
    tried: List[Tuple[str, Optional[str]]],
    placed: List[bool],
    ran: Optional[List[Optional[str]]] = None,
) -> List[Optional[str]]:
    """
    One tier's login under the lane's gate, as a run's holds its engine's (every Test shares one); ``placed``: in.

    ``ran``, when given (Postgres), is filled with each statement's answer as it finishes.
    """
    async with lane.engine_login(_TEST_ENGINE):
        placed.append(True)
        if ran is None:
            return await probe(lane, upstream, statements, tried=tried)
        return await probe(lane, upstream, statements, tried=tried, ran=ran)


def _skipped_words(tried: Sequence[Tuple[str, Optional[str]]]) -> str:
    """The hosts of a list a Test skipped, each with the lane's words for why; empty when none was."""
    skipped = [f'{where}: {why}' for where, why in tried if why is not None]
    return f' (skipped {"; ".join(skipped)})' if skipped else ''


def _login_result(
    database: str,
    tier: str,
    protocol: str,
    states: Sequence[Optional[str]],
    needs: Sequence[str],
    *,
    answered: Optional[str] = None,
) -> Dict[str, Any]:
    """
    One database's result for one tier, from its statements' SQLSTATEs (None: ran).

    On Postgres the second (the pgvector check) is missing when the Test's
    time cut it off after SELECT 1 answered: the login's verdict stands.

    ``answered`` names a host list's host that answered (the connection's
    owner wrote the list: the Test's answer goes to the owner only, never to a node).
    """
    who = 'the read-only user' if tier == READ_SCOPE else "the connection's user"
    if answered is not None:
        who = f'{who}, on {answered},'
    if states[0] is not None:
        return _result(
            database,
            tier=tier,
            ok=False,
            code=states[0],
            message=f'{who} logged in, but SELECT 1 failed (SQLSTATE {states[0]})',
        )
    if protocol != 'postgres':
        return _result(database, tier=tier, ok=True, message=f'{who} logged in and ran SELECT 1')
    # pgvector: a fact reported always; a failure only for a node that needs it. With no second state the
    # Test's time cut the check off: it said nothing, as one that did not finish
    finished = len(states) > 1
    vector = states[1] if finished else None
    installed = finished and vector is None
    if installed:
        said = 'pgvector is installed'
    elif not finished:
        said = 'pgvector could not be checked in time'
    elif vector == UNDEFINED_OBJECT:
        said = 'pgvector is not installed, or not on the search_path'
    else:
        said = f'pgvector could not be checked (SQLSTATE {vector})'
    if NEED_PGVECTOR in needs and vector == UNDEFINED_OBJECT:
        return _result(
            database,
            tier=tier,
            ok=False,
            code='no_pgvector',
            pgvector=False,
            message=f'pgvector is not installed in {database}, or not on the search_path',
        )
    if NEED_PGVECTOR in needs and not installed:
        # The check did not finish (cancelled, no permission, out of time ...): no word on pgvector,
        # and no pass for a node that needs it
        if not finished:
            return _result(
                database,
                tier=tier,
                ok=False,
                code='timed_out',
                message=f'pgvector could not be checked in {database} in time',
            )
        return _result(
            database,
            tier=tier,
            ok=False,
            code=vector,
            message=f'pgvector could not be checked in {database} (SQLSTATE {vector})',
        )
    # pgvector named only when the check said: True it ran, False no such type; one that did not finish says neither
    fact = {'pgvector': installed} if installed or vector == UNDEFINED_OBJECT else {}
    return _result(database, tier=tier, ok=True, **fact, message=f'{who} logged in and ran SELECT 1; {said}')


def row_grants(ctype: CredentialType, row_id: str) -> GrantFor:
    """
    A saved connection's grants for its Test: its keyring row's, as a run's are built.

    Args:
        ctype: The connection's type.
        row_id: Its keyring row.

    Returns:
        The ``grant_for`` :func:`run_connection_test` takes: None when the row is gone or disabled.
    """

    async def grant_for(scope: Optional[str], tier: Optional[str] = None) -> Optional[Grant]:
        # A login Test asks for one tier, as a run's label does: a tier the
        # connection's scopes do not allow is refused here (scope_not_granted)
        return await grant_for_row(
            ctype,
            row_id,
            control_id=TEST_CONTROL_ID,
            account=TEST_ACCOUNT,
            names=(tier,) if tier else (),
            targets=(scope,) if scope is not None else (),
            asked=(tier,) if tier else (),
        )

    return grant_for


async def run_connection_test(
    ctype: CredentialType,
    targets: Sequence[str],
    *,
    grant_for: GrantFor,
    client: httpx.AsyncClient,
    tls_clients: Optional[TlsClients] = None,
    grpc_relay: Optional[GrpcRelayFor] = None,
    listing: bool = False,
    audit: Callable[[str], None] = lambda _line: None,
    linger: Optional[Callable[['asyncio.Future[Any]'], None]] = None,
    lane: Optional[LoginLane] = None,
    needs: Sequence[str] = (),
) -> Dict[str, Any]:
    """
    Run a connection's Test: its type's request, once per target, through the relay.

    Args:
        ctype: The connection's type, as the proxy serves it.
        targets: The targets to run a scoped test for, first
            :data:`TEST_MAX_TARGETS`; ignored for an unscoped one.
        grant_for: The grant each request is sent on: a saved
            connection's from :func:`row_grants`; one not saved yet from
            what its form holds, built by the caller and never written to
            the keyring. None from it: the connection is gone or disabled.
        client: The upstream client the HTTP relay sends with (the service's own).
        tls_clients: The listener's clients for a store's own TLS (O7): a
            connection with its own CA or its check off is tested on the
            client a run would use; None builds them for this Test from ``client``.
        grpc_relay: Makes the relay a gRPC test's call goes through, as the
            service's own is made; None where the service runs no gRPC
            listener, when a gRPC test is not available.
        listing: Run ``testList``, for a scope no single target stands for.
        audit: Where each request's audit line goes, marked as a test.
        linger: Given each gRPC Test's worker thread still running when the Test
            stops waiting for it (its time ran out, or the Test was cancelled):
            the thread ends on its call's own deadline, and the caller holds the
            connection's one-at-a-time guard until it has.
        lane: The service's login lane, for a login type's Test (:func:`_run_login_test`).
        needs: What the node the Test runs for needs of its database
            (``pgvector``); none for a connection's own Test.

    Returns:
        ``{ok, available, message, results}``: ``available`` False when the
        type declares no such test (``ok`` False then says nothing about the
        connection); ``results`` one per request, ``{scope?, ok, status?,
        code?, refusal?, message}``; ``untested`` the targets beyond
        :data:`TEST_MAX_TARGETS`, when there are any.
    """
    # A login type's Test is the protocol's own: a login and a query per database
    if getattr(ctype, 'protocol', None):
        return await _run_login_test(ctype, targets, grant_for=grant_for, lane=lane, needs=needs, audit=audit)
    test = ctype.test_list if listing else ctype.test
    if test is None:
        which = 'a listing test' if listing else 'a test'
        return {'ok': False, 'available': False, 'message': f'The {ctype.name} type declares no {which}', 'results': []}
    if test.grpc and grpc_relay is None:
        return {
            'ok': False,
            'available': False,
            'message': 'This egress proxy runs no gRPC listener, so a gRPC connection cannot be tested here',
            'results': [],
        }
    wanted = [target for target in targets if isinstance(target, str) and target]
    runs: List[Optional[str]] = list(wanted[:TEST_MAX_TARGETS]) if test.scoped else [None]
    if test.scoped and not runs:
        return {
            'ok': False,
            'available': True,
            'message': f'The {ctype.name} connection names no target to test: name one',
            'results': [],
        }

    loop = asyncio.get_running_loop()
    deadline = loop.time() + TEST_TOTAL
    # This Test's own engine token: no other process can name it to the relay
    token = secrets.token_urlsafe(32)
    results: List[Dict[str, Any]] = []
    stopped: List[str] = []
    for index, scope in enumerate(runs):
        remaining = deadline - loop.time()
        if remaining <= 0:
            results.append(_result(scope, ok=False, code='timed_out', message='The Test ran out of time before this'))
            continue
        # The grant's lookup spends the Test's time too (CodeRabbit on #3705)
        try:
            grant = await asyncio.wait_for(grant_for(scope), timeout=remaining)
        except asyncio.TimeoutError:
            results.append(
                _result(scope, ok=False, code='timed_out', message='The connection could not be read in time')
            )
            continue
        except IdentityError as error:
            results.append(_result(scope, ok=False, refusal=error.code, message=str(error)))
            continue
        if grant is None:
            gone = 'The connection is gone or disabled'
            if not results:
                return {'ok': False, 'available': True, 'message': gone, 'results': []}
            # Gone after some targets were tested: their results stand, and nothing more is sent
            results.append(_result(scope, ok=False, code='gone', message=gone))
            stopped = [target for target in runs[index + 1 :] if target is not None]
            break
        remaining = deadline - loop.time()
        if remaining <= 0:
            results.append(_result(scope, ok=False, code='timed_out', message='The Test ran out of time before this'))
            continue
        try:
            if test.grpc and grpc_relay is not None:
                results.append(await _send_grpc(ctype, test, grant, grpc_relay, audit, deadline, token, linger))
            else:
                results.append(
                    await asyncio.wait_for(
                        _send(ctype, test, grant, scope, client, tls_clients, audit, token),
                        timeout=min(TEST_TIMEOUT, remaining),
                    )
                )
        except asyncio.TimeoutError:
            results.append(_result(scope, ok=False, code='timed_out', message='The provider did not answer in time'))
        except httpx.HTTPError as error:
            results.append(
                _result(scope, ok=False, code='unreachable', message=f'The request failed: {type(error).__name__}')
            )

    answer: Dict[str, Any] = {
        'ok': bool(results) and all(result['ok'] for result in results),
        'available': True,
        'message': 'passed'
        if results and all(result['ok'] for result in results)
        else 'failed: ' + '; '.join(result['message'] for result in results if not result['ok']),
        'results': results,
    }
    untested = [*stopped, *(wanted[TEST_MAX_TARGETS:] if test.scoped else [])]
    if untested:
        answer['untested'] = untested
    return answer
