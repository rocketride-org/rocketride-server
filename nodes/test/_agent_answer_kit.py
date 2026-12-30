# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The answer contract every agent driver meets.

Every agent type returns the same Answer an LLM node does, built once by the shared base
(``AgentBase.run_agent``) from the model's final reply. ``AgentAnswerContract`` holds the cases;
each driver's ``test_structured_answer.py`` subclasses it and says only how its framework's model
calls a tool and gives a final answer, so the same cases run against all five drivers:

- an item in the model's final list is in the answer at that place, with its path and a fresh link;
- a file generated and not listed is absent from the answer and still in ``.tmp`` (nothing deleted);
- two files come out in the list's order, not the order they were generated;
- an entry naming a file this run did not generate is dropped;
- a final reply that is not a list is one text item;
- a JSON question is answered with one json item;
- a question that carries tools is refused before the model or a tool is called;
- the stop reason is mapped: finished ``end_turn``, the step limit ``max_tokens``, a failure ``error``.

The model is scripted (a fake ``call_llm``), and the one tool is a fake image generator whose
descriptor declares a media output, as a media node's tool does. Nothing here imports the engine
at module level, so the driver modules decide what they need and skip when it is missing.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

import pytest

#: The fake media tool, namespaced as the host names a tool node's tools.
MEDIA_TOOL = 'images_1.generate'

#: Its descriptor: the output schema declares a media value (``mimeType``), which is what makes it a media tool.
MEDIA_DESCRIPTOR: Dict[str, Any] = {
    'name': MEDIA_TOOL,
    'description': 'Generate an image from a description. Returns the image as a stored file.',
    'inputSchema': {
        'type': 'object',
        'required': ['prompt'],
        'properties': {'prompt': {'type': 'string', 'description': 'What to draw'}},
    },
    'outputSchema': {
        'type': 'object',
        'properties': {
            'answer': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'type': {'type': 'string'},
                        'value': {
                            'type': 'object',
                            'properties': {'mimeType': {'type': 'string'}, 'path': {'type': 'string'}},
                        },
                    },
                },
            }
        },
    },
}

#: Seconds the base asks a listed file's link to live.
LINK_SECONDS = 3600

#: A path this run never generated.
FORGED = '.tmp/forged.png'


def made(n: int) -> str:
    """The client path of the n-th image the fake tool generates (1-based)."""
    return f'.tmp/gen{n}.png'


def text(value: str) -> Dict[str, Any]:
    """A text entry of the final list, as the instruction shows it."""
    return {'type': 'text', 'text': value}


def image(path: str) -> Dict[str, Any]:
    """An image entry of the final list, naming a file by its path."""
    return {'type': 'image', 'path': path}


def items_json(*entries: Dict[str, Any]) -> str:
    """The final list, as the model writes it."""
    return json.dumps(list(entries))


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class MediaTools:
    """The host tools channel: one image generator. Each call writes a new file under the caller's .tmp."""

    def __init__(self) -> None:
        self.list: List[Dict[str, Any]] = [dict(MEDIA_DESCRIPTOR)]
        self.invocations: List[Any] = []
        self.made: List[str] = []

    def get(self, tool_name: str) -> Dict[str, Any]:
        """The descriptor of a tool, as the host's catalog lookup returns it."""
        for descriptor in self.list:
            if descriptor['name'] == tool_name:
                return descriptor
        raise ValueError(f'Tool {tool_name} not found')

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Generate one image: the answer a media node's tool returns, its item stored and given by path."""
        self.invocations.append((tool_name, args))
        path = made(len(self.made) + 1)
        self.made.append(path)
        return {
            'answer': [{'type': 'image', 'value': {'mimeType': 'image/png', 'path': path}}],
            'expectJson': False,
            'stopReason': 'end_turn',
        }


class CancelledDuringTheTool(MediaTools):
    """
    The image generator on a request the person stops while it generates.

    Its first call marks the request cancelled, as the engine does, and fails as a node's failure reaches
    an agent across the engine's invoke: a plain ``Exception`` with the node's words, nothing that says
    it was a cancel. An ``Invoker`` built with it gives it the request's lane (``lane``).
    """

    def __init__(self) -> None:
        super().__init__()
        self.lane: Any = None

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Cancel the request and fail; a call after the cancel is recorded too, and is a test's failure."""
        self.invocations.append((tool_name, args))
        self.lane.cancelled = True
        raise Exception('the request was cancelled')


class TmpFiles:
    """The invoker's files door (``self.files``): its ``.tmp`` folder makes links, and records any delete."""

    def __init__(self) -> None:
        self.links: List[Any] = []
        self.deleted: List[str] = []

    @property
    def tmp(self) -> 'TmpFiles':
        """The .tmp door: the same fake."""
        return self

    def at(self, scope: str) -> 'TmpFiles':
        """Another scope's door: the same fake."""
        return self

    def get_url(self, path: str, expires_in: Optional[int] = None, download_name: Optional[str] = None) -> str:
        """A link to a file inside .tmp."""
        self.links.append((path, expires_in))
        return f'https://files.test/{path}?ttl={expires_in}'

    def delete(self, path: str) -> None:
        """Delete a file: an agent must never call this for a file it did not list."""
        self.deleted.append(path)


class Memory:
    """The memory node, for the driver that needs one (agent_rocketride)."""

    def __init__(self) -> None:
        self.store: Dict[str, Any] = {}

    def put(self, key: str, value: Any) -> Dict[str, Any]:
        """Store a value."""
        self.store[key] = value
        return {'ok': True}

    def get(self, key: str) -> Dict[str, Any]:
        """Read a value."""
        return {'ok': key in self.store, 'value': self.store.get(key)}

    def list(self) -> Dict[str, Any]:
        """The stored keys."""
        return {'keys': list(self.store)}

    def clear(self, key: Optional[str] = None) -> Dict[str, Any]:
        """Clear one key, or all."""
        if key is None:
            self.store.clear()
        else:
            self.store.pop(key, None)
        return {'ok': True}


class Settings(dict):
    """A call's settings: read with ``get`` (the base) or as attributes (CrewAI's persona); a missing one is ''."""

    def __getattr__(self, name: str) -> Any:
        """A setting by attribute, '' when unset; a private or special name is not a setting."""
        if name.startswith('_'):
            raise AttributeError(name)
        return self.get(name, '')


class Lane:
    """Stands in for ``iInstance.instance``: the answers lane, the status stream, the request's cancel flag, no controller nodes."""

    def __init__(self) -> None:
        self.pipeId = 7
        self.written: List[Any] = []
        self.sse: List[Any] = []
        self.cancelled = False

    def isRequestCancelled(self) -> bool:
        """Whether the caller cancelled the request (the engine's flag)."""
        return self.cancelled

    def writeAnswers(self, answer: Any) -> None:
        """Record an answer written to the answers lane."""
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        """Record a status event."""
        self.sse.append((type, kwargs))

    def getControllerNodeIds(self, channel: str) -> List[str]:
        """No sub-agents on any channel."""
        return []


class Invoker:
    """A node instance whose host is already built (so ``run_agent`` does no discovery), with a files door."""

    def __init__(
        self, *, memory: Optional[Memory] = None, settings: Optional[Dict[str, Any]] = None, tools: Any = None
    ) -> None:
        """
        Args:
            memory: The memory node, for a driver that needs one.
            settings: The call's settings.
            tools: The host's tools channel (``list``, ``get``, ``invoke``); None is the fake image generator.
        """
        self.tools = tools if tools is not None else MediaTools()
        self.memory = memory
        self._agent_host = type('Host', (), {})()
        self._agent_host.llm = object()
        self._agent_host.tools = self.tools
        self._agent_host.memory = memory
        self.instance = Lane()
        if isinstance(self.tools, CancelledDuringTheTool):
            # The tool cancels the request it is called on: this one
            self.tools.lane = self.instance
        self.settings = Settings(settings or {})
        self.files = TmpFiles()


class NoTools:
    """A host tools channel with no tool: the run's own channel has nothing to list."""

    def __init__(self) -> None:
        self.list: List[Dict[str, Any]] = []


class ToolNodeLane(Lane):
    """
    A delegate's ``iInstance.instance``: one tool node, ``images_1``, answering the host's query and invoke.

    It answers as a media node does: the query with its one tool, named without the node's prefix (the host
    namespaces it), and an invoke with the fake image generator's answer.
    """

    def __init__(self, tools: MediaTools) -> None:
        super().__init__()
        self.tools = tools

    def getControllerNodeIds(self, channel: str) -> List[str]:
        """The image node on the ``tool`` channel; nothing on any other."""
        return ['images_1'] if channel == 'tool' else []

    def invoke(self, param: Any, component_id: str) -> None:
        """Answer the host's tool query or tool call."""
        from rocketlib.types import IInvokeTool

        if isinstance(param, IInvokeTool.Query):
            param.tools.append({**MEDIA_DESCRIPTOR, 'name': MEDIA_TOOL.split('.', 1)[1]})
        elif isinstance(param, IInvokeTool.Invoke):
            param.output = self.tools.invoke(f'{component_id}.{param.tool_name}', param.input)


class Delegate:
    """A delegate's node instance (a CrewAI crew member, a Deep Agent sub-agent) whose one tool makes images."""

    def __init__(self, tools: Optional[MediaTools] = None) -> None:
        """
        Args:
            tools: The image node it reaches; None is one of its own. Two delegates wired to one node share it.
        """
        self.tools = tools if tools is not None else MediaTools()
        self.instance = ToolNodeLane(self.tools)
        self.settings = Settings()


class DelegatingLane(Lane):
    """
    The ``iInstance.instance`` of an agent with delegates on ``channel``: each answers the describe fan-out.

    Args:
        channel: The invoke channel the delegates are wired on (``crewai``, ``deepagent``).
        delegates: Each delegate's node id and instance.
        describe: The describe answer of one delegate, from its node id and instance.
    """

    def __init__(self, channel: str, delegates: Dict[str, Delegate], describe: Any) -> None:
        super().__init__()
        self.channel = channel
        self.delegates = delegates
        self.describe = describe
        self.described: List[str] = []

    def getControllerNodeIds(self, channel: str) -> List[str]:
        """The delegates' node ids on their channel; nothing on any other."""
        return list(self.delegates) if channel == self.channel else []

    def invoke(self, param: Any, component_id: str) -> None:
        """Answer the describe fan-out for one delegate, and record that it was described."""
        self.described.append(component_id)
        param.agents.append(self.describe(component_id, self.delegates[component_id]))


def delegate_context(driver: Any, context: Any, delegate: Any, llm: Any = None) -> Any:
    """
    A delegate's context, built as the CrewAI manager builds a crew member's and the Deep Agent a sub-agent's.

    Its own tools channel, passed through the driver's ``run_tools`` (so it is offered the run's ``get_file``),
    and the run's tally, produced files and question media shared.

    Args:
        driver: The agent driver running.
        context: The run's context.
        delegate: The delegate's node instance.
        llm: The delegate's model channel, when the case asks its model.
    """
    from ai.common.agent import AgentContext
    from ai.common.agent._internal.host import AgentHostServices

    return AgentContext(
        invoker=delegate,
        llm=llm,
        tools=driver.run_tools(context, AgentHostServices.Tools(delegate)),
        memory=None,
        run_id=context.run_id,
        pipe_id=context.pipe_id,
        framework=context.framework,
        started_at=context.started_at,
        invoked_tools=context.invoked_tools,
        media=context.media,
        question_media=context.question_media,
    )


def draw_on_delegate(driver: Any, context: Any, delegate: Any) -> None:
    """
    Call the media tool on a delegate, as the CrewAI manager's crew member or a Deep Agent's sub-agent does.

    The file its tool makes is the run's: the delegate's context shares the run's files (``delegate_context``).

    Args:
        driver: The agent driver running.
        context: The run's context.
        delegate: The delegate's node instance.
    """
    driver.call_tool(delegate_context(driver, context, delegate), MEDIA_TOOL, {'prompt': 'a tiger'})


class Run:
    """One finished agent run: what the caller got, what the model was sent, what the tool did."""

    def __init__(self, payload: Dict[str, Any], prompts: List[Any], invoker: Invoker) -> None:
        self.payload = payload
        self.prompts = prompts
        self.invoker = invoker
        written = invoker.instance.written
        assert len(written) == 1, f'one answer is written, not {len(written)}'
        self.answer = written[0]

    @property
    def types(self) -> List[str]:
        """The answer's item types, in order."""
        return [item.type for item in self.answer.items()]

    @property
    def media_paths(self) -> List[str]:
        """The paths of the answer's media items, in order."""
        return [item.value.path for item in self.answer.media()]


def scripted(replies: Sequence[Any], prompts: List[Any]) -> Any:
    """
    A model that sends ``replies`` in order, the last one repeating; an exception in the list is raised.

    Args:
        replies: What the model says, call by call.
        prompts: Each prompt sent is appended here.
    """

    def ask(context: Any, prompt: Any, *args: Any, **kwargs: Any) -> Any:
        prompts.append(prompt)
        reply = replies[min(len(prompts) - 1, len(replies) - 1)]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    return ask


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------


class AgentAnswerContract:
    """
    The cases every agent driver passes. A driver's test class subclasses this and defines:

    - ``run(replies, *, question=None, settings=None, tools=None) -> Run``: run the real driver through
      ``run_agent`` on an ``Invoker`` with the model scripted to send ``replies``; ``tools`` replaces
      the image generator as the host's tools channel;
    - ``call(prompt)``: the reply in which its framework's model calls ``MEDIA_TOOL`` once;
    - ``final(answer)``: the reply in which its model gives ``answer`` (text, or JSON text) as the final answer;
    - ``again(answer)`` and ``never_mended(answer)``, only when its driver sends a refused answer back itself
      (the wave agent, through its plan check): what its model says when it is asked again;
    - ``limit_replies()``: replies that run the driver into its step limit while it still answers,
      or None when the driver has no such limit (the case is then skipped, saying why), and
      ``limit_settings()`` when the limit is a setting to lower for the case.
    """

    #: Why a driver has no step limit that still answers, for the skip message.
    NO_LIMIT = 'this framework stops at its limit with no answer, which is a failure (error)'

    # Hooks -----------------------------------------------------------------

    def run(
        self,
        replies: Sequence[Any],
        *,
        question: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        tools: Any = None,
    ) -> Run:
        """Run the driver; defined by the driver's test class."""
        raise NotImplementedError

    def call(self, prompt: str) -> Any:
        """The reply that calls the media tool; defined by the driver's test class."""
        raise NotImplementedError

    def final(self, answer: str) -> Any:
        """The reply that gives the final answer; defined by the driver's test class."""
        raise NotImplementedError

    def again(self, answer: str) -> Any:
        """
        The reply in which the model, asked again for an answer that was refused, gives ``answer``.

        The base asks through ``call_llm`` with the question, the refused reply and the reason, and none of
        the framework's own conversation, so the model answers with the answer alone: no "Final Answer:",
        no envelope. A driver that sends a refused answer back itself overrides this.
        """
        return answer

    def never_mended(self, answer: str) -> List[Any]:
        """What the model says, call after call, when it gives the same refused ``answer`` every time it is asked."""
        return [self.again(answer)]

    def limit_replies(self) -> Optional[List[Any]]:
        """Replies that reach the step limit, or None; defined by the driver's test class."""
        return None

    def limit_settings(self) -> Optional[Dict[str, Any]]:
        """The call's settings for the step-limit case (a lower limit), or None for the defaults."""
        return None

    # Helpers ---------------------------------------------------------------

    @staticmethod
    def question(prompt: str = 'Draw a tiger and tell me about it.', *, expect_json: bool = False) -> Any:
        """The caller's question."""
        from ai.common.schema import Question

        q = Question(expectJson=expect_json)
        q.addQuestion(prompt)
        return q

    # Cases -----------------------------------------------------------------

    def test_a_listed_file_is_in_the_answer_at_its_place(self) -> None:
        """Text, the image, text: the image sits between the two, with its path, type, link and the link's expiry."""
        listed = items_json(text('Here is the tiger.'), image(made(1)), text('It is orange.'))

        run = self.run([self.call('a tiger'), self.final(listed)])

        assert run.answer.error is None
        assert run.types == ['text', 'image', 'text']
        value = run.answer.items()[1].value
        assert value.path == made(1)
        assert value.mimeType == 'image/png'
        assert value.url == f'https://files.test/gen1.png?ttl={LINK_SECONDS}'
        assert value.urlExpires and value.urlExpires.endswith('Z')
        # Read as text, the two text items stand a blank line apart
        assert run.answer.getText() == 'Here is the tiger.\n\nIt is orange.'
        assert run.invoker.files.links == [('gen1.png', LINK_SECONDS)]
        # Every run is told how to answer: the instruction reached the model
        assert any('JSON array of items' in str(prompt) for prompt in run.prompts)

    def test_a_file_made_and_not_listed_is_absent_and_stays_in_tmp(self) -> None:
        """Two images generated, one listed: only that one is in the answer, and nothing is deleted."""
        run = self.run(
            [self.call('a tiger'), self.call('a lion'), self.final(items_json(text('Done.'), image(made(1))))]
        )

        assert run.invoker.tools.made == [made(1), made(2)]
        assert run.media_paths == [made(1)]
        assert run.invoker.files.deleted == []

    def test_items_follow_the_list_not_the_order_they_were_made(self) -> None:
        """Made first the tiger, then the lion; listed the lion first: the answer has the lion first."""
        run = self.run(
            [self.call('a tiger'), self.call('a lion'), self.final(items_json(image(made(2)), image(made(1))))]
        )

        assert run.media_paths == [made(2), made(1)]

    def test_a_list_naming_a_file_this_run_did_not_make_is_sent_back_with_the_reason(self) -> None:
        """An entry names a path no tool returned: the list is not the answer; the model is told why and answers again."""
        forged = items_json(text('Look:'), image(FORGED), image(made(1)))
        mended = items_json(text('Look:'), image(made(1)))

        run = self.run([self.call('a tiger'), self.final(forged), self.again(mended)])

        assert run.answer.error is None
        assert run.types == ['text', 'image']
        assert run.media_paths == [made(1)]
        # What was wrong reached the model, with the files it may list
        assert any(
            'entry 1 names a file no tool of this run returned' in str(prompt)
            and f'The files the tools of this run returned: {made(1)}' in str(prompt)
            for prompt in run.prompts
        )

    def test_a_list_that_is_not_clean_json_is_never_shown_as_text(self) -> None:
        """The comma between two entries is missing: the person does not get the JSON as written; the model mends it."""
        broken = items_json(text('Here.'), image(made(1))).replace('}, {', '} {')

        run = self.run(
            [self.call('a tiger'), self.final(broken), self.again(items_json(text('Here.'), image(made(1))))]
        )

        assert run.answer.error is None
        assert run.types == ['text', 'image']
        assert run.answer.getText() == 'Here.'
        assert any('is not valid JSON' in str(prompt) for prompt in run.prompts)

    def test_a_list_that_is_never_mended_is_a_failure_and_never_an_empty_answer(self) -> None:
        """Every entry names a file no tool made, however often the model is asked: an error that says so."""
        forged = items_json(image(FORGED))

        run = self.run([self.call('a tiger'), self.final(forged), *self.never_mended(forged)])

        assert run.answer.error is not None
        assert run.answer.error.code == 'provider_error'
        assert 'names a file no tool of this run returned' in run.answer.error.message
        assert run.answer.items() == []
        assert run.answer.stopReason is None
        assert run.payload['meta']['stop_reason'] == 'error'

    def test_a_reply_that_is_not_a_list_is_one_text_item(self) -> None:
        """Plain text is an answer: one text item, as written, and the model is asked nothing more for it."""
        listed = self.run([self.call('a tiger'), self.final(items_json(text('I drew a tiger for you.')))])

        run = self.run([self.call('a tiger'), self.final('I drew a tiger for you.')])

        assert run.types == ['text']
        assert run.answer.getText() == 'I drew a tiger for you.'
        assert run.answer.stopReason == 'end_turn'
        # As many model calls as the same answer written as a list takes
        assert len(run.prompts) == len(listed.prompts)

    def test_a_list_is_its_items_with_no_file_tool_wired(self) -> None:
        """No tool that makes files, and the model answers with two text items: two items, not the JSON as written."""
        run = self.run([self.final(items_json(text('Step one.'), text('Step two.')))], tools=NoTools())

        assert run.answer.error is None
        assert run.types == ['text', 'text']
        assert run.answer.getText() == 'Step one.\n\nStep two.'
        # The run was told how to answer although nothing it has makes a file
        assert any('JSON array of items' in str(prompt) for prompt in run.prompts)

    def test_a_json_question_is_answered_with_a_json_item(self) -> None:
        """expectJson: the reply's JSON value is one json item."""
        run = self.run(
            [self.final('{"animal": "tiger", "legs": 4}')],
            question=self.question('Describe a tiger as JSON.', expect_json=True),
        )

        assert run.answer.error is None
        assert run.types == ['json']
        assert run.answer.getJson() == {'animal': 'tiger', 'legs': 4}
        assert run.answer.expectJson is True

    def test_a_question_with_tools_is_refused(self) -> None:
        """An agent calls the tools wired to it: a question that brings its own is refused before anything runs."""
        from ai.common.schema import Tool

        question = self.question()
        question.tools = [Tool(name='weather.get', description='The weather.')]

        run = self.run([self.final('never sent')], question=question)

        assert run.answer.error is not None
        assert run.answer.error.code == 'invalid_request'
        assert 'tools' in run.answer.error.message
        assert run.answer.items() == []
        assert run.prompts == []
        assert run.invoker.tools.invocations == []
        assert run.payload['meta']['stop_reason'] == 'error'

    def test_a_finished_run_stops_with_end_turn(self) -> None:
        """Finished maps to end_turn."""
        run = self.run([self.call('a tiger'), self.final(items_json(image(made(1))))])

        assert run.answer.stopReason == 'end_turn'
        assert run.media_paths == [made(1)]

    def test_a_failure_is_an_error_with_no_content(self) -> None:
        """The model fails: the Answer has error set and no items, and no stop reason."""
        run = self.run([RuntimeError('the model is down')])

        assert run.answer.error is not None
        assert run.answer.error.code == 'provider_error'
        assert run.answer.items() == []
        assert run.answer.stopReason is None
        assert run.payload['meta']['stop_reason'] == 'error'

    def test_a_request_cancelled_during_a_tool_ends_the_run(self) -> None:
        """
        The person stops the request while the media tool generates: the run ends there.

        The driver takes the tool's failure for an observation, and its model, asked what next, calls the
        tool again and then answers. None of that happens to the person's request: the tool is not invoked
        a second time, no answer is written, and ``run_agent`` raises the cancel, which the engine fails
        as the cancelled request it is.
        """
        from ai.common.agent import AgentCancelled

        tools = CancelledDuringTheTool()

        with pytest.raises(AgentCancelled):
            self.run([self.call('a tiger'), self.call('a tiger again'), self.final('I drew it.')], tools=tools)

        assert len(tools.invocations) == 1
        assert tools.lane.written == []

    def test_the_step_limit_stops_with_max_tokens(self) -> None:
        """A run that reaches its step limit and still answers maps to max_tokens."""
        replies = self.limit_replies()
        if replies is None:
            pytest.skip(self.NO_LIMIT)

        run = self.run(replies, settings=self.limit_settings())

        assert run.answer.error is None
        assert run.answer.stopReason == 'max_tokens'
