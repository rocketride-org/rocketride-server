# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for ``AgentBase.attach_question_media``: the question's own media go to the agent's model once.

Every prompt the base sends the agent's model passes through the hook (``call_llm``,
``call_llm_json``). The run's question media ride with the first prompt as items, which
the LLM node reads from the caller's ``.tmp``; later prompts carry none, even when a
framework copies the caller's Question (its media included) into every prompt.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_question_media_hook.py -v
"""

from __future__ import annotations

from ai.common.agent import AgentBase, AgentContext, QuestionMedia
from ai.common.schema import ImageItem, MediaValue, Question, TextItem, UserMessage, is_media_item


class _Driver(AgentBase):
    """A driver of the real base; its framework is never run here."""

    FRAMEWORK = 'stub'

    def _run(self, *, context, question):
        raise AssertionError('the framework is not run by these tests')


def _image(path: str) -> ImageItem:
    return ImageItem(value=MediaValue(mimeType='image/png', path=path))


def _context(media) -> AgentContext:
    """A run's context holding the question's media, as ``run_agent`` builds it."""
    return AgentContext(
        invoker=None,
        llm=None,
        tools=None,
        memory=None,
        run_id='run-1',
        pipe_id=0,
        framework='stub',
        started_at='2026-12-24T00:00:00Z',
        question_media=QuestionMedia(media),
    )


def _transcript(text: str) -> Question:
    """A prompt the base builds from a framework's messages: text only."""
    prompt = Question()
    prompt.addQuestion(text)
    return prompt


def test_the_first_prompt_carries_the_questions_media_and_later_prompts_none():
    hook = _Driver.__new__(_Driver).attach_question_media
    cat, dog = _image('.tmp/cat.png'), _image('@team/.tmp/dog.png')
    context = _context([cat, dog])
    first_prompt, second_prompt = _transcript('Describe them.'), _transcript('Thought: next step')

    first = hook(context, first_prompt)
    second = hook(context, second_prompt)

    assert [item.value.path for item in first.items if is_media_item(item)] == [
        '.tmp/cat.png',
        '@team/.tmp/dog.png',
    ]
    assert first.questions == first_prompt.questions and first_prompt.items == []
    assert second is second_prompt and second.items == []
    assert context.question_media.take() == []


def test_a_prompt_that_copies_the_callers_question_keeps_its_media_once_then_sends_none():
    hook = _Driver.__new__(_Driver).attach_question_media
    cat = _image('.tmp/cat.png')
    caller = Question()
    caller.addQuestion('What is in this picture?')
    caller.addItem(TextItem(value='Look closely.'))
    caller.addItem(cat)
    context = _context([cat])

    first = hook(context, caller.model_copy(deep=True))
    later = hook(context, caller.model_copy(deep=True))

    assert [item.type for item in first.items] == ['text', 'image']
    assert [item.type for item in later.items] == ['text']
    assert [item.type for item in caller.items] == ['text', 'image']


def test_a_turn_prompt_is_sent_as_it_is_and_the_next_prompt_still_carries_the_media():
    hook = _Driver.__new__(_Driver).attach_question_media
    turn = Question(messages=[UserMessage(content='hi')])
    context = _context([_image('.tmp/cat.png')])

    assert hook(context, turn) is turn
    after = hook(context, _transcript('Describe it.'))

    assert [item.value.path for item in after.items if is_media_item(item)] == ['.tmp/cat.png']


def test_a_sub_agent_context_sharing_the_question_media_sends_them_once_per_run():
    hook = _Driver.__new__(_Driver).attach_question_media
    parent = _context([_image('.tmp/cat.png')])
    child = AgentContext(
        invoker=None,
        llm=None,
        tools=None,
        memory=None,
        run_id='run-1',
        pipe_id=0,
        framework='stub',
        started_at='2026-12-24T00:00:00Z',
        question_media=parent.question_media,
    )

    first = hook(parent, _transcript('Delegate it.'))
    delegated = hook(child, _transcript('Describe it.'))

    assert [item.type for item in first.items] == ['image']
    assert delegated.items == []
