# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What the planner writes to the engine log: sizes and shape, never the text.

The planner used to log the whole planning prompt, then the first 500 characters
of each reply. The prompt holds the caller's question, their documents, earlier
tool results and the scratch notes; the reply holds the model's answer, notes and
call arguments. All of it went into the engine log. Each test puts one marker
word in every one of those places, runs ``plan`` with only the model call
replaced, and asserts no debug line carries the marker while the sizes do.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai.common.agent._internal.answer import MediaRegistry

# A word no prompt or reply contains unless a test puts it there
MARK = 'zqxmarker42'


class _Replies:
    """A model that records each planning prompt and sends the next reply in a list."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def call_llm_json(self, context, prompt):
        self.prompts.append(prompt.getPrompt())
        return self.replies.pop(0)


@pytest.fixture
def logged(wave, monkeypatch):
    """Every line the planner sends to debug, in order."""
    lines = []
    monkeypatch.setattr(wave.planner, 'debug', lambda msg, *a, **kw: lines.append(str(msg)))
    return lines


def _plan(wave, model):
    """Run ``plan`` with the marker in the question, a document, a prior result and the scratch."""
    question = wave.planner.Question()
    question.addQuestion(f'How many rows mention {MARK}?')
    question.addDocuments(f'Quarterly notes for {MARK}.')
    waves = [{'results': [{'key': 'wave-0.r0', 'tool': 'workspace.read', 'summary': f'text with {MARK}'}]}]
    context = SimpleNamespace(
        tools=SimpleNamespace(list=[{'name': 'workspace.read'}, {'name': 'workspace.list'}]), media=MediaRegistry()
    )
    return wave.planner.plan(
        agent_base=model, context=context, question=question, waves=waves, current_scratch=f'notes on {MARK}'
    )


def test_the_request_line_gives_sizes_not_the_prompt(wave, logged):
    """The request line used to be the whole prompt, so the caller's question went into the log."""
    model = _Replies({'thought': f'about {MARK}', 'scratch': f'more on {MARK}', 'done': True, 'answer': f'4 ({MARK})'})

    _plan(wave, model)

    assert MARK in model.prompts[0], 'the marker reached the prompt, so logging the prompt would show it'
    assert not [line for line in logged if MARK in line]
    request = next(line for line in logged if line.startswith('plan: request '))
    assert f'{len(model.prompts[0]):,} chars' in request
    assert '2 tools' in request
    assert '1 documents' in request
    assert '1 prior waves' in request


def test_the_result_line_gives_keys_and_counts_not_the_reply(wave, logged):
    """The result line used to print 500 characters of the reply: its thought, notes and call arguments."""
    reply = {
        'thought': f'read {MARK}',
        'scratch': f'looking for {MARK}',
        'tool_calls': [
            {'tool': 'workspace.read', 'args': {'path': f'{MARK}.txt'}},
            {'tool': 'workspace.list', 'args': {'filter': MARK}},
        ],
    }

    _plan(wave, _Replies(reply))

    assert not [line for line in logged if MARK in line]
    assert 'plan: result keys=[scratch, thought, tool_calls], 2 calls, answer 0 chars' in logged


def test_the_retry_line_gives_keys_and_counts_not_the_reply(wave, logged):
    """An unusable reply is asked again, and the retry's line printed its reply the same way."""
    unusable = {'thought': f'unsure about {MARK}', 'tool_calls': 'none'}
    answer = f'Four rows mention {MARK}.'
    retry = {'thought': f'done with {MARK}', 'done': True, 'answer': answer}

    _plan(wave, _Replies(unusable, retry))

    assert not [line for line in logged if MARK in line]
    assert f'plan: retry result keys=[answer, done, thought], 0 calls, answer {len(answer):,} chars' in logged


def test_a_reply_key_the_schema_does_not_have_is_counted_never_named(wave):
    """A model that writes a credential where a key belongs: the log counts that key and never names it."""
    credential = 'sk-live-0123456789abcdefABCD'  # gitleaks:allow (a fixture: it must never reach the log)
    shape = wave.planner._reply_shape({credential: 1, 'done': True, 'answer': 'ok'})

    assert credential not in shape
    assert shape == 'keys=[answer, done] and 1 other, 0 calls, answer 2 chars'
