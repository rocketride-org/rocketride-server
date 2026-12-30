# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The question's files reach the agent's model when it needs them, not only on the run's first request.

Three ways a model lost a picture it was given:

* its first reply was empty or unusable, the agent asked again, and the second request had no picture;
* the chat was too long for the model, the driver shortened it and tried again, and the retry had none;
* a specialist that took over (a CrewAI crew member, a Deep Agent sub-agent) was never sent it.

The base sends the question's image, audio and video items with the run's first request, as before.
Two things are added, for every agent type:

* a file counts as sent only when the request that carried it came back: a request that failed gives
  the question's files back for the next one, once (the retry after a chat that was too long);
* the agent offers its model a tool of its own, ``get_file(path)``, which puts a file of the run on
  the asking agent's next request: the question's own files and those the run's tools produced, by
  the exact path they were given under, and nothing else.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_question_files.py -v
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent._internal.answer import ANSWER_FORMAT
from ai.common.schema import Answer, AnswerError, ImageItem, MediaValue, Question, UserMessage, is_media_item

#: The question's picture, and a second one.
CAT = '.tmp/cat.png'
DOG = '.tmp/dog.png'

#: The name of the agent's own tool.
GET_FILE = 'get_file'

# ---------------------------------------------------------------------------
# Stand-ins
# ---------------------------------------------------------------------------


def _image(path: str) -> ImageItem:
    return ImageItem(value=MediaValue(mimeType='image/png', path=path))


class _Model:
    """
    The model channel: each request is recorded with the media it carried, and answered from a script.

    A script entry is the reply's text, an exception to raise (the request failed), or an ``AnswerError``
    (the model node explained the failure as the Answer's error). The last entry repeats.
    """

    def __init__(self, *script: Any) -> None:
        self._script = list(script) or ['ok']
        self.carried: List[List[str]] = []

    def invoke(self, ask: Any) -> Answer:
        self.carried.append([item.value.path for item in ask.question.items if is_media_item(item)])
        reply = self._script[min(len(self.carried) - 1, len(self._script) - 1)]
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, AnswerError):
            return Answer(error=reply)
        answer = Answer()
        answer.setAnswer(reply)
        return answer


class _Tools:
    """A host tools channel. A name it does not know is answered as a node would refuse it: in words."""

    def __init__(self, descriptors: Tuple[Dict[str, Any], ...] = (), results: Optional[Dict[str, Any]] = None) -> None:
        self.list = [dict(descriptor) for descriptor in descriptors]
        self._results = dict(results or {})
        self.invoked: List[str] = []

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        self.invoked.append(tool_name)
        return self._results.get(tool_name, {'error': f'no tool named {tool_name}'})


class _Lane:
    def __init__(self) -> None:
        self.pipeId = 9
        self.written: List[Any] = []

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        pass


class _Instance:
    def __init__(self, model: _Model, tools: _Tools, **settings: Any) -> None:
        self._agent_host = type('Host', (), {'llm': model, 'tools': tools, 'memory': None})()
        self.instance = _Lane()
        self.settings: Dict[str, Any] = dict(settings)


RunImpl = Callable[[AgentBase, AgentContext, Question], Tuple[str, Any]]


def _driver(run: RunImpl) -> AgentBase:
    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return run(self, context, question)

    return _Driver.__new__(_Driver)


def _question(*paths: str) -> Question:
    question = Question()
    question.addQuestion('What is in the picture?')
    for path in paths:
        question.addItem(_image(path))
    return question


def _run(
    run: RunImpl, model: _Model, *, tools: Optional[_Tools] = None, question: Optional[Question] = None
) -> _Instance:
    instance = _Instance(model, tools if tools is not None else _Tools())
    _driver(run).run_agent(instance, question if question is not None else _question(CAT))
    return instance


def _ask_again_on_failure(times: int) -> RunImpl:
    """A driver that sends a prompt, and on a failed request shortens the chat and sends again, ``times`` in all."""

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        reply = ''
        for attempt in range(times):
            try:
                reply = driver.call_llm(context, f'The chat, attempt {attempt}.')
                break
            except Exception:
                continue
        # One more request once it answered: a later step of the same run
        driver.call_llm(context, 'The next step.')
        return reply or 'no reply', {'stop_reason': 'done'}

    return run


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

#: A tool that makes no file.
PLAIN_TOOL = {'name': 'search_1.search', 'description': 'Search.', 'inputSchema': {'type': 'object'}}


# ---------------------------------------------------------------------------
# A file counts as sent when its request came back (the retry after a failed request)
# ---------------------------------------------------------------------------


def test_a_request_that_failed_gives_the_questions_files_to_the_next_one():
    """The chat is too long, the driver shortens it and sends again: the retry carries the picture too."""
    model = _Model(RuntimeError('the chat is longer than the model takes'), 'A cat.', 'ok')

    _run(_ask_again_on_failure(2), model)

    assert model.carried == [[CAT], [CAT], []]


def test_the_files_are_given_back_once():
    """A second failure does not send them a third time: a request that keeps failing is not fed the files for ever."""
    model = _Model(RuntimeError('too long'), RuntimeError('still too long'), 'A cat.', 'ok')

    _run(_ask_again_on_failure(3), model)

    assert model.carried == [[CAT], [CAT], [], []]


def test_a_request_the_model_node_refused_as_the_callers_to_fix_does_not_get_the_files_again():
    """The node refused the request for what it carried (a file too large): sent again, it is refused again."""
    refused = AnswerError(code='invalid_request', message='the image is larger than this model takes')
    model = _Model(refused, 'I cannot see it.', 'ok')

    _run(_ask_again_on_failure(2), model)

    assert model.carried == [[CAT], [], []]


def test_a_request_that_came_back_sends_the_files_once_as_before():
    model = _Model('A cat.', 'ok')

    _run(_ask_again_on_failure(2), model)

    assert model.carried == [[CAT], []]


# ---------------------------------------------------------------------------
# get_file: the model asks for a file of the run
# ---------------------------------------------------------------------------


def _reply_then_fetch(path: str, results: List[Any]) -> RunImpl:
    """A run whose first reply is unusable: it asks its tool for the file, then asks the model again."""

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'What is in the picture?')
        results.append(driver.call_tool(context, GET_FILE, {'path': path}))
        return driver.call_llm(context, 'Look at it again.'), {'stop_reason': 'done'}

    return run


def test_a_model_whose_first_reply_was_unusable_gets_the_picture_again_by_asking_for_it():
    """The first request came back (empty), so nothing is given back by itself: the model calls ``get_file``."""
    model = _Model('', 'A cat.')
    results: List[Any] = []

    _run(_reply_then_fetch(CAT, results), model)

    assert model.carried == [[CAT], [CAT]]
    assert results and results[0].get('sent') is True


def test_the_tool_is_offered_to_the_model_when_the_question_has_a_file_and_not_otherwise():
    listed: List[List[str]] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        listed.append([tool['name'] for tool in context.tools.list])
        return 'done', {'stop_reason': 'done'}

    _run(run, _Model(), tools=_Tools((PLAIN_TOOL,)), question=_question(CAT))
    _run(run, _Model(), tools=_Tools((PLAIN_TOOL,)), question=_question())
    _run(run, _Model(), tools=_Tools((MEDIA_TOOL,)), question=_question())

    # After the host's own tools; absent for a run with no file to fetch; there once a tool can make one
    assert listed == [
        ['search_1.search', GET_FILE],
        ['search_1.search'],
        ['images_1.generate', GET_FILE],
    ]


def test_get_file_is_not_a_tool_that_makes_files():
    """Its descriptor declares no media value: a channel that offers it and nothing else makes no files."""
    from ai.common.agent._internal.answer import makes_files
    from ai.common.agent._internal.host import FILE_TOOL_DESCRIPTOR, RunTools

    offering = RunTools(_Tools((PLAIN_TOOL,)), True)

    assert [tool['name'] for tool in offering.list] == ['search_1.search', GET_FILE]
    assert makes_files(offering) is False
    assert 'mimeType' not in str(FILE_TOOL_DESCRIPTOR['outputSchema'])


def test_get_file_changes_nothing_about_how_the_run_answers():
    """
    A question file and no media tool: the run is told how to answer as every run is, and its text is the answer.

    Every run gets the same Answer Format instruction, whatever tools it has. ``get_file`` makes no file,
    and its descriptor declares no media value, so offering it adds nothing to that and takes nothing away.
    """
    seen: List[Question] = []

    def run(driver: AgentBase, context: AgentContext, question: Question) -> Tuple[str, Any]:
        seen.append(question)
        return 'A cat.', {'stop_reason': 'done'}

    instance = _run(run, _Model(), tools=_Tools((PLAIN_TOOL,)), question=_question(CAT))
    plain = _run(run, _Model(), tools=_Tools((PLAIN_TOOL,)), question=_question())

    with_file, without = seen
    assert [(i.subtitle, i.instructions) for i in with_file.instructions] == [('Answer Format', ANSWER_FORMAT)]
    assert with_file.instructions == without.instructions
    for answered in (instance, plain):
        assert [item.type for item in answered.instance.written[0].items()] == ['text']


def test_get_file_reaches_no_node_and_is_not_a_tool_call_the_guard_counts():
    """It is the agent's own: the host's tools channel never sees it, and it is not the run grounding itself."""
    tools = _Tools((PLAIN_TOOL,))
    instance = _Instance(_Model('', 'A cat.'), tools, require_tool_call=True)
    results: List[Any] = []

    payload = _driver(_reply_then_fetch(CAT, results)).run_agent(instance, _question(CAT))

    assert tools.invoked == []
    # No tool of the pipeline was called, so the guard refuses the answer as it would without get_file
    assert payload['meta']['tool_calls'] == 0
    assert instance.instance.written[0].error is not None


def test_a_file_a_tool_of_the_run_produced_is_reachable_by_its_exact_path():
    made = {'type': 'image', 'value': {'mimeType': 'image/png', 'path': DOG, 'url': 'https://files.test/dog'}}
    model = _Model('ok')
    results: List[Any] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'Draw a dog.')
        driver.call_tool(context, 'images_1.generate', {'prompt': 'a dog'})
        results.append(driver.call_tool(context, GET_FILE, {'path': DOG}))
        return driver.call_llm(context, 'Is it a dog?'), {'stop_reason': 'done'}

    _run(run, model, tools=_Tools((MEDIA_TOOL,), {'images_1.generate': made}), question=_question())

    assert model.carried == [[], [DOG]]
    assert results[0]['sent'] is True


def test_nothing_else_is_reachable_and_the_refusal_names_only_the_runs_own_files():
    """
    Another path under ``.tmp``, a server path, the file's link, a near miss: each is refused in words.

    The words list the files that can be asked for and nothing else: not the path that was asked,
    which can be anything the model wrote.
    """
    made = {'type': 'image', 'value': {'mimeType': 'image/png', 'path': DOG, 'url': 'https://files.test/dog'}}
    model = _Model('ok')
    refusals: List[Dict[str, Any]] = []
    asked = ['.tmp/other.png', 'C:/server/store/secret.png', 'https://files.test/dog', 'dog.png', '', None, 7]

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_tool(context, 'images_1.generate', {'prompt': 'a dog'})
        for path in asked:
            refusals.append(driver.call_tool(context, GET_FILE, {'path': path}))
        refusals.append(driver.call_tool(context, GET_FILE, 'not even arguments'))
        return driver.call_llm(context, 'Next.'), {'stop_reason': 'done'}

    _run(run, model, tools=_Tools((MEDIA_TOOL,), {'images_1.generate': made}), question=_question(CAT))

    assert len(refusals) == len(asked) + 1
    for refusal in refusals:
        assert refusal['sent'] is False
        assert CAT in refusal['note'] and DOG in refusal['note']
        assert 'other.png' not in refusal['note'] and 'secret' not in refusal['note']
        assert 'https://' not in refusal['note'] and 'C:/' not in refusal['note']
    # Nothing was queued: the next request carries the question's own picture alone
    assert model.carried == [[CAT]]


# ---------------------------------------------------------------------------
# The three bounds on a model that asks in a loop
# ---------------------------------------------------------------------------


def test_a_file_already_waiting_is_not_queued_twice():
    model = _Model('', 'A cat.')
    results: List[Any] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        for _ in range(3):
            results.append(driver.call_tool(context, GET_FILE, {'path': CAT}))
        return driver.call_llm(context, 'Again.'), {'stop_reason': 'done'}

    _run(run, model)

    assert [result['sent'] for result in results] == [True, False, False]
    assert 'already going' in results[1]['note']
    assert model.carried == [[CAT], [CAT]]


def test_one_request_carries_no_more_asked_for_files_than_its_limit():
    import ai.common.agent._internal.host as host

    paths = [f'.tmp/pic{n}.png' for n in range(host.FILES_PER_REQUEST + 2)]
    model = _Model('', 'ok')
    results: List[Any] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        for path in paths:
            results.append(driver.call_tool(context, GET_FILE, {'path': path}))
        return driver.call_llm(context, 'Again.'), {'stop_reason': 'done'}

    _run(run, model, question=_question(*paths))

    assert [result['sent'] for result in results] == [True] * host.FILES_PER_REQUEST + [False, False]
    assert model.carried[1] == paths[: host.FILES_PER_REQUEST]


def test_one_file_is_sent_again_only_so_often_in_a_run():
    import ai.common.agent._internal.host as host

    model = _Model('')
    results: List[Any] = []
    rounds = host.FILE_SENDS_PER_RUN + 2

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        for _ in range(rounds):
            results.append(driver.call_tool(context, GET_FILE, {'path': CAT}))
            driver.call_llm(context, 'Again.')
        return 'I give up.', {'stop_reason': 'done'}

    _run(run, model)

    assert [result['sent'] for result in results] == [True] * host.FILE_SENDS_PER_RUN + [False, False]
    assert f'{host.FILE_SENDS_PER_RUN} times' in results[-1]['note']
    # The first request, then one per granted send, then requests with no picture
    assert model.carried == [[CAT]] + [[CAT]] * host.FILE_SENDS_PER_RUN + [[], []]


# ---------------------------------------------------------------------------
# A specialist that takes over
# ---------------------------------------------------------------------------


def _delegate_of(driver: AgentBase, context: AgentContext, model: _Model, tools: _Tools) -> AgentContext:
    """A delegate's context, as the CrewAI manager and the Deep Agent build one: the run's files shared."""
    return AgentContext(
        invoker=None,
        llm=model,
        tools=driver.run_tools(context, tools),
        memory=None,
        run_id=context.run_id,
        pipe_id=context.pipe_id,
        framework=context.framework,
        started_at=context.started_at,
        invoked_tools=context.invoked_tools,
        media=context.media,
        question_media=context.question_media,
    )


def test_a_specialist_that_was_never_sent_the_picture_gets_it_by_asking():
    """The manager's first request took the picture. Its specialist asks for it, and its own next request carries it."""
    manager_model = _Model('Hand it to the vet.', 'ok')
    vet_model = _Model('I see no picture.', 'A cat with a limp.')
    offered: List[List[str]] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'Who should look at this?')
        vet = _delegate_of(driver, context, vet_model, _Tools((PLAIN_TOOL,)))
        offered.append([tool['name'] for tool in vet.tools.list])

        driver.call_llm(vet, 'Look at the picture.')
        driver.call_tool(vet, GET_FILE, {'path': CAT})
        # The manager asks its own model meanwhile: the file is the vet's to get, not the manager's
        driver.call_llm(context, 'Anything else?')
        return driver.call_llm(vet, 'Look at the picture.'), {'stop_reason': 'done'}

    _run(run, manager_model)

    assert offered == [['search_1.search', GET_FILE]]
    assert vet_model.carried == [[], [CAT]]
    assert manager_model.carried == [[CAT], []]


def test_a_delegate_of_a_run_with_no_file_is_offered_no_tool():
    offered: List[List[str]] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        delegate = _delegate_of(driver, context, _Model(), _Tools((PLAIN_TOOL,)))
        offered.append([tool['name'] for tool in delegate.tools.list])
        return 'done', {'stop_reason': 'done'}

    _run(run, _Model(), tools=_Tools((PLAIN_TOOL,)), question=_question())

    assert offered == [['search_1.search']]


def _with_a_delegate(delegate_tools: _Tools, run: RunImpl) -> AgentBase:
    """A driver that names one delegate's tools as the run's (the CrewAI manager's and the Deep Agent's hook)."""

    class _Driver(AgentBase):
        FRAMEWORK = 'stub'

        def answer_tools(self, context: AgentContext) -> Any:
            yield from super().answer_tools(context)
            yield delegate_tools

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return run(self, context, question)

    return _Driver.__new__(_Driver)


def test_a_delegates_file_tool_makes_get_file_offered_to_the_run_and_to_its_other_delegates():
    """
    No file in the question, no file tool on the run itself: one delegate's tool makes files.

    That file is the run's (the registry is shared), so the run's own model and a delegate with plain tools
    have to be able to ask for it. ``get_file`` is offered to all of them, before any tool list is read.
    """
    painter_tools = _Tools((MEDIA_TOOL,))
    offered: Dict[str, List[str]] = {}

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        offered['run'] = [tool['name'] for tool in context.tools.list]
        painter = _delegate_of(driver, context, _Model(), painter_tools)
        writer = _delegate_of(driver, context, _Model(), _Tools((PLAIN_TOOL,)))
        offered['painter'] = [tool['name'] for tool in painter.tools.list]
        offered['writer'] = [tool['name'] for tool in writer.tools.list]
        return 'done', {'stop_reason': 'done'}

    instance = _Instance(_Model(), _Tools((PLAIN_TOOL,)))
    _with_a_delegate(painter_tools, run).run_agent(instance, _question())

    assert offered == {
        'run': ['search_1.search', GET_FILE],
        'painter': ['images_1.generate', GET_FILE],
        'writer': ['search_1.search', GET_FILE],
    }


def test_delegates_that_make_no_file_do_not_make_get_file_offered():
    offered: List[List[str]] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        offered.append([tool['name'] for tool in context.tools.list])
        return 'done', {'stop_reason': 'done'}

    instance = _Instance(_Model(), _Tools((PLAIN_TOOL,)))
    _with_a_delegate(_Tools((PLAIN_TOOL,)), run).run_agent(instance, _question())

    assert offered == [['search_1.search']]


def test_the_sends_of_a_file_are_counted_for_the_run_and_its_delegates_together():
    import ai.common.agent._internal.host as host

    results: List[Any] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        for n in range(host.FILE_SENDS_PER_RUN + 1):
            # A new specialist each time, each with a waiting list of its own
            specialist = _delegate_of(driver, context, _Model('ok'), _Tools())
            results.append(driver.call_tool(specialist, GET_FILE, {'path': CAT}))
        return 'done', {'stop_reason': 'done'}

    _run(run, _Model('ok'))

    assert [result['sent'] for result in results] == [True] * host.FILE_SENDS_PER_RUN + [False]


# ---------------------------------------------------------------------------
# An asked-for file and a request that fails; turn mode
# ---------------------------------------------------------------------------


def test_an_asked_for_file_whose_request_failed_goes_with_the_next_one():
    model = _Model('', RuntimeError('too long'), 'A cat.', 'ok')

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        driver.call_tool(context, GET_FILE, {'path': CAT})
        try:
            driver.call_llm(context, 'Again.')
        except Exception:
            pass
        driver.call_llm(context, 'Again, shorter.')
        return driver.call_llm(context, 'Next.'), {'stop_reason': 'done'}

    _run(run, model)

    assert model.carried == [[CAT], [CAT], [CAT], []]


def test_an_asked_for_file_goes_back_after_a_failed_request_only_once():
    """
    A framework that sends a failed request again and again on one context does not carry the file every time.

    CrewAI retries a failed agent on the same context. The file the model asked for goes with the first
    request, and once more after that one failed; a second failure does not bring it back. The model can
    still ask for it again, under the run's count of sends.
    """
    failed = RuntimeError('the provider failed')
    model = _Model('', failed, failed, 'I cannot see it.', 'A cat.')
    again: List[Any] = []

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, 'First.')
        driver.call_tool(context, GET_FILE, {'path': CAT})
        for _attempt in range(3):
            try:
                driver.call_llm(context, 'Again.')
                break
            except Exception:
                continue
        again.append(driver.call_tool(context, GET_FILE, {'path': CAT}))
        return driver.call_llm(context, 'Look again.'), {'stop_reason': 'done'}

    _run(run, model)

    # The first request; the asked-for file; the one retry that carries it; the retry that does not; the second ask
    assert model.carried == [[CAT], [CAT], [CAT], [], [CAT]]
    assert again[0]['sent'] is True


class _WatchedLock:
    """The waiting list's lock, watched: whether it is held now, and how often it was taken."""

    def __init__(self) -> None:
        self.held = False
        self.taken = 0

    def __enter__(self) -> '_WatchedLock':
        assert not self.held, 'the lock was taken while it was held'
        self.held = True
        self.taken += 1
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.held = False


class _WatchingSends:
    """The run's record of sends, noting for each question it is asked whether the waiting list's lock was held."""

    def __init__(self, lock: _WatchedLock, *, grants: bool = True, returns: bool = True) -> None:
        self._lock, self._grants, self._returns = lock, grants, returns
        self.asked_under_lock: List[bool] = []
        self.went_back: List[str] = []

    def may_send_again(self, path: str) -> bool:
        self.asked_under_lock.append(self._lock.held)
        return self._grants

    def may_go_back(self, path: str) -> bool:
        self.asked_under_lock.append(self._lock.held)
        if self._returns:
            self.went_back.append(path)
        return self._returns


def test_letting_a_file_in_is_one_step_under_the_waiting_lists_lock():
    """
    The duplicate check, the room check, the run's grant and the append happen under one hold of the lock.

    Seen without any thread: the lock is taken exactly once for one ``admit``, and it is held at the
    moment the run is asked for the grant, which comes after the two checks and before the append. Two
    holds, or a grant asked outside the lock, would let a second caller in between.
    """
    import ai.common.agent._internal.host as host

    waiting = host.WaitingFiles()
    lock = _WatchedLock()
    waiting._lock = lock
    sends = _WatchingSends(lock)

    assert waiting.admit(_image(CAT), sends) == ''
    assert (lock.taken, sends.asked_under_lock, lock.held) == (1, [True], False)

    # A duplicate is refused under one hold too, before the run is asked for anything
    assert waiting.admit(_image(CAT), sends) == host.WaitingFiles.WAITING
    assert (lock.taken, sends.asked_under_lock) == (2, [True])

    # Taking the files for a prompt, and putting them back after its request failed, are one hold each
    taken = waiting.take()
    assert lock.taken == 3 and [item.value.path for item in taken] == [CAT]
    waiting.put_back(taken, sends)
    assert (lock.taken, sends.asked_under_lock) == (4, [True, True])
    assert len(waiting) == 1


def test_a_failed_requests_files_go_back_only_as_far_as_the_next_request_has_room():
    """
    Four files went with a request; while it was out, the model's other tool calls asked for four more.

    The request fails. Its files do not go back on top of the four that wait: one request carries no more
    than its limit. Those that do not fit keep their one return, so nothing is used up for a file that was
    not sent again.
    """
    import ai.common.agent._internal.host as host

    limit = host.FILES_PER_REQUEST
    first = [_image(f'.tmp/first{n}.png') for n in range(limit)]
    since = [_image(f'.tmp/since{n}.png') for n in range(limit)]
    sends = host.QuestionMedia([*first, *since])
    waiting = host.WaitingFiles()

    for item in first:
        assert waiting.admit(item, sends) == ''
    out = waiting.take()
    for item in since:
        assert waiting.admit(item, sends) == ''
    waiting.put_back(out, sends)

    assert [item.value.path for item in waiting.take()] == [item.value.path for item in since]
    # None of the first four used its return: each may still go back once
    assert all(sends.may_go_back(item.value.path) for item in first)


def test_a_failed_requests_files_fill_the_room_there_is_in_the_order_asked():
    import ai.common.agent._internal.host as host

    limit = host.FILES_PER_REQUEST
    first = [_image(f'.tmp/first{n}.png') for n in range(limit)]
    since = [_image('.tmp/since.png')]
    sends = host.QuestionMedia([*first, *since])
    waiting = host.WaitingFiles()

    for item in first:
        waiting.admit(item, sends)
    out = waiting.take()
    waiting.admit(since[0], sends)
    waiting.put_back(out, sends)

    # The failed request's files first, as many as fit beside the one asked for since
    assert [item.value.path for item in waiting.take()] == [
        *(item.value.path for item in first[: limit - 1]),
        '.tmp/since.png',
    ]
    # The one left out kept its return; the ones put back used theirs
    assert sends.may_go_back(first[-1].value.path) is True
    assert not any(sends.may_go_back(item.value.path) for item in first[:-1])


def test_files_asked_for_side_by_side_never_exceed_what_one_request_carries():
    """
    A driver can call tools on one context from several threads (a wave of agent_rocketride).

    Letting a file in is one step: however the calls fall, no more files wait than one request carries,
    no file waits twice, and each call that was refused says so.
    """
    import threading

    import ai.common.agent._internal.host as host

    callers = 24
    distinct = [_image(f'.tmp/pic{n}.png') for n in range(callers // 2)]
    files = [*distinct, *distinct]
    waiting = host.WaitingFiles()
    sends = host.QuestionMedia(distinct)
    together = threading.Barrier(callers)
    answers: List[str] = []
    said = threading.Lock()

    def ask(item: ImageItem) -> None:
        together.wait()
        refused = waiting.admit(item, sends)
        with said:
            answers.append(refused)

    threads = [threading.Thread(target=ask, args=(item,)) for item in files]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    taken = [item.value.path for item in waiting.take()]
    assert len(taken) == host.FILES_PER_REQUEST
    assert len(set(taken)) == len(taken)
    assert answers.count('') == host.FILES_PER_REQUEST
    assert all(answer in ('', host.WaitingFiles.WAITING, host.WaitingFiles.FULL) for answer in answers)
    # A refused call cost the run none of its sends of that file: only the files let in were counted
    assert sum(not sends.may_send_again(item.value.path) for item in distinct) == 0


def test_a_turn_mode_prompt_carries_no_file_and_leaves_it_for_the_next_prompt():
    """No agent type sends turn-mode prompts today; one sent through the adapter is left as it is."""
    model = _Model('ok')

    def run(driver: AgentBase, context: AgentContext, _question: Question) -> Tuple[str, Any]:
        driver.call_llm(context, Question(messages=[UserMessage(content='hi')]))
        driver.call_tool(context, GET_FILE, {'path': CAT})
        driver.call_llm(context, Question(messages=[UserMessage(content='hi again')]))
        return driver.call_llm(context, 'Describe it.'), {'stop_reason': 'done'}

    _run(run, model)

    assert model.carried == [[], [], [CAT]]
