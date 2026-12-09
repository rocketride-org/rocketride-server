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
test_result_summary.py covers how a summary renders text.

The modules come from the ``wave`` fixture in conftest.py. The model and the
tool list are small fakes, so no pipeline, model or key is involved.
"""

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
