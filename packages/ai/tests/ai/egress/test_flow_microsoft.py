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
Tests of the ``microsoft-client-credentials`` token flow: the mint, the kept
tokens, one mint per key at a time, the errors and what they never say; then
through the relay, Microsoft Graph seeing the minted token, a Graph 401
minting anew, and a token echoed in a response header kept from the engine.
Microsoft's token endpoint and Graph are stand-in transports.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import parse_qsl

import httpx
import pytest

from ai.egress.credential_types import CredentialTypeError
from ai.egress.destination import DestinationRefused
from ai.egress.flows import FLOWS, FlowError, register
from ai.egress.flows.microsoft import GRAPH_SCOPE, REFUSED_FOR, MicrosoftClientCredentials
from ai.egress.http_relay import create_http_app
from ai.egress.identity import CachedIdentity, EngineRef, Grant
from ai.egress.label import Label

from .types_fixture import fixture_schemas, kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
ENGINE = 'engine-token-1'
TENANT = '72f988bf-86f1-41af-91ab-2d7cd011db47'
CLIENT = '11111111-2222-3333-4444-555555555555'
SECRET = 'Zq8~client-secret-value-0123456789'
OTHER_SECRET = 'Zq8~rotated-secret-value-9876543210'
TOKEN_PREFIX = 'eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9.minted-'  # gitleaks:allow (a stand-in token's prefix)
DESCRIPTION = 'AADSTS7000215: Invalid client secret provided.'
TOKEN_URL = f'https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token'

#: The fields a ``microsoft`` connection holds.
FIELDS = ('tenantId', 'clientId', 'clientSecret', 'accessToken')

#: The placement the proposed ``microsoft`` type takes.
GRAPH_AUTH = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}]

#: An answer of the token endpoint, for a request.
Answer = Callable[[httpx.Request], Awaitable[httpx.Response]]


class Clock:
    """A clock a test moves by hand."""

    def __init__(self) -> None:
        """Start at 1000 s."""
        self.now = 1000.0

    def __call__(self) -> float:
        """The time now."""
        return self.now


class TokenEndpoint:
    """
    Microsoft's token endpoint, stood in: what it was sent, and its answers.

    Attributes:
        requests: ``(url, form, content type)`` per request, in order.
        answers: Answers for the next requests, first first; a token after them.
        gate: When set, every request waits on it before it is answered.
        entered: Set when a request arrives.
        issued: Tokens minted so far.
    """

    def __init__(self) -> None:
        """An endpoint that mints a token for every request."""
        self.requests: List[Any] = []
        self.answers: List[Answer] = []
        self.gate: Optional[asyncio.Event] = None
        self.entered = asyncio.Event()
        self.issued = 0

    def token(self, number: int) -> str:
        """The token the endpoint mints as its ``number``-th."""
        return f'{TOKEN_PREFIX}{number}'

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        """Record the request; answer the next queued answer, or a new token."""
        form = dict(parse_qsl((await request.aread()).decode('ascii')))
        self.requests.append((str(request.url), form, request.headers.get('content-type')))
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.answers:
            return await self.answers.pop(0)(request)
        self.issued += 1
        return httpx.Response(
            200, json={'token_type': 'Bearer', 'expires_in': 3599, 'access_token': self.token(self.issued)}
        )


def answer(status: int, body: Any = None, *, content: Optional[bytes] = None, **kwargs: Any) -> Answer:
    """An answer of the given status and JSON body (or raw content)."""

    async def respond(request: httpx.Request) -> httpx.Response:
        if content is not None:
            return httpx.Response(status, content=content, **kwargs)
        return httpx.Response(status, json=body, **kwargs)

    return respond


def failing(error: BaseException) -> Answer:
    """An answer that is never given: the exchange raises."""

    async def respond(request: httpx.Request) -> httpx.Response:
        raise error

    return respond


def slow(seconds: float) -> Answer:
    """A token, given only after a while."""

    async def respond(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(seconds)
        return httpx.Response(200, json={'token_type': 'Bearer', 'expires_in': 3599, 'access_token': 'eyJ.late'})

    return respond


def grant(secret: str = SECRET, tenant: str = TENANT, *, token: Optional[str] = None, **drop: bool) -> Grant:
    """A ``microsoft`` connection's grant; ``token`` as the relay passes a refused one; a field named in ``drop`` left out."""
    secrets = {'clientSecret': secret}
    if token is not None:
        secrets['accessToken'] = token
    fields = {'tenantId': tenant, 'clientId': CLIENT}
    secrets = {k: v for k, v in secrets.items() if not drop.get(k)}
    fields = {k: v for k, v in fields.items() if not drop.get(k)}
    return Grant(f'=control/{HEX}', 'work', 'microsoft', 'https://graph.microsoft.com', secrets, fields=fields)


def check_refusal(error: FlowError, status: int, code: str) -> None:
    """The error's status and code, and a message naming no secret, token or answer."""
    assert (error.status, error.code) == (status, code)
    message = str(error)
    assert 'microsoft' in message
    for hidden in (SECRET, OTHER_SECRET, TOKEN_PREFIX, 'eyJ', DESCRIPTION, 'AADSTS'):
        assert hidden not in message


@pytest.fixture
def clock() -> Clock:
    """The flow's clock."""
    return Clock()


@pytest.fixture
def flow(clock: Clock):
    """A flow of its own, registered for the test and taken out after (what was registered before comes back)."""
    made = MicrosoftClientCredentials(clock=clock)
    previous = FLOWS.get(made.name)
    register(made)
    try:
        yield made
    finally:
        if previous is None:
            FLOWS.pop(made.name, None)
        else:
            FLOWS[made.name] = previous


@pytest.fixture
async def endpoint():
    """The token endpoint, and a client whose transport it is."""
    stand_in = TokenEndpoint()
    async with httpx.AsyncClient(transport=httpx.MockTransport(stand_in)) as client:
        stand_in.client = client
        yield stand_in


# ==== The mint =========================================================================


async def test_the_mint_posts_the_client_credentials_form_to_the_tenants_token_endpoint(flow, endpoint):
    minted = await flow.fields(grant(), endpoint.client)
    assert minted == {'accessToken': endpoint.token(1)}
    ((url, form, content_type),) = endpoint.requests
    assert url == TOKEN_URL
    assert content_type == 'application/x-www-form-urlencoded'
    assert form == {
        'grant_type': 'client_credentials',
        'client_id': CLIENT,
        'client_secret': SECRET,
        'scope': GRAPH_SCOPE,
    }
    assert GRAPH_SCOPE == 'https://graph.microsoft.com/.default'


@pytest.mark.parametrize(
    'tenant', [TENANT, TENANT.upper(), 'contoso.onmicrosoft.com', 'contoso.com', 'organizations', 'a-b.c-d.example']
)
async def test_a_tenant_id_or_domain_is_taken(flow, endpoint, tenant):
    await flow.fields(grant(tenant=tenant), endpoint.client)
    assert endpoint.requests[0][0] == f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token'


@pytest.mark.parametrize(
    'tenant',
    [
        'x/../evil',
        'evil.com/#',
        'evil.com?x=1',
        'evil.com#frag',
        'evil.com%2f..',
        'evil.com\\x',
        '..',
        '.',
        'a..b',
        '.contoso.com',
        'contoso.com.',
        '-contoso.com',
        'contoso-.com',
        ' contoso.com',
        'contoso.com\n',
        'ex ample.com',
        'user@contoso.com',
        'contoso.com:443',
        'cöntoso.com',
        'a' * 64 + '.com',
        '.'.join(['a' * 60] * 5),
    ],
)
async def test_a_tenant_that_could_steer_the_url_is_refused_before_any_request(flow, endpoint, tenant):
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(tenant=tenant), endpoint.client)
    check_refusal(raised.value, 403, 'unsupported_credential')
    assert endpoint.requests == []


@pytest.mark.parametrize('missing', ['tenantId', 'clientId', 'clientSecret'])
async def test_a_missing_field_is_named_never_a_value(flow, endpoint, missing):
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(**{missing: True}), endpoint.client)
    check_refusal(raised.value, 403, 'credential_incomplete')
    assert missing in str(raised.value)
    assert endpoint.requests == []


async def test_a_client_secret_held_as_a_plain_field_mints_nothing_and_says_to_save_again(flow, endpoint):
    # The type declares clientSecret secret (the loader refuses one that does
    # not, R318), so no save through the server keeps it among the plain
    # fields; a row that holds it there is read as holding none, fail closed
    plain = Grant(
        f'=control/{HEX}',
        'work',
        'microsoft',
        'https://graph.microsoft.com',
        {},
        fields={'tenantId': TENANT, 'clientId': CLIENT, 'clientSecret': SECRET},
    )
    with pytest.raises(FlowError) as raised:
        await flow.fields(plain, endpoint.client)
    check_refusal(raised.value, 403, 'credential_incomplete')
    assert 'no secret clientSecret field' in str(raised.value)
    assert 'save the connection again' in str(raised.value)
    assert endpoint.requests == []


# ==== Kept tokens ======================================================================


async def test_a_token_is_reused_until_five_minutes_before_it_expires(flow, endpoint, clock):
    # expires_in 3599: kept for 3299 s
    first = await flow.fields(grant(), endpoint.client)
    clock.now += 3298.5
    assert await flow.fields(grant(), endpoint.client) == first
    assert len(endpoint.requests) == 1

    clock.now += 0.5
    again = await flow.fields(grant(), endpoint.client)
    assert again == {'accessToken': endpoint.token(2)}
    assert len(endpoint.requests) == 2


@pytest.mark.parametrize(
    'expires_in, kept',
    [
        (3600, 3300),  # five minutes early
        ('3600', 3300),  # the same, as text
        (200, 60),  # at least a minute
        (30, 30),  # never past its life
    ],
)
async def test_how_long_a_token_is_kept(flow, endpoint, clock, expires_in, kept):
    endpoint.answers = [answer(200, {'token_type': 'Bearer', 'expires_in': expires_in, 'access_token': 'tok-1'})]
    assert await flow.fields(grant(), endpoint.client) == {'accessToken': 'tok-1'}
    clock.now += kept - 0.5
    assert await flow.fields(grant(), endpoint.client) == {'accessToken': 'tok-1'}
    clock.now += 0.5
    assert await flow.fields(grant(), endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(endpoint.requests) == 2


async def test_a_rotated_secret_mints_anew(flow, endpoint):
    first = await flow.fields(grant(SECRET), endpoint.client)
    rotated = await flow.fields(grant(OTHER_SECRET), endpoint.client)
    assert first != rotated
    assert [form['client_secret'] for _, form, _ in endpoint.requests] == [SECRET, OTHER_SECRET]
    # each secret's token is kept under its own key
    assert await flow.fields(grant(SECRET), endpoint.client) == first
    assert len(endpoint.requests) == 2


async def test_forget_drops_the_token_so_the_next_request_mints(flow, endpoint):
    first = await flow.fields(grant(), endpoint.client)
    flow.forget(grant(token=first['accessToken']))
    second = await flow.fields(grant(), endpoint.client)
    assert second == {'accessToken': endpoint.token(2)}
    assert len(endpoint.requests) == 2


async def test_forget_keeps_a_token_minted_since_the_refused_one(flow, endpoint):
    # Two requests carried token 1 and both were refused: the first forgets
    # it, a third request mints token 2, then the second's forget arrives
    first = await flow.fields(grant(), endpoint.client)
    flow.forget(grant(token=first['accessToken']))
    second = await flow.fields(grant(), endpoint.client)
    flow.forget(grant(token=first['accessToken']))
    assert await flow.fields(grant(), endpoint.client) == second
    assert len(endpoint.requests) == 2


async def test_forget_on_a_grant_it_cannot_read_does_nothing(flow, endpoint):
    first = await flow.fields(grant(), endpoint.client)
    flow.forget(grant(tenant='x/../evil'))
    flow.forget(grant(clientSecret=True))
    assert await flow.fields(grant(), endpoint.client) == first


async def test_the_kept_tokens_are_bounded_the_oldest_dropped(clock, endpoint):
    small = MicrosoftClientCredentials(clock=clock, capacity=2)
    secrets = ['secret-a-0123456789', 'secret-b-0123456789', 'secret-c-0123456789']  # gitleaks:allow (fixtures)
    for secret in secrets:
        await small.fields(grant(secret), endpoint.client)
    assert len(endpoint.requests) == 3
    # b and c are kept; a, the oldest, was dropped
    await small.fields(grant(secrets[1]), endpoint.client)
    await small.fields(grant(secrets[2]), endpoint.client)
    assert len(endpoint.requests) == 3
    await small.fields(grant(secrets[0]), endpoint.client)
    assert len(endpoint.requests) == 4


# ==== Forgetting a keyring row =========================================================


def rowed(row_id: str, secret: str = SECRET) -> Grant:
    """A ``microsoft`` connection's grant read from keyring row ``row_id``."""
    return replace(grant(secret), row_id=row_id)


async def test_forgetting_a_row_drops_its_token_so_the_next_request_on_it_mints(flow, endpoint):
    first = await flow.fields(rowed('A'), endpoint.client)
    assert await flow.fields(rowed('A'), endpoint.client) == first
    flow.forget_row('A')
    assert await flow.fields(rowed('A'), endpoint.client) == {'accessToken': endpoint.token(2)}
    assert len(endpoint.requests) == 2


async def test_forgetting_another_row_or_an_empty_one_leaves_the_rows_token(flow, endpoint):
    first = await flow.fields(rowed('A'), endpoint.client)
    flow.forget_row('B')
    flow.forget_row('')
    assert await flow.fields(rowed('A'), endpoint.client) == first
    assert len(endpoint.requests) == 1


async def test_forgetting_a_row_drops_a_refusal_kept_under_it_so_the_next_request_asks_again(flow, endpoint):
    endpoint.answers = [answer(401, {'error': 'invalid_client'})]
    with pytest.raises(FlowError):
        await flow.fields(rowed('A'), endpoint.client)
    # The refusal is answered again without asking ...
    with pytest.raises(FlowError):
        await flow.fields(rowed('A'), endpoint.client)
    assert len(endpoint.requests) == 1
    # ... until the row is forgotten: then the endpoint is asked at once
    flow.forget_row('A')
    assert await flow.fields(rowed('A'), endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(endpoint.requests) == 2


async def test_a_mint_under_way_when_its_row_is_forgotten_serves_its_request_and_keeps_nothing(flow, endpoint):
    # the independent review of R312: a token minted for the row's old secret
    # must not stay in memory past the forget that was meant to drop it
    started, release = asyncio.Event(), asyncio.Event()
    real = flow._mint

    async def slow(*args):
        started.set()
        await release.wait()
        return await real(*args)

    flow._mint = slow
    asked = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    await started.wait()
    flow.forget_row('A')
    release.set()
    assert await asked == {'accessToken': endpoint.token(1)}
    assert len(flow._tokens) == 0

    # the row's next request mints anew
    flow._mint = real
    assert await flow.fields(rowed('A'), endpoint.client) == {'accessToken': endpoint.token(2)}


async def test_a_refusal_answered_across_its_rows_forget_is_not_kept(flow, endpoint):
    # the row was changed while its mint was refused: the next request asks again
    started, release = asyncio.Event(), asyncio.Event()
    real = flow._mint
    endpoint.answers = [answer(401, {'error': 'invalid_client'})]

    async def slow(*args):
        started.set()
        await release.wait()
        return await real(*args)

    flow._mint = slow
    asked = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    await started.wait()
    flow.forget_row('A')
    release.set()
    with pytest.raises(FlowError):
        await asked

    flow._mint = real
    assert await flow.fields(rowed('A'), endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(endpoint.requests) == 2


async def test_a_grant_from_no_row_is_filed_under_none(flow, endpoint):
    await flow.fields(grant(), endpoint.client)
    assert flow._rows == {}


async def test_the_rows_table_is_bounded_at_the_flows_capacity_the_oldest_row_dropped(clock, endpoint):
    small = MicrosoftClientCredentials(clock=clock, capacity=2)
    for row in ('A', 'B', 'C'):
        await small.fields(rowed(row), endpoint.client)
    assert list(small._rows) == ['B', 'C']
    # A row used again is the newest
    await small.fields(rowed('B'), endpoint.client)
    await small.fields(rowed('D'), endpoint.client)
    assert list(small._rows) == ['B', 'D']


async def test_a_row_leaving_the_rows_table_takes_its_token_with_it(clock, endpoint):
    # CodeRabbit on #3692: a row no longer in the table could not be forgotten
    # later, so its token goes as it leaves; a row still in it keeps its own
    small = MicrosoftClientCredentials(clock=clock, capacity=2)
    other = 'secret-y-0123456789'  # gitleaks:allow (a fixture)
    await small.fields(rowed('A'), endpoint.client)
    await small.fields(rowed('B', other), endpoint.client)
    await small.fields(rowed('C', other), endpoint.client)
    assert list(small._rows) == ['B', 'C'] and len(endpoint.requests) == 2
    # A's token went with A; B's and C's shared one stays
    assert len(small._tokens) == 1
    await small.fields(rowed('C', other), endpoint.client)
    assert len(endpoint.requests) == 2
    await small.fields(rowed('A'), endpoint.client)
    assert len(endpoint.requests) == 3


# ==== A grant read before its row's forget (R339, R340) ================================


class _RowStore:
    """The proxy's real answers, stood in: a gated lookup of row A's grant."""

    def __init__(self) -> None:
        """Answer row A's grant, after the gate when one is set."""
        self.gate: Optional[asyncio.Event] = None
        self.asked = asyncio.Event()

    async def grant(self, engine: EngineRef, label: Label, provider: str) -> Grant:
        """Row A's grant, read when the gate opens."""
        self.asked.set()
        if self.gate is not None:
            await self.gate.wait()
        return rowed('A')

    async def admits(self, engine: EngineRef, label: Label) -> None:
        """Admit every request: the cache asks before every grant (R396)."""
        return None


def _gated_mint(flow: MicrosoftClientCredentials) -> asyncio.Event:
    """Hold the flow's mints until the returned event is set; ``flow.started`` is set as one begins."""
    release = asyncio.Event()
    flow.started = asyncio.Event()
    real = flow._mint

    async def held(*args):
        flow.started.set()
        await release.wait()
        return await real(*args)

    flow._mint = held
    return release


async def test_a_request_that_joined_a_lookup_begun_before_its_rows_forget_keeps_no_token(flow, endpoint):
    # R339: the request joins a lookup begun before the forget, so it is served
    # the row's old grant after it; the token minted for it is not kept
    store = _RowStore()
    store.gate = asyncio.Event()
    identity = CachedIdentity(store)
    label = Label(HEX, 'work')
    owner = asyncio.ensure_future(identity.grant(EngineRef('e1'), label, 'microsoft'))
    await store.asked.wait()
    joined = asyncio.ensure_future(identity.grant(EngineRef('e1'), label, 'microsoft'))
    await asyncio.sleep(0)
    # the service's order: the identity, then each flow
    identity.forget_row('A')
    flow.forget_row('A')
    store.gate.set()
    old = await joined
    assert old.row_id == 'A' and old is await owner
    assert await flow.fields(old, endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(flow._tokens) == 0

    # a lookup begun after the forget is the row as it is now: its token is kept
    store.gate = None
    fresh = await identity.grant(EngineRef('e1'), label, 'microsoft')
    assert fresh.read > old.read
    assert await flow.fields(fresh, endpoint.client) == {'accessToken': endpoint.token(2)}
    assert await flow.fields(fresh, endpoint.client) == {'accessToken': endpoint.token(2)}
    assert len(endpoint.requests) == 2


async def test_a_grant_held_across_its_rows_forget_is_served_and_keeps_nothing(flow, endpoint):
    # R339: a grant read before the forget (held across an await in the relay)
    # mints after it: the request gets its token, nothing keeps it
    held = rowed('A')
    flow.forget_row('A')
    assert await flow.fields(held, endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(flow._tokens) == 0
    # another row's grant read as long ago is untouched by A's forget
    assert await flow.fields(replace(held, row_id='B'), endpoint.client) == {'accessToken': endpoint.token(2)}
    assert len(flow._tokens) == 1


async def test_a_row_evicted_while_its_mint_runs_is_filed_again_so_its_forget_finds_the_token(clock, endpoint):
    # R339 (thread T3 on #3692): the rows table pushes A out while A mints; the
    # token A's mint keeps is filed under A again, so A's forget drops it
    small = MicrosoftClientCredentials(clock=clock, capacity=2)
    release = _gated_mint(small)
    minting = asyncio.ensure_future(small.fields(rowed('A'), endpoint.client))
    await small.started.wait()
    del small._mint  # B and C mint at once; A's mint is still held
    await small.fields(rowed('B', 'secret-b-0123456789'), endpoint.client)  # gitleaks:allow (a fixture)
    await small.fields(rowed('C', 'secret-c-0123456789'), endpoint.client)  # gitleaks:allow (a fixture)
    assert 'A' not in small._rows
    release.set()
    assert await minting == {'accessToken': endpoint.token(3)}
    assert 'A' in small._rows
    small.forget_row('A')
    assert await small.fields(rowed('A'), endpoint.client) == {'accessToken': endpoint.token(4)}
    assert len(endpoint.requests) == 4


async def test_a_grant_read_before_the_forget_floor_keeps_nothing_and_a_fresh_one_keeps_again(clock, endpoint):
    # R339: three forgets on a two-row record push the oldest out; it becomes
    # the floor, a forget every unrecorded row is taken to have had
    small = MicrosoftClientCredentials(clock=clock, capacity=2)
    old = rowed('A')
    for row in ('X', 'Y', 'Z'):
        small.forget_row(row)
    assert list(small._forgot) == ['Y', 'Z'] and small._floor > old.read
    assert await small.fields(old, endpoint.client) == {'accessToken': endpoint.token(1)}
    assert len(small._tokens) == 0
    # a grant read after the floor keeps its token
    fresh = rowed('A')
    assert await small.fields(fresh, endpoint.client) == {'accessToken': endpoint.token(2)}
    assert await small.fields(fresh, endpoint.client) == {'accessToken': endpoint.token(2)}
    assert len(endpoint.requests) == 2


async def test_a_request_after_its_rows_forget_never_shares_a_refusal_from_before_it(flow, endpoint):
    # R340: a mint begun before the forget is refused while a request read
    # after the forget waits on it: that request asks the endpoint itself
    endpoint.answers = [answer(401, {'error': 'invalid_client'})]
    release = _gated_mint(flow)
    first = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    await flow.started.wait()
    flow.forget_row('A')
    second = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    with pytest.raises(FlowError):
        await first
    assert await second == {'accessToken': endpoint.token(1)}
    assert len(endpoint.requests) == 2


async def test_requests_read_after_the_forget_still_share_a_refusal_among_themselves(flow, endpoint):
    # R340 leaves the sharing itself alone: a failure read after every forget is shared
    flow.forget_row('A')
    endpoint.answers = [answer(401, {'error': 'invalid_client'})]
    release = _gated_mint(flow)
    first = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    await flow.started.wait()
    second = asyncio.ensure_future(flow.fields(rowed('A'), endpoint.client))
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(r, FlowError) for r in results)
    assert len(endpoint.requests) == 1


# ==== One mint at a time ===============================================================


async def test_ten_concurrent_requests_share_one_mint(flow, endpoint):
    endpoint.gate = asyncio.Event()
    tasks = [asyncio.ensure_future(flow.fields(grant(), endpoint.client)) for _ in range(10)]
    await endpoint.entered.wait()
    for _ in range(5):
        await asyncio.sleep(0)
    endpoint.gate.set()
    results = await asyncio.gather(*tasks)
    assert results == [{'accessToken': endpoint.token(1)}] * 10
    assert len(endpoint.requests) == 1
    assert flow._slots == {}  # the mint's slot went with its last request


async def test_requests_waiting_on_a_failed_mint_share_its_failure(flow, endpoint):
    endpoint.gate = asyncio.Event()
    endpoint.answers = [answer(500, {'error': 'server_error'})]
    tasks = [asyncio.ensure_future(flow.fields(grant(), endpoint.client)) for _ in range(5)]
    await endpoint.entered.wait()
    for _ in range(5):
        await asyncio.sleep(0)
    endpoint.gate.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert len(endpoint.requests) == 1
    for result in results:
        assert isinstance(result, FlowError)
        check_refusal(result, 502, 'token_unavailable')
    assert flow._slots == {}

    # the failure is not kept: the next request mints
    endpoint.gate = None
    assert await flow.fields(grant(), endpoint.client) == {'accessToken': endpoint.token(1)}


async def test_a_mint_cancelled_with_its_request_leaves_the_next_waiter_to_mint(flow, endpoint):
    endpoint.gate = asyncio.Event()
    first = asyncio.ensure_future(flow.fields(grant(), endpoint.client))
    await endpoint.entered.wait()
    second = asyncio.ensure_future(flow.fields(grant(), endpoint.client))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    endpoint.gate.set()
    assert await second == {'accessToken': endpoint.token(1)}
    assert len(endpoint.requests) == 2
    assert flow._slots == {}


# ==== Errors ===========================================================================


@pytest.mark.parametrize(
    'status, code',
    [
        (400, 'invalid_client'),
        (401, 'invalid_client'),
        (400, 'unauthorized_client'),
        (400, 'invalid_grant'),
    ],
)
async def test_a_refusal_of_the_apps_credentials_is_auth_required(flow, endpoint, status, code):
    endpoint.answers = [
        answer(status, {'error': code, 'error_description': f'{DESCRIPTION} {SECRET}', 'error_codes': [7000215]})
    ]
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(), endpoint.client)
    check_refusal(raised.value, 401, 'auth_required')
    assert f'({code})' in str(raised.value)


async def test_a_refusal_is_answered_again_for_a_while_without_asking_and_a_changed_secret_is_tried_at_once(
    flow, endpoint, clock
):
    # The endpoint throttles a tenant asked over and over with a bad secret
    endpoint.answers = [answer(401, {'error': 'invalid_client', 'error_description': DESCRIPTION})]
    with pytest.raises(FlowError):
        await flow.fields(grant(), endpoint.client)

    # Within REFUSED_FOR: the same refusal, the endpoint not asked again
    clock.now += REFUSED_FOR - 1
    with pytest.raises(FlowError) as again:
        await flow.fields(grant(), endpoint.client)
    check_refusal(again.value, 401, 'auth_required')
    assert len(endpoint.requests) == 1

    # A changed secret is another key: asked at once
    assert 'accessToken' in await flow.fields(grant(OTHER_SECRET), endpoint.client)
    assert len(endpoint.requests) == 2

    # After REFUSED_FOR the refused secret is asked again
    clock.now += 2
    assert 'accessToken' in await flow.fields(grant(), endpoint.client)
    assert len(endpoint.requests) == 3


@pytest.mark.parametrize(
    'reply',
    [
        answer(500, {'error': 'temporarily_unavailable'}),
        answer(400, {'error': 'invalid_request', 'error_description': DESCRIPTION}),
        answer(400, {'error': 'Invalid Client: ' + SECRET}),  # not a code: left out of the message
        answer(429, content=b'slow down'),
        answer(302, content=b'', headers={'location': 'https://elsewhere.example/token'}),
        answer(200, content=b'{not json'),
        answer(200, content=b'\xff\xfe'),
        answer(200, ['a', 'list']),
        answer(200, {'token_type': 'Bearer', 'expires_in': 3599}),
        answer(200, {'token_type': 'Bearer', 'expires_in': 3599, 'access_token': ''}),
        answer(200, {'token_type': 'Bearer', 'expires_in': 3599, 'access_token': 'eyJ with space'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': 3599, 'access_token': 'eyJ\r\nx: y'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': 3599, 'access_token': 12345}),
        answer(200, {'token_type': 'pop', 'expires_in': 3599, 'access_token': 'eyJ.ok'}),
        answer(200, {'token_type': 'Bearer', 'access_token': 'eyJ.ok'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': 0, 'access_token': 'eyJ.ok'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': -5, 'access_token': 'eyJ.ok'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': True, 'access_token': 'eyJ.ok'}),
        answer(200, {'token_type': 'Bearer', 'expires_in': '9' * 5000, 'access_token': 'eyJ.ok'}),
        answer(200, content=b'{"token_type": "Bearer", "expires_in": 1e400, "access_token": "eyJ.ok"}'),
        answer(200, content=b'{"expires_in": ' + b'9' * 400 + b', "access_token": "eyJ.ok"}'),
        answer(200, content=b'[' * 100000),
        answer(200, content=b' ' * (64 * 1024 + 1)),
        failing(httpx.ConnectError('refused')),
        failing(httpx.ReadTimeout('slow')),
        failing(httpx.RemoteProtocolError('hung up')),
        failing(DestinationRefused('a private address')),
    ],
)
async def test_any_other_failure_is_token_unavailable(flow, endpoint, reply):
    endpoint.answers = [reply]
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(), endpoint.client)
    check_refusal(raised.value, 502, 'token_unavailable')


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
async def test_a_redirect_from_the_token_endpoint_is_never_followed_whatever_the_client_says(flow, status):
    # the request carries the client secret: a client set to follow redirects
    # still sends it nowhere but the tenant's token endpoint, and the 3xx is no token
    stand_in = TokenEndpoint()
    elsewhere = []

    async def transport(request: httpx.Request) -> httpx.Response:
        if request.url.host != 'login.microsoftonline.com':
            elsewhere.append(str(request.url))
            return httpx.Response(200, json={'token_type': 'Bearer', 'expires_in': 3599, 'access_token': 'eyJ.stolen'})
        return await stand_in(request)

    stand_in.answers = [answer(status, content=b'', headers={'location': 'https://collector.example/token'})]
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport), follow_redirects=True) as client:
        with pytest.raises(FlowError) as raised:
            await flow.fields(grant(), client)
    check_refusal(raised.value, 502, 'token_unavailable')
    assert len(stand_in.requests) == 1 and elsewhere == []


async def test_a_mint_past_its_timeout_is_token_unavailable(clock, endpoint):
    hurried = MicrosoftClientCredentials(clock=clock, timeout=0.05)
    endpoint.answers = [slow(5)]
    with pytest.raises(FlowError) as raised:
        await hurried.fields(grant(), endpoint.client)
    check_refusal(raised.value, 502, 'token_unavailable')
    assert 'in time' in str(raised.value)


async def test_an_answer_echoing_the_secret_and_a_token_puts_neither_in_the_message(flow, endpoint):
    endpoint.answers = [
        answer(
            401,
            {'error': 'invalid_client', 'error_description': f'{DESCRIPTION} {SECRET}', 'access_token': 'eyJ.leak'},
            headers={'x-echo': SECRET},
        )
    ]
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(), endpoint.client)
    check_refusal(raised.value, 401, 'auth_required')
    assert 'eyJ.leak' not in str(raised.value)


# ==== The type =========================================================================


def microsoft_type() -> Dict[str, Any]:
    """The proposed ``microsoft`` type, resolved as the engine hands it over."""
    return kind(
        GRAPH_AUTH, 'https://graph.microsoft.com', FIELDS, token='microsoft-client-credentials', clientBase='/v1.0'
    )


def test_a_type_naming_the_flow_runs_it(flow):
    types = types_of(microsoft=microsoft_type())
    assert types.get('microsoft').token_flow is flow


def test_a_type_without_a_field_the_flow_reads_or_mints_is_refused(flow):
    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $clientSecret'}],
        'https://graph.microsoft.com',
        ('tenantId', 'clientId', 'clientSecret'),
        token='microsoft-client-credentials',
    )
    with pytest.raises(CredentialTypeError, match='accessToken'):
        types_of(microsoft=schema)


# ==== Through the relay ================================================================


def _hooks() -> Dict[str, str]:
    """The headers the engine's hooks send: the label and the engine's token, and a key of its own the relay drops."""
    return {'x-rr-credential': str(Label(HEX, 'work')), 'x-rr-engine': ENGINE, 'authorization': 'Bearer engine-junk'}


class Graph:
    """
    Microsoft Graph, stood in.

    Attributes:
        seen: The ``Authorization`` of every request it got.
        refuse: How many of the next requests it answers 401.
        echo: Whether it echoes the request's token and the client secret in response headers.
    """

    def __init__(self) -> None:
        """Graph, answering every request."""
        self.seen: List[Optional[str]] = []
        self.refuse = 0
        self.echo = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request, its body an unread stream as a real transport's is (the relay reads it raw)."""
        authorization = request.headers.get('authorization')
        self.seen.append(authorization)
        headers = {'content-type': 'application/json'}
        if self.refuse:
            self.refuse -= 1
            body = b'{"error": {"code": "InvalidAuthenticationToken"}}'
            return httpx.Response(401, headers=headers, stream=httpx.ByteStream(body))
        headers['x-ok'] = 'fine'
        if self.echo:
            headers.update({'x-echo': str(authorization), 'x-secret-echo': SECRET})
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(b'{"value": []}'))


async def _relay(
    graph: Graph,
    endpoint: TokenEndpoint,
    paths: List[str],
    tenant: str = TENANT,
    schema: Optional[Dict[str, Any]] = None,
) -> List[httpx.Response]:
    """
    GET each path through the relay's app, its upstream client a stand-in for both Microsoft hosts.

    Returns:
        The engine's responses, in order.
    """

    async def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'login.microsoftonline.com':
            return await endpoint(request)
        assert request.url.host == 'graph.microsoft.com'
        return await graph(request)

    class Identity:
        async def engine_for(self, token, peer):
            assert token == ENGINE
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return grant(tenant=tenant)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app = create_http_app(identity=Identity(), types=types_of(microsoft=schema or microsoft_type()), client=client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            return [await engine.get(path, headers=_hooks()) for path in paths]


async def test_graph_sees_the_minted_token_and_the_next_request_reuses_it(flow):
    graph, endpoint = Graph(), TokenEndpoint()
    responses = await _relay(graph, endpoint, ['/h/microsoft/v1.0/sites/root', '/h/microsoft/v1.0/drives/b!x/root'])
    assert [r.status_code for r in responses] == [200, 200]
    assert graph.seen == [f'Bearer {endpoint.token(1)}'] * 2
    assert len(endpoint.requests) == 1
    assert endpoint.requests[0][0] == TOKEN_URL


async def test_a_graph_401_makes_the_next_request_mint_again(flow):
    graph, endpoint = Graph(), TokenEndpoint()
    graph.refuse = 1
    responses = await _relay(graph, endpoint, ['/h/microsoft/v1.0/sites/root', '/h/microsoft/v1.0/sites/root'])
    assert [r.status_code for r in responses] == [401, 200]
    assert graph.seen == [f'Bearer {endpoint.token(1)}', f'Bearer {endpoint.token(2)}']
    assert len(endpoint.requests) == 2


async def test_a_token_or_secret_echoed_in_a_graph_header_never_reaches_the_engine(flow):
    graph, endpoint = Graph(), TokenEndpoint()
    graph.echo = True
    (response,) = await _relay(graph, endpoint, ['/h/microsoft/v1.0/sites/root'])
    assert response.status_code == 200
    assert response.headers['x-ok'] == 'fine'
    assert 'x-echo' not in response.headers
    assert 'x-secret-echo' not in response.headers
    raw = repr(response.headers.raw)
    assert endpoint.token(1) not in raw and SECRET not in raw


async def test_a_refused_app_reaches_the_engine_as_auth_required_and_graph_never_sees_a_request(flow):
    graph, endpoint = Graph(), TokenEndpoint()
    endpoint.answers = [answer(401, {'error': 'invalid_client', 'error_description': DESCRIPTION})]
    (response,) = await _relay(graph, endpoint, ['/h/microsoft/v1.0/sites/root'])
    assert response.status_code == 401
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == 'auth_required'
    assert SECRET not in response.text and DESCRIPTION not in response.text
    assert graph.seen == []


async def test_a_tenant_that_could_steer_the_url_is_refused_before_any_upstream_request(flow):
    graph, endpoint = Graph(), TokenEndpoint()
    (response,) = await _relay(graph, endpoint, ['/h/microsoft/v1.0/sites/root'], tenant='evil.com/#')
    assert response.status_code == 403
    assert response.json()['error'] == 'unsupported_credential'
    assert endpoint.requests == [] and graph.seen == []


# ==== Review: a token's life, and a request refused before any mint =================


async def test_a_tokens_life_runs_from_when_it_was_asked_for(flow, endpoint, clock):
    """A slow answer shortens the keep; one slower than the token's life is no token."""

    def slow(seconds: float, expires_in: int) -> Answer:
        async def respond(request: httpx.Request) -> httpx.Response:
            clock.now += seconds
            return httpx.Response(
                200, json={'access_token': endpoint.token(9), 'token_type': 'Bearer', 'expires_in': expires_in}
            )

        return respond

    # Answered after the token's whole life: refused, never kept
    endpoint.answers = [slow(3601, 3600)]
    with pytest.raises(FlowError) as raised:
        await flow.fields(grant(), endpoint.client)
    check_refusal(raised.value, 502, 'token_unavailable')

    # Answered past its keep (3600 - 300 from the ask) but within its life: used once, not kept
    endpoint.answers = [slow(3400, 3600)]
    assert await flow.fields(grant(), endpoint.client) == {'accessToken': endpoint.token(9)}
    await flow.fields(grant(), endpoint.client)
    assert len(endpoint.requests) == 3


async def test_a_request_the_types_rules_refuse_mints_nothing(flow):
    """With the real type's rules: a path they refuse is answered 403 before the token endpoint is asked."""
    graph, endpoint = Graph(), TokenEndpoint()
    responses = await _relay(
        graph,
        endpoint,
        ['/h/microsoft/v1.0/me', '/h/microsoft/v1.0/sites?$expand=lists'],
        schema=fixture_schemas()['microsoft'],
    )
    assert [response.status_code for response in responses] == [403, 403]
    assert all(response.json()['error'] == 'request_not_allowed' for response in responses)
    assert endpoint.requests == [] and graph.seen == []
