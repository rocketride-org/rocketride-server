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

A login type (a database: postgres, mysql, mariadb, redis) takes no ``test``
member: its Test is the protocol's own (:func:`_run_login_test`, postgres
item 14 and the old database nodes' save-time probe). For each database
the connection lists it logs in through the login lane's own code, exactly
as a run: the run's decision first (``LoginLane.admit``: a database the
connection does not allow, or a tier its scopes do not, is refused with no
login), then ``upstream_for`` and ``open``, the lane's TLS policy, the
database's own login (its key derived in the lane's one pool, under the
lane's gate for a Test's logins) and a host list walked as the terminator
walks it. It logs in as the connection's user and its read-only user, each
tier its scopes allow (each reported apart; a tier they allow that the
connection cannot serve, a read tier with no read-only user, fails with the
run's own refusal), and runs ``SELECT 1`` (on Redis
``PING``, in each db index the connection lists); on Postgres also
``SELECT NULL::vector``, reporting whether pgvector is installed. A
database fails for lacking pgvector only when the Test runs for a node
that needs it (``needs``). The answer names the lane's fixed
words and SQLSTATEs, never the database's own message.

Bounded: :data:`TEST_TIMEOUT` seconds per request (a database's login: a
run's own login budget for each tier's walk of its hosts, each address its
connect timeout or what is left), at most :data:`TEST_MAX_TARGETS` targets
and :data:`TEST_TOTAL` seconds in all, none retried (a connection that
lists origins, ``originList``, goes on to its next origin within the one
request, as a run's does, only while nothing was sent, and its answer names
the origin that answered). The answer names, per target, whether it passed, the status, the
provider's own error code (``x-ms-error-code``, S3's ``<Code>``, a gRPC
status's name, Milvus's status code) or the proxy's refusal code, and a
sentence; never a body, a header's value, a provider's message, a signature
or a secret.

A type that serves its gRPC address too (``grpcOrigin``, Weaviate) is
tested on both lanes, each reported apart (``check``: ``rest`` or ``grpc``,
``address``: where it went, never the key): its REST half by its ``test``,
or by :data:`READY_TEST` (``GET /v1/.well-known/ready``, as Weaviate's
client checks it) when it declares none; its gRPC address by
``grpc.health.v1.Health/Check`` (:data:`HEALTH_TEST`), through the gRPC
relay as a run's call goes, which passes when the service answers
``SERVING``. The type's rules judge both, as they judge every request.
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
from .login import redis as redis_login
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

#: The statements a login Test runs in each database, by protocol: a query; on Postgres, pgvector's presence.
_LOGIN_STATEMENTS = {
    'postgres': (b'SELECT 1', b'SELECT NULL::vector'),
    'mysql': (b'SELECT 1',),
    'mariadb': (b'SELECT 1',),
    'redis': (b'PING',),
}

#: What a protocol's first statement is called in a Test's answer, and what names its failure
_LOGIN_CHECKS = {'redis': ('PING', 'error')}

#: Each protocol's login budget, a run's (its terminator's LOGIN_TIMEOUT): a Test's walk of one tier has
#: as long, within TEST_TOTAL, so it reaches every host a run's login would
_LOGIN_BUDGETS = {
    'postgres': postgres_login.LOGIN_TIMEOUT,
    'mysql': mysql_login.LOGIN_TIMEOUT,
    'mariadb': mysql_login.LOGIN_TIMEOUT,
    'redis': redis_login.LOGIN_TIMEOUT,
}

#: Each protocol's probe: logs in as a run does and runs the statements (``login.postgres.probe``, ``login.mysql.probe``).
_LOGIN_PROBES = {
    'postgres': postgres_login.probe,
    'mysql': mysql_login.probe,
    'mariadb': mysql_login.probe,
    'redis': redis_login.probe,
}

#: The SQLSTATE ``SELECT NULL::vector`` fails with where the vector type does not exist: pgvector is not installed.
UNDEFINED_OBJECT = '42704'

#: What a node declares it needs of its database, which a Test then fails a database for lacking.
NEED_PGVECTOR = 'pgvector'

#: How much of a provider's error body is read for its code (never returned).
_CODE_BYTES = 4096

#: S3's error code in its XML body.
_S3_CODE = re.compile(rb'<Code>([A-Za-z0-9._-]{1,64})</Code>')

#: An Azure error code as x-ms-error-code names one (``ContainerNotFound``): any other header text is not returned.
_AZURE_CODE = re.compile(r'[A-Za-z][A-Za-z0-9]{0,63}')

#: The REST check of a type that serves its gRPC address too (``grpcOrigin``) and declares no
#: test: Weaviate's readiness, as its client checks it (``/v1`` and ``/.well-known/ready``).
READY_TEST = TypeTest(method='GET', path='/v1/.well-known/ready')

#: The gRPC check of such a type, at its gRPC address: gRPC's own health service, an empty request.
HEALTH_SERVICE = 'grpc.health.v1.Health'
HEALTH_TEST = TypeTest(grpc=f'/{HEALTH_SERVICE}/Check')

#: grpc.health.v1's serving statuses, by number; SERVING passes.
_HEALTH_STATUSES = {0: 'UNKNOWN', 1: 'SERVING', 2: 'NOT_SERVING', 3: 'SERVICE_UNKNOWN'}
_SERVING = 1


class _HealthTypes(CredentialTypes):
    """A gRPC check's table: the one type, which also takes gRPC's health service for the check (no type lists it)."""

    def __init__(self, ctype: CredentialType) -> None:
        super().__init__([ctype])
        self._ctype = ctype

    def for_grpc_service(self, service: str) -> Optional[CredentialType]:
        return self._ctype if service == HEALTH_SERVICE else super().for_grpc_service(service)


def _health_problem(response: bytes) -> Optional[str]:
    """What a health check's answer says is wrong (its status, field 1, not SERVING), or None when it serves."""
    try:
        found = _fields(response).get(1, [])
    except ValueError:
        return 'an answer that is not a health check response'
    if any(wire != 0 for wire, _ in found):
        return 'an answer that is not a health check response'
    status = found[-1][1] if found else 0
    if status == _SERVING:
        return None
    return f'the health service answered {_HEALTH_STATUSES.get(status, str(status))}'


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
    """
    Send one test request through the relay app; its answer, read for its status and code only.

    A connection that lists origins (``originList``) is tried as a run's
    request is: its current origin, then the next only while nothing was
    sent (``http_relay.CurrentOrigins``, the relay's own). Its answer then
    names the origin that answered, or the last one tried, as
    ``scheme://host[:port]``.
    """
    reached: List[str] = []

    def meter(_grant: Grant, traffic: Traffic) -> None:
        # The run's audit line, marked as a connection test; nothing is booked on a control
        reached.append(traffic.origin)
        audit(f'connection test: {traffic.audit()}')

    def tried(result: Dict[str, Any]) -> Dict[str, Any]:
        # Which of a list's origins the relay went to last: the one that answered, when one did
        if len(grant.origins) > 1 and reached:
            result['origin'] = reached[-1]
        return result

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
        return tried(
            _result(scope, ok=False, status=status, refusal=refusal or 'refused', message=message or f'HTTP {status}')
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
    return tried(_result(scope, ok=passed, status=status, **({'code': code} if code else {}), message=message))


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
    types: Optional[CredentialTypes] = None,
    problem_of: Optional[Callable[[bytes], Optional[str]]] = None,
) -> Dict[str, Any]:
    """
    Make the one gRPC call through a relay holding the Test's grant alone; its answer, read for its status only.

    ``types`` is the relay's table (the type alone, unless given: a
    ``grpcOrigin`` type's health check's, :class:`_HealthTypes`), and
    ``problem_of`` reads an OK answer for what it says is wrong (the health
    status), in place of the test's ``statusField``.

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

    relay = relay_for(_OneGrant(grant, token), types if types is not None else CredentialTypes([ctype]), meter)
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
    if problem_of is not None:
        problem = problem_of(response)
        if problem is not None:
            return _result(None, ok=False, code='health', message=f'gRPC OK, but {problem}')
        return _result(None, ok=True, message='gRPC OK')
    problem = _status_problem(response) if test.status_field else None
    if problem is not None:
        return _result(None, ok=False, code='status_field', message=f'gRPC OK, but {problem}')
    return _result(None, ok=True, message='gRPC OK')


async def _grpc_check(
    ctype: CredentialType,
    grant: Grant,
    relay_for: Optional[GrpcRelayFor],
    audit: Callable[[str], None],
    deadline: float,
    token: str,
    linger: Optional[Callable[['asyncio.Future[Any]'], None]],
) -> Dict[str, Any]:
    """
    A ``grpcOrigin`` type's gRPC check: gRPC's health service at the connection's gRPC address, through the gRPC relay.

    Args:
        ctype: The type.
        grant: The connection's grant (its ``grpc_origin``).
        relay_for: Makes the relay, as for a gRPC test; None where the service runs no gRPC listener.
        audit: Where the call's audit line goes.
        deadline: The Test's deadline, on the running loop's clock.
        token: The Test's engine token.
        linger: As for :func:`_send_grpc`.

    Returns:
        One result, ``check`` ``grpc`` and ``address`` the gRPC address,
        its message naming that address (never the key).
    """
    address = grant.grpc_origin
    remaining = deadline - asyncio.get_running_loop().time()
    if relay_for is None:
        result = _result(
            None,
            ok=False,
            code='unavailable',
            message='this egress proxy runs no gRPC listener, so the gRPC address cannot be tested here',
        )
    elif remaining <= 0:
        result = _result(None, ok=False, code='timed_out', message='The Test ran out of time before this')
    else:
        try:
            result = await _send_grpc(
                ctype,
                HEALTH_TEST,
                grant,
                relay_for,
                audit,
                deadline,
                token,
                linger,
                types=_HealthTypes(ctype),
                problem_of=_health_problem,
            )
        except asyncio.TimeoutError:
            result = _result(None, ok=False, code='timed_out', message='The provider did not answer in time')
    result.update(check='grpc', address=address)
    result['message'] = f'gRPC at {address}: {result["message"]}'
    return result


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
        # The connection's user, and its read-only user where its type has one: each
        # reported apart, each tier its scopes allow tested as a run would take it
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
            try:
                # B1: the run's own decision (a database the connection does not allow: refused, no login)
                taken = lane.admit(grant, database)
                upstream = await lane.upstream_for(ctype, grant, protocol, database, taken)
                # A1: the run's own login budget, within what is left of the Test's;
                # each address waits its own bound or what is left of this
                budget = min(_LOGIN_BUDGETS[protocol], remaining)
                with login_budget(budget):
                    states = await asyncio.wait_for(
                        _gated_probe(lane, probe, upstream, _LOGIN_STATEMENTS[protocol], tried), timeout=budget
                    )
            except LoginRefused as refused:
                # Every refusal fails its tier in the run's own words, whatever its code: a
                # tier the scopes allow is one a run may ask for, so one the connection cannot
                # serve (no read-only user: no_read_user) is a run refused, never left out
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
                results.append(
                    _result(
                        database,
                        tier=tier,
                        ok=False,
                        code='timed_out',
                        message='The database did not answer in time' + _skipped_words(tried),
                    )
                )
                continue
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
) -> List[Optional[str]]:
    """One tier's login under the lane's gate, as a run's holds its engine's (every Test shares one)."""
    async with lane.engine_login(_TEST_ENGINE):
        return await probe(lane, upstream, statements, tried=tried)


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

    ``answered`` names a host list's host that answered (the connection's
    owner wrote the list: the Test's answer goes to the owner only, never to a node).
    """
    who = 'the read-only user' if tier == READ_SCOPE else "the connection's user"
    if answered is not None:
        who = f'{who}, on {answered},'
    check, failure = _LOGIN_CHECKS.get(protocol, ('SELECT 1', 'SQLSTATE'))
    if states[0] is not None:
        return _result(
            database,
            tier=tier,
            ok=False,
            code=states[0],
            message=f'{who} logged in, but {check} failed ({failure} {states[0]})',
        )
    if protocol != 'postgres':
        return _result(database, tier=tier, ok=True, message=f'{who} logged in and ran {check}')
    # pgvector: a fact reported always; a failure only for a node that needs it
    vector = states[1]
    installed = vector is None
    if installed:
        said = 'pgvector is installed'
    elif vector == UNDEFINED_OBJECT:
        said = 'pgvector is not installed'
    else:
        said = f'pgvector could not be checked (SQLSTATE {vector})'
    if NEED_PGVECTOR in needs and not installed:
        return _result(
            database,
            tier=tier,
            ok=False,
            code='no_pgvector',
            pgvector=False,
            message=f'pgvector is not installed in {database}',
        )
    return _result(
        database, tier=tier, ok=True, pgvector=installed, message=f'{who} logged in and ran SELECT 1; {said}'
    )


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
        code?, refusal?, message, origin?}`` (``origin``: for a connection
        that lists origins, the one that answered or was tried last);
        ``untested`` the targets beyond
        :data:`TEST_MAX_TARGETS`, when there are any.
    """
    # A login type's Test is the protocol's own: a login and a query per database
    if getattr(ctype, 'protocol', None):
        return await _run_login_test(ctype, targets, grant_for=grant_for, lane=lane, needs=needs, audit=audit)
    test = ctype.test_list if listing else ctype.test
    # A type that serves its gRPC address too (grpcOrigin): its REST half checked by its test, or
    # by Weaviate's readiness when it declares none; its gRPC address by the health service below
    both = ctype.grpc_origin is not None
    if test is None and both and not listing:
        test = READY_TEST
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
    # The last grant read: a grpcOrigin type's gRPC check goes on it
    held: Optional[Grant] = None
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
        held = grant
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
        if both:
            # Which lane and address each result is of: the REST origin here
            results[-1].update(check='rest', address=grant.origin)
            results[-1]['message'] = f'REST at {grant.origin}: {results[-1]["message"]}'

    # A grpcOrigin type's gRPC address, checked apart on the last grant read (none read: the
    # REST results say why, and there is nothing to check it with)
    if both and held is not None:
        results.append(await _grpc_check(ctype, held, grpc_relay, audit, deadline, token, linger))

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
