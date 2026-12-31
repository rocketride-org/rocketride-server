# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for tool_brightdata (no network, no engine runtime).

Bootstrap mirrors test_notion.py: stub the engine-only modules (rocketlib,
ai.common.*), load the node's submodules standalone via a synthetic package,
then restore sys.modules so the stubs never leak into a shared pytest session.

brightdata_client.request() does `import requests` inside the function, so
tests stand a fake module in for it via sys.modules instead of patching an
attribute.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_brightdata'


def _load_modules():
    """Import tool_brightdata's submodules standalone, stubbing engine-only deps."""
    _core = ('rocketlib', 'ai', 'ai.common', 'ai.common.utils')
    _saved = {name: sys.modules.get(name) for name in _core}

    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IGlobalBase = type('IGlobalBase', (), {})
    rocketlib.IInstanceBase = type('IInstanceBase', (), {})
    rocketlib.IValidatorBase = type('IValidatorBase', (), {})

    def _tool_function(*args, **kwargs):
        def decorator(fn):
            fn.__tool_meta__ = kwargs
            return fn

        return decorator

    rocketlib.tool_function = _tool_function
    rocketlib.warning = Mock()
    sys.modules['rocketlib'] = rocketlib

    sys.modules['ai'] = types.ModuleType('ai')
    sys.modules['ai'].__path__ = []
    sys.modules['ai.common'] = types.ModuleType('ai.common')
    sys.modules['ai.common'].__path__ = []

    ai_utils = types.ModuleType('ai.common.utils')

    def normalize_tool_input(value, **kwargs):
        return value if isinstance(value, dict) else {}

    ai_utils.normalize_tool_input = normalize_tool_input
    ai_utils.no_cookie_session = Mock(name='no_cookie_session')
    sys.modules['ai.common.utils'] = ai_utils

    names = ('brightdata_client', 'IGlobal', 'IInstance', 'IValidator')
    pkg = types.ModuleType('tool_brightdata')
    pkg.__path__ = [str(_DIR)]
    sys.modules['tool_brightdata'] = pkg
    try:
        for name in names:
            spec = importlib.util.spec_from_file_location(f'tool_brightdata.{name}', _DIR / f'{name}.py')
            module = importlib.util.module_from_spec(spec)
            sys.modules[f'tool_brightdata.{name}'] = module
            spec.loader.exec_module(module)
        return tuple(sys.modules[f'tool_brightdata.{name}'] for name in names), rocketlib, ai_utils
    finally:
        sys.modules.pop('tool_brightdata', None)
        for name in names:
            sys.modules.pop(f'tool_brightdata.{name}', None)
        for name, mod in _saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


(_bd, _ig, _ii, _iv), _rocketlib, _ai_utils = _load_modules()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resp(status=200, *, text='', headers=None):
    resp = Mock(spec=requests.Response)
    resp.status_code = status
    resp.ok = 200 <= status < 300
    resp.text = text
    resp.reason = 'reason'
    resp.headers = headers or {}
    return resp


@pytest.fixture
def mock_requests(monkeypatch):
    """Stand in for the real `requests` package (see module docstring)."""
    fake = Mock()
    fake.exceptions = requests.exceptions
    monkeypatch.setitem(sys.modules, 'requests', fake)
    return fake


def _glob(**overrides):
    """An IGlobal-shaped object with the node's defaults."""
    glob = Mock()
    glob.apikey = 'test-key'
    # The fake `requests` when the test uses one, so a tool call's post is recorded there
    glob.session = sys.modules['requests']
    glob.unlocker_zone = 'unlocker_zone'
    glob.serp_zone = 'serp_zone'
    glob.default_country = ''
    glob.max_results = 10
    glob.max_content_bytes = 200000
    glob.allowed_domains = ''
    glob.allow_render = False
    for key, value in overrides.items():
        setattr(glob, key, value)
    return glob


def _instance(**overrides):
    """Build an IInstance without running the engine lifecycle."""
    inst = _ii.IInstance.__new__(_ii.IInstance)
    inst.IGlobal = _glob(**overrides)
    return inst


def _body(mock_requests):
    return mock_requests.post.call_args.kwargs['json']


SERP_JSON = json.dumps(
    {
        'organic': [
            {'rank': 1, 'title': 'Pizza', 'link': 'https://example.com/pizza', 'description': 'About pizza'},
            {'rank': 2, 'title': 'More', 'link': 'https://example.org/', 'description': 'More pizza'},
        ]
    }
)


# ---------------------------------------------------------------------------
# build_search_url
# ---------------------------------------------------------------------------


class TestBuildSearchUrl:
    def test_google_url_carries_every_parameter(self):
        url = _bd.build_search_url('google', 'pizza', num=5, country='us', language='en')
        parts = urlsplit(url)
        assert f'{parts.scheme}://{parts.netloc}{parts.path}' == 'https://www.google.com/search'
        assert parse_qs(parts.query) == {
            'q': ['pizza'],
            'hl': ['en'],
            'gl': ['us'],
            'num': ['5'],
            'brd_json': ['1'],
        }

    def test_bing_uses_its_own_parameter_names(self):
        url = _bd.build_search_url('bing', 'pizza', num=7, country='gb', language='en')
        parts = urlsplit(url)
        assert parts.netloc == 'www.bing.com'
        assert parse_qs(parts.query) == {
            'q': ['pizza'],
            'setlang': ['en'],
            'cc': ['gb'],
            'count': ['7'],
            'brd_json': ['1'],
        }

    def test_country_and_language_are_left_out_when_empty(self):
        query = parse_qs(urlsplit(_bd.build_search_url('google', 'x', num=3)).query)
        assert set(query) == {'q', 'num', 'brd_json'}

    def test_query_is_percent_encoded_and_round_trips(self):
        text = 'a&b=c d/é#?'
        url = _bd.build_search_url('google', text, num=1)
        assert '&b=c' not in url
        assert parse_qs(urlsplit(url).query)['q'] == [text]

    def test_engine_url_is_fixed_so_the_agent_cannot_choose_a_host(self):
        url = _bd.build_search_url('google', 'https://evil.example/', num=1)
        assert urlsplit(url).netloc == 'www.google.com'


# ---------------------------------------------------------------------------
# country / language cleaning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'value,expected', [('US', 'us'), (' gb ', 'gb'), ('usa', ''), ('1a', ''), ('', ''), (None, ''), (5, '')]
)
def test_clean_country(value, expected):
    assert _bd.clean_country(value) == expected


@pytest.mark.parametrize(
    'value,expected', [('EN', 'en'), ('pt-BR', 'pt-br'), ('en_US', ''), ('english', ''), ('', ''), (None, '')]
)
def test_clean_language(value, expected):
    assert _bd.clean_language(value) == expected


# ---------------------------------------------------------------------------
# map_results / parse_search_body
# ---------------------------------------------------------------------------


class TestMapResults:
    def test_maps_the_organic_fields(self):
        out = _bd.map_results(json.loads(SERP_JSON), 10)
        assert out == [
            {'position': 1, 'title': 'Pizza', 'url': 'https://example.com/pizza', 'description': 'About pizza'},
            {'position': 2, 'title': 'More', 'url': 'https://example.org/', 'description': 'More pizza'},
        ]

    def test_position_falls_back_to_global_rank_then_index(self):
        data = {
            'organic': [
                {'global_rank': 4, 'link': 'https://a.example/'},
                {'link': 'https://b.example/'},
            ]
        }
        assert [r['position'] for r in _bd.map_results(data, 10)] == [4, 2]

    def test_a_boolean_rank_is_not_a_position(self):
        out = _bd.map_results({'organic': [{'rank': True, 'link': 'https://a.example/'}]}, 10)
        assert out[0]['position'] == 1

    def test_url_and_snippet_are_accepted_as_alternate_keys(self):
        out = _bd.map_results({'organic': [{'url': 'https://a.example/', 'snippet': 'text'}]}, 10)
        assert out[0]['url'] == 'https://a.example/'
        assert out[0]['description'] == 'text'

    def test_results_without_an_http_link_are_dropped(self):
        data = {
            'organic': [
                {'title': 'no link'},
                {'link': 'javascript:alert(1)'},
                {'link': 'ftp://a.example/'},
                {'link': 5},
                'not a dict',
                {'link': 'https://ok.example/'},
            ]
        }
        assert [r['url'] for r in _bd.map_results(data, 10)] == ['https://ok.example/']

    @pytest.mark.parametrize('link', ['https://[invalid.example', 'https:///missing-host', 'https://:443/'])
    def test_a_link_that_is_no_url_is_dropped_and_the_rest_are_kept(self, link):
        data = {'organic': [{'link': link}, {'link': 'https://ok.example/'}]}
        assert [r['url'] for r in _bd.map_results(data, 10)] == ['https://ok.example/']

    def test_limit_caps_the_list(self):
        data = {'organic': [{'link': f'https://a.example/{i}'} for i in range(10)]}
        assert len(_bd.map_results(data, 3)) == 3

    @pytest.mark.parametrize('data', [{}, {'organic': None}, {'organic': 'x'}, {'organic': {}}])
    def test_missing_or_malformed_organic_gives_no_results(self, data):
        assert _bd.map_results(data, 10) == []


class TestParseSearchBody:
    def test_plain_json_is_parsed(self):
        assert _bd.parse_search_body(SERP_JSON)['organic'][0]['title'] == 'Pizza'

    def test_an_envelope_with_a_string_body_is_unwrapped(self):
        envelope = json.dumps({'status_code': 200, 'headers': {}, 'body': SERP_JSON})
        assert _bd.parse_search_body(envelope)['organic'][1]['title'] == 'More'

    def test_a_non_json_page_names_the_serp_zone(self):
        with pytest.raises(_bd.BrightDataAPIError, match='serpZone'):
            _bd.parse_search_body('<html>results</html>')

    def test_a_json_list_is_refused(self):
        with pytest.raises(_bd.BrightDataAPIError, match='unexpected'):
            _bd.parse_search_body('[1, 2]')


# ---------------------------------------------------------------------------
# unwrap_envelope
# ---------------------------------------------------------------------------


class TestUnwrapEnvelope:
    def test_a_page_is_returned_unchanged(self):
        assert _bd.unwrap_envelope('# Title\n\ntext') == (None, '# Title\n\ntext')

    def test_an_envelope_gives_its_status_and_body(self):
        text = json.dumps({'status_code': 404, 'headers': {}, 'body': 'gone'})
        assert _bd.unwrap_envelope(text) == (404, 'gone')

    def test_a_non_string_envelope_body_is_serialised(self):
        text = json.dumps({'status_code': 200, 'body': {'a': 1}})
        assert _bd.unwrap_envelope(text) == (200, '{"a": 1}')

    def test_json_without_envelope_keys_is_a_page(self):
        page = json.dumps({'status_code': 200})
        assert _bd.unwrap_envelope(page) == (None, page)

    def test_broken_json_is_a_page(self):
        assert _bd.unwrap_envelope('{not json') == (None, '{not json')


# ---------------------------------------------------------------------------
# domain allow-list
# ---------------------------------------------------------------------------


class TestParseDomains:
    def test_splits_trims_and_lowercases(self):
        assert _bd.parse_domains(' Example.COM , docs.example.org ') == ['example.com', 'docs.example.org']

    def test_a_wildcard_or_dot_prefix_is_dropped(self):
        assert _bd.parse_domains('*.example.com, .example.org') == ['example.com', 'example.org']

    @pytest.mark.parametrize('value', ['', None, ' , ,'])
    def test_empty_gives_no_domains(self, value):
        assert _bd.parse_domains(value) == []


class TestCheckTarget:
    def test_empty_allow_list_allows_any_host(self):
        assert _bd.check_target('https://anything.example/page', '') == 'anything.example'

    def test_exact_host_is_allowed(self):
        assert _bd.check_target('https://example.com/x', 'example.com') == 'example.com'

    def test_subdomain_is_allowed(self):
        assert _bd.check_target('https://docs.example.com/x', 'example.com') == 'docs.example.com'

    def test_host_case_does_not_matter(self):
        assert _bd.check_target('https://DOCS.Example.COM/x', 'example.com') == 'docs.example.com'

    def test_other_host_is_refused(self):
        with pytest.raises(_bd.BrightDataAPIError, match='not in allowedDomains'):
            _bd.check_target('https://other.example/x', 'example.com')

    def test_a_lookalike_suffix_is_refused(self):
        with pytest.raises(_bd.BrightDataAPIError, match='not in allowedDomains'):
            _bd.check_target('https://evilexample.com/x', 'example.com')

    def test_userinfo_cannot_smuggle_an_allowed_host(self):
        with pytest.raises(_bd.BrightDataAPIError, match='not in allowedDomains'):
            _bd.check_target('https://example.com@evil.example/x', 'example.com')

    @pytest.mark.parametrize('url', ['ftp://example.com/x', 'file:///etc/passwd', 'example.com/x', 'https:///x', ''])
    def test_only_absolute_http_urls_pass(self, url):
        with pytest.raises(_bd.BrightDataAPIError, match='http or https'):
            _bd.check_target(url, '')


# ---------------------------------------------------------------------------
# clip_content
# ---------------------------------------------------------------------------


class TestClipContent:
    def test_short_text_is_untouched(self):
        assert _bd.clip_content('hello', 10) == ('hello', False)

    def test_text_exactly_at_the_cap_is_untouched(self):
        assert _bd.clip_content('hello', 5) == ('hello', False)

    def test_long_text_is_cut_and_flagged(self):
        assert _bd.clip_content('hello world', 5) == ('hello', True)

    def test_a_multibyte_character_is_never_split(self):
        text, truncated = _bd.clip_content('aé', 2)  # é is 2 bytes, so only 'a' fits
        assert (text, truncated) == ('a', True)
        assert len(text.encode('utf-8')) <= 2


# ---------------------------------------------------------------------------
# request()
# ---------------------------------------------------------------------------


class TestRequest:
    def test_posts_the_documented_body_and_bearer_header(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='page')
        resp = _bd.request(session=mock_requests, api_key='k', zone='z', url='https://example.com/')
        assert resp.text == 'page'
        call = mock_requests.post.call_args
        assert call.args == ('https://api.brightdata.com/request',)
        assert call.kwargs['headers']['Authorization'] == 'Bearer k'
        assert call.kwargs['json'] == {'zone': 'z', 'url': 'https://example.com/', 'format': 'raw'}
        assert call.kwargs['timeout'] == 60

    def test_the_response_format_can_be_json(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='{}')
        _bd.request(session=mock_requests, api_key='k', zone='z', url='u', response_format='json', data_format='parsed')
        assert (_body(mock_requests)['format'], _body(mock_requests)['data_format']) == ('json', 'parsed')

    def test_optional_fields_are_sent_only_when_set(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='page')
        _bd.request(
            session=mock_requests, api_key='k', zone='z', url='u', data_format='markdown', country='us', render=True
        )
        assert _body(mock_requests) == {
            'zone': 'z',
            'url': 'u',
            'format': 'raw',
            'data_format': 'markdown',
            'country': 'us',
            'render': 'true',
        }

    def test_a_401_names_the_api_key(self, mock_requests):
        mock_requests.post.return_value = _resp(401, text='unauthorized')
        with pytest.raises(_bd.BrightDataAPIError, match='API key') as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert info.value.status_code == 401
        assert mock_requests.post.call_count == 1

    def test_a_400_returns_the_error_header_verbatim(self, mock_requests):
        mock_requests.post.return_value = _resp(400, text='body', headers={'x-brd-err-msg': 'zone not found'})
        with pytest.raises(_bd.BrightDataAPIError) as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert str(info.value) == 'Bright Data 400: zone not found'
        assert info.value.status_code == 400

    def test_a_400_falls_back_to_the_body(self, mock_requests):
        mock_requests.post.return_value = _resp(400, text='bad url')
        with pytest.raises(_bd.BrightDataAPIError, match='bad url'):
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')

    def test_a_long_error_is_cut(self, mock_requests):
        mock_requests.post.return_value = _resp(402, text='x' * 5000)
        with pytest.raises(_bd.BrightDataAPIError) as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert len(str(info.value)) < 600

    def test_a_4xx_is_never_retried(self, mock_requests):
        mock_requests.post.return_value = _resp(403, text='forbidden')
        with pytest.raises(_bd.BrightDataAPIError):
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert mock_requests.post.call_count == 1

    def test_a_returned_page_is_never_retried(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='page')
        _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert mock_requests.post.call_count == 1

    def test_a_5xx_is_retried_once_then_succeeds(self, mock_requests):
        mock_requests.post.side_effect = [_resp(502, text='bad gateway'), _resp(200, text='page')]
        assert _bd.request(session=mock_requests, api_key='k', zone='z', url='u').text == 'page'
        assert mock_requests.post.call_count == 2

    def test_two_5xx_in_a_row_raise_after_exactly_two_attempts(self, mock_requests):
        mock_requests.post.return_value = _resp(503, text='down')
        with pytest.raises(_bd.BrightDataAPIError, match='503') as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert info.value.status_code == 503
        assert mock_requests.post.call_count == 2

    def test_a_timeout_is_retried_once_then_succeeds(self, mock_requests):
        mock_requests.post.side_effect = [requests.exceptions.Timeout('slow'), _resp(200, text='page')]
        assert _bd.request(session=mock_requests, api_key='k', zone='z', url='u').text == 'page'
        assert mock_requests.post.call_count == 2

    def test_two_timeouts_raise_an_error_naming_the_url(self, mock_requests):
        mock_requests.post.side_effect = requests.exceptions.Timeout('slow')
        with pytest.raises(_bd.BrightDataAPIError, match='https://example.com/slow') as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='https://example.com/slow')
        assert 'timed out after 60 s' in str(info.value)
        assert mock_requests.post.call_count == 2

    def test_a_connection_error_is_not_retried_and_is_normalised(self, mock_requests):
        mock_requests.post.side_effect = requests.exceptions.ConnectionError('boom')
        with pytest.raises(_bd.BrightDataAPIError, match='ConnectionError') as info:
            _bd.request(session=mock_requests, api_key='k', zone='z', url='u')
        assert info.value.status_code == 0
        assert isinstance(info.value.__cause__, requests.exceptions.ConnectionError)
        assert mock_requests.post.call_count == 1

    @pytest.mark.parametrize(
        'status, text, headers',
        [
            (400, 'invalid key SECRET-KEY-123', {}),
            (403, '', {'x-brd-err-msg': 'token SECRET-KEY-123 is not allowed'}),
            (502, 'upstream refused SECRET-KEY-123', {}),
            # The key straddles the length cap
            (400, 'x' * (_bd.MAX_ERROR_LENGTH - 6) + 'SECRET-KEY-123', {}),
        ],
    )
    def test_the_api_key_never_appears_in_an_error(self, status, text, headers, mock_requests):
        mock_requests.post.return_value = _resp(status, text=text, headers=headers)
        with pytest.raises(_bd.BrightDataAPIError) as info:
            _bd.request(session=mock_requests, api_key='SECRET-KEY-123', zone='z', url='u')
        assert 'SECRET' not in str(info.value)


# ---------------------------------------------------------------------------
# IGlobal
# ---------------------------------------------------------------------------


class _Server:
    """Stands in for ``self.server``: the node's Bright Data connection, or its refusal."""

    def __init__(self, key='k', refusal=None):
        self.key = key
        self.refusal = refusal
        self.fetches = []

    def credentials(self, type):  # noqa: A002 - the engine's own word
        self.fetches.append(type)
        if self.refusal:
            raise RuntimeError(self.refusal)
        return types.SimpleNamespace(fields={'apikey': self.key})


@pytest.fixture(autouse=True)
def _session_helper(monkeypatch):
    """``beginGlobal`` imports ``ai.common.utils`` when it runs, so the stub goes back for each test."""
    monkeypatch.setitem(sys.modules, 'ai.common.utils', _ai_utils)
    _ai_utils.no_cookie_session.reset_mock()
    _rocketlib.warning.reset_mock()


def _global_instance(cfg, server=None):
    glob = _ig.IGlobal.__new__(_ig.IGlobal)
    glob.config = dict(cfg)
    glob.server = server or _Server()
    return glob


def _validator(cfg):
    validator = _iv.IValidator.__new__(_iv.IValidator)
    validator.config = dict(cfg)
    return validator


class TestIGlobal:
    def test_defaults(self):
        glob = _global_instance({})
        glob.beginGlobal()
        assert glob.unlocker_zone == ''
        assert glob.serp_zone == ''
        assert glob.default_country == ''
        assert glob.max_results == 10
        assert glob.max_content_bytes == 200000
        assert glob.allowed_domains == ''
        assert glob.allow_render is False

    def test_every_setting_is_read(self):
        glob = _global_instance(
            {
                'unlockerZone': ' unlock ',
                'serpZone': 'serp',
                'defaultCountry': 'US',
                'maxResults': 4,
                'maxContentBytes': 1000,
                'allowedDomains': 'example.com',
                'allowRender': True,
            }
        )
        glob.beginGlobal()
        assert (glob.unlocker_zone, glob.serp_zone, glob.default_country) == ('unlock', 'serp', 'us')
        assert (glob.max_results, glob.max_content_bytes) == (4, 1000)
        assert glob.allowed_domains == 'example.com'
        assert glob.allow_render is True

    @pytest.mark.parametrize('raw,expected', [(0, 1), (99, 20), ('7', 7), ('x', 10), (None, 10), (True, 10)])
    def test_max_results_is_clamped_to_1_to_20(self, raw, expected):
        glob = _global_instance({'maxResults': raw})
        glob.beginGlobal()
        assert glob.max_results == expected

    @pytest.mark.parametrize('raw,expected', [(-5, 1), ('x', 200000), (None, 200000), (5000, 5000)])
    def test_max_content_bytes_is_at_least_one(self, raw, expected):
        glob = _global_instance({'maxContentBytes': raw})
        glob.beginGlobal()
        assert glob.max_content_bytes == expected

    @pytest.mark.parametrize(
        'raw,expected', [(True, True), ('true', True), ('TRUE', True), ('false', False), ('', False), (False, False)]
    )
    def test_allow_render_reads_bools_and_strings(self, raw, expected):
        glob = _global_instance({'allowRender': raw})
        glob.beginGlobal()
        assert glob.allow_render is expected

    def test_the_key_comes_from_the_bright_data_connection(self):
        server = _Server(key=' connection-key ')
        glob = _global_instance({}, server)
        glob.beginGlobal()
        assert server.fetches == ['brightdata']
        assert glob.apikey == 'connection-key'
        assert glob.session is _ai_utils.no_cookie_session.return_value

    def test_a_refused_connection_stops_the_start_before_a_session_is_opened(self):
        glob = _global_instance({}, _Server(refusal='No connection is chosen'))
        with pytest.raises(RuntimeError, match='No connection is chosen'):
            glob.beginGlobal()
        assert glob.session is None
        _ai_utils.no_cookie_session.assert_not_called()

    def test_end_global_closes_the_session_and_clears_the_key(self):
        glob = _global_instance({})
        glob.beginGlobal()
        session = glob.session
        glob.endGlobal()
        session.close.assert_called_once()
        assert glob.apikey == '' and glob.session is None


class TestIValidator:
    def test_warns_when_no_zone_is_set(self):
        _validator({}).validateConfig()
        assert any('zone' in call.args[0] for call in _rocketlib.warning.call_args_list)

    def test_is_quiet_with_one_zone(self):
        _validator({'serpZone': 'z'}).validateConfig()
        _rocketlib.warning.assert_not_called()


# ---------------------------------------------------------------------------
# brightdata_search
# ---------------------------------------------------------------------------


class TestSearchTool:
    def test_returns_parsed_results(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        out = _instance().brightdata_search({'query': 'pizza'})
        assert out['success'] is True
        assert (out['query'], out['engine'], out['num_results']) == ('pizza', 'google', 2)
        assert out['results'][0] == {
            'position': 1,
            'title': 'Pizza',
            'url': 'https://example.com/pizza',
            'description': 'About pizza',
        }

    def test_sends_the_serp_zone_and_a_brd_json_url(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        _instance().brightdata_search({'query': 'pizza', 'country': 'US', 'language': 'en', 'num': 5})
        body = _body(mock_requests)
        assert body['zone'] == 'serp_zone'
        assert (body['format'], body['data_format']) == ('json', 'parsed')
        assert body['country'] == 'us'
        query = parse_qs(urlsplit(body['url']).query)
        assert query['q'] == ['pizza'] and query['brd_json'] == ['1'] and query['num'] == ['5']
        assert query['hl'] == ['en'] and query['gl'] == ['us']

    def test_bing_is_selectable(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        out = _instance().brightdata_search({'query': 'pizza', 'engine': 'Bing'})
        assert out['engine'] == 'bing'
        assert urlsplit(_body(mock_requests)['url']).netloc == 'www.bing.com'

    def test_an_unknown_engine_is_refused_without_a_request(self, mock_requests):
        out = _instance().brightdata_search({'query': 'pizza', 'engine': 'altavista'})
        assert out['success'] is False and 'engine' in out['error']
        mock_requests.post.assert_not_called()

    @pytest.mark.parametrize('args', [{}, {'query': ''}, {'query': '   '}])
    def test_a_query_is_required(self, args, mock_requests):
        out = _instance().brightdata_search(args)
        assert out['success'] is False and 'query' in out['error']
        mock_requests.post.assert_not_called()

    def test_a_missing_serp_zone_is_reported_without_a_request(self, mock_requests):
        out = _instance(serp_zone='').brightdata_search({'query': 'pizza'})
        assert out['success'] is False and 'serpZone' in out['error']
        mock_requests.post.assert_not_called()

    @pytest.mark.parametrize('num,expected', [(0, 1), (500, 20), (7, 7), ('x', 10), (True, 10), (None, 10)])
    def test_num_is_clamped_and_defaults_to_the_config(self, num, expected, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        _instance().brightdata_search({'query': 'pizza', 'num': num})
        assert parse_qs(urlsplit(_body(mock_requests)['url']).query)['num'] == [str(expected)]

    def test_results_are_capped_at_num(self, mock_requests):
        organic = [{'link': f'https://a.example/{i}', 'title': str(i)} for i in range(10)]
        mock_requests.post.return_value = _resp(200, text=json.dumps({'organic': organic}))
        out = _instance().brightdata_search({'query': 'x', 'num': 3})
        assert out['num_results'] == 3

    def test_the_default_country_is_used_when_the_agent_gives_none(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        _instance(default_country='de').brightdata_search({'query': 'pizza'})
        assert _body(mock_requests)['country'] == 'de'

    def test_an_invalid_country_is_ignored(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text=SERP_JSON)
        _instance().brightdata_search({'query': 'pizza', 'country': 'germany'})
        assert 'country' not in _body(mock_requests)

    def test_a_bright_data_error_comes_back_in_the_envelope(self, mock_requests):
        mock_requests.post.return_value = _resp(400, text='x', headers={'x-brd-err-msg': 'bad zone'})
        out = _instance().brightdata_search({'query': 'pizza'})
        assert out == {'success': False, 'error': 'Bright Data 400: bad zone'}

    def test_a_non_json_page_is_an_error_not_a_crash(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='<html></html>')
        out = _instance().brightdata_search({'query': 'pizza'})
        assert out['success'] is False and 'serpZone' in out['error']

    def test_zero_results_is_still_a_success(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='{"organic": []}')
        out = _instance().brightdata_search({'query': 'zzzz'})
        assert out['success'] is True and out['num_results'] == 0 and out['results'] == []


# ---------------------------------------------------------------------------
# brightdata_fetch
# ---------------------------------------------------------------------------


class TestFetchTool:
    def test_returns_markdown_by_default(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='# Title')
        out = _instance().brightdata_fetch({'url': 'https://example.com/a'})
        assert out == {
            'success': True,
            'url': 'https://example.com/a',
            'status': 200,
            'content': '# Title',
            'truncated': False,
        }
        body = _body(mock_requests)
        assert body['zone'] == 'unlocker_zone'
        assert body['data_format'] == 'markdown'
        assert 'render' not in body

    def test_html_asks_for_the_raw_page(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='<p>hi</p>')
        out = _instance().brightdata_fetch({'url': 'https://example.com/a', 'format': 'html'})
        assert out['content'] == '<p>hi</p>'
        assert 'data_format' not in _body(mock_requests)

    def test_an_unknown_format_is_refused_without_a_request(self, mock_requests):
        out = _instance().brightdata_fetch({'url': 'https://example.com/a', 'format': 'pdf'})
        assert out['success'] is False and 'format' in out['error']
        mock_requests.post.assert_not_called()

    @pytest.mark.parametrize('args', [{}, {'url': ''}, {'url': '  '}])
    def test_a_url_is_required(self, args, mock_requests):
        out = _instance().brightdata_fetch(args)
        assert out['success'] is False and 'url' in out['error']
        mock_requests.post.assert_not_called()

    def test_a_missing_unlocker_zone_is_reported_without_a_request(self, mock_requests):
        out = _instance(unlocker_zone='').brightdata_fetch({'url': 'https://example.com/a'})
        assert out['success'] is False and 'unlockerZone' in out['error']
        mock_requests.post.assert_not_called()

    def test_content_is_capped_and_flagged(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='x' * 100)
        out = _instance(max_content_bytes=10).brightdata_fetch({'url': 'https://example.com/a'})
        assert out['content'] == 'x' * 10 and out['truncated'] is True

    def test_a_domain_outside_the_allow_list_is_refused_without_a_request(self, mock_requests):
        out = _instance(allowed_domains='example.com').brightdata_fetch({'url': 'https://other.example/a'})
        assert out['success'] is False and 'allowedDomains' in out['error']
        mock_requests.post.assert_not_called()

    def test_a_domain_inside_the_allow_list_is_fetched(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='ok')
        out = _instance(allowed_domains='example.com').brightdata_fetch({'url': 'https://docs.example.com/a'})
        assert out['success'] is True

    def test_a_non_http_url_is_refused_without_a_request(self, mock_requests):
        out = _instance().brightdata_fetch({'url': 'file:///etc/passwd'})
        assert out['success'] is False
        mock_requests.post.assert_not_called()

    def test_render_is_refused_when_the_node_does_not_allow_it(self, mock_requests):
        out = _instance().brightdata_fetch({'url': 'https://example.com/a', 'render': True})
        assert out['success'] is False and 'allowRender' in out['error']
        mock_requests.post.assert_not_called()

    def test_render_is_sent_when_the_node_allows_it(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='ok')
        _instance(allow_render=True).brightdata_fetch({'url': 'https://example.com/a', 'render': True})
        assert _body(mock_requests)['render'] == 'true'

    def test_render_false_is_never_sent(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='ok')
        _instance(allow_render=True).brightdata_fetch({'url': 'https://example.com/a', 'render': False})
        assert 'render' not in _body(mock_requests)

    def test_a_string_render_value_does_not_turn_rendering_on(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='ok')
        out = _instance(allow_render=True).brightdata_fetch({'url': 'https://example.com/a', 'render': 'true'})
        assert out['success'] is True
        assert 'render' not in _body(mock_requests)

    def test_a_json_page_is_returned_exactly_as_fetched(self, mock_requests):
        page = json.dumps({'status_code': 203, 'body': 'inner page', 'extra': 'keep'})
        mock_requests.post.return_value = _resp(200, text=page)
        out = _instance().brightdata_fetch({'url': 'https://example.com/a'})
        assert (out['status'], out['content']) == (200, page)

    def test_a_malformed_url_is_an_error_not_an_exception(self, mock_requests):
        out = _instance().brightdata_fetch({'url': 'https://[example.com'})
        assert out['success'] is False
        assert 'absolute http or https URL' in out['error']
        mock_requests.post.assert_not_called()

    def test_the_country_goes_in_the_body(self, mock_requests):
        mock_requests.post.return_value = _resp(200, text='ok')
        _instance(default_country='fr').brightdata_fetch({'url': 'https://example.com/a', 'country': 'JP'})
        assert _body(mock_requests)['country'] == 'jp'

    def test_a_bright_data_error_comes_back_in_the_envelope(self, mock_requests):
        mock_requests.post.return_value = _resp(403, text='restricted account')
        out = _instance().brightdata_fetch({'url': 'https://example.com/a'})
        assert out == {'success': False, 'error': 'Bright Data 403: restricted account'}

    def test_a_timeout_comes_back_in_the_envelope(self, mock_requests):
        mock_requests.post.side_effect = requests.exceptions.Timeout('slow')
        out = _instance().brightdata_fetch({'url': 'https://example.com/slow'})
        assert out['success'] is False and 'https://example.com/slow' in out['error']


# ---------------------------------------------------------------------------
# Tool metadata
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'name,required',
    [('brightdata_search', ['query']), ('brightdata_fetch', ['url'])],
)
def test_tool_schemas_declare_their_required_arguments(name, required):
    meta = getattr(_ii.IInstance, name).__tool_meta__
    assert meta['input_schema']['required'] == required
    assert 'success' in meta['output_schema']['properties']
    assert meta['description']


def test_the_search_engine_enum_matches_the_supported_engines():
    meta = _ii.IInstance.brightdata_search.__tool_meta__
    assert meta['input_schema']['properties']['engine']['enum'] == ['bing', 'google']
