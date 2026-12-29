"""The response node writes a turn-mode answer as one object, as before; text and JSON answers in the items form.

The end-to-end case runs the server side of ``client.chat()`` offline: the client's JSON is
parsed as data_conn parses it, the real llm_anthropic driver answers over a mocked HTTP
transport, LLMBase writes the answer, and the response node's result is read back with
``Answer.fromResult``, as a client would.
"""

import contextlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig

from ai.common.chat import ChatCall
from ai.common.llm_base import LLMBase
from ai.common.schema import Answer, Question

ROOT = Path(__file__).resolve().parents[3]
NODES_SRC = ROOT / 'nodes' / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from response.IInstance import IInstance  # noqa: E402

FIXTURE = json.loads((ROOT / 'packages/client-python/tests/fixtures/turn_blocks.json').read_text(encoding='utf-8'))


class _Obj:
    def __init__(self):
        self.response = {}


class _Inst:
    def __init__(self):
        self.currentObject = _Obj()


def _response_node() -> IInstance:
    node = IInstance.__new__(IInstance)
    node.instance = _Inst()
    # The result keys beginInstance reads from the call's settings: none configured
    node._lane_name = None
    node._lanes = {}
    return node


def _texts(response: dict) -> list:
    """Each answers entry read back as a client reads it, as its text."""
    return [Answer.fromEntry(entry).getText() for entry in response['answers']]


def test_text_and_json_answers_are_written_in_the_items_form():
    node = _response_node()
    text, data = Answer(), Answer(expectJson=True)
    text.setAnswer('hello')
    data.setAnswer({'message': 'a JSON answer, not a turn'})

    node.writeAnswers(text)
    node.writeAnswers(data)

    assert node.instance.currentObject.response['answers'] == [
        {'answer': [{'type': 'text', 'value': 'hello'}], 'expectJson': False, 'tokens': None, 'stopReason': 'end_turn'},
        {
            'answer': [{'type': 'json', 'value': {'message': 'a JSON answer, not a turn'}}],
            'expectJson': True,
            'tokens': None,
            'stopReason': 'end_turn',
        },
    ]


def test_text_answers_keep_their_tokens_beside_them():
    """Each entry carries its own counts, they are summed under `tokens`, and that key is not a lane."""
    node = _response_node()
    first, second, bare = Answer(), Answer(), Answer()
    first.setAnswer('one')
    first.tokens = {'input': 100, 'output': 10, 'cache_read': 50, 'cache_creation': 0, 'model': 'gpt-5.4'}
    second.setAnswer('two')
    second.tokens = {
        'input': 7,
        'output': 3,
        'cache_read': 0,
        'cache_creation': 20,
        'model': 'gpt-5.4',
        'calls': 2,
        'breakdown': [],
    }
    bare.setAnswer('three')  # no counts: adds nothing

    for answer in (first, second, bare):
        node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert _texts(response) == ['one', 'two', 'three']
    assert [entry['tokens'] for entry in response['answers']] == [first.tokens, second.tokens, None]
    assert response['tokens'] == {'input': 107, 'output': 13, 'cache_read': 50, 'cache_creation': 20}
    assert 'tokens' not in response['result_types']


def test_a_count_that_is_not_a_number_does_not_fail_the_answer():
    """An answer written from outside may carry anything as a count; its text is kept and the real counts are summed."""
    node = _response_node()
    good, odd = Answer(), Answer()
    good.setAnswer('one')
    good.tokens = {'input': 5, 'output': 2, 'cache_read': 0, 'cache_creation': 0}
    odd.setAnswer('two')
    odd.tokens = {'input': 'unknown', 'output': 3.0, 'cache_read': float('nan'), 'cache_creation': True}

    for answer in (good, odd):
        node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert _texts(response) == ['one', 'two']
    assert response['tokens'] == {'input': 5, 'output': 5, 'cache_read': 0, 'cache_creation': 0}


def test_a_count_too_large_to_be_one_does_not_fail_the_answer():
    """The result object takes a whole number up to 2**31 - 1; a count beyond it is left out, not a failed write."""
    node = _response_node()
    answer = Answer()
    answer.setAnswer('one')
    answer.tokens = {'input': 10**400, 'output': 1, 'cache_read': 1e300, 'cache_creation': 2**31}

    node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert _texts(response) == ['one']
    assert response['tokens'] == {'input': 0, 'output': 1, 'cache_read': 0, 'cache_creation': 0}
    # The entry's own counts: the one the result cannot hold is None, the rest as the answer carries them
    assert response['answers'][0]['tokens'] == {
        'input': None,
        'output': 1,
        'cache_read': 1e300,
        'cache_creation': 2**31,
    }
    # And the engine's result object takes the entry
    result = rocketlib.IJson()
    result['answers'] = response['answers']


def test_a_whole_number_too_large_in_a_json_item_does_not_fail_the_answer():
    """A JSON item may hold any whole number; one the result object cannot hold is left out, and the rest is kept."""
    node = _response_node()
    answer = Answer()
    answer.addItem({'type': 'json', 'value': {'big': 10**400, 'kept': 7, 'rows': [1, 10**400]}})

    node.writeAnswers(answer)

    [entry] = node.instance.currentObject.response['answers']
    [item] = entry['answer']
    assert item['value'] == {'big': None, 'kept': 7, 'rows': [1, None]}
    # And the engine's result object takes the entry
    result = rocketlib.IJson()
    result['answers'] = [entry]


def test_a_whole_number_a_double_would_change_is_none_and_one_it_holds_is_kept():
    """Past 64 bits the result object keeps only a double that is the number itself; the answer is still written."""
    node = _response_node()
    answer = Answer()
    value = {
        'id': 12345678901234567890123,
        'below': -(2**63) - 1,
        'low': -(2**63) + 1,
        'top': 2**64 - 1,
        'exact': 2**64,
    }
    answer.addItem({'type': 'json', 'value': value})

    node.writeAnswers(answer)

    [entry] = node.instance.currentObject.response['answers']
    [item] = entry['answer']
    assert item['value'] == {'id': None, 'below': None, 'low': -(2**63) + 1, 'top': 2**64 - 1, 'exact': 2**64}
    # And the engine's result object takes the entry, the exact double as that double
    result = rocketlib.IJson()
    result['answers'] = [entry]
    assert result['answers'][0]['answer'][0]['value'].toDict() == {
        'id': None,
        'below': None,
        'low': -(2**63) + 1,
        'top': 2**64 - 1,
        'exact': 2.0**64,
    }


def test_the_sum_of_many_large_counts_stays_within_what_the_result_holds():
    """Each count may be as large as a count can be; their sum is held at that bound."""
    node = _response_node()
    for text in ('one', 'two', 'three'):
        answer = Answer()
        answer.setAnswer(text)
        answer.tokens = {'input': 2**31 - 1, 'output': 1}
        node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert _texts(response) == ['one', 'two', 'three']
    assert response['tokens'] == {'input': 2**31 - 1, 'output': 3, 'cache_read': 0, 'cache_creation': 0}


def test_the_bound_is_within_what_the_engines_result_object_takes():
    """The node clamps every count at its own bound; the engine's result object holds that bound and more (64-bit)."""
    from response.IInstance import _MAX_COUNT

    result = rocketlib.IJson()
    for value in (_MAX_COUNT, _MAX_COUNT + 1, 2**63 - 1):
        result['tokens'] = {'input': value}
        assert result['tokens']['input'] == value


def _anthropic_chat(monkeypatch, bodies):
    pytest.importorskip('langchain_anthropic')
    import langchain_anthropic.chat_models as lca

    client = type(lca._get_default_httpx_client(base_url=None))
    lib = importlib.import_module(
        next(c.__module__ for c in client.__mro__ if c.__module__.startswith('httpx')).split('.')[0]
    )

    reply = {
        'id': 'msg_1',
        'type': 'message',
        'role': 'assistant',
        'model': 'claude-sonnet-4-6',
        'content': [
            {'type': 'text', 'text': 'Labelling #42.'},
            {'type': 'tool_use', 'id': 'toolu_03', 'name': 'tool_github_1__create_issue', 'input': {'labels': ['bug']}},
        ],
        'stop_reason': 'tool_use',
        'stop_sequence': None,
        'usage': {'input_tokens': 120, 'output_tokens': 18},
    }

    def transport(request):
        bodies.append(json.loads(request.content))
        return lib.Response(200, headers={'content-type': 'application/json'}, content=json.dumps(reply).encode())

    # The chat is built as the IGlobal builds it, from the control's view and the connection's
    # key; the model and its windows are the call's, resolved from the node's settings (the same view here)
    schema = rocketlib.getServiceSchema('rocketride.llm_anthropic')
    assert schema is not None, 'llm_anthropic is not registered with the engine'
    view = resolveConfig(schema, {'model': 'claude-sonnet-4-6'})
    spec = importlib.util.spec_from_file_location('_turn_llm_anthropic', NODES_SRC / 'llm_anthropic' / 'anthropic.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # The chat builds its own HTTP client; the stand-in answers every request it sends
    monkeypatch.setattr(mod, 'DefaultHttpxClient', lambda **kw: lib.Client(transport=lib.MockTransport(transport)))
    return mod.Chat('llm_anthropic', view.restricted(refuse_params=True), {}, 'sk-ant-test'), view


class _LLMInner:
    """The LLM node's engine instance: its answers go straight to the response node."""

    def __init__(self, response_node: IInstance):
        self.writeAnswers = response_node.writeAnswers

    def sendSSE(self, *a, **k):
        pass


def _run(chat, question_json: str, settings=None) -> dict:
    response = _response_node()
    ig = type('G', (), {'_chat': chat})()
    # A node of the real base: its settings resolve the call
    cls = type('Node', (LLMBase,), {'IGlobal': ig, 'settings': settings if settings is not None else {}})
    llm = cls.__new__(cls)
    llm.instance = _LLMInner(response)
    llm.writeQuestions(Question.model_validate_json(question_json))
    return response.instance.currentObject.response


def test_a_turn_from_client_json_to_result_and_back(monkeypatch):
    bodies = []
    chat, view = _anthropic_chat(monkeypatch, bodies)
    result = _run(chat, json.dumps(FIXTURE['question']), view)

    entry = result['answers'][0]
    assert set(entry) == {'message', 'stopReason', 'tokens'}
    assert bodies[0]['messages'][-1]['content'][0]['tool_use_id'] == 'toolu_01'
    answer = Answer.fromResult(json.loads(json.dumps(result)))
    assert answer.stopReason == 'tool_use'
    assert answer.getText() == 'Labelling #42.'
    assert [(c.id, c.name, c.args) for c in answer.toolCalls()] == [
        ('toolu_03', 'tool_github_1.create_issue', {'labels': ['bug']})
    ]
    assert answer.tokens['output'] == 18


def test_a_refused_turn_reaches_the_client_as_a_typed_error():
    class _NoTools:
        def resolve_call(self, settings):
            return ChatCall(settings=settings, model='some-model', total_tokens=1, output_tokens=1, reasoning=False)

        @contextlib.contextmanager
        def calling(self, call):
            yield call

        def chat(self, question):
            raise AssertionError('the provider must not be called')

    result = _run(_NoTools(), json.dumps(FIXTURE['question']))

    assert Answer.fromResult(result).error.code == 'tools_unsupported'
