# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Native tool calling: the name map, the stop table, the LangChain codec, and the turn path.

The codec is checked by what the provider would receive: each turn is encoded, then
LangChain's own request builder turns it into the wire payload, which is what the
assertions read. The turn path runs the real drivers over mocked HTTP transports.
"""

from __future__ import annotations

import ast
import base64
import contextlib
import importlib.util
import json
import re
from collections import ChainMap
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig
from rocketlib.doors import FILES_READ_MAX_SIZE, DoorError

from ai.common.chat import ChatCall
from ai.common.llm_base import LLMBase

from ai.common.llm_tools import (
    InvalidRequest,
    InvalidTurn,
    MediaBlock,
    MediaInputUnsupported,
    MediaUserMessage,
    ToolNames,
    ToolsUnsupported,
    conversation,
    from_langchain,
    gemini_stop_reason,
    is_structured,
    model_origin,
    needs_native_tools,
    provider_tool_name,
    stop_reason,
    to_langchain,
    tool_specs,
    turn_message,
)
from ai.common.schema import (
    AssistantMessage,
    AudioItem,
    ImageItem,
    MediaValue,
    Question,
    QuestionHistory,
    ReasoningBlock,
    TextBlock,
    TextItem,
    Tool,
    ToolCallBlock,
    ToolResultItem,
    ToolResultValue,
    UserMessage,
)

langchain_anthropic = pytest.importorskip('langchain_anthropic')
from langchain_core.messages import AIMessage, AIMessageChunk  # noqa: E402

PROVIDER_NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
SIG = 'EqQBCkYIBxgCKkBsig=='


def _anthropic():
    return langchain_anthropic.ChatAnthropic(model='claude-sonnet-4-5', api_key='sk-ant-test', max_tokens=1024)


def _payload(llm, question: Question, cache: bool = False):
    """The request body LangChain would send for this turn."""
    origin = model_origin(llm)
    messages = to_langchain(question.getSystemPrompt(), question.getTurnMessages(), origin, cache)
    bound = llm.bind_tools(tool_specs(question.tools))
    return bound.bound._get_request_payload(messages, **bound.kwargs)


def _loop_question(llm) -> Question:
    """A wave after one call: the assistant thought, called two tools (one with bad args), and got results."""
    q = Question(
        role='You are the Rocket agent.',
        tools=[{'name': 'tool_github_1.create_issue'}, {'name': 'memory.peek'}],
        messages=[UserMessage(content='File an issue.')],
    )
    q.addMessage(
        AssistantMessage(
            content=[
                ReasoningBlock(
                    text='I should file it.',
                    state={
                        'origin': model_origin(llm),
                        'block': {'type': 'thinking', 'thinking': 'I should file it.', 'signature': SIG},
                    },
                ),
                TextBlock(text='Filing it.'),
                ToolCallBlock(id='call_1', name='tool_github_1.create_issue', args={'title': 'Flaky'}),
                ToolCallBlock(id='call_2', name='memory.peek', args='{"key": '),
            ]
        )
    )
    q.addToolResult('call_1', '#42')
    q.addToolResult('call_2', 'bad arguments', isError=True)
    return q


def test_provider_names_are_legal_distinct_and_map_back():
    names = [
        'navigate',
        'memory.peek',
        'tool_github_1.create_issue',
        'a__b',
        'a_.b',
        'a._b',
        'x y',
        'é',
        'm.' + 'n' * 70,
    ]
    tools = [{'name': n} for n in names]
    q = Question(tools=tools, messages=[UserMessage(content='hi')])
    table = ToolNames.build(q.tools, q.messages)

    provider = [provider_tool_name(n) for n in names]
    assert all(PROVIDER_NAME.match(p) for p in provider)
    assert len(set(provider)) == len(names)
    assert [table.caller(p) for p in provider] == names
    assert provider[:3] == ['navigate', 'memory__peek', 'tool_github_1__create_issue']
    assert table.caller('memory.peek') == 'memory.peek'


@pytest.mark.parametrize(
    'raw, has_calls, expected',
    [
        ('end_turn', False, 'end_turn'),
        ('tool_use', True, 'tool_use'),
        ('tool_calls', True, 'tool_use'),
        ('stop', True, 'tool_use'),
        ('stop', False, 'end_turn'),
        ('length', False, 'max_tokens'),
        ('max_output_tokens', False, 'max_tokens'),
        ('content_filter', False, 'refusal'),
        ('stop_sequence', False, 'stop_sequence'),
        ('tool_use', False, 'end_turn'),
        (None, False, 'end_turn'),
        # Mistral: the model's own context length
        ('model_length', False, 'max_tokens'),
        # Gemini's upper-case FinishReason
        ('STOP', False, 'end_turn'),
        ('STOP', True, 'tool_use'),
        ('MAX_TOKENS', False, 'max_tokens'),
        ('CONTINUATION', False, 'max_tokens'),
        ('SAFETY', False, 'refusal'),
        ('RECITATION', False, 'refusal'),
        ('PROHIBITED_CONTENT', False, 'refusal'),
        ('IMAGE_SAFETY', False, 'refusal'),
        ('OTHER', False, 'end_turn'),
    ],
)
def test_stop_reasons_normalize_and_agree_with_the_calls(raw, has_calls, expected):
    assert stop_reason(raw, has_calls) == expected


def test_a_gemini_response_names_its_stop_reason_on_its_first_candidate():
    import enum
    from types import SimpleNamespace

    # google-genai's FinishReason is an enum whose values are the API's names
    FinishReason = enum.Enum('FinishReason', {'MAX_TOKENS': 'MAX_TOKENS', 'SAFETY': 'SAFETY'})

    def response(*reasons):
        return SimpleNamespace(candidates=[SimpleNamespace(finish_reason=reason) for reason in reasons])

    assert gemini_stop_reason(response(FinishReason.MAX_TOKENS)) == 'max_tokens'
    assert gemini_stop_reason(response(FinishReason.SAFETY, FinishReason.MAX_TOKENS)) == 'refusal'
    assert gemini_stop_reason(response(None)) == 'end_turn'
    assert gemini_stop_reason(SimpleNamespace(candidates=None)) == 'end_turn'


def test_anthropic_wire_carries_signed_thinking_calls_results_and_cache_marks():
    llm = _anthropic()
    q = _loop_question(llm)
    q.addContext('The page is /home.')

    payload = _payload(llm, q, cache=True)

    assert payload['system'] == [{'type': 'text', 'text': q.getSystemPrompt(), 'cache_control': {'type': 'ephemeral'}}]
    assert [t['name'] for t in payload['tools']] == ['tool_github_1__create_issue', 'memory__peek']
    user, assistant, results = payload['messages']
    assert user == {'role': 'user', 'content': [{'type': 'text', 'text': 'File an issue.'}]}
    assert assistant['content'][0] == {'type': 'thinking', 'thinking': 'I should file it.', 'signature': SIG}
    assert [(b['type'], b.get('id'), b.get('name')) for b in assistant['content'][1:]] == [
        ('text', None, None),
        ('tool_use', 'call_1', 'tool_github_1__create_issue'),
        ('tool_use', 'call_2', 'memory__peek'),
    ]
    kinds = [(b['type'], b.get('tool_use_id'), b.get('is_error')) for b in results['content']]
    assert kinds == [('tool_result', 'call_1', False), ('tool_result', 'call_2', True), ('text', None, None)]
    assert 'The page is /home.' in results['content'][-1]['text']
    assert results['content'][-1]['cache_control'] == {'type': 'ephemeral'}
    assert sum('cache_control' in b for m in payload['messages'] for b in m['content']) == 1


def test_reasoning_from_another_model_is_not_sent():
    llm = _anthropic()
    q = _loop_question(llm)
    q.messages[1].content[0].state['origin'] = 'SomeOtherChatModel'

    assistant = _payload(llm, q)['messages'][1]

    assert [b['type'] for b in assistant['content']] == ['text', 'tool_use', 'tool_use']


def test_openai_wire_maps_names_and_sends_unparsable_arguments_back_empty():
    langchain_openai = pytest.importorskip('langchain_openai')
    llm = langchain_openai.ChatOpenAI(model='gpt-4.1', api_key='sk-test')
    q = _loop_question(_anthropic())

    payload = _payload(llm, q)

    assistant = payload['messages'][2]
    assert [(c['id'], c['function']['name'], c['function']['arguments']) for c in assistant['tool_calls']] == [
        ('call_1', 'tool_github_1__create_issue', '{"title": "Flaky"}'),
        ('call_2', 'memory__peek', '{}'),
    ]
    assert 'thinking' not in str(assistant['content'])
    assert [(m['role'], m.get('tool_call_id')) for m in payload['messages'][3:]] == [
        ('tool', 'call_1'),
        ('tool', 'call_2'),
    ]


def test_a_model_message_decodes_with_caller_names_and_its_reasoning_kept_whole():
    q = _loop_question(_anthropic())
    names = ToolNames.build(q.tools, q.messages)
    thinking = {'type': 'thinking', 'thinking': 'Label it.', 'signature': SIG, 'index': 0}
    reply = AIMessage(
        content=[thinking, {'type': 'text', 'text': 'Labelling.'}],
        tool_calls=[{'id': 'call_3', 'name': 'tool_github_1__create_issue', 'args': {'labels': ['bug']}}],
        invalid_tool_calls=[{'id': 'call_4', 'name': 'memory__peek', 'args': '{oops', 'error': 'bad json'}],
        response_metadata={'stop_reason': 'tool_use'},
    )

    items, stop = from_langchain(reply, names, 'ChatAnthropic')

    assert stop == 'tool_use'
    reasoning, text, call, bad = items
    assert (reasoning.value.text, reasoning.value.state) == (
        'Label it.',
        {'origin': 'ChatAnthropic', 'block': thinking},
    )
    assert text.value == 'Labelling.'
    assert (call.value.id, call.value.name, call.value.args) == (
        'call_3',
        'tool_github_1.create_issue',
        {'labels': ['bug']},
    )
    assert (bad.value.id, bad.value.name, bad.value.args) == ('call_4', 'memory.peek', '{oops')


def test_a_reply_keeps_the_providers_order_and_a_turn_message_regroups_it():
    """A call written between two texts is an item between them; the turn's message keeps reasoning, text, calls."""
    names = ToolNames.build([Tool(name='memory.peek')], [])
    reply = AIMessage(
        content=[
            {'type': 'text', 'text': 'Looking.'},
            {'type': 'tool_use', 'id': 'toolu_1', 'name': 'memory__peek', 'input': {}},
            {'type': 'text', 'text': 'Then this.'},
        ],
        tool_calls=[{'id': 'toolu_1', 'name': 'memory__peek', 'args': {}}],
    )

    items, stop = from_langchain(reply, names, 'ChatAnthropic')

    assert [item.type for item in items] == ['text', 'toolCall', 'text']
    assert stop == 'tool_use'
    assert [block.type for block in turn_message(items).content] == ['text', 'text', 'tool_call']


def test_a_streamed_call_without_an_id_gets_a_unique_one_and_a_call_without_a_name_is_dropped():
    chunks = [
        {'name': 'memory__peek', 'args': '{"key": "a"}', 'id': None, 'index': 0},
        {'name': 'memory__peek', 'args': '{"key": "b"}', 'id': None, 'index': 1},
        {'name': None, 'args': '{}', 'id': 'call_9', 'index': 2},
    ]
    names = ToolNames.build([Tool(name='memory.peek')], [])

    items, stop = from_langchain(AIMessageChunk(content='', tool_call_chunks=chunks), names, 'ChatAnthropic')

    first, second = items
    assert (first.value.name, first.value.args, second.value.args) == ('memory.peek', {'key': 'a'}, {'key': 'b'})
    assert first.value.id and second.value.id and first.value.id != second.value.id
    assert stop == 'tool_use'


def test_think_tags_in_plain_text_become_reasoning_not_text():
    items, stop = from_langchain(AIMessage(content='<think>plan</think>Done.'), ToolNames({}), 'ChatOpenAI')

    assert [(item.type, getattr(item.value, 'text', item.value)) for item in items] == [
        ('reasoning', 'plan'),
        ('text', 'Done.'),
    ]
    assert [(type(b).__name__, b.text) for b in turn_message(items).content] == [
        ('ReasoningBlock', 'plan'),
        ('TextBlock', 'Done.'),
    ]
    assert stop == 'end_turn'


# ---------------------------------------------------------------------------
# The turn path, through the real drivers
# ---------------------------------------------------------------------------

NODES = Path(__file__).resolve().parents[5] / 'nodes' / 'src' / 'nodes'


class _Transport:
    """Replays canned HTTP responses and records each request body."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.bodies = []

    def __call__(self, request):
        import importlib

        # The Anthropic SDK is on httpx2 in newer pins and httpx in older ones; answer in its flavour.
        lib = importlib.import_module(type(request).__module__.split('.')[0])
        self.bodies.append(json.loads(request.content))
        status, content_type, body = self.responses.pop(0)
        return lib.Response(status, headers={'content-type': content_type}, content=body)


def _sse(events, named=True):
    return ''.join((f'event: {e["type"]}\n' if named else '') + f'data: {json.dumps(e)}\n\n' for e in events).encode()


class _Serving:
    """A driver's chat with one call published around each request, as LLMBase serves it.

    The model, its limits and the tuning leaves are the call's: the chat is built
    from the control's view and every request runs inside ``calling``.
    """

    def __init__(self, chat, view):
        self._chat = chat
        self.view = view

    def chat(self, *args, **kwargs):
        with self._chat.calling(self._chat.resolve_call(self.view)):
            return self._chat.chat(*args, **kwargs)

    def turn_values(self):
        """The call and the request values a turn of it binds."""
        with self._chat.calling(self._chat.resolve_call(self.view)) as call:
            return call, self._chat.turn_kwargs()

    def __getattr__(self, name):
        return getattr(self._chat, name)


#: The key the drivers are built with, as each IGlobal builds its chat from the connection's key.
_KEY = 'native-tools-test-key'  # gitleaks:allow


def _driver(node: str, module: str, config: dict, transport=None, lib=None):
    """
    Load a driver and build its chat as the IGlobal does: the config resolved through the node's schema, and the key.

    With transport, the HTTP client the chat builds for itself (the SDK's
    DefaultHttpxClient, named in the driver's module) answers from it, in
    the httpx flavour lib (the SDK's), so every client of the chat sends
    through it.
    """
    # The engine knows the node by its full name; ``node`` is its folder
    provider = f'rocketride.{node}'
    schema = rocketlib.getServiceSchema(provider)
    if schema is None:
        pytest.skip(f'{node} is not registered with the engine')
    view = resolveConfig(schema, config)
    spec = importlib.util.spec_from_file_location(f'_turn_{node}', NODES / node / module)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if transport is not None:
        # A module of this test's own: replaced outright, never restored
        mod.DefaultHttpxClient = lambda **kwargs: lib.Client(transport=lib.MockTransport(transport))
    # The IGlobal's view refuses the per-call leaves; the call's settings serve them
    return mod, _Serving(mod.Chat(provider, view.restricted(refuse_params=True), {}, _KEY), view)


def _anthropic_http_lib():
    """The httpx flavour langchain-anthropic's SDK uses (httpx2 in newer pins, httpx in older ones)."""
    import importlib

    import langchain_anthropic.chat_models as lca

    client = type(lca._get_default_httpx_client(base_url=None))
    return importlib.import_module(
        next(c.__module__ for c in client.__mro__ if c.__module__.startswith('httpx')).split('.')[0]
    )


def _anthropic_driver(monkeypatch, transport, thinking=True):
    # The context window, the output window and the reasoning constant are the model branch's
    config = {'model': 'claude-sonnet-4-6', 'extendedThinking': thinking}
    return _driver('llm_anthropic', 'anthropic.py', config, transport, _anthropic_http_lib())[1]


def _anthropic_stream(text, tool=None):
    events = [
        {
            'type': 'message_start',
            'message': {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'model': 'claude-sonnet-4-6',
                'content': [],
                'stop_reason': None,
                'stop_sequence': None,
                'usage': {'input_tokens': 50, 'output_tokens': 1},
            },
        },
        {
            'type': 'content_block_start',
            'index': 0,
            'content_block': {'type': 'thinking', 'thinking': '', 'signature': ''},
        },
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'Plan the call.'}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': SIG}},
        {'type': 'content_block_stop', 'index': 0},
        {'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}},
        {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': text}},
        {'type': 'content_block_stop', 'index': 1},
    ]
    if tool:
        events += [
            {
                'type': 'content_block_start',
                'index': 2,
                'content_block': {'type': 'tool_use', 'id': 'toolu_1', 'name': tool, 'input': {}},
            },
            {
                'type': 'content_block_delta',
                'index': 2,
                'delta': {'type': 'input_json_delta', 'partial_json': '{"title": "Flaky"}'},
            },
            {'type': 'content_block_stop', 'index': 2},
        ]
    events += [
        {
            'type': 'message_delta',
            'delta': {'stop_reason': 'tool_use' if tool else 'end_turn', 'stop_sequence': None},
            'usage': {'output_tokens': 30},
        },
        {'type': 'message_stop'},
    ]
    return 200, 'text/event-stream', _sse(events)


def _turn(**fields) -> Question:
    return Question(
        role='You are the Rocket agent.',
        cachePrefix=True,
        tools=[{'name': 'tool_github_1.create_issue', 'description': 'File an issue.'}],
        messages=[UserMessage(content='File an issue about the flaky test.')],
        **fields,
    )


def _colliding_names() -> Question:
    q = Question(tools=[{'name': provider_tool_name('a/b')}], messages=[UserMessage(content='hi')])
    q.addMessage(AssistantMessage(content=[ToolCallBlock(id='call_1', name='a/b', args={})]))
    q.addToolResult('call_1', 'done')
    return q


def _edited_by_hand() -> Question:
    q = _turn()
    q.addQuestion('and this too')  # skips the turn rules; chat_turn checks them again
    return q


@pytest.mark.parametrize(
    'build, problem', [(_colliding_names, 'a/b'), (_edited_by_hand, 'questions cannot be used with messages')]
)
def test_a_question_the_caller_must_fix_is_an_invalid_request_before_any_request(monkeypatch, build, problem):
    transport = _Transport()
    chat = _anthropic_driver(monkeypatch, transport)
    node = _node(chat)

    with pytest.raises(InvalidTurn, match=problem):
        chat.chat(build())
    node.writeQuestions(build())

    error = node.instance.written[0].error
    assert error.code == 'invalid_request' and problem in error.message
    assert transport.bodies == []


def test_a_streamed_anthropic_tool_loop_with_thinking(monkeypatch):
    transport = _Transport(
        _anthropic_stream('Filing it.', tool='tool_github_1__create_issue'), _anthropic_stream('Filed #42.')
    )
    chat = _anthropic_driver(monkeypatch, transport)
    q = _turn()
    thinking = []

    first = chat.chat(q, on_chunk=lambda _t: None, on_reasoning_chunk=thinking.append)

    sent = transport.bodies[0]
    call, bound = chat.turn_values()
    assert sent['thinking'] == bound['thinking']
    assert (sent['model'], sent['max_tokens']) == (call.model, call.output_tokens)
    assert sent['tools'][0]['name'] == 'tool_github_1__create_issue'
    assert sent['system'][0]['cache_control'] == {'type': 'ephemeral'}
    assert 'Plan the call.' in ''.join(thinking)
    # A turn's answer is the model's message, not items
    assert isinstance(first.message, AssistantMessage) and first.answer == []
    assert first.stopReason == 'tool_use'
    assert first.getText() == 'Filing it.'
    assert [(c.id, c.name, c.args) for c in first.toolCalls()] == [
        ('toolu_1', 'tool_github_1.create_issue', {'title': 'Flaky'})
    ]

    q.addMessage(first.message)
    q.addToolResult('toolu_1', '#42')
    second = chat.chat(q, on_chunk=lambda _t: None)

    replayed = transport.bodies[1]['messages'][1]['content']
    assert replayed[0] == {'type': 'thinking', 'thinking': 'Plan the call.', 'signature': SIG}
    assert replayed[-1]['type'] == 'tool_use' and replayed[-1]['id'] == 'toolu_1'
    assert transport.bodies[1]['messages'][2]['content'][0]['tool_use_id'] == 'toolu_1'
    assert (second.stopReason, second.getText(), second.toolCalls()) == ('end_turn', 'Filed #42.', [])


def _anthropic_reply(text):
    """One Messages API reply, as a request that is not streamed receives it."""
    reply = {
        'id': 'msg_2',
        'type': 'message',
        'role': 'assistant',
        'model': 'claude-sonnet-4-6',
        'content': [{'type': 'text', 'text': text}],
        'stop_reason': 'end_turn',
        'stop_sequence': None,
        'usage': {'input_tokens': 10, 'output_tokens': 2},
    }
    return 200, 'application/json', json.dumps(reply).encode()


def test_a_failed_stream_falls_back_to_one_invoke(monkeypatch):
    error = {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'bad stream'}}
    rejected = (400, 'application/json', json.dumps(error).encode())
    transport = _Transport(rejected, rejected, _anthropic_reply('Done.'))
    chat = _anthropic_driver(monkeypatch, transport, thinking=False)
    finished = []

    answer = chat.chat(_turn(), on_chunk=lambda _t: None, on_finish=finished.append)

    assert [body.get('stream', False) for body in transport.bodies] == [True, True, False]
    assert (answer.getText(), answer.stopReason, finished) == ('Done.', 'end_turn', ['end_turn'])


def test_an_openai_reasoning_turn_round_trips_encrypted_reasoning(monkeypatch):
    pytest.importorskip('langchain_openai')
    import httpx

    def response(item_id):
        return {
            'id': item_id,
            'type': 'reasoning',
            'summary': [{'type': 'summary_text', 'text': 'Need to file.'}],
            'encrypted_content': 'gAAAAenc==',
        }

    call = {
        'id': 'fc_1',
        'type': 'function_call',
        'call_id': 'call_1',
        'name': 'tool_github_1__create_issue',
        'arguments': '{"title": "Flaky"}',
        'status': 'completed',
    }
    usage = {
        'input_tokens': 40,
        'output_tokens': 20,
        'total_tokens': 60,
        'input_tokens_details': {'cached_tokens': 0},
        'output_tokens_details': {'reasoning_tokens': 10},
    }
    base = {
        'id': 'resp_1',
        'object': 'response',
        'created_at': 1,
        'model': 'gpt-5',
        'tools': [],
        'parallel_tool_calls': True,
        'tool_choice': 'auto',
    }
    events = [
        {'type': 'response.created', 'sequence_number': 0, 'response': {**base, 'status': 'in_progress', 'output': []}},
        {
            'type': 'response.output_item.added',
            'sequence_number': 1,
            'output_index': 0,
            'item': {**response('rs_1'), 'summary': []},
        },
        {
            'type': 'response.reasoning_summary_part.added',
            'sequence_number': 2,
            'item_id': 'rs_1',
            'output_index': 0,
            'summary_index': 0,
            'part': {'type': 'summary_text', 'text': ''},
        },
        {
            'type': 'response.reasoning_summary_text.delta',
            'sequence_number': 3,
            'item_id': 'rs_1',
            'output_index': 0,
            'summary_index': 0,
            'delta': 'Need to file.',
        },
        {'type': 'response.output_item.done', 'sequence_number': 4, 'output_index': 0, 'item': response('rs_1')},
        {
            'type': 'response.output_item.added',
            'sequence_number': 5,
            'output_index': 1,
            'item': {**call, 'arguments': '', 'status': 'in_progress'},
        },
        {
            'type': 'response.function_call_arguments.delta',
            'sequence_number': 6,
            'item_id': 'fc_1',
            'output_index': 1,
            'delta': call['arguments'],
        },
        {'type': 'response.output_item.done', 'sequence_number': 7, 'output_index': 1, 'item': call},
        {
            'type': 'response.completed',
            'sequence_number': 8,
            'response': {**base, 'status': 'completed', 'output': [response('rs_1'), call], 'usage': usage},
        },
    ]
    transport = _Transport(
        (200, 'text/event-stream', _sse(events, named=False)), (200, 'text/event-stream', _sse(events, named=False))
    )
    # Every client of the driver (the Responses one built on the first reasoning turn too) sends through the transport
    mod, chat = _driver('llm_openai', 'openai_client.py', {'model': 'gpt-5'}, transport, httpx)
    call, _bound = chat.turn_values()
    assert call.reasoning, 'gpt-5 carries the reasoning constant on its branch'
    q = _turn()
    thinking = []

    first = chat.chat(q, on_chunk=lambda _t: None, on_reasoning_chunk=thinking.append)
    q.addMessage(first.message)
    q.addToolResult('call_1', '#42')
    chat.chat(q, on_chunk=lambda _t: None)

    sent = transport.bodies[0]
    assert (sent['store'], sent['include']) == (False, ['reasoning.encrypted_content'])
    # One client for every reasoning model: the turn binds the call's model and output window
    assert (sent['model'], sent['max_output_tokens']) == (call.model, call.output_tokens)
    assert 'Need to file.' in ''.join(thinking)
    assert first.stopReason == 'tool_use'
    assert [(c.id, c.name) for c in first.toolCalls()] == [('call_1', 'tool_github_1.create_issue')]
    replayed = transport.bodies[1]['input']
    kinds = [item.get('type') for item in replayed]
    assert kinds.index('reasoning') < kinds.index('function_call') < kinds.index('function_call_output')
    assert replayed[kinds.index('reasoning')]['encrypted_content'] == 'gAAAAenc=='


# ---------------------------------------------------------------------------
# The structured path: tools and items in history, no messages
# ---------------------------------------------------------------------------


def _items_question() -> Question:
    """A question with tools and no messages: the structured path."""
    q = Question(
        role='You are the Rocket agent.',
        tools=[{'name': 'tool_github_1.create_issue', 'description': 'File an issue.'}],
    )
    q.addQuestion('File an issue about the flaky test.')
    return q


def test_a_question_with_tools_and_no_messages_gets_tool_call_items_and_a_result_round_trips_through_history(
    monkeypatch,
):
    transport = _Transport(
        _anthropic_stream('Filing it.', tool='tool_github_1__create_issue'), _anthropic_stream('Filed #42.')
    )
    chat = _anthropic_driver(monkeypatch, transport)
    q = _items_question()

    first = chat.chat(q, on_chunk=lambda _t: None)

    sent = transport.bodies[0]
    assert sent['tools'][0]['name'] == 'tool_github_1__create_issue'
    assert [m['role'] for m in sent['messages']] == ['user']
    assert sent['messages'][0]['content'][0]['text'] == 'File an issue about the flaky test.'
    assert first.message is None and first.stopReason == 'tool_use'
    assert [item.type for item in first.items()] == ['reasoning', 'text', 'toolCall']
    call = first.items()[-1].value
    assert (call.id, call.name, call.args) == ('toolu_1', 'tool_github_1.create_issue', {'title': 'Flaky'})

    # The caller's loop: the answer's items as the assistant's entry, the result in the next user entry
    follow = Question(role=q.role, tools=q.tools)
    follow.addHistory(QuestionHistory(role='user', content='File an issue about the flaky test.'))
    follow.addHistory(QuestionHistory(role='assistant', content=first.items()))
    follow.addHistory(
        QuestionHistory(role='user', content=[ToolResultItem(value=ToolResultValue(callId='toolu_1', content='#42'))])
    )
    second = chat.chat(follow, on_chunk=lambda _t: None)

    body = transport.bodies[1]
    assert [m['role'] for m in body['messages']] == ['user', 'assistant', 'user']
    replayed = body['messages'][1]['content']
    assert replayed[0] == {'type': 'thinking', 'thinking': 'Plan the call.', 'signature': SIG}
    assert replayed[-1]['type'] == 'tool_use' and replayed[-1]['id'] == 'toolu_1'
    assert body['messages'][2]['content'][0]['tool_use_id'] == 'toolu_1'
    assert (second.stopReason, second.getText(), second.toolCalls()) == ('end_turn', 'Filed #42.', [])
    assert [item.type for item in second.items()] == ['reasoning', 'text']


def test_a_tool_result_that_answers_no_call_is_an_invalid_request_before_any_request(monkeypatch):
    transport = _Transport()
    chat = _anthropic_driver(monkeypatch, transport)
    node = _node(chat)
    q = _items_question()
    q.addHistory(
        QuestionHistory(role='user', content=[ToolResultItem(value=ToolResultValue(callId='c9', content='x'))])
    )

    with pytest.raises(InvalidRequest, match="'c9' has no matching tool call"):
        chat.chat(q)
    node.writeQuestions(q)

    assert node.instance.written[0].error.code == 'invalid_request'
    assert transport.bodies == []


def _items_history() -> Question:
    """A question whose whole conversation is its history, ending on a user entry, as the Rocket Builder sends one."""
    q = Question(tools=[Tool(name='memory.peek')])
    q.addHistory(QuestionHistory(role='user', content=[TextItem(value='Draw a cat.')]))
    q.addHistory(QuestionHistory(role='assistant', content=[TextItem(value='Drawn.')]))
    q.addHistory(QuestionHistory(role='user', content=[TextItem(value='Now a dog.')]))
    return q


def test_a_history_ending_on_a_user_entry_and_no_question_text_ends_on_that_entry_alone():
    messages = conversation(_items_history())

    assert [message.role for message in messages] == ['user', 'assistant', 'user']
    assert messages[-1].content == [TextBlock(text='Now a dog.')]


def test_question_text_after_a_history_ending_on_a_user_entry_follows_that_entry_in_its_message():
    q = _items_history()
    q.addQuestion('Make it brown.')

    messages = conversation(q)

    assert [message.role for message in messages] == ['user', 'assistant', 'user']
    assert messages[-1].content == [TextBlock(text='Now a dog.'), TextBlock(text='Make it brown.')]


# ---------------------------------------------------------------------------
# Media in a question: read from the caller's .tmp, sent as bytes
# ---------------------------------------------------------------------------

#: A file's bytes, as a client uploaded it to its .tmp
PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(64))
PNG_B64 = base64.b64encode(PNG).decode('ascii')


class _TmpDoor:
    """
    One scope's ``.tmp`` as the files door serves it: ``stat`` and ``read`` (``rocketlib.doors.NodeFiles``), each read kept.

    ``at`` reaches the scopes it was given; any other is refused as the door refuses a
    scope the caller cannot reach (another person's or team's files).
    """

    def __init__(self, files, scopes=None):
        self.files = dict(files)
        self.scopes = dict(scopes or {})
        self.reads = []

    def at(self, scope):
        if scope not in self.scopes:
            raise DoorError(f'fs_stat: the caller cannot reach {scope}')
        return self.scopes[scope]

    def stat(self, path):
        if path not in self.files:
            return {'exists': False}
        return {'exists': True, 'type': 'file', 'size': len(self.files[path])}

    def read(self, path, max_size=FILES_READ_MAX_SIZE):
        self.reads.append(path)
        data = self.files[path]
        if len(data) > max_size:
            raise DoorError(f'{path} is {len(data)} bytes, more than the {max_size} allowed')
        return data


class _Files:
    """A node's ``self.files``: only its ``.tmp`` door is read for media."""

    def __init__(self, tmp):
        self.tmp = tmp


def _taking(chat, *kinds):
    """
    The driver's chat serving calls whose settings name `kinds` as the model branch's ``mediaInput`` constant.

    The real ``resolve_call`` reads the constant from the call's settings: here they are
    the node's resolved view with the constant laid over it, so the conversion is tested
    whatever schema the engine has loaded (``test_every_media_input_constant_names_known_kinds``
    pins the constants in the services files). No kinds names none: the model takes text only.

    Returns:
        A new serving chat over the same driver; `chat` is left as it was.
    """
    return _Serving(chat._chat, ChainMap({'mediaInput': list(kinds) or None}, chat.view))


def _picture_question(path='.tmp/2026-12/cat.png') -> Question:
    q = Question()
    q.addQuestion('What is in this picture?')
    q.addItem(ImageItem(value=MediaValue(mimeType='image/png', path=path)))
    return q


def test_an_image_in_a_question_reaches_anthropic_as_its_base64_block_read_once_from_tmp(monkeypatch):
    transport = _Transport(_anthropic_reply('A cat.'))
    chat = _taking(_anthropic_driver(monkeypatch, transport, thinking=False), 'image')
    tmp = _TmpDoor({'2026-12/cat.png': PNG})
    node = _node(chat, _Files(tmp))

    node.writeQuestions(_picture_question())

    (body,) = transport.bodies
    assert body['messages'] == [
        {
            'role': 'user',
            'content': [
                {'type': 'text', 'text': 'What is in this picture?'},
                {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': PNG_B64}},
            ],
        }
    ]
    assert tmp.reads == ['2026-12/cat.png']
    answer = node.instance.written[0]
    assert (answer.error, answer.getText(), answer.stopReason) == (None, 'A cat.', 'end_turn')


def test_an_image_in_a_user_history_entry_is_sent_and_one_in_an_assistant_entry_is_not(monkeypatch):
    transport = _Transport(_anthropic_reply('Grey.'))
    chat = _taking(_anthropic_driver(monkeypatch, transport, thinking=False), 'image')
    tmp = _TmpDoor({'a/cat.png': PNG, 'a/drawn.png': b'not sent'})
    node = _node(chat, _Files(tmp))
    q = Question()
    q.addHistory(
        QuestionHistory(
            role='user',
            content=[
                TextItem(value='Look at this.'),
                ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/cat.png')),
            ],
        )
    )
    q.addHistory(
        QuestionHistory(
            role='assistant',
            content=[
                TextItem(value='A cat. I drew one too.'),
                ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/a/drawn.png')),
            ],
        )
    )
    q.addQuestion('What colour is it?')

    node.writeQuestions(q)

    (body,) = transport.bodies
    user, assistant, asked = body['messages']
    assert user['content'][1] == {
        'type': 'image',
        'source': {'type': 'base64', 'media_type': 'image/png', 'data': PNG_B64},
    }
    assert [block['type'] for block in assistant['content']] == ['text']
    assert asked['content'] == [{'type': 'text', 'text': 'What colour is it?'}]
    assert tmp.reads == ['a/cat.png']
    assert node.instance.written[0].getText() == 'Grey.'


def test_an_image_reaches_openai_as_a_data_url():
    langchain_openai = pytest.importorskip('langchain_openai')
    llm = langchain_openai.ChatOpenAI(model='gpt-4.1', api_key='sk-test')
    message = MediaUserMessage(
        content=[TextBlock(text='What is it?'), MediaBlock(kind='image', mimeType='image/png', data=PNG_B64)]
    )

    payload = llm._get_request_payload(to_langchain('', [message], model_origin(llm), False))

    assert payload['messages'][0]['content'] == [
        {'type': 'text', 'text': 'What is it?'},
        {'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{PNG_B64}'}},
    ]


def test_a_kind_the_model_does_not_take_is_refused_naming_it_and_the_model_with_nothing_read_or_sent(monkeypatch):
    transport = _Transport()
    driver = _anthropic_driver(monkeypatch, transport, thinking=False)
    text_only, images = _taking(driver), _taking(driver, 'image')
    tmp = _TmpDoor({'2026-12/cat.png': PNG, 'q/talk.wav': b'RIFF'})
    text_node, image_node = _node(text_only, _Files(tmp)), _node(images, _Files(tmp))
    spoken = Question()
    spoken.addQuestion('What does it say?')
    spoken.addItem(AudioItem(value=MediaValue(mimeType='audio/wav', path='.tmp/q/talk.wav')))

    text_node.writeQuestions(_picture_question())
    image_node.writeQuestions(spoken)
    with pytest.raises(MediaInputUnsupported, match="'claude-sonnet-4-6' does not take audio"):
        images.chat(spoken)

    (image_refused,) = text_node.instance.written
    (audio_refused,) = image_node.instance.written
    assert image_refused.error.code == 'invalid_request'
    assert "'claude-sonnet-4-6' does not take image" in image_refused.error.message
    assert audio_refused.error.code == 'invalid_request' and 'audio' in audio_refused.error.message
    assert transport.bodies == [] and tmp.reads == []


@pytest.mark.parametrize(
    'path, why',
    [
        ('.tmp/2026-12/gone.png', 'no such file'),
        ('@Other Team/.tmp/2026-12/cat.png', 'cannot reach @Other Team'),
        ('photos/cat.png', "path in the caller's .tmp"),
    ],
)
def test_a_media_file_that_cannot_be_read_is_an_invalid_request_before_any_request(monkeypatch, path, why):
    transport = _Transport()
    chat = _taking(_anthropic_driver(monkeypatch, transport, thinking=False), 'image')
    tmp = _TmpDoor({'2026-12/cat.png': PNG})
    node = _node(chat, _Files(tmp))

    node.writeQuestions(_picture_question(path))

    error = node.instance.written[0].error
    assert error.code == 'invalid_request' and 'cannot be read' in error.message and why in error.message
    assert transport.bodies == [] and tmp.reads == []


def test_an_image_over_the_providers_inline_limit_is_refused_before_it_is_read(monkeypatch):
    transport = _Transport()
    chat = _taking(_anthropic_driver(monkeypatch, transport, thinking=False), 'image')
    # The Claude API's limit: 10 MB base64-encoded, 7,500,000 bytes of file
    limit = chat.media_input_limit('image')
    tmp = _TmpDoor({'2026-12/cat.png': bytes(limit + 1)})
    node = _node(chat, _Files(tmp))

    node.writeQuestions(_picture_question())

    error = node.instance.written[0].error
    assert limit == 7_500_000
    assert error.code == 'invalid_request' and f'{limit + 1} bytes' in error.message and str(limit) in error.message
    assert transport.bodies == [] and tmp.reads == []


def test_no_byte_of_the_media_is_in_the_answer_the_question_or_the_log(monkeypatch):
    import ai.common.chat as chat_module
    import ai.common.llm_base as llm_base_module

    logged = []
    for module in (chat_module, llm_base_module):
        monkeypatch.setattr(module, 'debug', lambda text: logged.append(str(text)))
        monkeypatch.setattr(module, 'warning', lambda text: logged.append(str(text)))
    transport = _Transport(_anthropic_reply('A cat.'))
    chat = _taking(_anthropic_driver(monkeypatch, transport, thinking=False), 'image')
    node = _node(chat, _Files(_TmpDoor({'2026-12/cat.png': PNG})))
    q = _picture_question()

    node.writeQuestions(q)

    # What the trace records of the call: the question on its lane, the answer on the answers lane
    answer = node.instance.written[0]
    assert answer.getText() == 'A cat.'
    for traced in (answer.model_dump_json(), q.model_dump_json()):
        assert PNG_B64 not in traced and PNG_B64[:16] not in traced
    assert q.items[0].value.data is None and q.items[0].value.path == '.tmp/2026-12/cat.png'
    # The read is logged by its MIME type and size alone
    assert f'image/png, {len(PNG)} bytes' in ' '.join(logged)
    assert not any(PNG_B64[:16] in line for line in logged)


def test_a_media_block_keeps_its_bytes_out_of_its_repr():
    block = MediaBlock(kind='image', mimeType='image/png', data=PNG_B64)

    assert PNG_B64 not in repr(block) and 'image/png' in repr(block)


def test_media_without_tools_needs_no_native_tool_calling_and_a_tool_item_does():
    pictured = _picture_question()
    called = Question()
    called.addQuestion('Next?')
    called.addHistory(
        QuestionHistory(role='user', content=[ToolResultItem(value=ToolResultValue(callId='c1', content='ok'))])
    )

    assert needs_native_tools(pictured) is False
    assert needs_native_tools(called) is True
    assert needs_native_tools(_items_question()) is True
    assert needs_native_tools(_turn()) is True


def test_a_question_whose_history_is_null_has_no_history():
    """``history`` is Optional on the wire: ``null`` is no history, for a plain question and a pictured one."""
    plain = Question.model_validate({'questions': [{'text': 'Hi?'}], 'history': None})
    pictured = _picture_question()
    pictured.history = None

    assert is_structured(plain) is False and needs_native_tools(plain) is False
    assert is_structured(pictured) is True and needs_native_tools(pictured) is False


def test_a_model_branch_constant_names_the_kinds_its_model_takes():
    from ai.common.chat import ChatBase

    chat = ChatBase.__new__(ChatBase)

    assert chat.resolve_call({'model': 'm', 'mediaInput': ['image', 'video']}).media_input == {'image', 'video'}
    assert chat.resolve_call({'model': 'm'}).media_input == frozenset()
    with pytest.raises(ValueError, match='mediaInput'):
        chat.resolve_call({'model': 'm', 'mediaInput': ['picture']})


def _model_branches(services: Path):
    """Each model branch of a node's services.json source, by model id, with its constants."""
    import json5

    definition = json5.loads(services.read_text(encoding='utf-8'))
    for prop in definition.get('properties', []):
        if isinstance(prop, dict) and prop.get('name') == 'model' and isinstance(prop.get('enum'), dict):
            for model, branch in prop['enum'].items():
                constants = {
                    entry['name']: entry.get('default')
                    for entry in branch.get('properties', [])
                    if isinstance(entry, dict) and entry.get('type') == 'constant'
                }
                yield model, constants


def test_every_media_input_constant_names_known_kinds():
    declared = {}
    for services in sorted(NODES.glob('llm_*/services*.json')):
        for model, constants in _model_branches(services):
            if 'mediaInput' in constants:
                declared[(services.parent.name, model)] = constants['mediaInput']

    assert declared, 'no model branch names the media its model takes'
    for where, kinds in declared.items():
        assert isinstance(kinds, list) and kinds and set(kinds) <= {'image', 'audio', 'video'}, where
    assert declared[('llm_anthropic', 'claude-sonnet-4-6')] == ['image']
    assert ('llm_openai', 'gpt-oss-120b') not in declared and ('llm_anthropic', 'custom') not in declared


class _Inner:
    def __init__(self):
        self.written = []

    def writeAnswers(self, answer):
        self.written.append(answer)

    def sendSSE(self, *a, **k):
        pass


class _CallingChat:
    """The per-call surface LLMBase drives: a call resolved from the settings, served around chat()."""

    def resolve_call(self, settings):
        return ChatCall(settings=settings, model='some-model', total_tokens=1, output_tokens=1, reasoning=False)

    @contextlib.contextmanager
    def calling(self, call):
        yield call


class _Untouchable(_CallingChat):
    """A driver without native tools whose model fails the test if it is ever called."""

    def chat(self, question):
        raise AssertionError('the provider must not be called')


def _node(chat, files=None) -> LLMBase:
    ig = type('G', (), {'_chat': chat})()
    # A node of the real base: its settings resolve the call (a driver built by _driver carries its view);
    # its files door, when given, stands in for the server's (``self.files``)
    attributes = {'IGlobal': ig, 'settings': getattr(chat, 'view', {})}
    if files is not None:
        attributes['files'] = files
    cls = type('Node', (LLMBase,), attributes)
    node = cls.__new__(cls)
    node.instance = _Inner()
    return node


def test_a_structured_question_to_a_driver_without_native_tools_is_refused_before_any_request():
    node = _node(_Untouchable())

    node.writeQuestions(_items_question())

    assert node.instance.written[0].error.code == 'tools_unsupported'


def test_a_turn_to_a_driver_without_native_tools_is_refused_before_any_request():
    node = _node(_Untouchable())

    node.writeQuestions(_turn())

    error = node.instance.written[0].error
    assert error.code == 'tools_unsupported'
    with pytest.raises(Exception, match='does not support native tool calling'):
        node.ask(type('Ask', (), {'question': _turn(), 'stop': None})())


def test_a_failed_call_is_a_typed_error_with_no_text_for_a_turn_and_a_text_question_alike():
    class _Failing(_CallingChat):
        supports_tools = True

        def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
            raise RuntimeError('provider down')

    node = _node(_Failing())
    text = Question()
    text.addQuestion('hi')

    node.writeQuestions(_turn())
    node.writeQuestions(text)

    turn_answer, text_answer = node.instance.written
    assert (turn_answer.error.code, turn_answer.message) == ('provider_error', None)
    assert 'RuntimeError' in turn_answer.error.message and 'provider down' not in turn_answer.error.message
    assert text_answer.error == turn_answer.error
    assert (text_answer.getText(), text_answer.items(), text_answer.stopReason) == ('', [], None)


def test_chat_refuses_a_turn_on_a_driver_without_native_tools():
    from ai.common.chat import ChatBase

    chat = ChatBase.__new__(ChatBase)
    chat._control_call = ChatCall(settings={}, model='some-model', total_tokens=1, output_tokens=1, reasoning=False)
    chat.chat_turn = lambda *_: pytest.fail('the turn must not run')

    with pytest.raises(ToolsUnsupported, match='some-model'):
        chat.chat(_turn())


def test_a_question_like_object_takes_the_text_path():
    from ai.common.chat import ChatBase

    class _QuestionLike:
        expectJson = False
        cachePrefix = False

        def getPrompt(self):
            return 'hi'

    chat = ChatBase.__new__(ChatBase)
    chat.chat_string = lambda prompt, **_: f'echo {prompt}'

    assert chat.chat(_QuestionLike()).getText() == 'echo hi'


def _flagged_drivers():
    """Each llm_* Chat class that sets SUPPORTS_NATIVE_TOOLS = True, with the methods it defines."""
    found = {}
    for path in sorted(NODES.glob('llm_*/*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.ClassDef) and node.name == 'Chat':
                flags = {
                    t.id
                    for s in node.body
                    if isinstance(s, ast.Assign) and getattr(s.value, 'value', None) is True
                    for t in s.targets
                    if isinstance(t, ast.Name)
                }
                if 'SUPPORTS_NATIVE_TOOLS' in flags:
                    found[path.parent.name] = {s.name for s in node.body if isinstance(s, ast.FunctionDef)}
    return found


def test_drivers_with_native_tools_do_not_override_chat():
    drivers = _flagged_drivers()

    assert set(drivers) == {'llm_anthropic', 'llm_openai', 'llm_openai_api'}
    assert [name for name, methods in drivers.items() if 'chat' in methods] == []
