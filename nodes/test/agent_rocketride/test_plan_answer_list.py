# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A finished plan whose answer is a broken list of items goes back to the model through the planner's own retry.

The agent base refuses a final reply that holds a list of items it cannot use, and asks the model
again. The wave agent's final reply is a plan, already checked by ``normalize_plan`` and already
sent back once when it is unusable, so the list is checked there, by the same reader, with the
same reasons: the model is asked again in the planning conversation it is in, and the base finds
nothing left to refuse.

These tests call ``normalize_plan`` and ``plan`` from the node's source (the ``wave`` fixture in
conftest.py).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai.common.agent._internal.answer import MediaRegistry

MADE = '.tmp/gen1.png'
GOOD = [{'type': 'text', 'text': 'Here it is.'}, {'type': 'image', 'path': MADE}]


def _produced() -> MediaRegistry:
    """The files of a run whose tools made one image."""
    registry = MediaRegistry()
    registry.add('image', {'mimeType': 'image/png', 'path': MADE})
    return registry


@pytest.fixture
def check(wave):
    """normalize_plan from the node's source."""
    return wave.planner.normalize_plan


BROKEN = [
    ([{'type': 'text', 'text': 'Hi.'}, {'text': 'no type'}], 'entry 1 has no type'),
    ([{'type': 'text', 'text': 'Hi.'}, {'type': 'picture', 'path': MADE}], 'entry 1 has an unknown type'),
    ([{'type': 'text', 'text': ''}], 'entry 0 is a text entry with no text'),
    ([{'type': 'text', 'text': 'Look'}, {'type': 'image', 'path': '.tmp/forged.png'}], 'entry 1 names a file no tool'),
    ([{'type': 'image', 'path': 'https://example.com/cat.png'}], 'entry 0 gives a web address as a file'),
    # The list written as text, as a model does that puts its JSON in a string
    ('[{"type": "text", "text": "Hi."} {"type": "image", "path": ".tmp/gen1.png"}]', 'is not valid JSON'),
    ('[{"type": "image", "path": ".tmp/forged.png"}]', 'entry 0 names a file no tool'),
]


@pytest.mark.parametrize(('answer', 'reason'), BROKEN)
def test_a_finished_plan_with_a_broken_list_is_not_done_and_says_why(check, answer, reason):
    plan, problems = check({'done': True, 'answer': answer}, _produced())

    assert plan['done'] is False and plan['asked_done'] is True
    assert len(problems) == 1
    assert problems[0].startswith('its answer is not a valid list of items (')
    assert reason in problems[0]


@pytest.mark.parametrize(
    'answer',
    [
        GOOD,
        'Here is your tiger.',
        # JSON the model answers with that is not a list of items: data, as written
        [{'company': 'Acme'}],
        {'company': 'Acme', 'type': 'supplier'},
        [{'company': 'Acme', 'type': 'supplier'}],
        [1, 2, 3],
        'The rows:\n```json\n[{"name": "a"}]\n```',
        # A list with words around it is text, as written, whatever it holds
        'Final: [{"type": "text", "text": "Hi."}]',
        'Here it is: [{"type": "image", "path": ".tmp/gen1.png"}]',
        # JSON that is not a list of our items: types of the model's own, one item outside a list, an empty array
        [{'type': 'file', 'path': '/docs/a.md'}],
        [{'type': 'picture', 'path': MADE}],
        {'type': 'text', 'text': 'Hi.'},
        [],
    ],
)
def test_text_data_and_a_valid_list_are_answers(check, answer):
    plan, problems = check({'done': True, 'answer': answer}, _produced())

    assert plan['done'] is True
    assert problems == []


def test_a_json_question_is_answered_with_any_json(check):
    """No registry is given for a JSON question: its answer is the JSON value, whatever its shape."""
    plan, problems = check({'done': True, 'answer': [{'type': 'picture'}]})

    assert plan['done'] is True and problems == []


def test_a_file_the_replys_own_calls_may_still_make_is_left_to_the_base(check):
    """The calls have not run, so the file cannot be known yet: the list's entries are checked, its files are not."""
    call = {'tool': 'images_1.generate', 'args': {'prompt': 'a tiger'}}
    later = [{'type': 'text', 'text': 'Here.'}, {'type': 'image', 'path': '.tmp/not-yet.png'}]

    plan, problems = check({'done': True, 'answer': later, 'tool_calls': [call]}, _produced())
    assert plan['done'] is True and problems == []

    plan, problems = check({'done': True, 'answer': [{'text': 'no type'}, later[1]], 'tool_calls': [call]}, _produced())
    assert plan['done'] is False
    assert 'entry 0 has no type' in problems[0]


def test_a_path_given_by_a_memory_ref_is_left_to_the_base(check):
    """The ref is filled in when the answer is built; until then the path is not a path."""
    listed = [{'type': 'text', 'text': 'Here.'}, {'type': 'image', 'path': '{{memory.ref:wave-0.r0:text:path}}'}]

    plan, problems = check({'done': True, 'answer': listed}, _produced())
    assert plan['done'] is True and problems == []

    # A text answer with a ref in it may hold anything once filled in: it is not read here at all
    plan, problems = check({'done': True, 'answer': '[{"type": "text" {{memory.ref:wave-0.r0}}'}, _produced())
    assert plan['done'] is True and problems == []


class _Replies:
    """A planning model: one reply per prompt, in order. It has no ``call_llm``: the base's own repair is not used."""

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def call_llm_json(self, context, prompt):
        self.prompts.append(prompt.getPrompt())
        return self.replies.pop(0)


def _plan(wave, model, question=None):
    context = SimpleNamespace(tools=SimpleNamespace(list=[]), media=_produced())
    return wave.planner.plan(
        agent_base=model,
        context=context,
        question=question if question is not None else wave.planner.Question(),
        waves=[],
        current_scratch='',
    )


def test_a_broken_list_goes_through_the_planners_own_retry_with_the_reason(wave):
    forged = [{'type': 'text', 'text': 'Look'}, {'type': 'image', 'path': '.tmp/forged.png'}]
    model = _Replies({'done': True, 'answer': forged}, {'done': True, 'answer': GOOD})

    result = _plan(wave, model)

    assert result['done'] is True and result['answer'] == GOOD
    assert result['problems'] == []
    # Asked once more, in the planning conversation, with what was wrong and the files it may list
    assert 'unknown_file' not in result
    assert len(model.prompts) == 2
    assert 'Your previous reply was not usable' not in model.prompts[0]
    assert (
        'Your previous reply was not usable: its answer is not a valid list of items '
        '(entry 1 names a file no tool of this run returned). '
        f'The files the tools of this run returned: {MADE}. Reply with exactly one of the two shapes'
    ) in model.prompts[1]


def test_the_files_a_run_made_are_told_to_the_model_and_not_to_the_engine_log(wave, monkeypatch):
    """The planner keeps the run's data out of the engine log; a file's name is the run's data."""
    logged = []
    monkeypatch.setattr(wave.planner, 'debug', lambda message, *args, **kwargs: logged.append(str(message)))
    forged = [{'type': 'image', 'path': '.tmp/forged.png'}]
    model = _Replies({'done': True, 'answer': forged}, {'done': True, 'answer': forged})

    result = _plan(wave, model)

    assert f'The files the tools of this run returned: {MADE}' in model.prompts[1]
    assert any('names a file no tool of this run returned' in line for line in logged)
    assert all(MADE not in line for line in logged)
    assert all(MADE not in problem for problem in result['problems'])


def test_a_list_still_broken_on_the_retry_is_no_plan_and_its_reason_is_kept(wave):
    """The driver then falls back to its synthesis, whose reply the base reads like any driver's."""
    unusable = [{'type': 'text', 'text': ''}]
    model = _Replies({'done': True, 'answer': unusable}, {'done': True, 'answer': unusable})

    result = _plan(wave, model)

    assert 'done' not in result and 'answer' not in result
    assert result['problems'] == ['its answer is not a valid list of items (entry 0 is a text entry with no text)']
    assert len(model.prompts) == 2


def test_a_json_questions_plan_is_not_read_as_a_list(wave):
    question = wave.planner.Question(expectJson=True)
    model = _Replies({'done': True, 'answer': []})

    result = _plan(wave, model, question)

    assert result['done'] is True and result['answer'] == []
    assert len(model.prompts) == 1
