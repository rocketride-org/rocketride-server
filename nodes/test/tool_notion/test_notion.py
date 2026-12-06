# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for tool_notion (no network).

The node's modules are imported for real (``nodes.tool_notion``), as the other
converted nodes' tests do. ``notion_client.request`` takes the control's httpx
client (``client=``); these tests hand it a ``Mock`` whose ``request`` answers
with real ``httpx.Response`` objects, so the retry policy, the error mapping and
the body handling run as they do in production. What the client sends to the
egress proxy (the label, the engine's token, no key) is covered by
test_notion_egress.py, against a stand-in proxy.
"""

from __future__ import annotations

import importlib
from unittest.mock import Mock

import httpx
import pytest

_nc = importlib.import_module('nodes.tool_notion.notion_client')
_ii = importlib.import_module('nodes.tool_notion.IInstance')

#: The control's client as the instance tests see it: only ever passed through, never called.
CLIENT = object()

#: Where every converted node's sentence sends a person: the connection, never a field of the node's.
_FIX = 'check the connection chosen for this node in Agent Connections'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resp(status=200, *, json_data=None, text='', headers=None):
    """A real answer: a JSON body when ``json_data`` is given, else ``text`` (empty: no body at all)."""
    if json_data is not None:
        return httpx.Response(status, json=json_data, headers=headers)
    return httpx.Response(status, text=text, headers=headers)


@pytest.fixture
def client():
    """The control's client: its ``request`` is what each test answers."""
    return Mock(spec=httpx.Client)


def _instance():
    """Build an IInstance without running the engine lifecycle, on a control whose client is ``CLIENT``."""
    inst = _ii.IInstance.__new__(_ii.IInstance)
    glob = Mock()
    glob.client = CLIENT
    inst.IGlobal = glob
    return inst


# ---------------------------------------------------------------------------
# notion_client._headers
# ---------------------------------------------------------------------------


def test_headers_carry_the_pinned_notion_version_and_no_key():
    headers = _nc._headers()
    # The egress proxy writes the connection's secret into Authorization; the node sends none
    assert {name.lower() for name in headers} == {'notion-version', 'content-type'}
    assert headers['Notion-Version'] == _nc.NOTION_VERSION
    assert headers['Content-Type'] == 'application/json'


# ---------------------------------------------------------------------------
# notion_client.request — retry/error handling
# ---------------------------------------------------------------------------


class TestRequest:
    def test_success_returns_the_parsed_json_body(self, client):
        client.request.return_value = _resp(200, json_data={'ok': True})
        out = _nc.request('GET', '/search', client=client)
        assert out == {'ok': True}
        call = client.request.call_args
        # A path under the connection's URL (which ends at /v1), never a host
        assert call.args == ('GET', '/search')
        assert 'Authorization' not in call.kwargs['headers']
        assert call.kwargs['timeout'] == _nc.DEFAULT_TIMEOUT

    def test_success_with_no_body_returns_empty_dict(self, client):
        client.request.return_value = _resp(200, json_data=None)
        out = _nc.request('PATCH', '/pages/x', client=client)
        assert out == {}

    def test_non_json_success_raises_notion_api_error(self, client):
        client.request.return_value = _resp(200, text='<html>upstream error</html>')

        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/pages/p1', client=client)

        assert exc_info.value.status_code == 200
        assert exc_info.value.code == 'invalid_json_response'
        assert isinstance(exc_info.value.__cause__, ValueError)
        client.request.assert_called_once()

    def test_json_body_and_params_are_forwarded(self, client):
        client.request.return_value = _resp(200, json_data={})
        _nc.request('POST', '/search', client=client, json_body={'query': 'x'}, params={'a': 1})
        call = client.request.call_args
        assert call.kwargs['json'] == {'query': 'x'}
        assert call.kwargs['params'] == {'a': 1}

    def test_error_response_raises_notion_api_error_with_code_and_message(self, client):
        client.request.return_value = _resp(
            404, json_data={'code': 'object_not_found', 'message': 'Could not find page'}
        )
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/pages/bad-id', client=client)
        assert exc_info.value.status_code == 404
        assert exc_info.value.code == 'object_not_found'
        assert 'Could not find page' in str(exc_info.value)

    def test_a_page_notion_cannot_find_is_named_by_its_id(self, client):
        # Notion names objects by UUID and its key is no UUID: the node keeps the id the caller needs
        page = '0f8fad5b-d9cb-469f-a165-70867728950e'
        said = f'Could not find page with ID: {page}. Make sure the relevant pages are shared with your integration.'
        client.request.return_value = _resp(404, json_data={'code': 'object_not_found', 'message': said})
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', f'/pages/{page}', client=client)
        assert f'Could not find page with ID: {page}.' in str(exc_info.value)

    def test_error_response_with_non_json_body_falls_back_to_text(self, client):
        resp = _resp(500, json_data=None, text='internal error')
        client.request.return_value = resp
        with pytest.raises(_nc.NotionAPIError, match='internal error'):
            _nc.request('GET', '/x', client=client, max_retries=0)

    def test_notions_message_is_sanitized_and_bounded(self, client):
        said = 'Bad body from https://api.notion.com/v1/pages with token secret_ab12cd34ef56gh78ij90kl12 ' + 'x ' * 400
        client.request.return_value = _resp(400, json_data={'code': 'validation_error', 'message': said})
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/x', client=client, max_retries=0)
        shown = str(exc_info.value)
        assert shown.startswith('Notion API 400 (validation_error): Bad body from <url> with token <redacted>')
        assert 'notion.com' not in shown and 'secret_ab12' not in shown
        assert len(shown) <= len('Notion API 400 (validation_error): ') + 300

    def test_a_whole_body_that_is_not_json_is_sanitized_and_bounded(self, client):
        page = '<html>proxy at 10.0.0.7:8443 said no ' + 'y ' * 5000 + '</html>'
        client.request.return_value = _resp(500, text=page)
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/x', client=client, max_retries=0)
        shown = str(exc_info.value)
        assert shown.startswith('Notion API 500 (unknown): <html>proxy at <host> said no')
        assert '10.0.0.7' not in shown
        assert len(shown) <= len('Notion API 500 (unknown): ') + 300

    def test_retries_on_429_then_succeeds(self, client, monkeypatch):
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.side_effect = [_resp(429), _resp(200, json_data={'ok': True})]
        out = _nc.request('GET', '/search', client=client)
        assert out == {'ok': True}
        assert client.request.call_count == 2

    def test_429_honors_retry_after_header_when_longer_than_backoff(self, client, monkeypatch):
        sleeps = []
        monkeypatch.setattr(_nc.time, 'sleep', lambda s: sleeps.append(s))
        client.request.side_effect = [
            _resp(429, headers={'Retry-After': '30'}),
            _resp(200, json_data={'ok': True}),
        ]
        _nc.request('GET', '/search', client=client, base_delay=2.0)
        assert sleeps == [30.0]

    def test_429_ignores_unparseable_retry_after_header(self, client, monkeypatch):
        sleeps = []
        monkeypatch.setattr(_nc.time, 'sleep', lambda s: sleeps.append(s))
        client.request.side_effect = [
            _resp(429, headers={'Retry-After': 'not-a-number'}),
            _resp(200, json_data={'ok': True}),
        ]
        _nc.request('GET', '/search', client=client, base_delay=2.0)
        assert sleeps == [2.0]

    def test_retries_on_5xx_then_gives_up_after_max_retries(self, client, monkeypatch):
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.return_value = _resp(503, text='unavailable')
        with pytest.raises(_nc.NotionAPIError):
            _nc.request('GET', '/search', client=client, max_retries=3)
        assert client.request.call_count == 4  # initial + 3 retries

    def test_connection_error_retries_then_raises_notion_api_error(self, client, monkeypatch):
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.side_effect = httpx.ConnectError('dns failure at 127.0.0.1:7480')
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/search', client=client, max_retries=2)
        assert client.request.call_count == 3
        assert exc_info.value.code == 'connection_error'
        # One fixed sentence naming the connection; the transport's text (an address) stays on the cause
        assert str(exc_info.value) == f'Notion: could not reach Notion (unreachable): {_FIX}'
        assert isinstance(exc_info.value.__cause__, httpx.ConnectError)

    def test_a_timeout_on_every_attempt_is_named_a_timeout(self, client, monkeypatch):
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.side_effect = httpx.ReadTimeout('timed out')
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/search', client=client, max_retries=1)
        assert str(exc_info.value) == f'Notion: could not reach Notion (timed out): {_FIX}'

    def test_a_tls_failure_is_named_tls_refused(self, client, monkeypatch):
        import ssl

        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        failure = httpx.ConnectError('handshake failed')
        failure.__cause__ = ssl.SSLError('certificate verify failed')
        client.request.side_effect = failure
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/search', client=client, max_retries=0)
        assert str(exc_info.value) == f'Notion: could not reach Notion (TLS refused): {_FIX}'

    def test_an_invalid_url_raises_notion_api_error_without_a_retry(self, client, monkeypatch):
        """httpx.InvalidURL is no RequestError: it must still come back as the one error type (CR #3753)."""
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: pytest.fail('a URL that cannot be built is not retried'))
        client.request.side_effect = httpx.InvalidURL('Invalid non-printable ASCII character in URL, secret-id')
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/pages/a\nb', client=client, max_retries=3)
        assert client.request.call_count == 1
        assert exc_info.value.code == 'invalid_url'
        # A fixed sentence: neither the value nor httpx's own text
        assert str(exc_info.value) == 'Notion: the request was not sent: an argument is not valid in a URL'
        assert 'secret-id' not in str(exc_info.value)

    def test_connection_error_recovers_on_retry(self, client, monkeypatch):
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.side_effect = [
            httpx.ReadTimeout('timed out'),
            _resp(200, json_data={'ok': True}),
        ]
        out = _nc.request('GET', '/search', client=client)
        assert out == {'ok': True}

    def test_a_refused_key_names_the_connection_and_never_notions_words(self, client):
        client.request.return_value = _resp(401, json_data={'code': 'unauthorized', 'message': 'API token is invalid.'})
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/search', client=client)
        assert client.request.call_count == 1
        assert exc_info.value.status_code == 401
        assert str(exc_info.value) == f'Notion: Notion refused the key: {_FIX}'

    def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason(self, client):
        client.request.return_value = _resp(
            403,
            json_data={'error': 'request_not_allowed', 'message': 'The notion credential does not allow this request'},
            headers={'x-rr-proxy': 'refused'},
        )
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/users/me', client=client)
        assert client.request.call_count == 1
        assert exc_info.value.code == 'proxy_refused'
        assert str(exc_info.value) == (
            'Notion request refused by the egress proxy: The notion credential does not allow this request'
        )

    def test_notion_unreachable_from_the_proxy_is_retried_then_named_in_the_proxys_words(self, client, monkeypatch):
        """The proxy answers 502 when Notion cannot be reached: a 5xx, retried as Notion's own 5xx was."""
        monkeypatch.setattr(_nc.time, 'sleep', lambda *_: None)
        client.request.return_value = _resp(
            502,
            json_data={'error': 'upstream_unreachable', 'message': 'notion could not be reached: no address answered'},
            headers={'x-rr-proxy': 'refused'},
        )
        with pytest.raises(_nc.NotionAPIError, match='refused by the egress proxy: notion could not be reached'):
            _nc.request('GET', '/search', client=client, max_retries=2)
        assert client.request.call_count == 3

    def test_a_redirect_is_not_followed_and_fails_the_call(self, client):
        client.request.return_value = _resp(302, headers={'location': 'https://elsewhere.example/'})
        with pytest.raises(_nc.NotionAPIError) as exc_info:
            _nc.request('GET', '/search', client=client)
        assert exc_info.value.status_code == 302


# ---------------------------------------------------------------------------
# notion_client.resolve_data_source_id
# ---------------------------------------------------------------------------


class TestResolveDataSourceId:
    def test_explicit_data_source_id_short_circuits_without_a_request(self, client):
        out = _nc.resolve_data_source_id('db-1', client=client, data_source_id='ds-explicit')
        assert out == 'ds-explicit'
        client.request.assert_not_called()

    def test_single_data_source_resolves(self, client):
        client.request.return_value = _resp(200, json_data={'data_sources': [{'id': 'ds-1', 'name': 'Main'}]})
        out = _nc.resolve_data_source_id('db-1', client=client)
        assert out == 'ds-1'

    def test_no_data_source_raises(self, client):
        client.request.return_value = _resp(200, json_data={'data_sources': []})
        with pytest.raises(_nc.NotionAPIError, match='no data sources'):
            _nc.resolve_data_source_id('db-1', client=client)

    def test_multiple_data_sources_without_disambiguation_raises(self, client):
        client.request.return_value = _resp(
            200, json_data={'data_sources': [{'id': 'ds-1', 'name': 'A'}, {'id': 'ds-2', 'name': 'B'}]}
        )
        with pytest.raises(_nc.NotionAPIError, match='ambiguous'):
            _nc.resolve_data_source_id('db-1', client=client)


class TestGetTitlePropertyName:
    def test_finds_the_property_whose_type_is_title(self, client):
        client.request.return_value = _resp(
            200,
            json_data={
                'properties': {
                    'Status': {'type': 'select'},
                    'Task': {'type': 'title'},
                }
            },
        )
        out = _nc.get_title_property_name('ds-1', client=client)
        assert out == 'Task'
        assert client.request.call_args.args == ('GET', '/data_sources/ds-1')

    def test_raises_when_no_title_property_exists(self, client):
        client.request.return_value = _resp(200, json_data={'properties': {'Status': {'type': 'select'}}})
        with pytest.raises(_nc.NotionAPIError, match='no title property'):
            _nc.get_title_property_name('ds-1', client=client)


# ---------------------------------------------------------------------------
# notion_client block-tree flattening
# ---------------------------------------------------------------------------


class TestBlockPlainText:
    def test_extracts_text_for_known_block_types(self):
        block = {'type': 'paragraph', 'paragraph': {'rich_text': [{'plain_text': 'hello '}, {'plain_text': 'world'}]}}
        assert _nc._block_plain_text(block) == 'hello world'

    def test_unrecognized_block_type_returns_empty(self):
        assert _nc._block_plain_text({'type': 'divider', 'divider': {}}) == ''

    def test_missing_rich_text_returns_empty(self):
        assert _nc._block_plain_text({'type': 'paragraph', 'paragraph': {}}) == ''


class TestGetPageContent:
    def test_flattens_a_single_page_of_blocks(self, client):
        client.request.return_value = _resp(
            200,
            json_data={
                'results': [
                    {'type': 'heading_1', 'heading_1': {'rich_text': [{'plain_text': 'Title'}]}, 'has_children': False},
                    {
                        'type': 'paragraph',
                        'paragraph': {'rich_text': [{'plain_text': 'Body text'}]},
                        'has_children': False,
                    },
                    {'type': 'divider', 'divider': {}, 'has_children': False},
                ],
                'has_more': False,
                'next_cursor': None,
            },
        )
        text = _nc.get_page_content('page-1', client=client)
        assert text == 'Title\nBody text'

    def test_paginates_across_multiple_result_pages(self, client):
        client.request.side_effect = [
            _resp(
                200,
                json_data={
                    'results': [
                        {
                            'type': 'paragraph',
                            'paragraph': {'rich_text': [{'plain_text': 'first'}]},
                            'has_children': False,
                        }
                    ],
                    'has_more': True,
                    'next_cursor': 'cursor-2',
                },
            ),
            _resp(
                200,
                json_data={
                    'results': [
                        {
                            'type': 'paragraph',
                            'paragraph': {'rich_text': [{'plain_text': 'second'}]},
                            'has_children': False,
                        }
                    ],
                    'has_more': False,
                    'next_cursor': None,
                },
            ),
        ]
        text = _nc.get_page_content('page-1', client=client)
        assert text == 'first\nsecond'
        assert client.request.call_args_list[1].kwargs['params']['start_cursor'] == 'cursor-2'

    def test_nested_children_are_indented_and_recursed_into(self, client):
        client.request.side_effect = [
            _resp(
                200,
                json_data={
                    'results': [
                        {
                            'id': 'toggle-1',
                            'type': 'toggle',
                            'toggle': {'rich_text': [{'plain_text': 'Toggle'}]},
                            'has_children': True,
                        }
                    ],
                    'has_more': False,
                    'next_cursor': None,
                },
            ),
            _resp(
                200,
                json_data={
                    'results': [
                        {
                            'type': 'paragraph',
                            'paragraph': {'rich_text': [{'plain_text': 'nested'}]},
                            'has_children': False,
                        }
                    ],
                    'has_more': False,
                    'next_cursor': None,
                },
            ),
        ]
        text = _nc.get_page_content('page-1', client=client)
        assert text == 'Toggle\n  nested'

    def test_recursion_stops_at_max_depth(self, client):
        client.request.return_value = _resp(
            200,
            json_data={
                'results': [
                    {
                        'id': 'x',
                        'type': 'toggle',
                        'toggle': {'rich_text': [{'plain_text': 'deep'}]},
                        'has_children': True,
                    }
                ],
                'has_more': False,
                'next_cursor': None,
            },
        )
        text = _nc.get_page_content('page-1', client=client, max_depth=0)
        assert text == 'deep'
        assert client.request.call_count == 1


# ---------------------------------------------------------------------------
# notion_client write helpers
# ---------------------------------------------------------------------------


def test_title_property_shape():
    assert _nc.title_property('My Title') == {'title': [{'type': 'text', 'text': {'content': 'My Title'}}]}


class TestParagraphBlocks:
    def test_one_block_per_non_empty_line(self):
        blocks = _nc.paragraph_blocks('line one\n\nline two')
        assert len(blocks) == 2
        assert blocks[0]['paragraph']['rich_text'][0]['text']['content'] == 'line one'
        assert blocks[1]['paragraph']['rich_text'][0]['text']['content'] == 'line two'

    def test_blank_only_text_yields_no_blocks(self):
        assert _nc.paragraph_blocks('   \n\n  ') == []

    def test_line_at_the_limit_is_accepted(self):
        line = 'x' * _nc.MAX_RICH_TEXT_LENGTH
        blocks = _nc.paragraph_blocks(line)
        assert len(blocks) == 1

    def test_line_over_the_limit_raises(self):
        line = 'x' * (_nc.MAX_RICH_TEXT_LENGTH + 1)
        with pytest.raises(_nc.NotionAPIError, match='rich-text limit'):
            _nc.paragraph_blocks(line)


class TestAppendBlockChildren:
    def _blocks(self, n):
        return _nc.paragraph_blocks('\n'.join(f'line {i}' for i in range(n)))

    def test_single_batch_for_under_the_limit(self, client):
        client.request.return_value = _resp(200, json_data={})
        appended = _nc.append_block_children('b1', self._blocks(5), client=client)
        assert appended == 5
        assert client.request.call_count == 1

    def test_batches_into_groups_of_at_most_100(self, client):
        client.request.return_value = _resp(200, json_data={})
        appended = _nc.append_block_children('b1', self._blocks(250), client=client)
        assert appended == 250
        assert client.request.call_count == 3
        sizes = [len(call.kwargs['json']['children']) for call in client.request.call_args_list]
        assert sizes == [100, 100, 50]

    def test_each_batch_is_sent_without_retries(self, client):
        client.request.return_value = _resp(503)
        with pytest.raises(_nc.NotionAPIError):
            _nc.append_block_children('b1', self._blocks(1), client=client)
        assert client.request.call_count == 1


# ---------------------------------------------------------------------------
# IInstance.notion_search
# ---------------------------------------------------------------------------


class TestNotionSearch:
    def test_schema_advertises_optional_start_cursor(self):
        schema = _ii.IInstance.notion_search.__tool_meta__['input_schema']

        assert schema['properties']['start_cursor']['type'] == 'string'
        assert 'start_cursor' not in schema.get('required', [])

    def test_builds_query_filter_and_page_size(self, monkeypatch):
        mock_request = Mock(return_value={'results': [{'id': 'p1'}], 'has_more': True, 'next_cursor': 'c1'})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_search({'query': 'roadmap', 'filter_type': 'page', 'page_size': 5})

        assert out == {'success': True, 'results': [{'id': 'p1'}], 'has_more': True, 'next_cursor': 'c1'}
        call = mock_request.call_args
        assert call.args == ('POST', '/search')
        assert call.kwargs['json_body'] == {
            'query': 'roadmap',
            'filter': {'property': 'object', 'value': 'page'},
            'page_size': 5,
        }

    def test_page_size_is_clamped_to_100(self, monkeypatch):
        mock_request = Mock(return_value={'results': []})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        inst.notion_search({'page_size': 500})

        assert mock_request.call_args.kwargs['json_body']['page_size'] == 100

    def test_forwards_start_cursor(self, monkeypatch):
        cursor = '3c90c3cc-0d44-4b50-8888-8dd25736052a'
        mock_request = Mock(return_value={'results': [], 'has_more': False, 'next_cursor': None})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_search({'query': 'roadmap', 'page_size': 5, 'start_cursor': cursor})

        assert out['success'] is True
        assert mock_request.call_args.args == ('POST', '/search')
        assert mock_request.call_args.kwargs['json_body'] == {
            'query': 'roadmap',
            'page_size': 5,
            'start_cursor': cursor,
        }

    @pytest.mark.parametrize('cursor', ['', None])
    def test_omits_empty_start_cursor(self, monkeypatch, cursor):
        mock_request = Mock(return_value={'results': [], 'has_more': False, 'next_cursor': None})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_search({'query': 'roadmap', 'start_cursor': cursor})

        assert out['success'] is True
        assert mock_request.call_args.kwargs['json_body'] == {'query': 'roadmap'}

    def test_error_is_wrapped_in_the_standard_envelope(self, monkeypatch):
        monkeypatch.setattr(
            _ii.notion_client, 'request', Mock(side_effect=_nc.NotionAPIError(401, 'unauthorized', 'bad key'))
        )
        inst = _instance()

        out = inst.notion_search({'query': 'x'})

        assert out['success'] is False
        assert 'bad key' in out['error']


# ---------------------------------------------------------------------------
# IInstance.notion_get_database
# ---------------------------------------------------------------------------


class TestNotionGetDatabase:
    def test_missing_database_id_is_rejected_before_any_request(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_get_database({})

        assert out['success'] is False
        mock_request.assert_not_called()

    def test_flattens_the_title_and_returns_data_sources(self, monkeypatch):
        mock_request = Mock(
            return_value={
                'title': [{'plain_text': 'Sales '}, {'plain_text': 'Pipeline'}],
                'data_sources': [{'id': 'ds-1', 'name': 'Main'}],
            }
        )
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_get_database({'database_id': 'db-1'})

        assert out == {'success': True, 'title': 'Sales Pipeline', 'data_sources': [{'id': 'ds-1', 'name': 'Main'}]}
        assert mock_request.call_args.args == ('GET', '/databases/db-1')


# ---------------------------------------------------------------------------
# IInstance.notion_query_database
# ---------------------------------------------------------------------------


class TestNotionQueryDatabase:
    def test_schema_advertises_optional_request_status(self):
        schema = _ii.IInstance.notion_query_database.__tool_meta__['output_schema']

        assert schema['properties']['request_status']['type'] == 'object'
        assert 'request_status' not in schema.get('required', [])

    def test_missing_database_id_is_rejected(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_query_database({})

        assert out['success'] is False
        mock_request.assert_not_called()

    def test_resolves_data_source_then_queries_it(self, monkeypatch):
        mock_resolve = Mock(return_value='ds-1')
        mock_request = Mock(return_value={'results': [{'id': 'row-1'}], 'has_more': False, 'next_cursor': None})
        monkeypatch.setattr(_ii.notion_client, 'resolve_data_source_id', mock_resolve)
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_query_database(
            {
                'database_id': 'db-1',
                'filter': {'property': 'Status', 'select': {'equals': 'Done'}},
                'sorts': [{'property': 'Name', 'direction': 'ascending'}],
                'page_size': 10,
                'start_cursor': 'c0',
            }
        )

        assert out['success'] is True
        assert out['results'] == [{'id': 'row-1'}]
        mock_resolve.assert_called_once_with('db-1', client=CLIENT, data_source_id=None)
        call = mock_request.call_args
        assert call.args == ('POST', '/data_sources/ds-1/query')
        assert call.kwargs['json_body'] == {
            'filter': {'property': 'Status', 'select': {'equals': 'Done'}},
            'sorts': [{'property': 'Name', 'direction': 'ascending'}],
            'page_size': 10,
            'start_cursor': 'c0',
        }

    def test_explicit_data_source_id_is_forwarded_to_resolve(self, monkeypatch):
        mock_resolve = Mock(return_value='ds-explicit')
        monkeypatch.setattr(_ii.notion_client, 'resolve_data_source_id', mock_resolve)
        monkeypatch.setattr(_ii.notion_client, 'request', Mock(return_value={'results': []}))
        inst = _instance()

        inst.notion_query_database({'database_id': 'db-1', 'data_source_id': 'ds-explicit'})

        mock_resolve.assert_called_once_with('db-1', client=CLIENT, data_source_id='ds-explicit')

    @pytest.mark.parametrize('has_more', [True, False])
    def test_preserves_incomplete_request_status(self, monkeypatch, has_more):
        status = {
            'type': 'incomplete',
            'incomplete_reason': 'query_result_limit_reached',
        }
        cursor = 'next-page' if has_more else None
        mock_request = Mock(
            return_value={
                'results': [{'id': 'row-1'}],
                'has_more': has_more,
                'next_cursor': cursor,
                'request_status': status,
            }
        )
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_query_database({'database_id': 'db-1', 'data_source_id': 'ds-1'})

        assert out == {
            'success': True,
            'results': [{'id': 'row-1'}],
            'has_more': has_more,
            'next_cursor': cursor,
            'request_status': status,
        }

    def test_omits_request_status_when_upstream_omits_it(self, monkeypatch):
        monkeypatch.setattr(
            _ii.notion_client,
            'request',
            Mock(return_value={'results': [], 'has_more': False, 'next_cursor': None}),
        )
        inst = _instance()

        out = inst.notion_query_database({'database_id': 'db-1', 'data_source_id': 'ds-1'})

        assert 'request_status' not in out

    def test_ambiguous_data_source_error_is_wrapped(self, monkeypatch):
        monkeypatch.setattr(
            _ii.notion_client,
            'resolve_data_source_id',
            Mock(side_effect=_nc.NotionAPIError(0, 'ambiguous_data_source', 'has 2 data sources')),
        )
        inst = _instance()

        out = inst.notion_query_database({'database_id': 'db-1'})

        assert out['success'] is False
        assert 'ambiguous' in out['error']


# ---------------------------------------------------------------------------
# IInstance.notion_get_page
# ---------------------------------------------------------------------------


class TestNotionGetPage:
    def test_missing_page_id_is_rejected(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_get_page({})

        assert out['success'] is False
        mock_request.assert_not_called()

    def test_returns_properties_url_and_in_trash(self, monkeypatch):
        mock_request = Mock(
            return_value={'properties': {'Name': {'title': []}}, 'url': 'https://notion.so/p1', 'in_trash': True}
        )
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_get_page({'page_id': 'p1'})

        assert out == {
            'success': True,
            'properties': {'Name': {'title': []}},
            'url': 'https://notion.so/p1',
            'in_trash': True,
        }

    def test_missing_in_trash_defaults_to_false(self, monkeypatch):
        mock_request = Mock(return_value={'properties': {}, 'url': ''})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_get_page({'page_id': 'p1'})

        assert out['in_trash'] is False

    def test_non_json_success_is_wrapped_in_the_standard_envelope(self, client):
        client.request.return_value = _resp(200, text='<html>upstream error</html>')
        inst = _instance()
        inst.IGlobal.client = client

        out = inst.notion_get_page({'page_id': 'p1'})

        assert out['success'] is False
        assert 'invalid_json_response' in out['error']
        client.request.assert_called_once()

    def test_a_control_character_in_the_page_id_returns_the_standard_envelope(self):
        """A real httpx client refuses the URL (InvalidURL) before sending: the tool still answers {success: false}."""
        sent = []
        transport = httpx.MockTransport(lambda req: sent.append(req) or httpx.Response(200, json={}))
        inst = _instance()
        inst.IGlobal.client = httpx.Client(base_url='http://127.0.0.1:7480/h/notion', transport=transport)

        out = inst.notion_get_page({'page_id': 'a\nb'})

        assert out['success'] is False
        assert out['error'] == 'Notion: the request was not sent: an argument is not valid in a URL'
        assert sent == []


# ---------------------------------------------------------------------------
# IInstance.notion_get_page_content
# ---------------------------------------------------------------------------


class TestNotionGetPageContent:
    def test_missing_page_id_is_rejected(self, monkeypatch):
        mock_get = Mock()
        monkeypatch.setattr(_ii.notion_client, 'get_page_content', mock_get)
        inst = _instance()

        out = inst.notion_get_page_content({})

        assert out['success'] is False
        mock_get.assert_not_called()

    def test_forwards_max_depth_and_returns_text(self, monkeypatch):
        mock_get = Mock(return_value='flattened text')
        monkeypatch.setattr(_ii.notion_client, 'get_page_content', mock_get)
        inst = _instance()

        out = inst.notion_get_page_content({'page_id': 'p1', 'max_depth': 2})

        assert out == {'success': True, 'text': 'flattened text'}
        mock_get.assert_called_once_with('p1', client=CLIENT, max_depth=2)

    def test_invalid_max_depth_falls_back_to_default(self, monkeypatch):
        mock_get = Mock(return_value='text')
        monkeypatch.setattr(_ii.notion_client, 'get_page_content', mock_get)
        inst = _instance()

        inst.notion_get_page_content({'page_id': 'p1', 'max_depth': 'not-an-int'})

        assert mock_get.call_args.kwargs['max_depth'] == 4


# ---------------------------------------------------------------------------
# IInstance.notion_create_page
# ---------------------------------------------------------------------------


class TestNotionCreatePage:
    def test_missing_parent_id_or_type_is_rejected(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        assert inst.notion_create_page({'parent_id': 'x'})['success'] is False
        assert inst.notion_create_page({'parent_type': 'page'})['success'] is False
        assert inst.notion_create_page({'parent_id': 'x', 'parent_type': 'bogus'})['success'] is False
        mock_request.assert_not_called()

    def test_page_parent_uses_page_id_type_and_title_property(self, monkeypatch):
        mock_request = Mock(return_value={'id': 'new-page', 'url': 'https://notion.so/new-page'})
        mock_title_lookup = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        monkeypatch.setattr(_ii.notion_client, 'get_title_property_name', mock_title_lookup)
        inst = _instance()

        out = inst.notion_create_page({'parent_id': 'parent-1', 'parent_type': 'page', 'title': 'New Page'})

        assert out == {'success': True, 'page_id': 'new-page', 'url': 'https://notion.so/new-page'}
        call = mock_request.call_args
        assert call.args == ('POST', '/pages')
        assert call.kwargs['max_retries'] == 0
        body = call.kwargs['json_body']
        assert body['parent'] == {'type': 'page_id', 'page_id': 'parent-1'}
        assert body['properties']['title'] == _nc.title_property('New Page')
        # A page parent's title key is always literally 'title' -- no schema lookup needed.
        mock_title_lookup.assert_not_called()

    def test_data_source_parent_uses_data_source_id_type_and_resolved_title_property(self, monkeypatch):
        mock_request = Mock(return_value={'id': 'row-1', 'url': ''})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        monkeypatch.setattr(_ii.notion_client, 'get_title_property_name', Mock(return_value='Task'))
        inst = _instance()

        inst.notion_create_page({'parent_id': 'ds-1', 'parent_type': 'data_source', 'title': 'New Row'})

        body = mock_request.call_args.kwargs['json_body']
        assert body['parent'] == {'type': 'data_source_id', 'data_source_id': 'ds-1'}
        assert body['properties']['Task'] == _nc.title_property('New Row')

    def test_title_property_lookup_uses_the_data_sources_own_schema(self, monkeypatch):
        """A database's title column isn't always called "Name" -- the key must
        come from the data source's schema, not a guessed default.
        """
        mock_lookup = Mock(return_value='Task')
        monkeypatch.setattr(_ii.notion_client, 'request', Mock(return_value={'id': 'row-1', 'url': ''}))
        monkeypatch.setattr(_ii.notion_client, 'get_title_property_name', mock_lookup)
        inst = _instance()

        inst.notion_create_page({'parent_id': 'ds-1', 'parent_type': 'data_source', 'title': 'New Row'})

        mock_lookup.assert_called_once_with('ds-1', client=CLIENT)

    def test_explicit_title_property_in_properties_is_not_overridden(self, monkeypatch):
        mock_request = Mock(return_value={'id': 'row-1', 'url': ''})
        mock_title_lookup = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        monkeypatch.setattr(_ii.notion_client, 'get_title_property_name', mock_title_lookup)
        inst = _instance()

        custom_title = {'title': [{'type': 'text', 'text': {'content': 'Custom'}}]}
        inst.notion_create_page(
            {
                'parent_id': 'ds-1',
                'parent_type': 'data_source',
                'title': 'Ignored',
                'properties': {'Task Name': custom_title},
            }
        )

        body = mock_request.call_args.kwargs['json_body']
        assert body['properties'] == {'Task Name': custom_title}
        # No schema lookup needed -- the caller already supplied the title property.
        mock_title_lookup.assert_not_called()

    def test_content_is_converted_to_paragraph_blocks(self, monkeypatch):
        mock_request = Mock(return_value={'id': 'p1', 'url': ''})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        inst.notion_create_page(
            {'parent_id': 'p0', 'parent_type': 'page', 'title': 'X', 'content': 'line one\nline two'}
        )

        body = mock_request.call_args.kwargs['json_body']
        assert len(body['children']) == 2

    def test_no_content_omits_children(self, monkeypatch):
        mock_request = Mock(return_value={'id': 'p1', 'url': ''})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        inst.notion_create_page({'parent_id': 'p0', 'parent_type': 'page', 'title': 'X'})

        assert 'children' not in mock_request.call_args.kwargs['json_body']


# ---------------------------------------------------------------------------
# IInstance.notion_update_page
# ---------------------------------------------------------------------------


class TestNotionUpdatePage:
    def test_missing_page_id_is_rejected(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_update_page({'in_trash': True})

        assert out['success'] is False
        mock_request.assert_not_called()

    def test_neither_properties_nor_in_trash_is_rejected(self, monkeypatch):
        mock_request = Mock()
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_update_page({'page_id': 'p1'})

        assert out['success'] is False
        mock_request.assert_not_called()

    def test_updates_properties_and_in_trash(self, monkeypatch):
        mock_request = Mock(return_value={})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        out = inst.notion_update_page(
            {'page_id': 'p1', 'properties': {'Status': {'select': {'name': 'Done'}}}, 'in_trash': True}
        )

        assert out == {'success': True, 'page_id': 'p1'}
        call = mock_request.call_args
        assert call.args == ('PATCH', '/pages/p1')
        assert call.kwargs['json_body'] == {'properties': {'Status': {'select': {'name': 'Done'}}}, 'in_trash': True}
        assert call.kwargs['max_retries'] == 0

    def test_in_trash_false_is_sent_not_omitted(self, monkeypatch):
        mock_request = Mock(return_value={})
        monkeypatch.setattr(_ii.notion_client, 'request', mock_request)
        inst = _instance()

        inst.notion_update_page({'page_id': 'p1', 'in_trash': False})

        assert mock_request.call_args.kwargs['json_body'] == {'in_trash': False}


# ---------------------------------------------------------------------------
# IInstance.notion_append_content
# ---------------------------------------------------------------------------


class TestNotionAppendContent:
    def test_missing_block_id_or_text_is_rejected(self, monkeypatch):
        mock_append = Mock()
        monkeypatch.setattr(_ii.notion_client, 'append_block_children', mock_append)
        inst = _instance()

        assert inst.notion_append_content({'text': 'x'})['success'] is False
        assert inst.notion_append_content({'block_id': 'b1'})['success'] is False
        assert inst.notion_append_content({'block_id': 'b1', 'text': '   '})['success'] is False
        mock_append.assert_not_called()

    def test_appends_one_block_per_line_and_reports_the_count(self, monkeypatch):
        mock_append = Mock(return_value=3)
        monkeypatch.setattr(_ii.notion_client, 'append_block_children', mock_append)
        inst = _instance()

        out = inst.notion_append_content({'block_id': 'b1', 'text': 'first\nsecond\nthird'})

        assert out == {'success': True, 'appended': 3}
        call = mock_append.call_args
        assert call.args[0] == 'b1'
        assert len(call.args[1]) == 3
        assert call.kwargs['client'] is CLIENT

    def test_error_is_wrapped(self, monkeypatch):
        monkeypatch.setattr(
            _ii.notion_client,
            'append_block_children',
            Mock(side_effect=_nc.NotionAPIError(404, 'not_found', 'block missing')),
        )
        inst = _instance()

        out = inst.notion_append_content({'block_id': 'bad', 'text': 'x'})

        assert out['success'] is False
        assert 'block missing' in out['error']

    def test_line_over_the_rich_text_limit_is_rejected_before_any_request(self, monkeypatch):
        mock_append = Mock()
        monkeypatch.setattr(_ii.notion_client, 'append_block_children', mock_append)
        inst = _instance()

        out = inst.notion_append_content({'block_id': 'b1', 'text': 'x' * 2001})

        assert out['success'] is False
        mock_append.assert_not_called()
