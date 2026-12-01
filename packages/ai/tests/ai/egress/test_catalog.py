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

"""Unit tests for ai.egress.catalog: where each provider's key goes."""

from __future__ import annotations

import pytest

from ai.egress.catalog import DEFAULT_CATALOG, Catalog, CatalogError, Placement, Provider


def test_a_header_placement_may_carry_a_prefix():
    placement = Placement('header', 'authorization', 'Bearer ')
    assert placement.prefix == 'Bearer '


@pytest.mark.parametrize(
    'kind, name, prefix',
    [('cookie', 'x', ''), ('header', '', ''), ('query', 'api_token', 'Bearer ')],
)
def test_a_placement_that_cannot_be_applied_is_refused(kind, name, prefix):
    with pytest.raises(CatalogError):
        Placement(kind, name, prefix)


@pytest.mark.parametrize('name', ['', 'open/ai', 'open ai', 'a.b'])
def test_a_provider_name_is_one_path_segment(name):
    with pytest.raises(CatalogError):
        Provider(name, Placement('header', 'x-api-key'))


@pytest.mark.parametrize('origin', ['http://api.example.com', 'https://api.example.com/v1', 'api.example.com'])
def test_a_fixed_origin_is_https_with_no_path(origin):
    with pytest.raises(CatalogError):
        Provider('example', Placement('header', 'x-api-key'), origin=origin)


@pytest.mark.parametrize('origin', ['http://127.0.0.1:11434', 'http://localhost:8000', 'http://[::1]:9000'])
def test_plain_http_is_allowed_on_loopback_only(origin):
    assert Provider('local', Placement('header', 'x-api-key'), origin=origin).origin == origin


@pytest.mark.parametrize(
    'origin',
    [
        'http://127.0.0.1:80@api.example.com',  # the host is api.example.com; the rest is user information
        'http://localhost@api.example.com',
        'https://user:secret@api.example.com',
        'https://api.example.com:99999',
        'https://api.example.com:0',
        'https://api.example.com:https',
        'https://api.example.com?x=1',
        'https://api.example.com#top',
        'https://[::1',
    ],
)
def test_an_origin_is_judged_by_its_parsed_host_and_port(origin):
    with pytest.raises(CatalogError):
        Provider('example', Placement('header', 'x-api-key'), origin=origin)


def test_an_https_origin_may_name_a_port():
    assert Provider('example', Placement('header', 'x-api-key'), origin='https://api.example.com:8443')


def test_a_frame_placement_names_its_pointer_and_its_frames():
    placement = Placement('frame', '/d/token', when=(('/op', (2, 6)),))
    assert placement.when == (('/op', (2, 6)),)


@pytest.mark.parametrize(
    'name, when',
    [
        ('d.token', (('/op', (2,)),)),  # not a JSON pointer
        ('/d/token', ()),  # no frames named
        ('/d/token', (('op', (2,)),)),  # a condition that is not a pointer
        ('/d/token', (('/op', ()),)),  # a condition with no values
    ],
)
def test_a_frame_placement_that_cannot_be_applied_is_refused(name, when):
    with pytest.raises(CatalogError):
        Placement('frame', name, when=when)


def test_only_a_frame_placement_takes_a_condition():
    with pytest.raises(CatalogError):
        Placement('header', 'authorization', when=(('/op', (2,)),))


def test_from_mapping_reads_a_frame_condition():
    catalog = Catalog.from_mapping(
        {
            'gw': {
                'placement': {'kind': 'frame', 'name': '/d/token', 'when': {'/op': [2, 6]}},
                'origin': 'https://gw.example',
            }
        }
    )
    assert catalog.get('gw') == DEFAULT_CATALOG.get('discord_gateway').__class__(
        'gw', Placement('frame', '/d/token', when=(('/op', (2, 6)),)), origin='https://gw.example'
    )


def test_a_client_base_is_a_path():
    with pytest.raises(CatalogError):
        Provider('example', Placement('header', 'x-api-key'), client_base='v1')


def test_a_catalog_names_each_provider_once():
    entry = Provider('example', Placement('header', 'x-api-key'))
    with pytest.raises(CatalogError):
        Catalog([entry, entry])


def test_from_mapping_builds_the_same_entries():
    catalog = Catalog.from_mapping(
        {
            'openai': {
                'placement': {'kind': 'header', 'name': 'authorization', 'prefix': 'Bearer '},
                'origin': 'https://api.openai.com',
                'client_base': '/v1',
                'usage': 'openai',
                'include_usage': True,
            },
            'qdrant': {'placement': {'kind': 'header', 'name': 'api-key'}},
        }
    )
    assert catalog.get('openai') == DEFAULT_CATALOG.get('openai')
    assert catalog.get('qdrant').origin == ''
    assert 'qdrant' in catalog
    assert catalog.get('nobody') is None


def test_from_mapping_refuses_a_malformed_entry():
    with pytest.raises(CatalogError, match='example'):
        Catalog.from_mapping({'example': {'origin': 'https://x.example'}})


def test_the_default_catalog_covers_the_providers_the_nodes_call_today():
    names = {p.name for p in DEFAULT_CATALOG}
    assert {'openai', 'anthropic', 'gemini', 'mistral', 'xai', 'perplexity', 'deepseek', 'zai'} <= names
    assert {'moonshot', 'gmi', 'minimax', 'qianfan', 'dashscope', 'nebius', 'openai_compatible'} <= names
    assert {'cohere', 'rime', 'elevenlabs', 'qdrant', 'pipedrive'} <= names
    assert DEFAULT_CATALOG.get('openai').client_base == '/v1'
    assert DEFAULT_CATALOG.get('zai').client_base == '/api/paas/v4'
    assert DEFAULT_CATALOG.get('dashscope').origin == ''  # the account picks the region
    assert DEFAULT_CATALOG.get('pipedrive').placement.kind == 'query'
    assert DEFAULT_CATALOG.get('gemini').placement.name == 'x-goog-api-key'


def test_only_openai_has_stream_usage_forced():
    assert [p.name for p in DEFAULT_CATALOG if p.include_usage] == ['openai']


@pytest.mark.parametrize('usage', ['cohere', 'tokens'])
def test_an_unknown_usage_kind_is_refused(usage):
    with pytest.raises(CatalogError):
        Provider('example', Placement('header', 'x-api-key'), usage=usage)


def test_include_usage_needs_the_openai_kind():
    with pytest.raises(CatalogError):
        Provider('example', Placement('header', 'x-api-key'), usage='anthropic', include_usage=True)
