# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
Regions and host templates, resolved (R269): where a connection's requests go, and the relay sending them there.

The real account store (``KeyringAccountStore``) reads a keyring of rows and
grants each connection its origin: its region's (base path included), or its
host template's labels before the suffix. Through the relay's app, its
upstream client a stand-in for every provider host (``httpx.MockTransport``),
each request goes to the provider's real https origin without leaving the
test. The types are the real ones, as the engine resolves them
(``credential_types.json``).
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx
import pytest

from ai.egress.credential_types import CredentialTypes
from ai.egress.http_relay import create_http_app
from ai.egress.identity import IdentityError
from ai.egress.keyring import AccountRef, set_keyring_backend
from ai.egress.label import Label
from ai.egress.task_identity import KeyringAccountStore, TaskIdentity, routed_origin

from .types_fixture import fixture_schemas, templated, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
TOKEN = 'engine-token-r269-0123456789'
SECRET = 'sk-REAL-r269-secret-value'

#: The real types with regions and host templates, S3, Reducto (a fixed origin a connection
#: may replace with its own, customOrigin), Hotdata (a plain field in a header) and an
#: OpenAI-compatible server (its origin the connection's URL), as the engine resolves them;
#: and 342's conversions: four with regions (llamaparse's and xtrace's with a customOrigin over
#: them), and cognee, whose origin is the server its connection names; and Elasticsearch (a
#: connection's url its origin).
TYPES = types_of(
    **{
        name: fixture_schemas()[name]
        for name in (
            'qianfan',
            'zai',
            'moonshot',
            'pipedrive',
            'gmi',
            's3',
            'reducto',
            'hotdata',
            'openai_compatible',
            'deepl',
            'landing_ai',
            'llamaparse',
            'xtrace',
            'cognee',
            'elasticsearch',
        )
    }
)

#: Each of 342's types with regions and its first region's origin: the old node's host, the default.
FIRST_REGIONS = [
    ('deepl', 'https://api.deepl.com'),
    ('landing_ai', 'https://api.va.landing.ai'),
    ('llamaparse', 'https://api.cloud.llamaindex.ai'),
    ('xtrace', 'https://api.production.xtrace.ai'),
]


class _Keyring:
    """A keyring of rows, each holding the one secret, as the account store reads one."""

    def __init__(self, *rows: AccountRef) -> None:
        """
        Args:
            *rows: The rows it holds.
        """
        self.rows = {row.row_id: row for row in rows}

    def get(self, row_id: str) -> Optional[AccountRef]:
        """The row of that id, or None."""
        return self.rows.get(row_id)

    def secret(self, row_id: str) -> str:
        """The row's sealed secret."""
        return json.dumps({'apikey': SECRET})


def _row(provider: str, origin: str = '', **fields: str) -> AccountRef:
    """A connection of a type, saved with that origin of its own (none by default) and those fields."""
    return AccountRef(f'row-{provider}', 'user', provider, 'work', origin, fields, ())


@pytest.fixture
def keyring():
    """Register a keyring for one test: rows are added to it; removed after."""
    registered = _Keyring()
    set_keyring_backend(registered)
    yield registered
    set_keyring_backend(None)


def _store(row: AccountRef, types: CredentialTypes = TYPES) -> KeyringAccountStore:
    """An account store whose live control resolved the row for node n_1."""
    return KeyringAccountStore(
        lambda control_id, node_id: (row, (), ()) if (control_id, node_id) == (CONTROL_ID, 'n_1') else None,
        types=types,
    )


async def _origin(keyring: _Keyring, row: AccountRef, types: CredentialTypes = TYPES) -> str:
    """The origin the store grants a connection."""
    keyring.rows[row.row_id] = row
    return (await _store(row, types).lookup(CONTROL_ID, 'n_1', row.provider)).origin


async def _refused(keyring: _Keyring, row: AccountRef, types: CredentialTypes = TYPES) -> IdentityError:
    """The store's refusal of a connection; its message names nothing the row holds."""
    keyring.rows[row.row_id] = row
    with pytest.raises(IdentityError) as refused:
        await _store(row, types).lookup(CONTROL_ID, 'n_1', row.provider)
    for value in (*row.fields.values(), SECRET):
        assert value not in str(refused.value)
    return refused.value


# ==== Regions ===========================================================================


@pytest.mark.parametrize(
    'provider, region, origin',
    [
        ('qianfan', 'china', 'https://qianfan.baidubce.com/v2'),
        ('qianfan', 'global', 'https://api.baiduqianfan.ai/v1'),
        ('zai', 'global', 'https://api.z.ai/api/paas/v4'),
        ('zai', 'china', 'https://open.bigmodel.cn/api/paas/v4'),
        ('zai', 'global_coding', 'https://api.z.ai/api/coding/paas/v4'),
        ('zai', 'china_coding', 'https://open.bigmodel.cn/api/coding/paas/v4'),
        # 342's conversions: a DeepL key's plan, Landing.ai's and LlamaCloud's environments, xTrace's hosts
        ('deepl', 'pro', 'https://api.deepl.com'),
        ('deepl', 'free', 'https://api-free.deepl.com'),
        ('landing_ai', 'production', 'https://api.va.landing.ai'),
        ('landing_ai', 'eu', 'https://api.va.eu-west-1.landing.ai'),
        ('llamaparse', 'na', 'https://api.cloud.llamaindex.ai'),
        ('llamaparse', 'eu', 'https://api.cloud.eu.llamaindex.ai'),
        ('xtrace', 'production', 'https://api.production.xtrace.ai'),
        ('xtrace', 'staging', 'https://api.staging.xtrace.ai'),
    ],
)
async def test_a_connection_is_granted_its_regions_origin_base_path_included(keyring, provider, region, origin):
    assert await _origin(keyring, _row(provider, region=region)) == origin


@pytest.mark.parametrize('fields', [{}, {'region': ''}, {'region': '  '}], ids=['missing', 'empty', 'blank'])
async def test_a_connection_that_names_no_region_takes_the_first(keyring, fields):
    assert await _origin(keyring, _row('qianfan', **fields)) == 'https://qianfan.baidubce.com/v2'
    assert await _origin(keyring, _row('zai', **fields)) == 'https://api.z.ai/api/paas/v4'


@pytest.mark.parametrize('fields', [{}, {'region': ''}, {'region': '  '}], ids=['missing', 'empty', 'blank'])
@pytest.mark.parametrize('provider, origin', FIRST_REGIONS)
async def test_a_converted_connection_naming_no_region_reaches_the_old_nodes_host(keyring, provider, origin, fields):
    assert await _origin(keyring, _row(provider, **fields)) == origin


@pytest.mark.parametrize('region', ['mars', 'China', 'global ', 'https://evil.example.com'])
async def test_a_region_the_type_does_not_offer_is_refused_naming_the_type_and_never_the_value(keyring, region):
    refused = await _refused(keyring, _row('qianfan', region=region))
    assert (refused.status, refused.code) == (403, 'bad_region')
    assert 'qianfan' in str(refused)


@pytest.mark.parametrize(
    'provider, region',
    [
        # another type's id, a spelling of one, or a host
        ('deepl', 'Pro'),
        ('deepl', 'production'),
        ('landing_ai', 'eu-west-1'),
        ('landing_ai', 'pro'),
        ('llamaparse', 'EU'),
        ('llamaparse', 'staging'),
        ('xtrace', 'eu'),
        ('xtrace', 'https://api.staging.xtrace.ai'),
    ],
)
async def test_a_converted_types_region_it_does_not_offer_is_refused_naming_the_type(keyring, provider, region):
    refused = await _refused(keyring, _row(provider, region=region))
    assert (refused.status, refused.code) == (403, 'bad_region')
    assert provider in str(refused)


async def test_a_row_saved_before_regions_reaches_the_region_its_origin_matches(keyring):
    # R198 and R269: no region field, an origin of its own on the international API
    assert await _origin(keyring, _row('qianfan', 'https://api.baiduqianfan.ai')) == 'https://api.baiduqianfan.ai/v1'
    assert await _origin(keyring, _row('qianfan', 'https://qianfan.baidubce.com')) == 'https://qianfan.baidubce.com/v2'
    refused = await _refused(keyring, _row('qianfan', 'https://elsewhere.example.com'))
    assert (refused.status, refused.code) == (403, 'saved_origin')


@pytest.mark.parametrize(
    'saved, origin',
    [
        # Its host's bare origin, as zai's own was before the API path moved into its regions
        ('https://api.z.ai', 'https://api.z.ai/api/paas/v4'),
        ('https://api.z.ai/', 'https://api.z.ai/api/paas/v4'),
        ('HTTPS://API.Z.AI:443', 'https://api.z.ai/api/paas/v4'),
        ('https://open.bigmodel.cn', 'https://open.bigmodel.cn/api/paas/v4'),
        # A path of a region still takes that region
        ('https://api.z.ai/api/coding/paas/v4', 'https://api.z.ai/api/coding/paas/v4'),
        ('https://open.bigmodel.cn/api/coding/paas/v4/', 'https://open.bigmodel.cn/api/coding/paas/v4'),
    ],
)
async def test_a_zai_row_saved_before_its_api_path_moved_into_its_regions_keeps_its_endpoint(keyring, saved, origin):
    # L6: no region field, an origin of its own saved while zai's origin was the bare host
    assert await _origin(keyring, _row('zai', saved)) == origin


@pytest.mark.parametrize('saved', ['https://api.z.ai/v1', 'http://api.z.ai', 'https://api.z.ai:8443'])
async def test_a_zai_row_saved_at_no_regions_path_or_on_another_site_is_still_refused(keyring, saved):
    refused = await _refused(keyring, _row('zai', saved))
    assert (refused.status, refused.code) == (403, 'saved_origin')


# ==== Host templates ======================================================================


async def test_a_template_field_left_empty_takes_its_default_api(keyring):
    # Rows saved under the fixed origins before the templates hold no field: the same endpoints as before
    for fields in ({}, {'company': ''}, {'company': '  '}):
        assert await _origin(keyring, _row('pipedrive', **fields)) == 'https://api.pipedrive.com'
    assert await _origin(keyring, _row('gmi')) == 'https://api.gmi-serving.com'


@pytest.mark.parametrize(
    'held, origin',
    [
        ('acme', 'https://acme.pipedrive.com'),
        ('ACME', 'https://acme.pipedrive.com'),
        ('acme.', 'https://acme.pipedrive.com'),
        ('Acme.', 'https://acme.pipedrive.com'),
        # An internationalized label in its ASCII form is one label like any other
        ('xn--bcher-kva', 'https://xn--bcher-kva.pipedrive.com'),
    ],
)
async def test_a_template_field_is_lowercased_and_its_trailing_dot_taken_off(keyring, held, origin):
    assert await _origin(keyring, _row('pipedrive', company=held)) == origin


@pytest.mark.parametrize(
    'held',
    [
        'a.b',  # too many labels for one
        'a..b',
        '-a',
        'a-',
        'a#b',
        'a@b',
        'a:443',
        'a/b',
        '%2e',
        'a' * 64,
        'a_b',
        'ａcme',
    ],
)
async def test_a_template_field_that_is_no_host_label_is_refused_naming_the_field(keyring, held):
    refused = await _refused(keyring, _row('pipedrive', company=held))
    assert (refused.status, refused.code) == (403, 'bad_origin')
    assert 'company' in str(refused)


async def test_a_host_longer_than_253_characters_with_its_suffix_is_refused(keyring):
    # Four labels of 63 would pass 253 with any suffix: the whole host is held to it
    wide = types_of(wide=templated('https://$company.example.com', hostLabels=4))
    longest = '.'.join(['a' * 63] * 3 + ['b' * 49])
    assert len(f'{longest}.example.com') == 253
    assert await _origin(keyring, _row('wide', company=longest), wide) == f'https://{longest}.example.com'
    refused = await _refused(keyring, _row('wide', company=longest + 'b'), wide)
    assert (refused.status, refused.code) == (403, 'bad_origin')
    # and gmi's field holds three labels at most
    assert (await _refused(keyring, _row('gmi', deployment='a.b.c.d'))).code == 'bad_origin'


async def test_a_pasted_domain_of_two_labels_is_refused_by_pipedrive_and_kept_under_the_suffix_by_gmi(keyring):
    # PINNED (Status): the suffix is always appended, by design, so no value leaves the provider's domain.
    # Pipedrive takes one label: evil.com is two, and is refused
    refused = await _refused(keyring, _row('pipedrive', company='evil.com'))
    assert (refused.status, refused.code) == (403, 'bad_origin')
    # gmi takes up to three: evil.com is two labels under gmi-serving.com, never evil.com itself
    assert await _origin(keyring, _row('gmi', deployment='evil.com')) == 'https://evil.com.gmi-serving.com'


async def test_a_template_field_with_no_value_and_no_default_has_nowhere_to_go(keyring):
    schema = fixture_schemas()['pipedrive']
    schema['properties'][0] = {key: value for key, value in schema['properties'][0].items() if key != 'default'}
    store = KeyringAccountStore(
        lambda control_id, node_id: (_row('pipedrive'), (), ()), types=types_of(pipedrive=schema)
    )
    keyring.rows['row-pipedrive'] = _row('pipedrive')
    with pytest.raises(IdentityError) as refused:
        await store.lookup(CONTROL_ID, 'n_1', 'pipedrive')
    assert (refused.value.status, refused.value.code) == (403, 'no_origin')
    assert 'company' in str(refused.value)


async def test_a_row_saved_before_the_template_reaches_its_own_subdomain(keyring):
    assert await _origin(keyring, _row('pipedrive', 'https://acme.pipedrive.com')) == 'https://acme.pipedrive.com'
    assert await _origin(keyring, _row('pipedrive', 'https://api.pipedrive.com/v1')) == 'https://api.pipedrive.com'
    refused = await _refused(keyring, _row('pipedrive', 'https://acme.example.com'))
    assert (refused.status, refused.code) == (403, 'saved_origin')


async def test_s3_keeps_its_own_region_field_for_signing(keyring):
    # "region" is the engine's only on a type with regions: S3's is its own, read by its signer
    row = _row('s3', endpoint='https://s3.eu-west-1.amazonaws.com', region='eu-west-1', accessKeyId='AKIA0')
    keyring.rows[row.row_id] = row
    grant = await _store(row).lookup(CONTROL_ID, 'n_1', 's3')
    assert grant.origin == 'https://s3.eu-west-1.amazonaws.com'
    assert grant.fields['region'] == 'eu-west-1'


# ==== Through the relay ===================================================================


async def _relay(
    row: AccountRef, path: str, method: str = 'GET', **headers: str
) -> Tuple[httpx.Response, List[httpx.Request]]:
    """
    Send one request (GET by default) through the relay as the engine holding CONTROL, for node n_1's connection.

    Args:
        row: The connection the control resolved for n_1, put in the registered keyring.
        path: ``/h/<type>/...``.
        method: The request's method.
        **headers: The request's other headers.

    Returns:
        The engine's response, and the requests that reached the stand-in upstream.
    """
    seen: List[httpx.Request] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        # Its body an unread stream, as a real transport's is: the relay reads it raw
        seen.append(request)
        return httpx.Response(
            200, headers={'content-type': 'application/json'}, stream=httpx.ByteStream(b'{"ok": true}')
        )

    identity = TaskIdentity(holds=lambda engine, control: control == CONTROL_ID, accounts=_store(row))
    identity.register('e1', TOKEN)
    hooks: Dict[str, str] = {'x-rr-engine': TOKEN, 'x-rr-credential': str(Label(CONTROL, 'n_1')), **headers}
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app = create_http_app(identity=identity, types=TYPES, client=client)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            return await engine.request(method, path, headers=hooks), seen


@pytest.mark.parametrize(
    'region, url',
    [
        (None, 'https://qianfan.baidubce.com/v2/chat/completions'),
        ('china', 'https://qianfan.baidubce.com/v2/chat/completions'),
        ('global', 'https://api.baiduqianfan.ai/v1/chat/completions'),
    ],
)
async def test_each_region_reaches_its_origin_and_the_nodes_path(keyring, region, url):
    row = _row('qianfan', **({} if region is None else {'region': region}))
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/qianfan/chat/completions')
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == url and sent.headers['authorization'] == f'Bearer {SECRET}'


async def test_a_region_shares_the_types_client_base_the_node_sends(keyring):
    # Kimi Code: another host and path of Moonshot's, the type's /v1 after it
    row = _row('moonshot', region='kimi_code')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/moonshot/v1/chat/completions')
    assert response.status_code == 200
    assert [str(sent.url) for sent in seen] == ['https://api.kimi.com/coding/v1/chat/completions']


@pytest.mark.parametrize(
    'region, url',
    [
        (None, 'https://api.z.ai/api/paas/v4/chat/completions'),
        ('china', 'https://open.bigmodel.cn/api/paas/v4/chat/completions'),
        ('global_coding', 'https://api.z.ai/api/coding/paas/v4/chat/completions'),
        ('china_coding', 'https://open.bigmodel.cn/api/coding/paas/v4/chat/completions'),
    ],
)
async def test_each_zai_region_reaches_its_own_api_path_the_coding_plans_included(keyring, region, url):
    row = _row('zai', **({} if region is None else {'region': region}))
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/zai/chat/completions')
    assert response.status_code == 200
    assert [str(sent.url) for sent in seen] == [url]


async def test_an_unknown_region_is_refused_at_the_relay_and_nothing_is_sent(keyring):
    row = _row('qianfan', region='mars')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/qianfan/chat/completions')
    assert response.status_code == 403 and response.json()['error'] == 'bad_region'
    assert 'mars' not in response.text and seen == []


@pytest.mark.parametrize(
    'provider, fields, method, path, url',
    [
        ('deepl', {}, 'POST', '/v2/translate', 'https://api.deepl.com/v2/translate'),
        ('deepl', {'region': 'free'}, 'POST', '/v2/write/rephrase', 'https://api-free.deepl.com/v2/write/rephrase'),
        ('landing_ai', {}, 'POST', '/v1/ade/parse', 'https://api.va.landing.ai/v1/ade/parse'),
        (
            'landing_ai',
            {'region': 'eu'},
            'POST',
            '/v1/ade/extract',
            'https://api.va.eu-west-1.landing.ai/v1/ade/extract',
        ),
        ('llamaparse', {}, 'POST', '/api/parsing/upload', 'https://api.cloud.llamaindex.ai/api/parsing/upload'),
        (
            'llamaparse',
            {'region': 'eu'},
            'GET',
            '/api/parsing/job/j-1',
            'https://api.cloud.eu.llamaindex.ai/api/parsing/job/j-1',
        ),
        ('xtrace', {}, 'POST', '/v1/memories', 'https://api.production.xtrace.ai/v1/memories'),
        (
            'xtrace',
            {'region': 'staging'},
            'GET',
            '/v1/memories/jobs/j-1',
            'https://api.staging.xtrace.ai/v1/memories/jobs/j-1',
        ),
    ],
)
async def test_each_converted_types_region_reaches_its_host_and_the_nodes_path(
    keyring, provider, fields, method, path, url
):
    # xtrace's org id rides in a header of its own: a plain field its connection holds
    row = _row(provider, **fields, **({'orgId': 'org_r269'} if provider == 'xtrace' else {}))
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, f'/h/{provider}{path}', method)
    assert response.status_code == 200
    assert [str(sent.url) for sent in seen] == [url]


async def test_a_pipedrive_company_reaches_its_subdomain_with_the_token_in_a_header_never_the_url(keyring):
    row = _row('pipedrive', company='acme')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/pipedrive/api/v2/deals?limit=5', **{'x-api-token': 'placeholder'})
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == 'https://acme.pipedrive.com/api/v2/deals?limit=5'
    assert sent.headers['x-api-token'] == SECRET
    assert 'api_token' not in str(sent.url) and SECRET not in str(sent.url)
    assert urlsplit(str(sent.url)).query == 'limit=5'


async def test_a_pipedrive_connection_with_no_company_reaches_the_api_host_as_before(keyring):
    row = _row('pipedrive')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/pipedrive/api/v1/deals')
    assert response.status_code == 200
    assert [str(sent.url) for sent in seen] == ['https://api.pipedrive.com/api/v1/deals']


async def test_a_template_field_that_is_no_host_label_is_refused_at_the_relay_and_nothing_is_sent(keyring):
    row = _row('pipedrive', company='evil.com')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/pipedrive/api/v2/deals')
    assert response.status_code == 403 and response.json()['error'] == 'bad_origin'
    assert 'evil' not in response.text and seen == []


# ==== A connection's own origin over the one it was saved with (customOrigin) ================


async def test_a_row_saved_with_its_own_origin_reaches_the_custom_endpoint_it_names_since(keyring):
    # R198: a Reducto row saved before the types with another origin than the type's, given a
    # customEndpoint since: its requests go there, so the saved origin is never read
    row = _row('reducto', 'https://legacy.example.com', customEndpoint='https://reducto.example.internal/base')
    assert await _origin(keyring, row) == 'https://reducto.example.internal/base'
    response, seen = await _relay(row, '/h/reducto/parse', 'POST')
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == 'https://reducto.example.internal/base/parse'
    assert sent.headers['authorization'] == f'Bearer {SECRET}'


async def test_a_row_saved_with_its_own_origin_and_no_custom_endpoint_is_still_refused(keyring):
    # Its key was given for the saved address, never the type's: it is not sent elsewhere
    refused = await _refused(keyring, _row('reducto', 'https://legacy.example.com'))
    assert (refused.status, refused.code) == (403, 'saved_origin')
    # ... nor with the field left empty or blank (the type's origin then)
    for held in ('', '  '):
        row = _row('reducto', 'https://legacy.example.com', customEndpoint=held)
        keyring.rows[row.row_id] = row
        response, seen = await _relay(row, '/h/reducto/parse', 'POST')
        assert response.status_code == 403 and response.json()['error'] == 'saved_origin' and seen == [], held


# ==== A placed plain value's surrounding whitespace (R376's rule for a plain field) =========

#: A CA's PEM: many lines, its trailing newline its own.
_PEM = '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n'


async def test_a_workspace_pasted_with_whitespace_is_sent_in_its_header_without_it(keyring):
    # The old Hotdata node stripped its workspace id (cfg.workspace_id.strip()); the row keeps it as pasted
    row = _row('hotdata', workspace=' ws-1\r\n', caCertificate=_PEM)
    keyring.rows[row.row_id] = row
    grant = await _store(row).lookup(CONTROL_ID, 'n_1', 'hotdata')
    assert grant.fields['workspace'] == 'ws-1'
    # a field the type keeps exactly (a multi-line PEM) is left as it is, and the row is never written
    assert grant.fields['caCertificate'] == _PEM
    assert row.fields['workspace'] == ' ws-1\r\n'

    # Through the relay (no CA of its own: the stand-in upstream is the usual roots' client)
    row = _row('hotdata', workspace=' ws-1\r\n')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/hotdata/v1/query', 'POST')
    assert response.status_code == 200
    (sent,) = seen
    assert sent.headers['x-workspace-id'] == 'ws-1'
    assert sent.headers['authorization'] == f'Bearer {SECRET}'


async def test_a_url_or_host_label_pasted_with_whitespace_is_where_the_requests_go_without_it(keyring):
    # The connection's URL (its origin) and a host template's labels, each once refused as bad_origin
    row = _row('openai_compatible', url=' https://llm.example.com/v1 \n')
    assert await _origin(keyring, row) == 'https://llm.example.com/v1'
    assert routed_origin(row, TYPES.get('openai_compatible')) == 'https://llm.example.com/v1'
    row = _row('pipedrive', company='\tacme\n')
    assert await _origin(keyring, row) == 'https://acme.pipedrive.com'
    assert routed_origin(row, TYPES.get('pipedrive')) == 'https://acme.pipedrive.com'


async def test_a_signers_plain_values_are_signed_without_the_whitespace_around_them(keyring):
    # S3's key id and region are written into the Authorization header it signs
    row = _row('s3', endpoint='https://s3.eu-west-1.amazonaws.com\n', region=' eu-west-1 ', accessKeyId='AKIA0\n')
    keyring.rows[row.row_id] = row
    grant = await _store(row).lookup(CONTROL_ID, 'n_1', 's3')
    assert grant.origin == 'https://s3.eu-west-1.amazonaws.com'
    assert (grant.fields['region'], grant.fields['accessKeyId']) == ('eu-west-1', 'AKIA0')


@pytest.mark.parametrize(
    'provider, fields',
    [
        ('llamaparse', {}),
        ('llamaparse', {'region': 'eu'}),
        ('xtrace', {}),
        ('xtrace', {'region': 'staging'}),
    ],
)
async def test_a_custom_endpoint_replaces_the_region_whichever_the_connection_names(keyring, provider, fields):
    # A self-hosted LlamaCloud, another xTrace host: the connection's own address, its region not read
    row = _row(provider, customEndpoint='https://api.example.internal/base/', **fields)
    assert await _origin(keyring, row) == 'https://api.example.internal/base'


@pytest.mark.parametrize('held', ['', '  '], ids=['empty', 'blank'])
@pytest.mark.parametrize(
    'provider, region, origin',
    [
        ('llamaparse', None, 'https://api.cloud.llamaindex.ai'),
        ('llamaparse', 'eu', 'https://api.cloud.eu.llamaindex.ai'),
        ('xtrace', None, 'https://api.production.xtrace.ai'),
        ('xtrace', 'staging', 'https://api.staging.xtrace.ai'),
    ],
)
async def test_an_empty_custom_endpoint_leaves_the_region_the_connection_names(keyring, provider, region, origin, held):
    row = _row(provider, customEndpoint=held, **({} if region is None else {'region': region}))
    assert await _origin(keyring, row) == origin


@pytest.mark.parametrize('provider', ['llamaparse', 'xtrace'])
@pytest.mark.parametrize(
    'value', ['ftp://x.example', 'https://u@x.example', 'not a url', 'https://x.example/?q', 'https://x.example/#f']
)
async def test_a_custom_endpoint_that_is_no_http_url_is_refused_naming_the_field(keyring, provider, value):
    refused = await _refused(keyring, _row(provider, customEndpoint=value))
    assert (refused.status, refused.code) == (403, 'bad_origin')
    assert 'customEndpoint' in str(refused)


async def test_a_llamaparse_custom_endpoint_gets_the_key_and_the_nodes_path(keyring):
    row = _row('llamaparse', customEndpoint='https://llama.example.internal/base', region='eu')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/llamaparse/api/parsing/upload', 'POST')
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == 'https://llama.example.internal/base/api/parsing/upload'
    assert sent.headers['authorization'] == f'Bearer {SECRET}'


async def test_an_xtrace_custom_endpoint_gets_the_key_and_the_org_id_each_in_its_header(keyring):
    row = _row('xtrace', customEndpoint='https://xtrace.example.internal', orgId='org_r269')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/xtrace/v1/memories/search', 'POST')
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == 'https://xtrace.example.internal/v1/memories/search'
    assert sent.headers.get_list('x-api-key') == [SECRET]
    assert sent.headers.get_list('x-org-id') == ['org_r269']


async def test_a_custom_endpoint_that_is_no_url_is_refused_at_the_relay_and_nothing_is_sent(keyring):
    row = _row('xtrace', customEndpoint='https://user@xtrace.example.internal', orgId='org_r269')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/xtrace/v1/memories/search', 'POST')
    assert response.status_code == 403 and response.json()['error'] == 'bad_origin'
    assert 'xtrace.example.internal' not in response.text and seen == []


# ==== A Cognee connection's own server (its origin, $url) ================================


@pytest.mark.parametrize(
    'url, origin',
    [
        # a self-hosted server on its own port, over http or https, or a Cognee Cloud instance
        ('http://localhost:8000', 'http://localhost:8000'),
        ('https://cognee.example.internal:8443/', 'https://cognee.example.internal:8443'),
        ('https://tenant.cognee.example.com/base', 'https://tenant.cognee.example.com/base'),
    ],
)
async def test_a_cognee_connection_reaches_the_server_its_url_names(keyring, url, origin):
    assert await _origin(keyring, _row('cognee', url=url)) == origin


async def test_a_cognee_connection_with_no_url_has_nowhere_to_go(keyring):
    refused = await _refused(keyring, _row('cognee'))
    assert (refused.status, refused.code) == (403, 'no_origin')
    assert 'url' in str(refused)


@pytest.mark.parametrize(
    'url',
    ['ftp://cognee.example.com', 'https://u@cognee.example.com', 'cognee.example.com', 'https://cognee.example.com/?q'],
)
async def test_a_cognee_url_that_is_no_http_url_is_refused_naming_the_field(keyring, url):
    refused = await _refused(keyring, _row('cognee', url=url))
    assert (refused.status, refused.code) == (403, 'bad_origin')
    assert 'url' in str(refused)


async def test_a_cognee_connection_reaches_its_server_with_its_key_and_the_status_query(keyring):
    row = _row('cognee', url='https://cognee.example.internal/')
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/cognee/api/v1/datasets/status?dataset=d-1&pipeline=cognify_pipeline')
    assert response.status_code == 200
    (sent,) = seen
    assert (
        str(sent.url) == 'https://cognee.example.internal/api/v1/datasets/status?dataset=d-1&pipeline=cognify_pipeline'
    )
    assert sent.headers.get_list('x-api-key') == [SECRET]


# ==== A connection's url as its origin (elasticsearch) ===================================

#: An Elastic Cloud Hosted deployment on the port pipes saved before the connection used.
ELASTIC_HOSTED = 'https://docs-r290.es.us-east-1.aws.elastic.cloud:9243'

#: The same deployment on 443, as written.
ELASTIC_443 = 'https://docs-r290.es.us-east-1.aws.elastic.cloud:443'


@pytest.mark.parametrize(
    'url, origin',
    [
        # Hosted on 9243 or 443, Serverless on 443, each as written; a URL with no port keeps https's own
        (ELASTIC_HOSTED, ELASTIC_HOSTED),
        (ELASTIC_443, ELASTIC_443),
        ('https://docs-r290.es.us-east-1.aws.elastic.cloud', 'https://docs-r290.es.us-east-1.aws.elastic.cloud'),
    ],
)
async def test_an_elasticsearch_connection_is_granted_its_url_as_its_origin(keyring, url, origin):
    assert await _origin(keyring, _row('elasticsearch', url=url)) == origin


async def test_an_elasticsearch_call_reaches_the_connections_url_with_the_key_after_apikey(keyring):
    row = _row('elasticsearch', url=ELASTIC_HOSTED)
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/elasticsearch/docs/_search?scroll=5m', 'POST', authorization='ApiKey x')
    assert response.status_code == 200
    (sent,) = seen
    assert str(sent.url) == f'{ELASTIC_HOSTED}/docs/_search?scroll=5m'
    assert sent.headers.get_list('authorization') == [f'ApiKey {SECRET}']


async def test_an_elasticsearch_call_on_a_system_index_never_reaches_the_deployment(keyring):
    row = _row('elasticsearch', url=ELASTIC_HOSTED)
    keyring.rows[row.row_id] = row
    response, seen = await _relay(row, '/h/elasticsearch/.security-7/_search', 'POST')
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert SECRET not in response.text and seen == []
