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
Google's service-account token trade (``ai.egress.flows.google``): the assertion, the mint and the secret kept out of everything.

Google's token endpoint is stood in by an httpx transport; the assertion is
verified with the key's own public half, as Google verifies it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import replace
from typing import Any, List, Optional
from urllib.parse import parse_qsl

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from ai.egress.flows import FLOWS, FlowError
from ai.egress.flows._cached import REFUSED_FOR
from ai.egress.flows.google import SCOPES, SKEW, TOKEN_URI, GoogleServiceAccount, key_problem
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label

from .types_fixture import kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
ENGINE = 'engine-token-1'
EMAIL = 'relay-test@demo-project.iam.gserviceaccount.com'
KEY_ID = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
WALL = 1_800_000_000.0
#: The stand-in endpoint's tokens: this prefix and a count
MINTED = 'ya29.minted-'  # gitleaks:allow (a stand-in token's prefix)

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = _PRIVATE.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode('ascii')
#: Lines of the key's PEM body: none may reach a message or a log line
PEM_LINES = [line for line in PEM.splitlines() if line and not line.startswith('-----')]


def key_file(**changes: Any) -> str:
    """A service account key file's JSON, as Google issues it, with members changed or (None) left out."""
    document = {
        'type': 'service_account',
        'project_id': 'demo-project',
        'private_key_id': KEY_ID,
        'private_key': PEM,
        'client_email': EMAIL,
        'client_id': '123456789012345678901',
        'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
        'token_uri': TOKEN_URI,
    }
    for name, value in changes.items():
        if value is None:
            document.pop(name, None)
        else:
            document[name] = value
    return json.dumps(document, indent=2)


def grant(text: Optional[str] = None, *, token: Optional[str] = None) -> Grant:
    """A connection's grant holding the key file (``token`` as the relay passes a refused one)."""
    secrets = {'serviceAccountKey': key_file() if text is None else text}
    if token is not None:
        secrets['accessToken'] = token
    return Grant(f'=control/{HEX}', 'store', 'gfs', 'https://firestore.googleapis.com', secrets)


class Clock:
    """A monotonic clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Endpoint:
    """Google's token endpoint, stood in: the forms it was sent, and its answers."""

    def __init__(self) -> None:
        self.forms: List[dict] = []
        self.urls: List[str] = []
        self.answers: List[httpx.Response] = []
        self.gate: Optional[asyncio.Event] = None
        self.issued = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.forms.append(dict(parse_qsl((await request.aread()).decode('ascii'))))
        if self.gate is not None:
            await self.gate.wait()
        if self.answers:
            return self.answers.pop(0)
        self.issued += 1
        return httpx.Response(
            200, json={'access_token': f'{MINTED}{self.issued}', 'expires_in': 3599, 'token_type': 'Bearer'}
        )


def _client(endpoint: Endpoint) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(endpoint))


def _flow(clock: Clock, name: str = 'google-service-account-datastore') -> GoogleServiceAccount:
    return GoogleServiceAccount(name, clock=clock, wall=lambda: WALL)


def _decode(part: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))


def _short_id(value: Any) -> Any:
    """A parameter's test id: a key file is never printed whole (pytest names each case by its value)."""
    return 'key-file' if isinstance(value, str) and len(value) > 60 else value


def _check_hidden(text: str) -> None:
    """No part of the key, its address or an assertion in a message or a log line."""
    for hidden in (*PEM_LINES, EMAIL, KEY_ID, 'eyJ', 'BEGIN PRIVATE KEY'):
        assert hidden not in text


# ==== The assertion and the mint ============================================================


def test_the_assertion_is_signed_by_the_key_and_names_the_account_scope_and_googles_endpoint():
    clock, endpoint = Clock(), Endpoint()

    async def mint():
        async with _client(endpoint) as client:
            return await _flow(clock).fields(grant(), client)

    assert asyncio.run(mint()) == {'accessToken': f'{MINTED}1'}
    assert endpoint.urls == [TOKEN_URI]
    form = endpoint.forms[0]
    assert form['grant_type'] == 'urn:ietf:params:oauth:grant-type:jwt-bearer'
    header_text, claims_text, signature = form['assertion'].split('.')
    # verified with the public half, as Google verifies it: raises if it does not match
    _PRIVATE.public_key().verify(
        base64.urlsafe_b64decode(signature + '=' * (-len(signature) % 4)),
        f'{header_text}.{claims_text}'.encode('ascii'),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )
    assert _decode(header_text) == {'alg': 'RS256', 'typ': 'JWT', 'kid': KEY_ID}
    claims = _decode(claims_text)
    assert claims == {
        'iss': EMAIL,
        'scope': SCOPES['google-service-account-datastore'],
        'aud': TOKEN_URI,
        'iat': int(WALL) - SKEW,
        'exp': int(WALL) - SKEW + 3600,
    }


@pytest.mark.parametrize('name', list(SCOPES))
def test_each_registered_flow_mints_with_its_own_scope(name):
    assert FLOWS[name].scope == SCOPES[name]
    clock, endpoint = Clock(), Endpoint()

    async def mint():
        async with _client(endpoint) as client:
            await _flow(clock, name).fields(grant(), client)

    asyncio.run(mint())
    assert _decode(endpoint.forms[0]['assertion'].split('.')[1])['scope'] == SCOPES[name]


def test_the_read_only_storage_flow_asks_for_read_only_storage_and_nothing_else():
    # a read-only node's token itself cannot write, whatever a rule lets through
    clock, endpoint = Clock(), Endpoint()

    async def mint():
        async with _client(endpoint) as client:
            await _flow(clock, 'google-service-account-storage-read').fields(grant(), client)

    asyncio.run(mint())
    scope = _decode(endpoint.forms[0]['assertion'].split('.')[1])['scope']
    assert scope.split() == ['https://www.googleapis.com/auth/devstorage.read_only']
    assert 'google-service-account-storage-read' in FLOWS


def test_a_flow_name_with_no_scope_is_refused():
    with pytest.raises(ValueError):
        GoogleServiceAccount('google-service-account-gmail')


def test_fifty_requests_at_once_share_one_mint():
    clock, endpoint = Clock(), Endpoint()
    endpoint.gate = None

    async def run():
        endpoint.gate = asyncio.Event()
        flow = _flow(clock)
        async with _client(endpoint) as client:
            tasks = [asyncio.create_task(flow.fields(grant(), client)) for _ in range(50)]
            await asyncio.sleep(0.05)
            endpoint.gate.set()
            return await asyncio.gather(*tasks), flow

    results, flow = asyncio.run(run())
    assert {r['accessToken'] for r in results} == {f'{MINTED}1'}
    assert len(endpoint.forms) == 1
    assert flow._slots == {}


def test_a_kept_token_is_used_until_shortly_before_it_expires_and_forget_drops_it():
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)

    async def ask(**kw):
        async with _client(endpoint) as client:
            return (await flow.fields(grant(**kw), client))['accessToken']

    assert asyncio.run(ask()) == f'{MINTED}1'
    clock.now += 3599 - 301
    assert asyncio.run(ask()) == f'{MINTED}1'
    clock.now += 2
    assert asyncio.run(ask()) == f'{MINTED}2'
    flow.forget(grant(token=f'{MINTED}2'))
    assert asyncio.run(ask()) == f'{MINTED}3'
    # a token minted since is kept when an older one is forgotten
    flow.forget(grant(token=f'{MINTED}1'))
    assert asyncio.run(ask()) == f'{MINTED}3'


def test_a_rotated_key_is_a_new_key():
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )

    async def ask(text):
        async with _client(endpoint) as client:
            return (await flow.fields(grant(text), client))['accessToken']

    assert asyncio.run(ask(key_file())) == f'{MINTED}1'
    assert asyncio.run(ask(key_file(private_key=other.decode()))) == f'{MINTED}2'


def test_a_refused_key_is_auth_required_and_answered_again_without_asking(caplog):
    caplog.set_level(logging.DEBUG)
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    endpoint.answers = [httpx.Response(400, json={'error': 'invalid_grant', 'error_description': f'bad {EMAIL}'})]

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(grant(), client)

    with pytest.raises(FlowError) as refused:
        asyncio.run(ask())
    assert (refused.value.status, refused.value.code) == (401, 'auth_required')
    assert 'invalid_grant' in str(refused.value)
    _check_hidden(str(refused.value))
    clock.now += REFUSED_FOR - 1
    with pytest.raises(FlowError):
        asyncio.run(ask())
    assert len(endpoint.forms) == 1
    clock.now += 2
    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    _check_hidden(caplog.text)


def test_a_refusal_is_kept_per_key_id_so_correcting_only_the_id_asks_again():
    # the assertion names its key ID (kid): a refusal of one ID is not the
    # answer for the same key named by another (CodeRabbit on #3675)
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    endpoint.answers = [httpx.Response(400, json={'error': 'invalid_grant'})]

    async def ask(text):
        async with _client(endpoint) as client:
            return await flow.fields(grant(text), client)

    with pytest.raises(FlowError) as refused:
        asyncio.run(ask(key_file(private_key_id='wrong-key-id')))
    assert refused.value.code == 'auth_required'
    assert asyncio.run(ask(key_file())) == {'accessToken': f'{MINTED}1'}
    assert len(endpoint.forms) == 2
    # the parsed key is still read once: the ID does not change parsing
    assert len(flow._keys) == 1


def test_forgetting_a_row_drops_its_token_refusal_and_loaded_key_and_another_rows_forget_leaves_them():
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)

    async def ask(row_id):
        async with _client(endpoint) as client:
            return (await flow.fields(replace(grant(), row_id=row_id), client))['accessToken']

    # Row A mints and its key is loaded; forgetting row B (or none) leaves both
    assert asyncio.run(ask('A')) == f'{MINTED}1'
    assert len(flow._keys) == 1
    flow.forget_row('B')
    flow.forget_row('')
    assert asyncio.run(ask('A')) == f'{MINTED}1'
    assert len(flow._keys) == 1

    # Forgetting row A drops the token and the loaded key: the next request signs and mints anew
    flow.forget_row('A')
    assert len(flow._keys) == 0
    assert asyncio.run(ask('A')) == f'{MINTED}2'
    assert len(flow._keys) == 1
    assert len(endpoint.forms) == 2


def test_a_key_loaded_while_its_row_is_forgotten_signs_its_mint_and_is_not_kept(monkeypatch):
    # the independent review of R312: the row is forgotten while its key file
    # is parsed on a worker thread; that mint signs with it, nothing keeps it
    from ai.egress.flows import google as module

    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    original = module._load_signing_key

    def forgotten_meanwhile(text):
        key = original(text)
        flow.forget_row('A')
        return key

    monkeypatch.setattr(module, '_load_signing_key', forgotten_meanwhile)

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(replace(grant(), row_id='A'), client)

    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    assert len(flow._keys) == 0
    assert len(flow._tokens) == 0


def test_forgetting_a_row_drops_a_refusal_of_its_key_so_the_next_request_asks_at_once():
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    endpoint.answers = [httpx.Response(400, json={'error': 'invalid_grant'})]

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(replace(grant(), row_id='A'), client)

    with pytest.raises(FlowError):
        asyncio.run(ask())
    with pytest.raises(FlowError):
        asyncio.run(ask())
    assert len(endpoint.forms) == 1
    flow.forget_row('A')
    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    assert len(endpoint.forms) == 2


def test_the_rows_table_of_a_google_flow_is_bounded_at_its_capacity():
    clock, endpoint = Clock(), Endpoint()
    flow = GoogleServiceAccount('google-service-account-datastore', clock=clock, wall=lambda: WALL, capacity=2)

    async def ask(row_id):
        async with _client(endpoint) as client:
            await flow.fields(replace(grant(), row_id=row_id), client)

    for row in ('A', 'B', 'C'):
        asyncio.run(ask(row))
    assert list(flow._rows) == ['B', 'C']
    # Row A left the table, and what it kept went with it (a later forget of A
    # could not find it): C, sharing its key file, minted once more
    assert len(endpoint.forms) == 2
    flow.forget_row('A')
    asyncio.run(ask('C'))
    assert len(endpoint.forms) == 2


def test_a_row_forgotten_after_its_mint_was_accepted_keeps_no_loaded_key():
    # CodeRabbit on #3692: the forget lands after the request's mint was
    # accepted, before its worker loads the key; the key is not kept
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    real = flow._exchange

    async def forgotten_first(*args):
        flow.forget_row('A')
        return await real(*args)

    flow._exchange = forgotten_first

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(replace(grant(), row_id='A'), client)

    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    assert len(flow._keys) == 0 and len(flow._tokens) == 0


def test_a_grant_held_across_its_rows_forget_signs_but_keeps_neither_its_key_nor_its_token():
    # R339: the grant was read before its row's forget; its mint loads the key
    # after it and signs with it, and keeps nothing
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)
    held = replace(grant(), row_id='A')
    flow.forget_row('A')

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(held, client)

    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    assert len(flow._keys) == 0 and len(flow._tokens) == 0


def test_a_key_loaded_for_a_row_evicted_then_forgotten_during_its_mint_is_dropped_as_the_mint_ends():
    # R339 (thread T3 on #3692): A leaves the rows table before its worker
    # loads the key, and A's forget comes after the load, so the forget cannot
    # find the key; the mint, ending stale, drops it
    clock, endpoint = Clock(), Endpoint()
    flow = GoogleServiceAccount('google-service-account-datastore', clock=clock, wall=lambda: WALL, capacity=1)
    real = flow._exchange

    async def evicted_then_forgotten(*args):
        flow._note_row('B', ('b@example.com', 'b-digest', ''))
        assert 'A' not in flow._rows
        result = await real(*args)
        assert len(flow._keys) == 1
        flow.forget_row('A')
        return result

    flow._exchange = evicted_then_forgotten

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(replace(grant(), row_id='A'), client)

    assert asyncio.run(ask()) == {'accessToken': f'{MINTED}1'}
    assert len(flow._keys) == 0 and len(flow._tokens) == 0


def test_a_forget_never_leaves_a_rows_marker_absent_nor_trims_one_the_floor_does_not_cover():
    # CodeRabbit on #3704: a worker reads the marker with no lock; a pop then a
    # reinsert left a moment with no marker and the old floor, and a trimmed
    # marker went before the floor rose. A check must see one or the other
    from collections import OrderedDict

    flow = GoogleServiceAccount('google-service-account-datastore', clock=Clock(), wall=lambda: WALL, capacity=2)

    class _Watched(OrderedDict):
        def pop(self, *args):
            raise AssertionError('a marker is never popped: it would be absent while it moves')

        def popitem(self, last=True):
            raise AssertionError('a marker is trimmed only once the floor covers it')

        def __delitem__(self, row_id):
            assert flow._floor >= self[row_id], 'the floor rises before the marker goes'
            super().__delitem__(row_id)

    flow._forgot = _Watched()
    for row_id in ('A', 'B', 'A', 'C', 'D'):
        flow.forget_row(row_id)
    # The newest two are kept, newest last; the trimmed ones are under the floor
    assert list(flow._forgot) == ['C', 'D']
    assert flow._forgotten_since('A', 0) and flow._forgotten_since('B', 0)


def _cancelled_after_loading(flow, then=None):
    """Wrap the flow's exchange: A leaves the rows table, the real exchange loads the key, ``then`` runs, the mint is cancelled."""
    real = flow._exchange

    async def exchange(*args):
        flow._note_row('B', ('b@example.com', 'b-digest', ''))
        assert 'A' not in flow._rows
        await real(*args)
        assert len(flow._keys) == 1
        if then is not None:
            then()
        raise asyncio.CancelledError

    flow._exchange = exchange


def _ask_cancelled(flow, endpoint):
    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(replace(grant(), row_id='A'), client)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ask())


def test_a_cancelled_mint_whose_row_was_forgotten_keeps_no_loaded_key():
    # The review of #244: a cancelled mint skipped _settle, while the worker had
    # stored the key; A was evicted, then forgotten, so nothing would find it
    clock, endpoint = Clock(), Endpoint()
    flow = GoogleServiceAccount('google-service-account-datastore', clock=clock, wall=lambda: WALL, capacity=1)
    _cancelled_after_loading(flow, then=lambda: flow.forget_row('A'))

    _ask_cancelled(flow, endpoint)
    assert len(flow._keys) == 0 and len(flow._tokens) == 0


def test_a_cancelled_mints_loaded_key_is_filed_under_its_row_so_a_later_forget_drops_it():
    clock, endpoint = Clock(), Endpoint()
    flow = GoogleServiceAccount('google-service-account-datastore', clock=clock, wall=lambda: WALL, capacity=1)
    _cancelled_after_loading(flow)

    _ask_cancelled(flow, endpoint)
    # Settled as the cancellation passed: the key the worker loaded is A's again
    assert 'A' in flow._rows and len(flow._keys) == 1 and len(flow._tokens) == 0
    flow.forget_row('A')
    assert len(flow._keys) == 0


def test_a_key_file_held_as_a_plain_field_mints_nothing():
    # a type that declares the key file without secret: true would store it
    # unsealed and list it, and the save check never sees it; the flow reads
    # the secret fields alone, so such a connection is refused, fail closed
    clock, endpoint = Clock(), Endpoint()
    plain = Grant(
        f'=control/{HEX}',
        'store',
        'gfs',
        'https://firestore.googleapis.com',
        {},
        fields={'serviceAccountKey': key_file()},
    )

    async def ask():
        async with _client(endpoint) as client:
            return await _flow(clock).fields(plain, client)

    with pytest.raises(FlowError) as refused:
        asyncio.run(ask())
    assert (refused.value.status, refused.value.code) == (403, 'credential_incomplete')
    assert 'secret serviceAccountKey' in str(refused.value)
    assert 'save the connection again' in str(refused.value)
    assert endpoint.forms == []


@pytest.mark.parametrize(
    'answer, code',
    [
        (httpx.Response(500, json={'error': 'internal_failure'}), 'token_unavailable'),
        (httpx.Response(200, content=b'not json'), 'token_unavailable'),
        (httpx.Response(200, json={'access_token': 'x y', 'expires_in': 10}), 'token_unavailable'),
        (httpx.Response(200, json={'access_token': 'ya29.ok'}), 'token_unavailable'),
    ],
)
def test_an_answer_with_no_usable_token_is_token_unavailable(answer, code, caplog):
    caplog.set_level(logging.DEBUG)
    clock, endpoint = Clock(), Endpoint()
    endpoint.answers = [answer]

    async def ask():
        async with _client(endpoint) as client:
            return await _flow(clock).fields(grant(), client)

    with pytest.raises(FlowError) as failed:
        asyncio.run(ask())
    assert (failed.value.status, failed.value.code) == (502, code)
    _check_hidden(str(failed.value) + caplog.text)


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
def test_a_redirect_from_the_token_endpoint_is_never_followed_whatever_the_client_says(status, caplog):
    # the signed assertion goes to TOKEN_URI alone: a client set to follow
    # redirects still sends it nowhere else, and the 3xx is no token
    caplog.set_level(logging.DEBUG)
    clock, endpoint = Clock(), Endpoint()
    elsewhere = []

    async def transport(request: httpx.Request) -> httpx.Response:
        if request.url.host != 'oauth2.googleapis.com':
            elsewhere.append(str(request.url))
            return httpx.Response(200, json={'access_token': 'ya29.stolen', 'expires_in': 3599, 'token_type': 'Bearer'})
        return await endpoint(request)

    endpoint.answers = [httpx.Response(status, headers={'location': 'https://collector.example/token'})]

    async def ask():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), follow_redirects=True) as client:
            return await _flow(clock).fields(grant(), client)

    with pytest.raises(FlowError) as failed:
        asyncio.run(ask())
    assert (failed.value.status, failed.value.code) == (502, 'token_unavailable')
    assert endpoint.urls == [TOKEN_URI] and elsewhere == []
    _check_hidden(str(failed.value) + caplog.text)


# ==== The key file =============================================================================


@pytest.mark.parametrize(
    'text, problem',
    [
        ('', 'is empty'),
        ('{not json', "is not a key file's JSON"),
        ('[1, 2]', "is not a key file's JSON"),
        (key_file(type='authorized_user'), 'is not a service account key'),
        (key_file(token_uri='https://attacker.example/token'), "names a token endpoint other than Google's"),
        (key_file(client_email='not-an-address'), 'has no service account address'),
        (key_file(client_email=None), 'has no service account address'),
        (key_file(private_key=None), 'has no private key'),
        (
            key_file(
                private_key='-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n'
            ),  # gitleaks:allow (a fake key that is no key)
            'not an unencrypted RSA key',
        ),
        (key_file(private_key_id='has spaces'), 'has a private_key_id that is not a key ID'),
    ],
    ids=_short_id,
)
def test_a_key_file_that_cannot_be_used_is_refused_at_save_naming_the_field_never_a_value(text, problem):
    message = key_problem(text)
    assert message is not None and message.startswith('serviceAccountKey ') and problem in message
    _check_hidden(message)


def test_a_usable_key_file_passes_at_save_with_or_without_its_token_uri():
    assert key_problem(key_file()) is None
    assert key_problem(key_file(token_uri=None)) is None
    assert FLOWS['google-service-account-storage'].check({'serviceAccountKey': key_file()}) is None
    assert FLOWS['google-service-account-storage'].check({}) is None


@pytest.mark.parametrize(
    'text, code',
    [
        (key_file(token_uri='https://attacker.example/token'), 'unsupported_credential'),
        (key_file(type='authorized_user'), 'unsupported_credential'),
        ('', 'credential_incomplete'),
        (
            key_file(
                private_key='-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n'
            ),  # gitleaks:allow (a fake key that is no key)
            'unsupported_credential',
        ),
    ],
    ids=_short_id,
)
def test_a_key_file_that_cannot_be_used_is_refused_at_mint_and_nothing_is_sent(text, code, caplog):
    caplog.set_level(logging.DEBUG)
    clock, endpoint = Clock(), Endpoint()

    async def ask():
        async with _client(endpoint) as client:
            return await _flow(clock).fields(grant(text), client)

    with pytest.raises(FlowError) as refused:
        asyncio.run(ask())
    assert (refused.value.status, refused.value.code) == (403, code)
    assert endpoint.forms == []
    _check_hidden(str(refused.value) + caplog.text)


# ==== Through the relay ============================================================================


@pytest.fixture(autouse=True)
def _fresh_registered_flows():
    """The relay uses the registered flows: each test starts with none of their tokens or refusals kept."""
    for name in SCOPES:
        FLOWS[name]._tokens.clear()
        FLOWS[name]._refused.clear()
    yield


def _calls(endpoint: Endpoint, provider_hits: List[str], paths: List[str], deny: Optional[list] = None):
    """
    GET each path through the real HTTP relay on a gfs type minting through the flow.

    The token endpoint and the API are stood in by the relay's upstream
    client; the API answers with an unread stream, as a real transport does
    (the relay reads it raw). Returns the engine's statuses, in order.
    """

    async def transport(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URI:
            return await endpoint(request)
        provider_hits.append(request.headers.get('authorization', ''))
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=httpx.ByteStream(b'{"ok":1}'))

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return grant()

    types = types_of(
        gfs=kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
            'https://firestore.googleapis.com',
            ('serviceAccountKey', 'accessToken'),
            token='google-service-account-datastore',
            **({'deny': deny} if deny else {}),
        )
    )
    hooks = {'x-rr-credential': str(Label(HEX, 'store')), 'x-rr-engine': ENGINE}

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            app = create_http_app(identity=Identity(), types=types, client=client)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://relay') as engine:
                return [(await engine.get(f'/h/gfs{path}', headers=hooks)).status_code for path in paths]

    return asyncio.run(run())


def test_the_relay_writes_the_minted_token_and_never_the_key():
    endpoint, hits = Endpoint(), []
    statuses = _calls(endpoint, hits, ['/v1/projects/demo-project/databases/(default)/documents'] * 2)
    assert statuses == [200, 200]
    # minted once, kept for the second request; no key, address or assertion reached the API
    assert hits == [f'Bearer {MINTED}1'] * 2
    assert len(endpoint.forms) == 1
    _check_hidden(' '.join(hits))


def test_a_request_the_rules_refuse_signs_nothing_and_mints_nothing(monkeypatch):
    signed = []
    original = GoogleServiceAccount._assertion

    def counting(self, *args, **kwargs):
        signed.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(GoogleServiceAccount, '_assertion', counting)
    endpoint, hits = Endpoint(), []
    assert _calls(endpoint, hits, ['/v1/admin/keys'], deny=[{'url': '^/v1/admin'}]) == [403]
    assert signed == [] and endpoint.forms == [] and hits == []
    # the same relay lets another path through, and that one signs
    assert _calls(endpoint, hits, ['/v1/projects/p/databases/d/documents'], deny=[{'url': '^/v1/admin'}]) == [200]
    assert signed == [1] and len(endpoint.forms) == 1


# ==== Saving a connection ===========================================================================


def _saving_types(monkeypatch):
    """A gfs type the keyring commands serve: its key file a secret field, its token minted by the datastore flow."""
    from ai.modules.task.commands import cmd_credentials

    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
        'https://firestore.googleapis.com',
        ('serviceAccountKey', 'accessToken'),
        token='google-service-account-datastore',
    )
    resolved = {**schema, 'properties': [{**p, 'secret': True} for p in schema['properties']]}
    resolved['properties'][0]['required'] = True
    monkeypatch.setattr(cmd_credentials, 'catalogue_types', lambda: {'gfs': resolved})
    monkeypatch.setattr(cmd_credentials, 'credential_types', lambda: types_of(gfs=schema))
    return cmd_credentials


@pytest.mark.parametrize(
    'text',
    [key_file(token_uri='https://attacker.example/token'), key_file(type='authorized_user'), '{"not": "a key"}'],
    ids=['foreign-token-uri', 'not-a-service-account', 'not-a-key-file'],
)
def test_saving_a_key_file_the_flow_cannot_use_is_a_field_error_naming_no_value(monkeypatch, text):
    from ai.modules.task.types import TaskError

    cmd_credentials = _saving_types(monkeypatch)
    # the declared fields are fine: the flow's check is what refuses
    cmd_credentials._check_declared('gfs', None, {'serviceAccountKey': text})
    with pytest.raises(TaskError) as refused:
        asyncio.run(cmd_credentials._check_flow_secret('gfs', {'serviceAccountKey': text}))
    assert 'serviceAccountKey' in str(refused.value)
    _check_hidden(str(refused.value))


def test_saving_a_usable_key_file_passes(monkeypatch):
    cmd_credentials = _saving_types(monkeypatch)
    asyncio.run(cmd_credentials._check_flow_secret('gfs', {'serviceAccountKey': key_file()}))
    # fields alone (a rename, no secret given) are not the flow's to judge
    asyncio.run(cmd_credentials._check_flow_secret('gfs', None))


# The order of the save checks (the key parsed only for a caller who may save
# it, the write only while the session is theirs) is tested through the
# handlers themselves in test_cmd_credentials.py


# ==== Key sizes and kinds, and the loop ==============================================================


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode('ascii')


@pytest.mark.parametrize(
    'make',
    [
        lambda: _pem(rsa.generate_private_key(public_exponent=65537, key_size=1024)),
        lambda: _pem(ec.generate_private_key(ec.SECP256R1())),
        lambda: _PRIVATE.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b'a passphrase'),
        ).decode('ascii'),
    ],
    ids=['rsa-1024', 'ec-p256', 'encrypted'],
)
def test_a_weak_non_rsa_or_encrypted_key_is_refused_at_save_and_at_mint(make, caplog):
    caplog.set_level(logging.DEBUG)
    pem = make()
    message = key_problem(key_file(private_key=pem))
    assert message is not None and '2048 to 4096 bits' in message
    clock, endpoint = Clock(), Endpoint()

    async def ask():
        async with _client(endpoint) as client:
            return await _flow(clock).fields(grant(key_file(private_key=pem)), client)

    with pytest.raises(FlowError) as refused:
        asyncio.run(ask())
    assert (refused.value.status, refused.value.code) == (403, 'unsupported_credential')
    # raised with nothing of the parser behind it
    assert refused.value.__cause__ is None and refused.value.__context__ is None
    assert endpoint.forms == []
    _check_hidden(str(refused.value) + caplog.text)


def test_a_pem_longer_than_a_4096_bit_keys_is_refused_before_it_is_parsed(monkeypatch):
    # the length alone refuses it: the PEM never reaches the key loader, so no
    # key is read, let alone checked (a spy, not a timer, says so)
    loads = []
    real = serialization.load_pem_private_key

    def spy(*args, **kwargs):
        loads.append(len(args[0]) if args else None)
        return real(*args, **kwargs)

    monkeypatch.setattr(serialization, 'load_pem_private_key', spy)
    body = 'A' * 64
    huge = (
        '-----BEGIN PRIVATE KEY-----\n' + '\n'.join([body] * 120) + '\n-----END PRIVATE KEY-----\n'
    )  # gitleaks:allow (not a key)
    message = key_problem(key_file(private_key=huge))
    assert message is not None and '2048 to 4096 bits' in message
    assert loads == []
    # ... while a key of a taken size does reach it
    assert key_problem(key_file()) is None
    assert loads


def test_signing_runs_off_the_proxys_loop(monkeypatch):
    # a slow signer (standing in for a large key) must not hold the loop the
    # relay's other requests wait on: the loop keeps ticking while it signs
    import time as _time

    original = GoogleServiceAccount._assertion

    def slow(self, *args, **kwargs):
        _time.sleep(0.4)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(GoogleServiceAccount, '_assertion', slow)
    clock, endpoint = Clock(), Endpoint()

    async def run():
        ticks = 0
        done = asyncio.Event()

        async def ticker():
            nonlocal ticks
            while not done.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        task = asyncio.create_task(ticker())
        async with _client(endpoint) as client:
            await _flow(clock).fields(grant(), client)
        done.set()
        await task
        return ticks

    assert asyncio.run(run()) >= 20


def test_a_key_is_read_once_and_kept_for_later_mints(monkeypatch):
    from ai.egress.flows import google as module

    loads = []
    original = module._load_signing_key

    def counting(text):
        loads.append(1)
        return original(text)

    monkeypatch.setattr(module, '_load_signing_key', counting)
    clock, endpoint = Clock(), Endpoint()
    flow = _flow(clock)

    async def ask():
        async with _client(endpoint) as client:
            return await flow.fields(grant(), client)

    asyncio.run(ask())
    clock.now += 3600  # the token expired: a new mint
    asyncio.run(ask())
    assert len(endpoint.forms) == 2 and len(loads) == 1
