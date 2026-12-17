# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Planning prompt tests for agent_rocketride (Wave bugs W1 and W2).

W2. AgentBase.run_agent adds the node's configured instructions to the question
before the driver runs. The driver also passed them to the planner, which added
them again, so every planning prompt carried two copies. Now the planner relies
on the copy the question already holds.

W1. Text in a tool result was cut to 80 characters before the planner saw it.
test_result_summary.py covers how a summary renders text at the top level. The
last test here covers text one level down, in a nested dict or a list row.

The modules come from the ``wave`` fixture in conftest.py. The model and the
tool list are small fakes, so no pipeline, model or key is involved.
"""

import json
from types import SimpleNamespace

RULE = 'Use the colors defined in src/theme.css.'


def _question(wave):
    """Return a question as run_agent hands it to the driver, with RULE already added."""
    q = wave.planner.Question()
    q.addQuestion('Make the page header blue.')
    # The same call AgentBase.run_agent makes for each configured instruction.
    q.addInstruction('Additional Instruction', RULE)
    return q


def _context(wave, **settings):
    """A real AgentContext: the driver copies it for each run with dataclasses.replace; the invoker's settings are the call's."""
    return wave.rocketride_agent.AgentContext(
        invoker=SimpleNamespace(settings=settings),
        llm=None,
        tools=SimpleNamespace(list=[]),
        memory=None,
        run_id='run-1',
        pipe_id=0,
        framework='wave',
        started_at='',
    )


def test_planning_prompt_has_each_instruction_once(wave):
    """The planner does not add an instruction the question already carries."""
    q = wave.planner._build_wave_question(context=_context(wave), question=_question(wave), waves=[])

    assert q.getPrompt().count(RULE) == 1


def test_driver_sends_each_instruction_once(wave):
    """The prompt the model gets on the first step holds the configured instruction once."""
    driver = object.__new__(wave.rocketride_agent.RocketRideDriver)
    driver.sendSSE = lambda *args, **kwargs: None
    prompts = []

    def call_llm_json(context, question):
        prompts.append(question.getPrompt())
        return {'done': True, 'answer': 'OK'}

    driver.call_llm_json = call_llm_json

    answer, _ = driver._run(context=_context(wave, instructions=[RULE], max_waves=1), question=_question(wave))

    assert answer == 'OK'
    assert prompts[0].count(RULE) == 1


def test_nested_text_is_whole_but_row_text_is_cut(wave):
    """A nested result field shows its text whole. In the rows of a sampled list it is still cut at 80."""
    text = 'x' * 500

    nested = wave.executor._describe({'result': {'content': text}})
    in_row = wave.executor._describe([{'name': name, 'meta': {'note': text}} for name in 'abc'])

    assert f'"{text}"' in nested
    assert f'"{"x" * 80}..." (500 chars)' in in_row


def _json_question(wave):
    q = wave.planner.Question(expectJson=True)
    q.addQuestion('Give the weather in NYC as JSON with keys city and temp.')
    return q


def test_planning_prompt_asks_for_a_json_answer_only_when_the_caller_does(wave):
    """The plan is always JSON; only a caller's expectJson asks for the answer itself as JSON."""
    rule = 'set "answer" to the JSON object or array itself'
    asked = wave.planner._build_wave_question(context=_context(wave), question=_json_question(wave), waves=[])
    plain = wave.planner._build_wave_question(context=_context(wave), question=_question(wave), waves=[])

    assert rule in asked.getPrompt()
    assert rule not in plain.getPrompt()


def test_an_object_answer_stays_json(wave):
    """An answer the model wrote as an object reaches run_agent as JSON text, not a Python repr."""
    driver = object.__new__(wave.rocketride_agent.RocketRideDriver)
    driver.sendSSE = lambda *args, **kwargs: None
    driver.call_llm_json = lambda context, question: {'done': True, 'answer': {'city': 'NYC', 'temp': 72}}

    answer, _ = driver._run(context=_context(wave, max_waves=1), question=_json_question(wave))

    assert json.loads(answer) == {'city': 'NYC', 'temp': 72}
