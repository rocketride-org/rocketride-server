# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A non-Anthropic model given as an ARN is called through the Converse API (F36).

InvokeModel words each model's prompt its own way, and an opaque ARN (a provisioned,
custom or imported model, an application inference profile) does not say which of a
provider's models it is: a Llama 2 template is not a Llama 3 one, and a Command body is
not a Command R one. Converse words one request and reply for every model, so an ARN of
any provider but Anthropic goes there; an Anthropic ARN stays on InvokeModel, which
carries the prompt-cache marker and Bedrock's own token counts.

These run the real driver and the real langchain-aws and botocore objects against a
local stand-in for bedrock-runtime (the node's ``_ENDPOINT_URL`` seam), which records
the operation each request was sent to: ``.../model/<id>/converse``,
``.../converse-stream``, ``.../invoke`` or ``.../invoke-with-response-stream``.
"""

from __future__ import annotations

import binascii
import importlib.util
import json
import os
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import pytest

pytest.importorskip('langchain_aws')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402
from ai.common.schema import Question  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock', 'bedrock.py'
)

#: A provisioned model's ARN: it names no provider and no model.
_PROVISIONED = 'arn:aws:bedrock:us-east-1:123456789012:provisioned-model/abc123def456'

#: A foundation model's ARN naming a Nova, which streams with tools on Converse.
_NOVA_ARN = 'arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-pro-v1:0'

_ANSWER = 'Paris is the capital of France.'
_PLAN = '```json\n{"done": false, "tool": "get_weather", "args": {"city": "Paris"}}\n```'

#: One tool, as LangChain takes it.
_WEATHER = {
    'name': 'get_weather',
    'description': 'The weather in a city.',
    'parameters': {'type': 'object', 'properties': {'city': {'type': 'string'}}, 'required': ['city']},
}


def _event(event_type: str, payload: dict) -> bytes:
    """One AWS event-stream message: a ConverseStream event of ``event_type`` holding ``payload``."""
    body = json.dumps(payload).encode()
    headers = b''
    for name, value in (
        (':event-type', event_type),
        (':content-type', 'application/json'),
        (':message-type', 'event'),
    ):
        headers += bytes([len(name)]) + name.encode() + b'\x07' + struct.pack('>H', len(value)) + value.encode()
    prelude = struct.pack('>II', 16 + len(headers) + len(body), len(headers))
    message = prelude + struct.pack('>I', binascii.crc32(prelude)) + headers + body
    return message + struct.pack('>I', binascii.crc32(message))


def _usage() -> dict:
    return {'inputTokens': 20, 'outputTokens': 8, 'totalTokens': 28}


def _converse_stream(text: str, tool: bool) -> bytes:
    """The events ConverseStream sends for a text reply, or for one tool call."""
    events = [('messageStart', {'role': 'assistant'})]
    if tool:
        events += [
            (
                'contentBlockStart',
                {'contentBlockIndex': 0, 'start': {'toolUse': {'toolUseId': 'tool-1', 'name': 'get_weather'}}},
            ),
            ('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'toolUse': {'input': '{"city": "Paris"}'}}}),
            ('contentBlockStop', {'contentBlockIndex': 0}),
            ('messageStop', {'stopReason': 'tool_use'}),
        ]
    else:
        half = len(text) // 2
        events += [
            ('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'text': text[:half]}}),
            ('contentBlockDelta', {'contentBlockIndex': 0, 'delta': {'text': text[half:]}}),
            ('contentBlockStop', {'contentBlockIndex': 0}),
            ('messageStop', {'stopReason': 'end_turn'}),
        ]
    events.append(('metadata', {'usage': _usage(), 'metrics': {'latencyMs': 5}}))
    return b''.join(_event(kind, payload) for kind, payload in events)


def _converse(text: str, tool: bool) -> bytes:
    """A Converse reply: the text, or one tool call."""
    if tool:
        content = [{'toolUse': {'toolUseId': 'tool-1', 'name': 'get_weather', 'input': {'city': 'Paris'}}}]
    else:
        content = [{'text': text}]
    return json.dumps(
        {
            'output': {'message': {'role': 'assistant', 'content': content}},
            'stopReason': 'tool_use' if tool else 'end_turn',
            'usage': _usage(),
            'metrics': {'latencyMs': 5},
        }
    ).encode()


def _invoke(model: str, text: str) -> bytes:
    """An InvokeModel reply: a Llama's for a Meta model id, else a Claude's."""
    if '.meta.' in model or model.startswith('meta.'):
        return json.dumps(
            {'generation': text, 'prompt_token_count': 20, 'generation_token_count': 8, 'stop_reason': 'stop'}
        ).encode()
    return json.dumps(
        {
            'id': 'msg_1',
            'type': 'message',
            'role': 'assistant',
            'model': model,
            'content': [{'type': 'text', 'text': text}],
            'stop_reason': 'end_turn',
            'stop_sequence': None,
            'usage': {'input_tokens': 20, 'output_tokens': 8},
        }
    ).encode()


def _invoke_stream(model: str, text: str) -> bytes:
    """The events InvokeModelWithResponseStream sends for a short Claude reply."""
    import base64

    events = [
        {
            'type': 'message_start',
            'message': {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'model': model,
                'content': [],
                'usage': {'input_tokens': 20, 'output_tokens': 1},
            },
        },
        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}},
        {'type': 'content_block_stop', 'index': 0},
        {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 8}},
        {'type': 'message_stop'},
    ]
    return b''.join(
        _event('chunk', {'bytes': base64.b64encode(json.dumps(event).encode()).decode()}) for event in events
    )


class _Bedrock(BaseHTTPRequestHandler):
    """Plays bedrock-runtime for the four operations, recording each request's operation, model and body."""

    requests: list = []
    reply: str = _ANSWER

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get('content-length') or 0)) or b'{}')
        # /model/<url-encoded id>/<operation>: an ARN's own "/" is encoded, so split before decoding
        _, _, model, operation = self.path.split('/', 3)
        model = unquote(model)
        _Bedrock.requests.append({'operation': operation, 'model': model, 'body': body})
        tool = 'toolConfig' in body
        if operation == 'converse-stream':
            data, content_type = _converse_stream(_Bedrock.reply, tool), 'application/vnd.amazon.eventstream'
        elif operation == 'converse':
            data, content_type = _converse(_Bedrock.reply, tool), 'application/json'
        elif operation == 'invoke-with-response-stream':
            data, content_type = _invoke_stream(model, _Bedrock.reply), 'application/vnd.amazon.eventstream'
        else:
            data, content_type = _invoke(model, _Bedrock.reply), 'application/json'
        self.send_response(200)
        self.send_header('content-type', content_type)
        self.send_header('content-length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


#: The running stand-in's URL, while a test has one
_STAND_IN = {'url': None}


@pytest.fixture
def server(monkeypatch):
    _Bedrock.requests = []
    _Bedrock.reply = _ANSWER
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Bedrock)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setitem(_STAND_IN, 'url', f'http://127.0.0.1:{httpd.server_address[1]}')
    yield _Bedrock.requests
    httpd.shutdown()


def _settings(model: str, provider=None) -> dict:
    custom = {'customModel': model, 'modelTotalTokens': 200000, 'modelOutputTokens': 1024}
    if provider is not None:
        custom['modelProvider'] = provider
    return custom


def _driver(model: str, provider=None):
    """The node's module, loaded against the stand-in, and its driver built from a resolved config."""
    spec = importlib.util.spec_from_file_location('_llm_bedrock_converse_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._ENDPOINT_URL = _STAND_IN['url']
    config = {
        'model': 'custom',
        'custom': _settings(model, provider),
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }
    schema = rocketlib.getServiceSchema('rocketride.llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    chat = module.Chat('llm_bedrock', resolveConfig(schema, config), {})
    chat.getTokens = lambda value: (len(value) + 3) // 4
    return module, chat


def _ask(chat, model: str, provider, question: Question, **callbacks):
    """Ask one question as LLMBase does: inside the call the settings resolve to."""
    with chat.calling(chat.resolve_call(_settings(model, provider))):
        return chat.chat(question, **callbacks)


def _object(chat, model: str, provider):
    """The model object a call on ``model`` is served by (the driver's own path)."""
    with chat.calling(chat.resolve_call(_settings(model, provider))):
        return chat._llm_for()


def _question(json_reply: bool = False) -> Question:
    q = Question(role='You are a helpful assistant.', expectJson=json_reply)
    q.addQuestion('What is the capital of France?')
    return q


# ---- Which API: Converse for every provider but Anthropic, InvokeModel for Anthropic ----


def test_a_meta_arn_is_sent_to_converse_not_invoke_model(server):
    module, chat = _driver(_PROVISIONED, 'meta')

    answer = _ask(chat, _PROVISIONED, 'meta', _question())

    assert [(r['operation'], r['model']) for r in server] == [('converse', _PROVISIONED)]
    # Converse's own request shape: messages of content blocks, no provider prompt template
    message = server[0]['body']['messages'][0]
    assert message['role'] == 'user' and 'What is the capital of France?' in message['content'][0]['text']
    assert 'prompt' not in server[0]['body']
    assert server[0]['body']['inferenceConfig']['maxTokens'] == 1024
    assert answer.getText() == _ANSWER


def test_a_meta_arn_streams_on_converse_stream(server):
    _module, chat = _driver(_PROVISIONED, 'meta')
    chunks: list = []

    answer = _ask(chat, _PROVISIONED, 'meta', _question(), on_chunk=chunks.append)

    assert [(r['operation'], r['model']) for r in server] == [('converse-stream', _PROVISIONED)]
    assert len(chunks) >= 2 and ''.join(chunks) == _ANSWER, 'the reply arrived in pieces, as streamed'
    assert answer.getText() == _ANSWER


@pytest.mark.parametrize('provider', ['amazon', 'cohere', 'deepseek', 'mistral', 'openai', 'qwen', 'writer'])
def test_every_other_non_anthropic_provider_is_sent_to_converse(server, provider):
    _module, chat = _driver(_PROVISIONED, provider)

    assert _ask(chat, _PROVISIONED, provider, _question()).getText() == _ANSWER
    assert [(r['operation'], r['model']) for r in server] == [('converse', _PROVISIONED)]


@pytest.mark.parametrize(('streamed', 'operation'), [(False, 'invoke'), (True, 'invoke-with-response-stream')])
def test_an_anthropic_arn_stays_on_invoke_model(server, streamed, operation):
    module, chat = _driver(_PROVISIONED, 'anthropic')
    callbacks = {'on_chunk': lambda text: None} if streamed else {}

    answer = _ask(chat, _PROVISIONED, 'anthropic', _question(), **callbacks)

    assert [(r['operation'], r['model']) for r in server] == [(operation, _PROVISIONED)]
    assert server[0]['body']['anthropic_version'], "the Anthropic Messages body, InvokeModel's"
    assert answer.getText() == _ANSWER
    assert isinstance(_object(chat, _PROVISIONED, 'anthropic'), module._ChatBedrock)


def test_a_model_id_that_names_its_provider_keeps_its_api(server):
    """Unchanged for an id: a Llama id on InvokeModel, as before; only an opaque ARN moves to Converse."""
    _module, chat = _driver('us.meta.llama3-3-70b-instruct-v1:0')

    _ask(chat, 'us.meta.llama3-3-70b-instruct-v1:0', None, _question())

    assert [r['operation'] for r in server] == ['invoke']


# ---- Tool calls on the Converse path ----


def test_an_agent_plan_comes_back_on_a_converse_arn(server):
    """The node takes no native tool turns: an agent's tool call is the JSON plan in the reply."""
    _module, chat = _driver(_PROVISIONED, 'meta')
    _Bedrock.reply = _PLAN

    answer = _ask(chat, _PROVISIONED, 'meta', _question(json_reply=True))

    assert server[0]['operation'] == 'converse'
    assert answer.getJson() == {'done': False, 'tool': 'get_weather', 'args': {'city': 'Paris'}}


def test_a_bound_tool_is_called_through_converse_on_a_meta_arn(server):
    """Llama streams on Converse but not with tools, so a tool call on a stream is asked through Converse."""
    _module, chat = _driver(_PROVISIONED, 'meta')
    llm = _object(chat, _PROVISIONED, 'meta').bind_tools([_WEATHER])

    invoked = llm.invoke('What is the weather in Paris?')
    streamed = None
    for chunk in llm.stream('What is the weather in Paris?'):
        streamed = chunk if streamed is None else streamed + chunk

    assert [r['operation'] for r in server] == ['converse', 'converse']
    assert server[0]['body']['toolConfig']['tools'][0]['toolSpec']['name'] == 'get_weather'
    for message in (invoked, streamed):
        assert [(c['name'], c['args']) for c in message.tool_calls] == [('get_weather', {'city': 'Paris'})]


def test_a_bound_tool_is_streamed_through_converse_stream_on_a_nova_arn(server):
    _module, chat = _driver(_NOVA_ARN, 'amazon')
    llm = _object(chat, _NOVA_ARN, 'amazon').bind_tools([_WEATHER])

    streamed = None
    for chunk in llm.stream('What is the weather in Paris?'):
        streamed = chunk if streamed is None else streamed + chunk

    assert [(r['operation'], r['model']) for r in server] == [('converse-stream', _NOVA_ARN)]
    assert [(c['name'], c['args']) for c in streamed.tool_calls] == [('get_weather', {'city': 'Paris'})]


# ---- The Converse object is built with the node's arguments only ----


#: What the environment offers in place of the node's credentials and endpoint.
_ENVIRONMENT = {
    'AWS_ACCESS_KEY_ID': 'AKIDFROMENVIRONMENT',
    'AWS_SECRET_ACCESS_KEY': 'secret-from-environment',
    'AWS_SESSION_TOKEN': 'session-token-from-environment',
    'AWS_BEARER_TOKEN_BEDROCK': 'bearer-token-from-environment',
    'AWS_ENDPOINT_URL': 'https://endpoint-from-environment.example',
    'AWS_ENDPOINT_URL_BEDROCK_RUNTIME': 'https://runtime-from-environment.example',
    # ChatBedrockConverse also reads langchain-core's gateway settings, which name an endpoint and a key
    'LANGSMITH_GATEWAY': 'https://gateway-from-environment.example',
    'LANGSMITH_GATEWAY_API_KEY': 'gateway-key-from-environment',
}


class _Stopped(Exception):
    """Raised in place of sending the request, once it has been signed."""


def test_the_converse_request_is_signed_with_the_nodes_keys_and_nothing_the_environment_holds(monkeypatch):
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setitem(_STAND_IN, 'url', None)  # AWS's own endpoint, which the request must name
    _module, chat = _driver(_PROVISIONED, 'meta')
    llm = _object(chat, _PROVISIONED, 'meta')

    assert llm.aws_session_token is None
    # Given as empty, not None: ChatBedrockConverse takes None as "not given" and reads the bearer token
    assert llm.bedrock_api_key is not None and llm.bedrock_api_key.get_secret_value() == ''
    assert llm.aws_access_key_id.get_secret_value() == 'AKIDEXAMPLE'
    assert llm.client is chat._client, "the driver's client, not one the object built"

    captured = {}

    def stop(request, **kwargs):
        captured['request'] = request
        raise _Stopped()

    llm.client.meta.events.register('before-send.bedrock-runtime.Converse', stop)
    with pytest.raises(_Stopped):
        llm.client.converse(modelId=_PROVISIONED, messages=[{'role': 'user', 'content': [{'text': 'hi'}]}])
    request = captured['request']
    authorization = request.headers['Authorization']
    if isinstance(authorization, bytes):
        authorization = authorization.decode()
    assert authorization.startswith('AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/')
    assert 'X-Amz-Security-Token' not in request.headers
    assert request.url.startswith('https://bedrock-runtime.us-east-1.amazonaws.com/')
    assert request.url.endswith('/converse')


def test_the_converse_object_shares_the_drivers_clients():
    _module, chat = _driver(_PROVISIONED, 'meta')

    invoke = chat._build('us.anthropic.claude-3-haiku-20240307-v1:0', 1024)
    converse = chat._build(_PROVISIONED, 1024, 'meta')

    assert converse.client is invoke.client
    assert converse.bedrock_client is invoke.bedrock_client
