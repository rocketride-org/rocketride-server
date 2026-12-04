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
Unit tests for a type's ``originList``: a connection's field holding several origins, and the relay failing over among them.

python-arango's endpoint list (graph_arango's parity): its client sent each
request to one coordinator and moved to the next only on a connection error,
staying there. The field's list is checked as a connection is saved and as its
grant is built (each origin as one is); the relay goes on to the next origin
only on upstream_unreachable or upstream_timeout, before anything was sent,
and the one that answers is the row's current origin. The upstream is a
stand-in transport whose hosts each answer, cannot be reached, or take the
request and then fail; the relay app is the real one, called in process.
"""

from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest

from ai.egress import http_relay
from ai.egress.connection_test import row_grants, run_connection_test
from ai.egress.credential_types import (
    ConnectionFieldError,
    CredentialTypes,
    connection_origins,
    normalize_connection_fields,
    parse_type,
)
from ai.egress.destination import DestinationRefused, NameUnresolved
from ai.egress.http_relay import CurrentOrigins, create_http_app, create_upstream_client
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.keyring import AccountRef, set_keyring_backend
from ai.egress.label import Label
from ai.egress.task_identity import _origin, _origins, grant_for_row

from .types_fixture import bearer

CONTROL = '0123456789abcdef0123456789abcdef'
ENGINE_TOKEN = 'engine-token-origin-list'

#: The connection's key: it must never reach an answer, an audit line or a refusal.
KEY = 'ak-REAL-arango-key'

#: Three coordinators, as a connection's url field lists them.
A, B, C = 'https://a.example.com', 'https://b.example.com:8530', 'https://c.example.com/db'
ORIGINS = (A, B, C)

#: A type whose origin field may hold up to three origins (ArangoDB's coordinators).
LISTED = parse_type('arango', bearer(originList=3))


# ==== The stand-in coordinators and the relay ===========================================


class _Coordinators(httpx.AsyncBaseTransport):
    """
    Stand-in upstreams, by host: each answers, or fails as a real connection would.

    ``unreachable`` and ``connect_timeout`` fail before anything is sent
    (the body is never read); ``pool_timeout`` is the proxy's own pool with
    no connection free, before anything is sent; ``unresolved`` and ``refused``
    are the destination check's refusals; ``broken`` and ``slow`` take the
    request (its body read) and then break off or go silent; ``taken`` reads
    the body and then fails to connect, which no real transport does.
    """

    def __init__(self, **behaviour: str) -> None:
        self.behaviour = behaviour
        self.tried = []
        self.bodies = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.tried.append(host)
        what = self.behaviour.get(host.split('.', 1)[0], 'answer')
        if what == 'unreachable':
            raise httpx.ConnectError('All connection attempts failed', request=request)
        if what == 'connect_timeout':
            raise httpx.ConnectTimeout('timed out', request=request)
        if what == 'pool_timeout':
            raise httpx.PoolTimeout('no connection free', request=request)
        if what == 'unresolved':
            raise NameUnresolved(f'{host!r} does not resolve: [Errno -2] Name or service not known')
        if what == 'refused':
            raise DestinationRefused(f'Open egress does not reach {host} (10.0.0.5 is a private address)')
        body = await request.aread()
        if what == 'broken':
            raise httpx.RemoteProtocolError('Server disconnected without sending a response.', request=request)
        if what == 'slow':
            raise httpx.ReadTimeout('timed out', request=request)
        if what == 'taken':
            raise httpx.ConnectError('All connection attempts failed', request=request)
        self.bodies.append(body)
        answer = {'host': host, 'path': request.url.path, 'authorization': request.headers.get('authorization')}
        return httpx.Response(200, json=answer)


class _Identity:
    """Knows one engine; grants each account the grant it was given."""

    def __init__(self, **grants: Grant) -> None:
        self.grants = grants

    async def engine_for(self, token, peer):
        if token != ENGINE_TOKEN:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        return self.grants[label.account]


def _grant(account='work', row_id='row-1', origins=ORIGINS):
    """A connection of the listed type: its origins in order, the first its origin."""
    control = Label(CONTROL, account).control_id
    return Grant(control, account, 'arango', origins[0], {'apikey': KEY}, row_id=row_id, origins=origins)


def _relay(upstream, identity, rotation, metered):
    """The real relay app on the stand-in upstream, its meter recording each request's traffic."""

    def meter(grant, traffic):
        metered.append((grant, traffic))

    return create_http_app(
        identity=identity,
        types=CredentialTypes([LISTED]),
        client=httpx.AsyncClient(transport=upstream),
        meter=meter,
        current_origins=rotation,
    )


def _calls(app, *requests):
    """Send each ``(account, method, body)`` through the relay in turn; the responses, each read whole."""

    async def run():
        answers = []
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://proxy') as engine:
            for account, method, body in requests:
                headers = {'x-rr-credential': str(Label(CONTROL, account)), 'x-rr-engine': ENGINE_TOKEN}
                answers.append(await engine.request(method, '/h/arango/_api/version', headers=headers, content=body))
        return answers

    return asyncio.run(run())


def _send(upstream, *requests, rotation=None, grants=None):
    """Requests through a relay on the upstream; the responses, the meter's records and the current origins."""
    rotation = rotation if rotation is not None else CurrentOrigins()
    metered = []
    identity = _Identity(**(grants or {'work': _grant(), 'other': _grant('other', 'row-2')}))
    answers = _calls(_relay(upstream, identity, rotation, metered), *(requests or (('work', 'GET', None),)))
    return answers, metered, rotation


# ==== Failover: only when nothing went out ===============================================


@pytest.mark.parametrize('failure', ['unreachable', 'connect_timeout'])
def test_a_request_goes_on_to_the_next_origin_when_its_current_one_cannot_be_reached(failure):
    upstream = _Coordinators(a=failure)
    (response,), metered, rotation = _send(upstream)

    assert response.status_code == 200
    assert response.json() == {'host': 'b.example.com', 'path': '/_api/version', 'authorization': f'Bearer {KEY}'}
    # Each tried once, in list order; the one that answered is the row's current origin
    assert upstream.tried == ['a.example.com', 'b.example.com']
    assert rotation.order(_grant()) == (B, C, A)
    # Booked and audited once, at the origin it went to
    ((grant, traffic),) = metered
    assert (traffic.status, traffic.origin, traffic.path) == (200, B, '/_api/version')
    assert grant.origin == B and grant.origins == ORIGINS
    assert 'origin=https://b.example.com:8530 ' in traffic.audit() and KEY not in traffic.audit()


def test_no_connection_free_in_the_proxys_own_pool_is_answered_never_sent_and_moves_no_origin():
    # A local condition (R269 item 8): it says nothing of the origin, so no other is tried and
    # none becomes current. It keeps its old answer, 504 upstream_timeout, which the nodes read
    # as never sent and retry. Its pair: a connect timeout (above) still fails over
    upstream = _Coordinators(a='pool_timeout')
    (response,), metered, rotation = _send(upstream, ('work', 'POST', b'{"query": "RETURN 1"}'))

    assert (response.status_code, response.json()) == (
        504,
        {
            'error': 'upstream_timeout',
            'message': 'The egress proxy had no connection free for arango in time; nothing was sent',
        },
    )
    assert upstream.tried == ['a.example.com'] and upstream.bodies == []
    assert len(rotation) == 0 and rotation.order(_grant()) == ORIGINS
    ((_, traffic),) = metered
    assert (traffic.status, traffic.origin) == (504, A)


def test_no_connection_free_leaves_a_row_on_the_origin_it_was_current_at():
    # A row already moved to b stays on b: a busy pool neither moves it on nor back
    rotation = CurrentOrigins()
    rotation.answered(_grant(), B)
    upstream = _Coordinators(b='pool_timeout')
    (response,), _, _ = _send(upstream, rotation=rotation)

    assert (response.status_code, response.json()['error']) == (504, 'upstream_timeout')
    assert upstream.tried == ['b.example.com']
    assert rotation.order(_grant()) == (B, C, A)


def test_a_name_that_does_not_resolve_is_skipped_as_the_login_lanes_host_list_skips_one():
    upstream = _Coordinators(a='unresolved')
    (response,), _, _ = _send(upstream)
    assert response.status_code == 200 and upstream.tried == ['a.example.com', 'b.example.com']


@pytest.mark.parametrize(
    'failure, status, code',
    [('broken', 502, 'upstream_broken'), ('slow', 504, 'upstream_slow')],
    ids=['broke off once sent', 'silent once sent'],
)
def test_a_request_that_reached_its_origin_never_goes_to_another(failure, status, code):
    # It may have been acted on: sending it again elsewhere could run it twice
    upstream = _Coordinators(a=failure)
    (response,), metered, rotation = _send(upstream, ('work', 'POST', b'{"query": "RETURN 1"}'))
    assert (response.status_code, response.json()['error']) == (status, code)
    assert upstream.tried == ['a.example.com']
    assert len(rotation) == 0 and metered[0][1].origin == A


def test_a_request_whose_body_began_to_go_out_never_goes_to_another_whatever_the_transport_says():
    upstream = _Coordinators(a='taken')
    (response,), _, _ = _send(upstream, ('work', 'POST', b'{"query": "RETURN 1"}'))
    assert (response.status_code, response.json()['error']) == (502, 'upstream_unreachable')
    assert upstream.tried == ['a.example.com']


def test_a_request_with_a_body_that_never_went_out_reaches_the_next_origin_whole():
    upstream = _Coordinators(a='unreachable')
    (response,), metered, _ = _send(upstream, ('work', 'POST', b'{"query": "RETURN 1"}'))
    assert response.status_code == 200 and upstream.tried == ['a.example.com', 'b.example.com']
    assert upstream.bodies == [b'{"query": "RETURN 1"}']
    assert metered[0][1].bytes_out == len(b'{"query": "RETURN 1"}')


def test_a_refused_destination_is_refused_as_today_and_no_other_origin_is_tried():
    upstream = _Coordinators(a='refused')
    (response,), metered, _ = _send(upstream)
    assert (response.status_code, response.json()['error']) == (403, 'destination_refused')
    assert upstream.tried == ['a.example.com'] and metered[0][1].status == 403


# ==== Stickiness: per keyring row, process-local =========================================


def test_the_origin_that_answered_stays_current_for_the_rows_next_requests_and_no_other_rows():
    upstream = _Coordinators(a='unreachable')
    rotation = CurrentOrigins()
    _send(upstream, rotation=rotation)
    assert upstream.tried == ['a.example.com', 'b.example.com']

    # a answers again, but the row stays on b, as python-arango's resolver stayed on its host
    upstream.behaviour.clear()
    upstream.tried.clear()
    answers, _, _ = _send(upstream, ('work', 'GET', None), ('work', 'GET', None), rotation=rotation)
    assert [answer.json()['host'] for answer in answers] == ['b.example.com', 'b.example.com']

    # another row with the same origins starts at its first
    upstream.tried.clear()
    (answer,), _, _ = _send(upstream, ('other', 'GET', None), rotation=rotation)
    assert answer.json()['host'] == 'a.example.com' and upstream.tried == ['a.example.com']


def test_each_origin_is_tried_once_in_list_order_after_the_current_one_wrapping():
    rotation = CurrentOrigins()
    rotation.answered(_grant(), B)
    upstream = _Coordinators(b='unreachable', c='connect_timeout')
    (response,), _, _ = _send(upstream, rotation=rotation)
    assert response.json()['host'] == 'a.example.com'
    assert upstream.tried == ['b.example.com', 'c.example.com', 'a.example.com']
    # Back at its first origin, the row holds no entry
    assert len(rotation) == 0 and rotation.order(_grant()) == ORIGINS


@pytest.mark.parametrize(
    'last, status, code, words',
    [
        ('unreachable', 502, 'upstream_unreachable', 'arango could not be reached: '),
        ('connect_timeout', 504, 'upstream_timeout', 'arango did not answer in time'),
        ('unresolved', 403, 'destination_refused', 'does not resolve'),
    ],
)
def test_when_every_origin_fails_the_answer_is_the_last_ones_as_a_single_origin_gives_it(last, status, code, words):
    upstream = _Coordinators(a='connect_timeout', b='unreachable', c=last)
    (response,), metered, rotation = _send(upstream)
    assert (response.status_code, response.json()['error']) == (status, code)
    assert words in response.json()['message'] and KEY not in response.text
    assert upstream.tried == ['a.example.com', 'b.example.com', 'c.example.com']
    # Booked once, at the last origin tried; the current origin is unchanged
    ((_, traffic),) = metered
    assert (traffic.status, traffic.origin, traffic.path) == (status, 'https://c.example.com', '/db/_api/version')
    assert len(rotation) == 0


def test_a_field_holding_one_origin_behaves_as_today():
    upstream = _Coordinators(a='unreachable')
    rotation = CurrentOrigins()
    (response,), metered, _ = _send(upstream, rotation=rotation, grants={'work': _grant(origins=(A,))})
    assert (response.status_code, response.json()['error']) == (502, 'upstream_unreachable')
    assert upstream.tried == ['a.example.com'] and len(rotation) == 0
    assert metered[0][0].origins == (A,)


def test_a_grant_of_no_row_starts_at_its_first_origin_every_time():
    upstream = _Coordinators(a='unreachable')
    rotation = CurrentOrigins()
    grants = {'work': _grant(row_id='')}
    _send(upstream, ('work', 'GET', None), ('work', 'GET', None), rotation=rotation, grants=grants)
    assert upstream.tried == ['a.example.com', 'b.example.com'] * 2 and len(rotation) == 0


def test_the_current_origins_are_bounded_the_row_used_longest_ago_dropped_first():
    rotation = CurrentOrigins(bound=2)
    for row in ('row-1', 'row-2', 'row-3'):
        rotation.answered(_grant(row_id=row), B)
    assert len(rotation) == 2
    assert rotation.order(_grant(row_id='row-1')) == ORIGINS
    assert rotation.order(_grant(row_id='row-3')) == (B, C, A)


def test_a_row_whose_list_no_longer_names_its_current_origin_starts_at_its_first():
    rotation = CurrentOrigins()
    rotation.answered(_grant(), C)
    assert rotation.order(_grant(origins=(A, B))) == (A, B)


def test_the_process_shares_one_set_of_current_origins_by_default():
    assert http_relay.MAX_CURRENT_ORIGINS == 10_000
    assert isinstance(http_relay.CURRENT_ORIGINS, CurrentOrigins)


# ==== The destination check, per origin ==================================================


def _dead_port():
    """A loopback port nothing listens on."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def _through_public_only(origins, allow_private):
    """One request through the relay on the real public-only upstream client; the response."""

    async def run():
        client = create_upstream_client(http2=False, public_only=True, allow_private=allow_private)
        app = create_http_app(
            identity=_Identity(work=_grant(origins=origins)),
            types=CredentialTypes([LISTED]),
            client=client,
            current_origins=CurrentOrigins(),
        )
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url='http://proxy') as engine:
                headers = {'x-rr-credential': str(Label(CONTROL, 'work')), 'x-rr-engine': ENGINE_TOKEN}
                return await engine.get('/h/arango/_api/version', headers=headers)
        finally:
            await client.aclose()

    return asyncio.run(run())


def test_a_private_address_in_the_list_is_refused_as_a_single_one_is():
    response = _through_public_only(('https://10.0.0.5:8529', 'https://127.0.0.1:8529'), allow_private=False)
    assert (response.status_code, response.json()['error']) == (403, 'destination_refused')
    assert '10.0.0.5' in response.json()['message']


def test_the_origin_failed_over_to_meets_the_destination_check_as_any_origin_does():
    # The first cannot be reached; the next is a metadata address, refused even where private ones pass
    response = _through_public_only((f'http://127.0.0.1:{_dead_port()}', 'http://169.254.169.254'), allow_private=True)
    assert (response.status_code, response.json()['error']) == (403, 'destination_refused')
    assert '169.254.169.254' in response.json()['message']


# ==== The field: up to N origins, each checked as one is =================================


def test_a_list_field_holds_up_to_its_types_count_each_read_as_a_single_origin_is():
    held = ' https://a.example.com/ ,https://b.example.com:8530,  http://10.0.0.3:8529/db/ '
    assert connection_origins(LISTED, held) == (
        'https://a.example.com',
        'https://b.example.com:8530',
        'http://10.0.0.3:8529/db',
    )
    assert connection_origins(LISTED, 'https://a.example.com/') == ('https://a.example.com',)


@pytest.mark.parametrize(
    'held, words',
    [
        (
            'https://a.example.com,https://b.example.com,https://c.example.com,https://d.example.com',
            'url lists 4 origins, and the arango type takes 3 at most',
        ),
        ('https://a.example.com,,https://b.example.com', 'url holds an empty origin between its commas'),
        ('https://a.example.com,', 'url holds an empty origin between its commas'),
        (
            'https://a.example.com, https://A.example.com:443/',
            'url lists one origin twice: its origins 1 and 2',
        ),
        (
            'https://a.example.com,ftp://b.example.com',
            'url holds its origin 2 that is not an http or https URL (scheme, host, optional port and base path)',
        ),
        ('https://a.example.com,https://user@b.example.com', 'url holds its origin 2 that is not an http or https URL'),
        ('ftp://b.example.com', 'url holds its origin that is not an http or https URL'),
        (7, 'url is up to 3 http or https URLs, separated by commas'),
    ],
)
def test_a_list_its_type_does_not_take_is_refused_naming_the_field_never_a_value(held, words):
    with pytest.raises(ConnectionFieldError) as refused:
        connection_origins(LISTED, held)
    assert refused.value.field == 'url' and words in str(refused.value)
    assert 'b.example.com' not in str(refused.value) and 'user@' not in str(refused.value)


def test_two_origins_one_naming_the_types_default_port_are_one_listed_twice():
    arango = parse_type('arango', bearer(originList=2, defaultPort=8529))
    with pytest.raises(ConnectionFieldError, match='lists one origin twice'):
        connection_origins(arango, 'http://db.example.com:8529,http://db.example.com')


def test_a_save_checks_a_list_field_and_keeps_it_as_given():
    held = 'https://a.example.com, https://b.example.com:8530'
    assert normalize_connection_fields(LISTED, {'url': held}) == {'url': held}
    assert normalize_connection_fields(LISTED, {'url': ''}) == {'url': ''}
    with pytest.raises(ConnectionFieldError) as refused:
        normalize_connection_fields(LISTED, {'url': 'https://a.example.com,https://a.example.com'})
    assert refused.value.field == 'url'
    # A type with no list checks no origin field as it is saved, as before
    assert normalize_connection_fields(parse_type('acme', bearer()), {'url': 'a,,b'}) == {'url': 'a,,b'}


# ==== Identity: the grant carries every origin, its origin the first =====================


def test_the_grants_origins_are_the_list_in_order_with_the_types_default_port_written_in():
    assert _origins(LISTED, {'url': f'{A}, {B} ,{C}/'}) == ORIGINS
    arango = parse_type('arango', bearer(originList=2, defaultPort=8529))
    assert _origins(arango, {'url': 'http://a.internal,http://b.internal:9000'}) == (
        'http://a.internal:8529',
        'http://b.internal:9000',
    )


def test_a_field_holding_one_origin_is_read_exactly_as_today():
    for held in ('https://a.example.com/', 'http://10.0.0.3:8529/db'):
        assert _origins(LISTED, {'url': held}) == (_origin(LISTED, {'url': held}),)
    with pytest.raises(IdentityError) as refused:
        _origins(LISTED, {'url': 'ftp://a.example.com'})
    assert refused.value.code == 'bad_origin' and 'is not an http or https URL' in str(refused.value)


def test_a_list_its_type_does_not_take_is_refused_as_the_grant_is_built():
    with pytest.raises(IdentityError) as refused:
        _origins(LISTED, {'url': 'https://a.example.com,,https://secret-host.example.com'})
    assert refused.value.code == 'bad_origin' and refused.value.status == 403
    assert 'url holds an empty origin' in str(refused.value) and 'secret-host' not in str(refused.value)


def test_a_grant_made_with_one_origin_lists_it_alone():
    grant = Grant('=control/x', 'work', 'arango', A, {})
    assert grant.origins == (A,)


class _Keyring:
    """The connection row-1 of the listed type, its url field holding three origins."""

    def __init__(self, url=f'{A},{B},{C}'):
        self.row = AccountRef('row-1', 'user', 'arango', 'coordinators', '', {'url': url}, ())

    def get(self, row_id):
        return self.row if row_id == 'row-1' else None

    def secret(self, row_id):
        if row_id != 'row-1':
            raise KeyError(row_id)
        return json.dumps({'apikey': KEY})


@pytest.fixture
def keyring():
    ring = _Keyring()
    set_keyring_backend(ring)
    yield ring
    set_keyring_backend(None)


def test_a_rows_grant_carries_every_origin_its_field_lists_and_its_origin_is_the_first(keyring):
    grant = asyncio.run(grant_for_row(LISTED, 'row-1', control_id='=control/x', account='work'))
    assert grant.origins == ORIGINS and grant.origin == A and grant.row_id == 'row-1'


# ==== A connection's Test: tried as the relay tries a run's request =======================


def test_a_connections_test_tries_its_origins_as_a_run_does_and_names_the_one_that_answered(keyring, monkeypatch):
    monkeypatch.setattr(http_relay, 'CURRENT_ORIGINS', CurrentOrigins())
    tested = parse_type('arango', bearer(originList=3, test={'method': 'GET', 'path': '/_api/version'}))
    upstream = _Coordinators(a='unreachable')
    lines = []

    async def run():
        async with httpx.AsyncClient(transport=upstream) as client:
            return await run_connection_test(
                tested, [], grant_for=row_grants(tested, 'row-1'), client=client, audit=lines.append
            )

    answer = asyncio.run(run())
    assert answer['ok'] and answer['results'] == [{'ok': True, 'status': 200, 'message': 'HTTP 200', 'origin': B}]
    assert upstream.tried == ['a.example.com', 'b.example.com']
    assert len(lines) == 1 and KEY not in lines[0]


def test_a_connections_test_of_one_origin_names_none(monkeypatch):
    monkeypatch.setattr(http_relay, 'CURRENT_ORIGINS', CurrentOrigins())
    tested = parse_type('arango', bearer(originList=3, test={'method': 'GET', 'path': '/_api/version'}))
    ring = _Keyring(url=A)
    set_keyring_backend(ring)
    try:

        async def run():
            async with httpx.AsyncClient(transport=_Coordinators()) as client:
                return await run_connection_test(tested, [], grant_for=row_grants(tested, 'row-1'), client=client)

        answer = asyncio.run(run())
    finally:
        set_keyring_backend(None)
    assert answer['results'] == [{'ok': True, 'status': 200, 'message': 'HTTP 200'}]
