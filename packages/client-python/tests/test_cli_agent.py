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
``rocketride agent ask`` against a fake client — no server (the TS twin is ``cli-agent.test.ts``).

The pure rules (parameters, operands, which source is asked, what a close
body prints) are tested directly; the verb runs through the real parse and
dispatch path with a client that answers ``interfaces``, ``get_service``
and ``submit`` from the test.
"""

import importlib
import json
from typing import Any, Dict, List, Optional

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_agent = importlib.import_module('rocketride.cli.commands.agent')

AGENT = {'nodeId': 'agent_1', 'name': 'agent_1', 'kind': 'dispatched', 'entry': 'data', 'lanes': ['questions']}
LISTENER = {'nodeId': 'telegram_1', 'name': 'telegram_1', 'kind': 'listener', 'entry': 'data', 'lanes': ['text']}


# =============================================================================
# Parameters (T5, T16, T49)
# =============================================================================


def test_param_is_a_literal_string_and_param_json_is_typed():
    parsed = cli_agent.ask_params(
        ['email=me@example.com', 'count=30'],
        ['timeout=30', 'temperature=0.5', 'on=true', 'none=null', 'tags=["a",1]', 'cfg={"k":2}', 'label="x"'],
    )
    assert parsed == {
        'params': {
            'email': 'me@example.com',
            'count': '30',
            'timeout': 30,
            'temperature': 0.5,
            'on': True,
            'none': None,
            'tags': ['a', 1],
            'cfg': {'k': 2},
            'label': 'x',
        }
    }


def test_param_json_that_is_not_json_names_the_option_and_the_entry():
    for value in ('hello', '', 'NaN', 'Infinity', '{bad}'):
        problem = cli_agent.ask_params(None, [f'p={value}'])['problem']
        assert problem.startswith(f"--param-json p: '{value}' is not JSON"), problem


def test_param_json_without_a_name_is_a_problem():
    assert cli_agent.ask_params(None, ['=1']) == {'problem': "--param-json takes name=<json>, got '=1'"}
    assert cli_agent.ask_params(None, ['1']) == {'problem': "--param-json takes name=<json>, got '1'"}


def test_a_name_given_by_both_options_is_a_problem():
    assert cli_agent.ask_params(['n=1'], ['n=1']) == {'problem': "'n' is given by both --param and --param-json"}


# =============================================================================
# Operands (T24)
# =============================================================================


def test_parser_takes_the_pipeline_form_and_the_address_form():
    parser = cli_main.setup_parser()
    shapes = {
        ('--pipeline', 'brief.pipe', 'What changed?'): {'address': None, 'prompt': 'What changed?'},
        ('What changed?', '--pipeline', 'brief.pipe'): {'address': None, 'prompt': 'What changed?'},
        ('acme.brief', 'q'): {'address': 'acme.brief', 'prompt': 'q'},
        ('acme.brief', '--param', 'a=1', 'q'): {'address': 'acme.brief', 'prompt': 'q'},
    }
    for argv, want in shapes.items():
        args = parser.parse_args(['agent', 'ask', *argv])
        assert cli_agent.ask_operands(args.address, args.prompt) == want, argv


# =============================================================================
# Which source is asked (T18, T21, T22)
# =============================================================================


def test_address_source_reads_the_third_segment_only():
    assert cli_agent.address_source('acme.brief.agent_2') == 'agent_2'
    assert cli_agent.address_source('@Production/acme.brief.agent_2:3') == 'agent_2'
    assert cli_agent.address_source('acme.brief') is None
    assert cli_agent.address_source('acme.brief:3') is None
    assert cli_agent.address_source('=control/0123abcd') is None


def test_published_source_is_the_one_the_address_names_not_the_first_listed():
    sources = {'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT}
    assert cli_agent.published_source(sources, 'acme.brief.agent_1', None) == {'source': AGENT}
    # --source overrides the address's segment, as the server's with_source does
    assert cli_agent.published_source(sources, 'acme.brief.agent_1', 'telegram_1') == {'source': LISTENER}


def test_published_source_with_several_and_none_named_says_so():
    sources = {'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT}
    picked = cli_agent.published_source(sources, 'acme.brief', None)
    assert picked['problem'] == (
        'acme.brief has several sources (telegram_1, agent_1), and which one is its default is not published'
    )
    assert cli_agent.published_source({'acme.brief.agent_1': AGENT}, 'acme.brief', None) == {'source': AGENT}
    assert cli_agent.published_source(sources, 'acme.brief.nope', None)['problem'] == (
        '"nope" is not a source of acme.brief.nope'
    )


def test_local_source_is_the_sole_source_mode_component_not_components_0():
    pipeline = {
        'components': [
            {'id': 'llm_1', 'provider': 'llm_openai', 'config': {}},
            {'id': 'agent_1', 'provider': 'agent_source', 'config': {'mode': 'Source'}},
        ]
    }
    assert cli_agent.local_source_component(pipeline, None)['component']['id'] == 'agent_1'
    # --source first, then the pipeline's own "source", then the Source-mode component
    assert cli_agent.local_source_component({**pipeline, 'source': 'llm_1'}, None)['component']['id'] == 'llm_1'
    assert cli_agent.local_source_component({**pipeline, 'source': 'llm_1'}, 'agent_1')['component']['id'] == 'agent_1'


def test_local_source_with_several_or_no_source_components_says_so():
    two = {
        'components': [
            {'id': 'a', 'provider': 'chat', 'config': {'mode': 'Source'}},
            {'id': 'b', 'provider': 'webhook', 'config': {'mode': 'Source'}},
        ]
    }
    assert cli_agent.local_source_component(two, None) == {
        'problem': 'it has several source components (a, b)',
        'hint': 'pass --source <id>',
    }
    assert cli_agent.local_source_component({'components': [{'id': 'x', 'provider': 'p'}]}, None)['problem'] == (
        'it names no source component'
    )
    assert cli_agent.local_source_component(two, 'c')['problem'] == 'it has no component "c"'


def test_local_source_reads_the_kind_from_the_service_definition():
    component = {'id': 'telegram_1', 'provider': 'telegram'}
    described = cli_agent.local_source(component, {'sourceKind': 'listener', 'lanes': {'_source': ['text']}})
    assert described == LISTENER
    assert cli_agent.ask_refusal(described).startswith('"telegram_1" is a listener source')
    # A service that declares no kind is a scan, as the server reads it
    assert cli_agent.local_source(component, {'lanes': {'_source': ['text']}})['kind'] == 'scan'
    assert cli_agent.local_source(component, {'sourceKind': 'dispatched', 'classType': ['tool']})['entry'] == 'tool'


# =============================================================================
# What a close body prints (T19, T20)
# =============================================================================


def test_answer_report_prints_text_results_when_there_are_no_answers():
    body = {'text': ['hello\n\n'], 'result_types': {'text': 'text'}, 'name': 'Prompt', 'token': 't'}
    assert cli_agent.answer_report(body) == {'lines': ['hello'], 'failure': None}


def test_answer_report_has_no_lines_for_a_body_with_no_result_data():
    assert cli_agent.answer_report({'name': 'Prompt', 'token': 't'}) == {'lines': [], 'failure': None}


def test_answer_report_names_a_media_result_instead_of_printing_it():
    body = {'image': ['aGVsbG8='], 'result_types': {'image': 'image'}}
    assert cli_agent.answer_report(body)['lines'] == ['(image result "image": see --json)']


def test_answer_report_fails_on_an_error_even_with_answers():
    report = cli_agent.answer_report({'answers': ['partial'], 'error': {'message': 'boom'}})
    assert report == {'lines': ['partial'], 'failure': 'The run failed: {"message":"boom"}'}


# =============================================================================
# The verb
# =============================================================================


class _FakeClient:
    """A client that answers the three calls ``agent ask`` makes."""

    def __init__(self, sources=None, service=None, answer=None):
        self.sources = sources or {}
        self.service = service or {}
        self.answer = answer if answer is not None else {'answers': ['42']}
        self.submitted: List[Dict[str, Any]] = []
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def interfaces(self, address: str) -> Dict[str, Any]:
        return {'address': address, 'sources': self.sources}

    async def get_service(self, provider: str) -> Dict[str, Any]:
        # One definition for every provider, or one per provider name
        return self.service.get(provider, {}) if self.service.get('$by_provider') else self.service

    async def submit(self, **kwargs: Any) -> Dict[str, Any]:
        kwargs.pop('on_sse', None)
        self.submitted.append(kwargs)
        return self.answer


async def run_cli(monkeypatch, client: _FakeClient, argv: List[str], pipeline: Optional[Dict[str, Any]] = None) -> int:
    """Run ``agent ask`` through the real parse and dispatch path with a fake client (and a fake ``.pipe``)."""

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_agent, 'connect_client', fake_connect_client)
    if pipeline is not None:
        monkeypatch.setattr(cli_agent, 'load_pipeline_config', lambda path: pipeline)
    args = cli_main.setup_parser().parse_args(['agent', 'ask', '--uri', 'http://127.0.0.1:9', '--apikey', 'k', *argv])
    return await cli_main._dispatch(args)


@pytest.mark.asyncio
async def test_a_failed_close_exits_nonzero_under_json_and_prints_the_whole_body(monkeypatch, capsys):
    body = {'answers': ['partial'], 'error': {'message': 'boom'}, 'token': 't'}
    client = _FakeClient(sources={'acme.brief.agent_1': AGENT}, answer=body)
    assert await run_cli(monkeypatch, client, ['acme.brief', 'q', '--json']) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == body
    assert 'The run failed: {"message":"boom"}' in captured.err


@pytest.mark.asyncio
async def test_a_failed_close_with_answers_exits_nonzero_in_human_mode(monkeypatch, capsys):
    body = {'answers': ['partial'], 'error': {'message': 'boom'}}
    client = _FakeClient(sources={'acme.brief.agent_1': AGENT}, answer=body)
    assert await run_cli(monkeypatch, client, ['acme.brief', 'q', '--quiet']) == 1
    captured = capsys.readouterr()
    assert 'partial' in captured.out and 'The run failed' in captured.err


@pytest.mark.asyncio
async def test_text_results_print_in_human_mode(monkeypatch, capsys):
    body = {'text': ['hello'], 'result_types': {'text': 'text'}}
    client = _FakeClient(sources={'acme.brief.agent_1': AGENT}, answer=body)
    assert await run_cli(monkeypatch, client, ['acme.brief', 'q', '--quiet']) == 0
    out = capsys.readouterr().out
    assert 'hello' in out and 'no answer' not in out


@pytest.mark.asyncio
async def test_the_address_source_is_checked_not_the_first_listed(monkeypatch, capsys):
    client = _FakeClient(sources={'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT})
    assert await run_cli(monkeypatch, client, ['acme.brief.agent_1', 'q', '--quiet']) == 0
    assert client.submitted[0]['name'] == 'acme.brief.agent_1'
    assert client.submitted[0]['mimetype'] == 'application/rocketride-question'


@pytest.mark.asyncio
async def test_a_local_listener_is_refused_before_anything_is_submitted(monkeypatch, capsys):
    pipeline = {'components': [{'id': 'telegram_1', 'provider': 'telegram', 'config': {'mode': 'Source'}}]}
    client = _FakeClient(service={'sourceKind': 'listener', 'lanes': {'_source': ['text']}})
    code = await run_cli(monkeypatch, client, ['--pipeline', 'b.pipe', 'q'], pipeline=pipeline)
    assert code == 1
    assert client.submitted == []
    assert '"telegram_1" is a listener source' in capsys.readouterr().err


@pytest.mark.asyncio
async def test_a_local_source_mode_component_after_an_llm_is_asked(monkeypatch, capsys):
    pipeline = {
        'components': [
            {'id': 'llm_1', 'provider': 'llm_openai', 'config': {}},
            {'id': 'agent_1', 'provider': 'agent_source', 'config': {'mode': 'Source'}},
        ]
    }
    services = {
        '$by_provider': True,
        'llm_openai': {'lanes': {'questions': ['answers']}},
        'agent_source': {'sourceKind': 'dispatched', 'lanes': {'_source': ['questions']}},
    }
    client = _FakeClient(service=services)
    assert await run_cli(monkeypatch, client, ['--pipeline', 'b.pipe', 'q', '--quiet'], pipeline=pipeline) == 0
    assert client.submitted[0]['mimetype'] == 'application/rocketride-question'


@pytest.mark.asyncio
async def test_param_json_reaches_submit_typed(monkeypatch, capsys):
    client = _FakeClient(sources={'acme.brief.agent_1': AGENT})
    argv = ['acme.brief', 'q', '--quiet', '--param', 'email=a@b.c', '--param-json', 'timeout=30']
    assert await run_cli(monkeypatch, client, argv) == 0
    assert client.submitted[0]['params'] == {'email': 'a@b.c', 'timeout': 30}
