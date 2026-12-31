# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Wave agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run here against the
real ``RocketRideDriver`` through ``AgentBase.run_agent``. The planner's model is scripted: a reply
that calls the media tool is ``{"tool_calls": [...]}``, a final answer is ``{"done": true, "answer": ...}``
with the list of items as the answer's value, as the Answer Format instruction asks. The step limit is
``max_waves``: the run then answers through the synthesis fallback, which maps to ``max_tokens``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

import pytest


def _kit() -> Any:
    """The shared contract, loaded by path: this directory is not a package."""
    name = '_agent_answer_kit'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


kit = _kit()

#: The plain tool: it returns data and declares no media, so with it alone the answer is not the list of items.
REPORT_TOOL = 'reports_1.fetch'


class ReportTools:
    """The host tools channel with one plain tool that returns ``result``."""

    def __init__(self, result: Any) -> None:
        """
        Args:
            result: What the tool returns, stored by the run under ``wave-0.r0``.
        """
        self.list: List[Dict[str, Any]] = [
            {
                'name': REPORT_TOOL,
                'description': 'Fetch the quarterly report.',
                'inputSchema': {'type': 'object', 'properties': {}},
            }
        ]
        self.result = result

    def get(self, tool_name: str) -> Dict[str, Any]:
        """The descriptor of a tool, as the host's catalog lookup returns it."""
        for descriptor in self.list:
            if descriptor['name'] == tool_name:
                return descriptor
        raise ValueError(f'Tool {tool_name} not found')

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        """Return the report."""
        return self.result


class TestWaveAnswer(kit.AgentAnswerContract):
    """The answer contract, against the Wave driver."""

    @pytest.fixture(autouse=True)
    def _modules(self, wave: Any) -> None:
        """The Wave node's modules, from the conftest fixture."""
        self.wave = wave

    def run(
        self,
        replies: Sequence[Any],
        *,
        question: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        tools: Any = None,
    ) -> Any:
        """Run the real driver with the planner's model (and the fallback's) scripted; ``tools`` replaces the image generator."""
        from rocketlib import IGlobalBase

        iglobal = IGlobalBase()
        iglobal.glb = SimpleNamespace(logicalType='rocketride.agent_rocketride', connConfig={})
        driver = self.wave.rocketride_agent.RocketRideDriver(iglobal, process=iglobal.process)
        prompts: List[Any] = []
        ask = kit.scripted(replies, prompts)
        driver.call_llm = ask
        driver.call_llm_json = ask

        invoker = kit.Invoker(memory=kit.Memory(), settings=settings, tools=tools)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return kit.Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """One planning step that calls the media tool."""
        return {'thought': 'Drawing it.', 'tool_calls': [{'tool': kit.MEDIA_TOOL, 'args': {'prompt': prompt}}]}

    def final(self, answer: str) -> Any:
        """The final planning reply; an answer written as JSON is the answer's value itself."""
        try:
            value: Any = json.loads(answer)
        except ValueError:
            value = answer
        return {'thought': 'Done.', 'done': True, 'answer': value}

    def again(self, answer: str) -> Any:
        """The planner's own retry: asked again for a plan whose answer was refused, the model plans the answer."""
        return self.final(answer)

    def never_mended(self, answer: str) -> List[Any]:
        """The same plan on the planner's retry, and then the same answer as text from the fallback and the base."""
        return [self.final(answer), answer]

    def limit_replies(self) -> Optional[List[Any]]:
        """One step allowed: the tool runs, the waves run out, the fallback answers."""
        return [self.call('a tiger'), 'I could draw only part of it: a tiger.']

    def limit_settings(self) -> Optional[Dict[str, Any]]:
        """The run's loop bound."""
        return {'max_waves': 1}

    def test_the_step_limit_stops_with_max_tokens(self) -> None:
        """max_waves reached: the fallback answers, and the Answer says max_tokens."""
        run = self.run(self.limit_replies(), settings=self.limit_settings())

        assert run.answer.error is None
        assert run.answer.stopReason == 'max_tokens'
        assert run.payload['meta']['stop_reason'] == 'max_waves'
        assert run.answer.getText() == 'I could draw only part of it: a tiger.'

    def test_memory_refs_are_filled_in_inside_a_listed_text_item(self) -> None:
        """The answer's memory refs still resolve when the answer is the list."""
        listed = [{'type': 'text', 'text': 'Result: {{memory.ref:wave-0.r0:json:answer[0].type}}'}]

        run = self.run([self.call('a tiger'), self.final(json.dumps(listed))])

        assert run.types == ['text']
        assert 'image' in run.answer.getText()
        assert '{{memory.ref' not in run.answer.getText()

    # A planning call that fails ----------------------------------------------

    def failed(self, *replies: Any) -> Any:
        """Run until a planning call raises; the Answer's error."""
        run = self.run(list(replies))

        assert run.answer.items() == []
        assert run.answer.stopReason is None
        assert run.payload['meta']['stop_reason'] == 'error'
        return run.answer.error

    def test_a_failed_plan_is_the_reply_a_parent_agent_reads(self) -> None:
        """A parent agent reads the same sentence as its tool result, not the provider's text."""
        run = self.run([RuntimeError('Error code: 429 - rate limit reached for org-a1b2c3 on gpt-4o')])

        assert run.payload['content'] == 'Planning the next step failed. The agent run failed.'

    def test_a_planning_failure_the_model_node_explains_is_its_sentence(self) -> None:
        """The model node's own sentence (a refused key) comes first, and keeps its code."""
        from ai.common.util import ExplainedError

        said = 'OpenAI refused the API key (401). Check the key in the node settings.'

        error = self.failed(ExplainedError(said, code='invalid_request'))

        assert error.message == (
            'Planning the next step failed: OpenAI refused the API key (401). '
            'Check the key in the node settings. The agent run failed.'
        )
        assert error.code == 'invalid_request'

    def test_a_planning_reply_with_no_text_is_the_model_node_sentence(self) -> None:
        """A reply with no text: the model node's sentence names the setting to raise."""
        from ai.common.util import EmptyResponseError

        said = (
            'model returned no text; it most likely used its whole output budget before replying. '
            'Raise modelOutputTokens (now 4096), or disable reasoning for this call'
        )

        error = self.failed(EmptyResponseError(said))

        assert error.message == f'Planning the next step failed: {said}. The agent run failed.'
        assert error.code == 'provider_error'

    def test_a_planning_reply_that_is_not_json_quotes_none_of_it(self) -> None:
        """The model's reply never read as JSON: the model node's sentence says so, and quotes nothing of the reply."""
        from ai.common.chat import JSON_ATTEMPTS, ChatBase

        # What the model node's chat raises when every reply is prose, from its real repair loop
        chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
        chat.chat_string = lambda _prompt, **_kwargs: 'Sure! Here is my plan: first I will ask the user.'
        question = self.question('Plan it.', expect_json=True)
        with pytest.raises(ValueError) as raised:
            chat.chat(question)

        error = self.failed(raised.value)

        assert error.message == (
            f"Planning the next step failed: the model's reply could not be read as JSON after {JSON_ATTEMPTS} "
            'attempts. The agent run failed.'
        )
        assert error.code == 'provider_error'
        assert 'Sure' not in error.message and 'ask the user' not in error.message

    def test_a_planning_call_the_provider_fails_names_none_of_its_text(self) -> None:
        """The provider's words (an organization, a model) stay in the log."""
        error = self.failed(RuntimeError('Error code: 429 - rate limit reached for org-a1b2c3 on gpt-4o'))

        assert error.message == 'Planning the next step failed. The agent run failed.'
        assert error.code == 'provider_error'

    def test_a_planning_failure_after_gathered_work_is_the_same_sentence(self) -> None:
        """A tool ran first: the run still fails with the sentence, and nothing is synthesized from what it made."""
        error = self.failed(self.call('a tiger'), RuntimeError('connection reset by peer'))

        assert error.message == 'Planning the next step failed. The agent run failed.'
        assert error.code == 'provider_error'

    def test_a_planning_failure_after_gathered_work_keeps_the_work_and_the_cause_in_the_trace(self) -> None:
        """The payload's trace holds the step that ran and the sanitized cause; the caller's error holds neither."""
        run = self.run([self.call('a tiger'), RuntimeError('Error code: 429 - rate limit reached on gpt-4o')])

        error = run.answer.error
        assert error.message == 'Planning the next step failed. The agent run failed.'
        assert 'rate limit' not in error.message and 'gpt-4o' not in error.message
        assert run.payload['meta']['stop_reason'] == 'error' and run.payload['meta']['tool_calls'] == 1
        traces = [entry['payload'] for entry in run.payload['stack'] if entry['name'] == 'framework.output']
        assert len(traces) == 1, 'the run keeps its trace when planning fails'
        trace = traces[0]
        assert trace['stop_reason'] == 'error'
        assert trace['error'] == 'RuntimeError: Error code: 429 - rate limit reached on gpt-4o'
        # The step that ran before the failure, with what the tool made
        assert [call['tool'] for call in trace['waves'][0]['calls']] == [kit.MEDIA_TOOL]
        assert kit.made(1) in json.dumps(trace['waves'][0]['results'])

    def test_a_reply_that_is_not_json_keeps_the_parse_failure_in_the_trace(self) -> None:
        """What the model node's sentence leaves out (where the parse failed) is in the trace, sanitized."""
        from ai.common.chat import ChatBase

        chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
        chat.chat_string = lambda _prompt, **_kwargs: 'Sure! Here is my plan.'
        with pytest.raises(ValueError) as raised:
            chat.chat(self.question('Plan it.', expect_json=True))

        run = self.run([self.call('a tiger'), raised.value])

        traces = [entry['payload'] for entry in run.payload['stack'] if entry['name'] == 'framework.output']
        assert len(traces) == 1, 'the run keeps its trace when planning fails'
        trace = traces[0]
        assert trace['error'].startswith("ExplainedError: the model's reply could not be read as JSON after ")
        assert trace['error'].endswith('(from JSONDecodeError: Expecting value: line 1 column 1 (char 0))')

    # Memory refs in an answer written as ordinary JSON -----------------------

    def fetch(self) -> Any:
        """One planning step that calls the plain tool."""
        return {'thought': 'Fetching it.', 'tool_calls': [{'tool': REPORT_TOOL, 'args': {}}]}

    def json_answer(self, answer: Any, result: Any = 'Revenue rose 4% in Q3.', *, expect_json: bool = False) -> Any:
        """Run one fetch of the report and a final answer that is ``answer``, a JSON value; return the value delivered."""
        question = self.question('Report on Q3.', expect_json=expect_json)
        run = self.run([self.fetch(), self.final(json.dumps(answer))], question=question, tools=ReportTools(result))

        assert run.answer.error is None
        assert run.types == ['json' if expect_json else 'text']
        return run.answer.items()[0].value if expect_json else json.loads(run.answer.getText())

    def test_a_memory_ref_in_a_json_answer_value_is_filled_in(self) -> None:
        """No media tool: the JSON answer is delivered as text, with the stored report in place of its ref."""
        delivered = self.json_answer({'report': '{{memory.ref:wave-0.r0}}'})

        assert delivered == {'report': 'Revenue rose 4% in Q3.'}

    def test_a_memory_ref_in_a_json_answer_list_entry_is_filled_in(self) -> None:
        """An ordinary list (not the list of items) has the refs in its entries filled in."""
        delivered = self.json_answer(['Q3', 'Summary: {{memory.ref:wave-0.r0}}'])

        assert delivered == ['Q3', 'Summary: Revenue rose 4% in Q3.']

    def test_memory_refs_nested_in_a_json_answer_are_filled_in(self) -> None:
        """Refs are filled in at any depth; numbers, booleans and nulls beside them stay as they are."""
        answer = {'sections': [{'title': 'Q3', 'body': ['{{memory.ref:wave-0.r0}}']}], 'count': 1, 'final': True}

        delivered = self.json_answer(answer)

        assert delivered == {
            'sections': [{'title': 'Q3', 'body': ['Revenue rose 4% in Q3.']}],
            'count': 1,
            'final': True,
        }

    def test_a_json_question_gets_the_refs_in_its_value_filled_in(self) -> None:
        """A JSON question's json item holds the stored report, not the ref."""
        delivered = self.json_answer({'report': '{{memory.ref:wave-0.r0}}'}, expect_json=True)

        assert delivered == {'report': 'Revenue rose 4% in Q3.'}

    def test_a_ref_to_stored_data_in_a_json_answer_value_is_its_json_text(self) -> None:
        """A value that is one whole tag for stored data gets the data as JSON text, as a whole answer does."""
        delivered = self.json_answer({'report': '{{memory.ref:wave-0.r0}}'}, {'revenue': 4.2, 'quarter': 'Q3'})

        assert delivered == {'report': '{"revenue": 4.2, "quarter": "Q3"}'}

    def test_a_ref_to_a_missing_key_in_a_json_answer_is_marked(self) -> None:
        """A key that is not stored renders as the missing-data marker, as it does in a text answer."""
        delivered = self.json_answer({'report': '{{memory.ref:wave-9.r0}}', 'note': 'See {{memory.ref:wave-9.r1}}.'})

        assert delivered == {'report': '[missing data: wave-9.r0]', 'note': 'See [missing data: wave-9.r1].'}

    def test_a_json_answer_with_no_ref_is_unchanged(self) -> None:
        """An answer with no ref is delivered as written."""
        answer = {'report': 'No data {yet}.', 'figures': [1, 2.5, None, True], 'nested': {'empty': [], 'text': ''}}

        assert self.json_answer(answer) == answer

    def test_memory_refs_are_filled_in_inside_a_listed_json_item(self) -> None:
        """The list of items: a json item's value has its refs filled in, as a text item's text does."""
        listed = [
            {'type': 'text', 'text': 'Kind: {{memory.ref:wave-0.r0:json:answer[0].type}}'},
            {'type': 'json', 'value': {'made': ['{{memory.ref:wave-0.r0:json:answer[0].value.path}}']}},
        ]

        run = self.run([self.call('a tiger'), self.final(json.dumps(listed))])

        assert run.types == ['text', 'json']
        assert 'image' in run.answer.getText()
        assert run.answer.items()[1].value == {'made': [kit.made(1)]}
