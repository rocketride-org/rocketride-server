# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for the structured answer the shared agent base builds.

Covers the framework-agnostic pieces in ``ai.common.agent._internal.answer`` and their use in
``AgentBase.run_agent`` / ``call_tool``, with a tiny in-test driver (built via ``__new__``, as in
``test_agent_base.py``) whose ``_run`` calls tools through ``call_tool`` and returns a final reply:

* the media registry, filled at ``call_tool`` from every shape a tool reports media in;
* which tools are media tools, and when the Answer Format instruction is added;
* reading the final reply as the list of items, in its order, a file checked against the registry;
* the link of a listed file, through the invoker's files door on the file's ``.tmp``;
* a JSON question, a question with tools, the stop reason, a failure;
* the payload a parent agent reads, the sub-context sharing the registry, the question's own media.

Each driver runs the same answer cases end to end in ``nodes/test/agent_*/test_structured_answer.py``.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_structured_answer.py -v
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent._internal.answer import (
    ANSWER_FORMAT,
    MediaRegistry,
    has_media_tools,
    items_reply,
    json_reply,
    media_values,
    reply_items,
)
from ai.common.llm_tools import tmp_location
from ai.common.schema import Answer, ImageItem, MediaValue, Question, Tool


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------

#: A media tool: its output schema declares a media value.
MEDIA_TOOL = {
    'name': 'images_1.generate',
    'description': 'Generate an image.',
    'inputSchema': {'type': 'object', 'properties': {'prompt': {'type': 'string'}}},
    'outputSchema': {
        'type': 'object',
        'properties': {'value': {'type': 'object', 'properties': {'mimeType': {'type': 'string'}}}},
    },
}

#: A tool that makes no media.
PLAIN_TOOL = {'name': 'db_1.query', 'description': 'Run a query.', 'outputSchema': {'type': 'object'}}


def _image_result(path: str, mime: str = 'image/png') -> Dict[str, Any]:
    """What a media node's tool returns: an answer whose item is stored and given by path."""
    return {'answer': [{'type': 'image', 'value': {'mimeType': mime, 'path': path}}], 'stopReason': 'end_turn'}


class _Tools:
    """Host tools channel: a catalog, and results handed out per call."""

    def __init__(self, descriptors: Tuple[Dict[str, Any], ...] = (MEDIA_TOOL,), results: Optional[List[Any]] = None):
        self.list = [dict(d) for d in descriptors]
        self.results = list(results or [])
        self.invocations: List[Tuple[str, Dict[str, Any]]] = []

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        self.invocations.append((tool_name, args))
        return self.results.pop(0) if self.results else {'ok': True}


class _Host:
    def __init__(self, tools: _Tools) -> None:
        self.llm = object()
        self.tools = tools
        self.memory = None


class _Lane:
    def __init__(self) -> None:
        self.pipeId = 3
        self.written: List[Any] = []
        self.sse: List[Tuple[Any, Dict[str, Any]]] = []

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        self.sse.append((type, kwargs))


class _Files:
    """The invoker's files door: records the scope and path of every link it makes."""

    def __init__(self, scope: str = '', fail: bool = False) -> None:
        self.scope = scope
        self.fail = fail
        self.links: List[Tuple[str, str, Optional[int]]] = []

    @property
    def tmp(self) -> '_Files':
        return self

    def at(self, scope: str) -> '_Files':
        return _Files(scope, self.fail).share(self)

    def share(self, other: '_Files') -> '_Files':
        self.links = other.links
        return self

    def get_url(self, path: str, expires_in: Optional[int] = None, download_name: Optional[str] = None) -> str:
        if self.fail:
            raise RuntimeError('this process has no data channel')
        self.links.append((self.scope, path, expires_in))
        return f'https://files.test/{self.scope or "me"}/{path}'


class _IInstance:
    def __init__(self, tools: _Tools, *, files: Optional[_Files] = None, **settings: Any) -> None:
        self._agent_host = _Host(tools)
        self.instance = _Lane()
        self.settings = dict(settings)
        self.files = files if files is not None else _Files()


RunImpl = Callable[[AgentBase, AgentContext, Any], Tuple[str, Any]]


def _driver(run_impl: RunImpl) -> AgentBase:
    """An AgentBase subclass instance built without __init__ (which needs an engine iGlobal)."""

    class _StubDriver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return run_impl(self, context, question)

    return _StubDriver.__new__(_StubDriver)


def _question(text: str = 'Draw a tiger.', *, expect_json: bool = False) -> Question:
    q = Question(expectJson=expect_json)
    q.addQuestion(text)
    return q


def _generate_then_reply(calls: int, reply: str, trace: Any = None) -> RunImpl:
    """A driver body that calls the media tool ``calls`` times, then gives ``reply``."""

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        for n in range(calls):
            driver.call_tool(context, 'images_1.generate', {'prompt': f'picture {n}'})
        return reply, trace

    return run


def _run(
    run_impl: RunImpl, *, results: List[Any], question: Optional[Question] = None, **kwargs: Any
) -> Tuple[Dict[str, Any], Answer, _IInstance]:
    ii = _IInstance(_Tools(results=results), **kwargs)
    payload = _driver(run_impl).run_agent(ii, question or _question())
    assert len(ii.instance.written) == 1
    return payload, ii.instance.written[0], ii


A = '.tmp/a.png'
B = '.tmp/b.png'


# ---------------------------------------------------------------------------
# Paths under a caller's .tmp
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('path', 'location'),
    [
        ('.tmp/a.png', ('', 'a.png')),
        ('/.tmp/a.png', ('', 'a.png')),
        # A file the caller put in a subfolder of its .tmp itself
        ('.tmp/uploads/a.png', ('', 'uploads/a.png')),
        ('.tmp\\uploads\\a.png', ('', 'uploads/a.png')),
        ('@me/.tmp/x.png', ('@me', 'x.png')),
        ('@team/.tmp/x.png', ('@team', 'x.png')),
        ('@Development/.tmp/uploads/x.png', ('@Development', 'uploads/x.png')),
        ('=team/t1/.tmp/x.png', ('=team/t1', 'x.png')),
    ],
)
def test_a_tmp_path_names_its_scope_and_its_place_inside_tmp(path, location):
    assert tmp_location(path) == location


@pytest.mark.parametrize(
    'path',
    ['', '.tmp', '.tmp/', 'photos/cat.png', '.node-storage/x.png', '.tmp/../secret.png', '.tmp/./a.png', None, 3],
)
def test_anything_else_is_not_a_tmp_path(path):
    assert tmp_location(path) is None


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


def test_every_shape_a_tool_reports_media_in_is_registered():
    """An item, a bare value, an Answer model, JSON text, and media nested in a list: all found."""
    answer = Answer()
    answer.setItems([ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/m/model.png'))])
    result = {
        'item': {'type': 'audio', 'value': {'mimeType': 'audio/mpeg', 'path': '.tmp/m/a.mp3'}},
        'bare': {'mimeType': 'video/mp4', 'path': '@team/.tmp/m/v.mp4', 'url': 'https://x/v'},
        'model': answer,
        'text': json.dumps(_image_result('.tmp/m/text.png')),
        'nested': [[{'type': 'image', 'value': {'mimeType': 'image/jpeg', 'path': '.tmp/m/deep.jpg'}}]],
    }

    found = sorted((kind, value['path']) for kind, value in media_values(result))

    assert found == [
        ('audio', '.tmp/m/a.mp3'),
        ('image', '.tmp/m/deep.jpg'),
        ('image', '.tmp/m/model.png'),
        ('image', '.tmp/m/text.png'),
        ('video', '@team/.tmp/m/v.mp4'),
    ]


@pytest.mark.parametrize(
    'result',
    [
        {'type': 'image', 'value': {'mimeType': 'image/png', 'path': 'photos/cat.png'}},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/../etc/passwd'}},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'url': 'https://x/a.png'}},
        {'type': 'image', 'value': {'path': '.tmp/a.png'}},
        {'mimeType': 'text/plain', 'path': '.tmp/notes.txt'},
        'a .tmp/a.png mentioned in text',
        42,
        None,
    ],
)
def test_a_value_that_is_not_a_stored_media_file_is_not_registered(result):
    registry = MediaRegistry()
    assert registry.add_from(result) == 0
    assert len(registry) == 0


def test_a_listed_file_is_found_by_its_path_or_its_link():
    registry = MediaRegistry()
    registry.add('image', {'mimeType': 'image/png', 'path': A, 'url': 'https://tool/a'})

    assert registry.find(A)['path'] == A
    assert registry.find('/' + A)['path'] == A
    assert registry.find('a.png')['path'] == A
    assert registry.find('https://tool/a')['path'] == A
    assert registry.find('.tmp/other.png') is None
    assert registry.find('') is None


def test_call_tool_registers_the_media_a_tool_returned_and_returns_the_result_unchanged():
    tools = _Tools(results=[_image_result(A)])
    context = AgentContext(
        invoker=None, llm=None, tools=tools, memory=None, run_id='r', pipe_id=0, framework='stub', started_at=''
    )

    out = _driver(lambda d, c, q: ('', None)).call_tool(context, 'images_1.generate', {'prompt': 'x'})

    assert out == _image_result(A)
    assert context.media.find(A) == {'type': 'image', 'mimeType': 'image/png', 'path': A}


def test_a_sub_context_shares_the_parents_registry():
    """The CrewAI manager and DeepAgent build sub-contexts; a delegate's file is the run's."""
    parent = AgentContext(
        invoker=None, llm=None, tools=_Tools(), memory=None, run_id='r', pipe_id=0, framework='s', started_at=''
    )
    child = AgentContext(
        invoker=None,
        llm=None,
        tools=_Tools(results=[_image_result(B)]),
        memory=None,
        run_id='r',
        pipe_id=0,
        framework='s',
        started_at='',
        invoked_tools=parent.invoked_tools,
        media=parent.media,
    )

    _driver(lambda d, c, q: ('', None)).call_tool(child, 'images_1.generate', {})

    assert parent.media.find(B) is not None
    assert hash(parent) == hash(parent)  # the registry stays out of the hash


# ---------------------------------------------------------------------------
# Media tools, and the instruction
# ---------------------------------------------------------------------------


def test_a_tool_whose_output_declares_a_mime_type_is_a_media_tool():
    assert has_media_tools(_Tools((PLAIN_TOOL, MEDIA_TOOL))) is True
    assert has_media_tools(_Tools((PLAIN_TOOL,))) is False
    assert has_media_tools(object()) is False


def test_an_agent_wired_as_a_tool_is_a_media_tool():
    """A sub-agent's answer can hold the files its own tools made: a parent asks for the list, and keeps them."""
    from ai.common.agent.types import AGENT_TOOL_INPUT_SCHEMA, AGENT_TOOL_OUTPUT_SCHEMA

    agent_tool = {
        'name': 'painter_1.run_agent',
        'description': 'Run the painter agent.',
        'inputSchema': AGENT_TOOL_INPUT_SCHEMA,
        'outputSchema': AGENT_TOOL_OUTPUT_SCHEMA,
    }

    assert has_media_tools(_Tools((PLAIN_TOOL, agent_tool))) is True


def test_the_agent_tool_output_schema_holds_a_file_to_its_fields_and_nothing_else():
    """A JSON item's value is whatever JSON the agent answered; only an image, audio or video value is a file."""
    from jsonschema import Draft202012Validator

    from ai.common.agent.types import AGENT_TOOL_OUTPUT_SCHEMA

    meta = {'framework': 'stub', 'agent_id': 'a', 'run_id': 'r', 'started_at': '', 'ended_at': ''}
    validator = Draft202012Validator(AGENT_TOOL_OUTPUT_SCHEMA)

    def errors(*items: Dict[str, Any]) -> List[str]:
        return [
            e.message for e in validator.iter_errors({'content': '', 'meta': meta, 'stack': [], 'items': list(items)})
        ]

    image = {'type': 'image', 'value': {'mimeType': 'image/png', 'path': A}}
    assert errors(image, {'type': 'json', 'value': {'path': 42, 'mimeType': 7}}, {'type': 'text', 'value': 'hi'}) == []
    assert errors({'type': 'image', 'value': {'mimeType': 'image/png', 'path': 42}}) != []
    assert errors({'type': 'audio', 'value': {'mimeType': 7, 'path': '.tmp/a.mp3'}}) != []


def _record_question(seen: List[Question]) -> RunImpl:
    def run(_driver: AgentBase, _context: AgentContext, question: Any) -> Tuple[str, Any]:
        seen.append(question)
        return 'ok', None

    return run


def test_the_answer_format_is_asked_for_only_when_a_media_tool_is_wired():
    seen: List[Question] = []
    shared = _question()
    _driver(_record_question(seen)).run_agent(_IInstance(_Tools((MEDIA_TOOL,))), shared)
    _driver(_record_question(seen)).run_agent(_IInstance(_Tools((PLAIN_TOOL,))), shared)

    with_media, without = seen
    assert [(i.subtitle, i.instructions) for i in with_media.instructions] == [('Answer Format', ANSWER_FORMAT)]
    assert without.instructions == []
    # The lane hands this one Question to every listener: it is not changed
    assert shared.instructions == []
    assert 'JSON array of items' in with_media.getPrompt()


def test_a_json_question_is_not_asked_for_the_list():
    seen: List[Question] = []
    _driver(_record_question(seen)).run_agent(_IInstance(_Tools((MEDIA_TOOL,))), _question(expect_json=True))

    assert seen[0].instructions == []


def _delegating_driver(delegate_tools: _Tools, reply: str, seen: List[Question]) -> AgentBase:
    """
    A driver whose delegate holds the media tool, as a CrewAI manager's crew member or a Deep Agent's sub-agent does.

    Its ``answer_tools`` adds the delegate's tools to the run's own; its ``_run`` calls the media tool through a
    sub-context that shares the run's registry, as those drivers build one per delegate, and gives ``reply``.
    """

    class _Delegating(AgentBase):
        FRAMEWORK = 'stub'

        def answer_tools(self, context: AgentContext) -> Any:
            yield from super().answer_tools(context)
            yield delegate_tools

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            seen.append(question)
            delegate = AgentContext(
                invoker=None,
                llm=None,
                tools=delegate_tools,
                memory=None,
                run_id=context.run_id,
                pipe_id=context.pipe_id,
                framework=context.framework,
                started_at=context.started_at,
                invoked_tools=context.invoked_tools,
                media=context.media,
            )
            self.call_tool(delegate, 'images_1.generate', {'prompt': 'a tiger'})
            return reply, None

    return _Delegating.__new__(_Delegating)


def test_a_file_a_delegates_media_tool_made_is_kept_when_the_driver_names_its_tools():
    """No media tool on the run's own channel, one on a delegate's: the list is asked for and its file kept."""
    seen: List[Question] = []
    reply = json.dumps([{'type': 'text', 'text': 'Here:'}, {'type': 'image', 'path': A}])
    ii = _IInstance(_Tools((PLAIN_TOOL,)))

    _delegating_driver(_Tools((MEDIA_TOOL,), results=[_image_result(A)]), reply, seen).run_agent(ii, _question())

    answer = ii.instance.written[0]
    assert [item.type for item in answer.items()] == ['text', 'image']
    assert answer.media()[0].value.path == A
    assert [i.subtitle for i in seen[0].instructions] == ['Answer Format']


def test_by_default_only_the_runs_own_tools_decide():
    """The base's ``answer_tools`` is the run's own channel: a media tool a driver does not name is not looked for."""
    reply = json.dumps([{'type': 'text', 'text': 'hi'}])
    ii = _IInstance(_Tools((PLAIN_TOOL,)))
    driver = _driver(lambda d, c, q: (reply, None))

    driver.run_agent(ii, _question())

    assert ii.instance.written[0].getText() == reply
    context = AgentContext(
        invoker=None,
        llm=None,
        tools=ii._agent_host.tools,
        memory=None,
        run_id='r',
        pipe_id=0,
        framework='s',
        started_at='',
    )
    assert list(driver.answer_tools(context)) == [ii._agent_host.tools]


# ---------------------------------------------------------------------------
# The final reply
# ---------------------------------------------------------------------------


def test_a_listed_file_is_in_the_answer_at_its_place_with_a_fresh_link():
    reply = json.dumps(
        [{'type': 'text', 'text': 'Here it is:'}, {'type': 'image', 'path': A}, {'type': 'text', 'text': 'Enjoy.'}]
    )

    payload, answer, ii = _run(_generate_then_reply(1, reply), results=[_image_result(A)])

    assert [item.type for item in answer.items()] == ['text', 'image', 'text']
    image = answer.items()[1].value
    assert (image.path, image.mimeType, image.url) == (A, 'image/png', 'https://files.test/me/a.png')
    assert image.urlExpires.endswith('Z')
    assert ii.files.links == [('', 'a.png', 3600)]
    assert answer.stopReason == 'end_turn' and answer.error is None
    # The parent agent's tool result: the text, and the items so its registry finds the file
    # The text a parent agent reads: the two text items, a blank line apart
    assert payload['content'] == 'Here it is:\n\nEnjoy.'
    assert payload['items'][1] == {'type': 'image', 'value': image.model_dump()}


def test_a_file_in_a_team_tmp_gets_its_link_through_that_scope():
    path = '@team/.tmp/t.png'

    _, answer, ii = _run(
        _generate_then_reply(1, json.dumps([{'type': 'image', 'path': path}])), results=[_image_result(path)]
    )

    assert answer.media()[0].value.path == path
    assert ii.files.links == [('@team', 't.png', 3600)]


def test_a_file_whose_link_cannot_be_made_keeps_its_path_and_the_tools_link():
    result = {'type': 'image', 'value': {'mimeType': 'image/png', 'path': A, 'url': 'https://tool/a'}}

    _, answer, _ = _run(
        _generate_then_reply(1, json.dumps([{'type': 'image', 'path': A}])),
        results=[result],
        files=_Files(fail=True),
    )

    value = answer.media()[0].value
    assert (value.path, value.url) == (A, 'https://tool/a')


def test_items_follow_the_list_not_the_order_they_were_made():
    reply = json.dumps([{'type': 'image', 'path': B}, {'type': 'image', 'path': A}])

    _, answer, _ = _run(_generate_then_reply(2, reply), results=[_image_result(A), _image_result(B)])

    assert [item.value.path for item in answer.media()] == [B, A]


def test_a_file_made_and_not_listed_is_not_in_the_answer():
    _, answer, _ = _run(
        _generate_then_reply(2, json.dumps([{'type': 'image', 'path': A}])),
        results=[_image_result(A), _image_result(B)],
    )

    assert [item.value.path for item in answer.media()] == [A]


def test_an_entry_naming_a_file_this_run_did_not_make_is_dropped():
    reply = json.dumps([{'type': 'text', 'text': 'Look'}, {'type': 'image', 'path': '.tmp/forged.png'}])

    _, answer, _ = _run(_generate_then_reply(1, reply), results=[_image_result(A)])

    assert [item.type for item in answer.items()] == ['text']


def test_an_entry_in_wire_form_or_by_link_names_its_file_too():
    result = {'type': 'image', 'value': {'mimeType': 'image/png', 'path': A, 'url': 'https://tool/a'}}
    reply = json.dumps(
        [{'type': 'image', 'value': {'mimeType': 'image/png', 'path': A}}, {'type': 'media', 'url': 'https://tool/a'}]
    )

    _, answer, _ = _run(_generate_then_reply(1, reply), results=[result])

    assert [item.value.path for item in answer.media()] == [A, A]


def test_text_items_stand_apart_for_whatever_reads_the_answer_as_text():
    """
    Discord, text to speech and a parent agent read the answer with ``getText``, which joins the text items.

    Each item is a thing of its own for the person, so the agent puts a blank line after every text item
    another one follows; "Step one." and "Step two." never reach a reader as "Step one.Step two.".
    """
    reply = json.dumps(
        [
            {'type': 'text', 'text': 'Step one.'},
            {'type': 'image', 'path': A},
            {'type': 'text', 'text': 'Step two.'},
            {'type': 'text', 'text': 'Ends on its own line break.\n'},
            {'type': 'text', 'text': 'Last.'},
        ]
    )

    payload, answer, _ = _run(_generate_then_reply(1, reply), results=[_image_result(A)])

    assert answer.getText() == 'Step one.\n\nStep two.\n\nEnds on its own line break.\nLast.'
    # The tool result a parent agent's model reads is the same text
    assert payload['content'] == answer.getText()
    # The items are the list's, in its order: nothing merged, and the last text as written
    assert [item.type for item in answer.items()] == ['text', 'image', 'text', 'text', 'text']
    assert answer.items()[-1].value == 'Last.'


def test_one_text_item_is_as_written():
    reply = json.dumps([{'type': 'image', 'path': A}, {'type': 'text', 'text': 'Here it is.'}])

    _, answer, _ = _run(_generate_then_reply(1, reply), results=[_image_result(A)])

    assert answer.getText() == 'Here it is.'


def test_a_reply_that_is_not_the_list_is_one_text_item_as_written():
    for reply in ('A tiger, as asked.', '[{"company": "Acme"}]', '[]', '{"type": "image", "path": "x"}'):
        _, answer, _ = _run(_generate_then_reply(1, reply), results=[_image_result(A)])

        assert [item.type for item in answer.items()] == ['text']
        assert answer.getText() == reply


def test_without_a_media_tool_a_list_is_text_as_written():
    """The list is read only when the base asked for it."""
    reply = json.dumps([{'type': 'text', 'text': 'hi'}])
    ii = _IInstance(_Tools((PLAIN_TOOL,)))

    _driver(lambda d, c, q: (reply, None)).run_agent(ii, _question())

    assert ii.instance.written[0].getText() == reply


@pytest.mark.parametrize(
    'reply',
    [
        '```json\n[{"type": "text", "text": "fenced"}]\n```',
        '<think>plan</think>[{"type": "text", "text": "fenced"}]',
        '[{{"type": "text", "text": "fenced"}}]',
    ],
)
def test_the_list_is_read_in_a_fence_after_reasoning_and_with_doubled_braces(reply):
    assert items_reply(reply) == [{'type': 'text', 'text': 'fenced'}]


def test_reasoning_tags_inside_a_json_string_are_the_replys_own():
    """Only a reasoning block before the reply is removed; the same tags inside a JSON string are its value."""
    assert json_reply('{"markup": "<think>keep</think>"}') == {'markup': '<think>keep</think>'}
    assert json_reply('<think>plan</think>\n{"markup": "<think>keep</think>"}') == {'markup': '<think>keep</think>'}
    assert items_reply('[{"type": "text", "text": "a <think>b</think> c"}]') == [
        {'type': 'text', 'text': 'a <think>b</think> c'}
    ]


def test_a_text_or_json_entry_with_nothing_usable_is_dropped():
    items, dropped = reply_items(
        [
            {'type': 'text', 'text': ''},
            {'type': 'json', 'value': 5},
            {'type': 'json', 'value': {'a': 1}},
            {'type': 'text', 'value': 'kept'},
        ],
        MediaRegistry(),
    )

    assert items == [{'type': 'json', 'value': {'a': 1}}, {'type': 'text', 'value': 'kept'}]
    assert len(dropped) == 2


# ---------------------------------------------------------------------------
# JSON questions
# ---------------------------------------------------------------------------


def test_a_json_question_is_answered_with_one_json_item():
    ii = _IInstance(_Tools((MEDIA_TOOL,)))

    _driver(lambda d, c, q: ('```json\n{"animal": "tiger"}\n```', None)).run_agent(ii, _question(expect_json=True))

    answer = ii.instance.written[0]
    assert [item.type for item in answer.items()] == ['json']
    assert answer.getJson() == {'animal': 'tiger'}
    assert answer.expectJson is True and answer.stopReason == 'end_turn'


def test_a_json_question_whose_reply_is_not_json_fails():
    ii = _IInstance(_Tools())

    payload = _driver(lambda d, c, q: ('A tiger.', None)).run_agent(ii, _question(expect_json=True))

    answer = ii.instance.written[0]
    assert answer.error is not None and answer.error.code == 'provider_error'
    assert 'not valid JSON' in answer.error.message
    assert answer.items() == []
    assert payload['meta']['stop_reason'] == 'error'


@pytest.mark.parametrize('reason', ['max_iterations', 'max_waves', 'max_steps'])
def test_a_json_reply_the_run_stopped_on_at_its_step_limit_says_so(reason):
    """The run ran out of steps mid-way: its last reply is half a reply, not badly formatted JSON."""
    ii = _IInstance(_Tools())

    _driver(lambda d, c, q: ('{"animal": "ti', {'stop_reason': reason})).run_agent(ii, _question(expect_json=True))

    error = ii.instance.written[0].error
    assert error is not None and error.code == 'provider_error'
    assert f'stopped at its step limit ({reason})' in error.message
    # What was wrong with the reply is still said
    assert 'not valid JSON' in error.message


class _Model:
    """The model channel: one reply, and why the model stopped on it."""

    def __init__(self, text: str, stop: str) -> None:
        self._text, self._stop = text, stop

    def invoke(self, _ask: Any) -> Answer:
        answer = Answer()
        answer.setAnswer(self._text)
        answer.stopReason = self._stop
        return answer


def _json_run_with(model: _Model) -> Answer:
    """A JSON question answered by a run whose final reply is the model's one reply."""
    ii = _IInstance(_Tools())
    ii._agent_host.llm = model

    _driver(lambda d, c, q: (d.call_llm(c, 'Answer in JSON.'), {'stop_reason': 'done'})).run_agent(
        ii, _question(expect_json=True)
    )

    return ii.instance.written[0]


def test_a_json_reply_the_model_cut_off_at_its_output_limit_says_so():
    """The model ran out of output mid-object: the reply is incomplete, and the error names that."""
    error = _json_run_with(_Model('{"animals": ["tiger", "li', 'max_tokens')).error

    assert error is not None and error.code == 'provider_error'
    assert 'cut off at its output limit' in error.message
    assert 'not valid JSON' in error.message


def test_a_complete_reply_that_is_not_json_is_only_that():
    """The model finished its reply and it is not JSON: nothing was cut short, and nothing says so."""
    error = _json_run_with(_Model('A tiger.', 'end_turn')).error

    assert error is not None and 'not valid JSON' in error.message
    assert 'cut off' not in error.message and 'step limit' not in error.message


class _Replies:
    """The model channel: one reply per call, in order, each with why the model stopped on it."""

    def __init__(self, *replies: Tuple[str, str]) -> None:
        self._replies = list(replies)

    def invoke(self, _ask: Any) -> Answer:
        text, stop = self._replies.pop(0)
        answer = Answer()
        answer.setAnswer(text)
        answer.stopReason = stop
        return answer


def _json_run_with_a_late_call(final: Tuple[str, str], late: Tuple[str, str]) -> Answer:
    """
    A JSON question whose final reply is the run's first model reply, with another model call returning after it.

    As when a tool argument the model formats outlives its tool's time limit: the driver waits for that
    call before it returns, so it is the run's last model reply, and it is not the final reply.
    """
    ii = _IInstance(_Tools())
    ii._agent_host.llm = _Replies(final, late)

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        reply = driver.call_llm(context, 'Answer in JSON.')
        driver.call_llm(context, 'Format this value for the tool.')
        return reply, {'stop_reason': 'done'}

    _driver(run).run_agent(ii, _question(expect_json=True))
    return ii.instance.written[0]


def test_a_later_call_that_was_cut_off_does_not_make_a_complete_final_reply_cut_off():
    """The final reply was complete and is not JSON. A call that returned after it was cut off: that is not its reason."""
    error = _json_run_with_a_late_call(('A tiger.', 'end_turn'), ('{"formatted": "va', 'max_tokens')).error

    assert error is not None and 'not valid JSON' in error.message
    assert 'cut off' not in error.message


def test_a_cut_off_final_reply_stays_cut_off_when_a_later_call_was_not():
    """The final reply was cut off. A complete reply to a later call does not take that away."""
    error = _json_run_with_a_late_call(('{"animals": ["tiger", "li', 'max_tokens'), ('formatted', 'end_turn')).error

    assert error is not None and 'cut off at its output limit' in error.message
    assert 'not valid JSON' in error.message


def test_a_final_reply_that_is_part_of_a_cut_off_reply_is_cut_off():
    """A driver keeps the part after its marker ("Answer:"): the reply it came from is still the one cut off."""
    ii = _IInstance(_Tools())
    ii._agent_host.llm = _Replies(('Thought: done.\nAnswer: {"animals": ["tiger", "li', 'max_tokens'))

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        reply = driver.call_llm(context, 'Answer in JSON.')
        return reply.split('Answer:', 1)[1], {'stop_reason': 'done'}

    _driver(run).run_agent(ii, _question(expect_json=True))

    assert 'cut off at its output limit' in ii.instance.written[0].error.message


def test_a_final_reply_read_out_of_a_cut_off_envelope_is_cut_off():
    """
    The model answers in an envelope and is cut off inside its content: the driver hands on the content it salvaged.

    That content is the reply's text with the JSON string's escapes read, so it is no part of the reply as the
    model wrote it. It is still that reply's, and the error still says the reply was cut off.
    """
    ii = _IInstance(_Tools())
    ii._agent_host.llm = _Replies(('{"type":"final","content":"{\\"animals\\": [\\"tiger\\",\\n \\"li', 'max_tokens'))

    def run(driver: AgentBase, context: AgentContext, _question: Any) -> Tuple[str, Any]:
        driver.call_llm(context, 'Answer in JSON.')
        # What the Deep Agent delivers: the envelope's content, unescaped
        return '{"animals": ["tiger",\n "li', {'stop_reason': 'done'}

    _driver(run).run_agent(ii, _question(expect_json=True))

    message = ii.instance.written[0].error.message
    assert 'cut off at its output limit' in message and 'not valid JSON' in message


def test_an_unescaped_late_reply_does_not_make_a_complete_final_reply_cut_off():
    """Reading the escapes of a late cut-off reply does not make an unrelated final reply part of it."""
    late = ('{"formatted": "a \\"quoted\\" va', 'max_tokens')

    error = _json_run_with_a_late_call(('A tiger, "quoted".', 'end_turn'), late).error

    assert error is not None and 'not valid JSON' in error.message
    assert 'cut off' not in error.message


def test_a_cut_off_reply_that_is_still_json_is_the_answer():
    """Why the model stopped matters only for a reply that cannot be the answer."""
    answer = _json_run_with(_Model('{"animal": "tiger"}', 'max_tokens'))

    assert answer.error is None and answer.getJson() == {'animal': 'tiger'}


@pytest.mark.parametrize('reply', ['5', '"text"', 'null'])
def test_a_json_reply_must_be_an_object_or_an_array(reply):
    with pytest.raises(ValueError):
        json_reply(reply)


# ---------------------------------------------------------------------------
# A question that carries tools
# ---------------------------------------------------------------------------


class _NoHostInstance:
    """An instance whose host was never built: building it would query the tool nodes."""

    def __init__(self) -> None:
        self._agent_host = None
        self.instance = _Lane()
        self.settings: Dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f'the refused run touched {name}')


def test_a_question_with_tools_is_refused_before_anything_runs():
    ran: List[bool] = []
    question = Question(tools=[Tool(name='weather.get')])
    question.addQuestion('What is the weather?')
    ii = _NoHostInstance()

    payload = _driver(lambda d, c, q: ran.append(True) or ('x', None)).run_agent(ii, question)

    assert ran == []
    answer = ii.instance.written[0]
    assert answer.error.code == 'invalid_request'
    assert 'does not take tools in the question' in answer.error.message
    assert answer.items() == [] and answer.stopReason is None
    assert payload['meta']['stop_reason'] == 'error'
    assert ii.instance.sse[-1][1]['stop_reason'] == 'error'


def test_a_sub_agent_refusal_writes_nothing():
    question = Question(tools=[Tool(name='weather.get')])
    ii = _NoHostInstance()

    payload = _driver(lambda d, c, q: ('x', None)).run_agent(ii, question, emit_answers_lane=False)

    assert ii.instance.written == [] and ii.instance.sse == []
    assert payload['stack'][0]['name'] == 'invalid_request'


# ---------------------------------------------------------------------------
# The stop reason, and failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('trace', 'stop'),
    [
        (None, 'end_turn'),
        ({'stop_reason': 'done'}, 'end_turn'),
        ({'stop_reason': 'empty_plan'}, 'end_turn'),
        ({'stop_reason': 'max_waves'}, 'max_tokens'),
        ({'stop_reason': 'max_iterations'}, 'max_tokens'),
        ({'stop_reason': 'something new'}, 'end_turn'),
    ],
)
def test_the_stop_reason_is_mapped_once(trace, stop):
    ii = _IInstance(_Tools())

    _driver(lambda d, c, q: ('answer', trace)).run_agent(ii, _question())

    assert ii.instance.written[0].stopReason == stop


def test_a_run_whose_trace_says_error_is_a_failure_with_no_content():
    """A driver that ends its run on a failure and answers anyway: the failure stands."""
    ii = _IInstance(_Tools())
    trace = {'stop_reason': 'error', 'error': 'RuntimeError: rate limited'}

    payload = _driver(lambda d, c, q: ('Best effort answer.', trace)).run_agent(ii, _question())

    answer = ii.instance.written[0]
    # The driver's text may be the provider's words: it stays in the payload, never in error.message
    assert answer.error.code == 'provider_error' and answer.error.message == 'the agent run failed'
    assert answer.items() == [] and answer.stopReason is None
    # A parent agent still reads what the run produced
    assert payload['content'] == 'Best effort answer.'


def test_a_run_that_raises_is_a_failure_named_by_its_type_alone():
    def boom(_d, _c, _q):
        raise RuntimeError('provider said no')

    ii = _IInstance(_Tools())
    _driver(boom).run_agent(ii, _question())

    answer = ii.instance.written[0]
    assert answer.error.code == 'provider_error'
    assert answer.error.message == 'the agent run failed (RuntimeError)'
    assert answer.items() == []


def test_a_failure_our_code_explains_keeps_its_code_and_its_sentence():
    from ai.common.util import ExplainedError

    said = "The model node refused the key. Set it in the node's settings."

    def refused(_d, _c, _q):
        raise ExplainedError(said, code='invalid_request')

    ii = _IInstance(_Tools())
    payload = _driver(refused).run_agent(ii, _question())

    error = ii.instance.written[0].error
    assert (error.code, error.message) == ('invalid_request', said)
    # A driver that raises with no trace of its own: the payload holds the error entry alone, as before
    assert payload['content'] == said
    assert [entry['kind'] for entry in payload['stack']] == ['RocketRide.agent.error.v1']
    assert payload['stack'][0]['payload'] == {'type': 'ExplainedError', 'message': said}


def test_a_run_that_fails_after_gathered_work_answers_with_its_sentence_and_keeps_its_trace():
    """A driver raises ``AgentRunError``: the caller's error is its sentence, the payload keeps the work and the cause."""
    from ai.common.agent import AgentRunError

    said = 'Planning the next step failed. The agent run failed.'
    cause = 'RuntimeError: rate limit reached for org-*** on gpt-4o'

    def fails_after_a_call(driver: AgentBase, context: AgentContext, _q: Any) -> Tuple[str, Any]:
        gathered = driver.call_tool(context, 'db_1.query', {'sql': 'select 1'})
        trace = {'waves': [{'results': [gathered]}], 'stop_reason': 'error', 'error': cause}
        raise AgentRunError(said, trace, code='invalid_request')

    ii = _IInstance(_Tools((PLAIN_TOOL,), results=[{'rows': 1}]))
    payload = _driver(fails_after_a_call).run_agent(ii, _question())

    answer = ii.instance.written[0]
    assert (answer.error.code, answer.error.message) == ('invalid_request', said)
    assert answer.items() == [] and answer.stopReason is None
    # The cause is in the trace, never in the caller's error
    assert 'rate limit' not in answer.error.message
    assert payload['content'] == said
    assert payload['meta']['stop_reason'] == 'error' and payload['meta']['tool_calls'] == 1
    kinds = [(entry['kind'], entry['name']) for entry in payload['stack']]
    assert kinds == [('RocketRide.agent.error.v1', 'exception'), ('RocketRide.agent.raw.v1', 'framework.output')]
    assert payload['stack'][1]['payload'] == {
        'waves': [{'results': [{'rows': 1}]}],
        'stop_reason': 'error',
        'error': cause,
    }


def test_the_tool_call_guard_is_a_failure_with_no_content():
    ii = _IInstance(_Tools(), require_tool_call=True)

    _driver(lambda d, c, q: ('narrated', None)).run_agent(ii, _question())

    answer = ii.instance.written[0]
    assert answer.error is not None and 'require_tool_call' in answer.error.message
    assert answer.items() == []


# ---------------------------------------------------------------------------
# The question's own media
# ---------------------------------------------------------------------------


def test_the_questions_files_are_named_by_path_for_the_tools():
    seen: List[Question] = []
    question = _question('What is in this picture?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/cat.png')))
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', url='https://only/a/link.png')))

    _driver(_record_question(seen)).run_agent(_IInstance(_Tools((PLAIN_TOOL,))), question)

    assert seen[0].context == [
        'Files given with this question. A tool that takes a file takes its path:\n- image (image/png): .tmp/cat.png'
    ]
    assert question.context == []


def test_every_prompt_to_the_model_passes_through_the_question_media_hook():
    """A driver's hook (``attach_question_media``) sees each prompt with the run's question media, and the model is sent what it returns."""
    from types import SimpleNamespace

    hooked: List[Tuple[Any, List[Any]]] = []
    sent: List[Any] = []

    class _Hooked(AgentBase):
        FRAMEWORK = 'stub'

        def attach_question_media(self, context, prompt):
            hooked.append((prompt, context.question_media.take()))
            return prompt

        def _run(self, *, context, question):
            return self.call_llm(context, 'hello'), None

    class _LLM:
        def invoke(self, param):
            sent.append(param.question)
            return SimpleNamespace(getText=lambda: 'hi there')

    question = _question()
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/q.png')))
    ii = _IInstance(_Tools((PLAIN_TOOL,)))
    ii._agent_host.llm = _LLM()

    _Hooked.__new__(_Hooked).run_agent(ii, question)

    assert len(hooked) == 1 and [item.value.path for item in hooked[0][1]] == ['.tmp/q.png']
    assert sent == [hooked[0][0]]
    assert ii.instance.written[0].getText() == 'hi there'
