# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""How ``agent_langchain`` reads the host LLM's replies (#3367).

The driver parses a reply into a tool call or an answer, retries a reply that is
neither with a hint about what was wrong, and decides what a turn ends on when
the retries run out. These are the unit tests of that code, which lives in
``agent_langchain/langchain.py``. What a caller of the node gets is checked in
``test_final_envelope.py``.

The cases come from three places:

* the reply handling of ``agent_deepagent`` (the sentinel, salvage of a broken
  `final` envelope, the retry hint), which this node now has its own copy of;
* this node's older parser tests in ``nodes/test/test_agent_langchain_parser.py``,
  which still run and pass unchanged;
* issue #3367: a `final` envelope whose content is an object (C), a bare JSON
  object (D) and an envelope cut off mid-answer (I).

Runs against the real ``langchain_core``, because the parser hands LangChain an
``AIMessage`` and a stub would not show what the framework is given.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, Callable, Iterator, List, Tuple

import pytest

from .._real_langchain import LANGCHAIN_SYMBOLS, load_adapter, real_langchain_or_skip
from ..linear_time import assert_linear_time

FINAL_SENTINEL = 'FINAL>>>'
ANSWER_JSON = '{"company": "Acme", "revenue": 1200}'

# A payload from agent_deepagent's tests, trimmed to the break:
# the content quotes a name and the inner quotes are not escaped.
BROKEN_FINAL = (
    '{"type":"final","content":"Here\'s what I found:\\n\\n'
    '| Contact | Person in Pipedrive? |\\n'
    '| Richard Vasquez | **Not found**; no org named "EARTH" found |\\n\\n'
    'Would you like me to create person records?"}'
)
BROKEN_TOOL_CALL = '{"type":"tool_call","name":"crm.note_create","args":{"content":"a "quoted" note"}}'
REPAIRED_TOOL_CALL = '{"type":"tool_call","name":"crm.note_create","args":{"content":"a \\"quoted\\" note"}}'
CUT_OFF_FINAL = '{"type":"final","content":"Acme reported revenue of 12'
# A short `final` envelope whose content has quotes that were not escaped.
BROKEN_MIDDLE_FINAL = '{"type":"final","content":"a "b" c"}'
# Closed `final` envelopes written as a JavaScript object and as a Python dict.
LOOSE_FINALS = ['{type:"final",content:"extra"}', "{'type': 'final', 'content': 'extra'}"]
PARALLEL_CALLS = '{"type":"tool_calls","calls":[{"name":"a.one","args":{}},{"name":"b.two","args":{"x":1}}]}'
TOOL_CALL = '{"type":"tool_call","name":"crm.create","args":{"name":"Acme"}}'
PRETTY_BROKEN_TOOL_CALL = '{\n  "name": "crm.create",\n  "args": {"note": "a "quoted" word"},\n  "type": "tool_call"\n}'
# Text a model stacks onto a call: an answer about the result of work that has not run yet.
STACKED_FINAL = '\nFINAL>>> I created the Acme record.'

CODE_WITH_A_NAME_AND_ARGS = (
    'function run(job) {\n  return spawn(job.name, job.args);\n}\nrun({"name": "ls", "args": ["-la"]});'
)


class _Adapter:
    """The loaded ``langchain.py``. Filled by the module fixture, so collection alone imports nothing."""

    module: Any = None

    def __getattr__(self, name: str) -> Any:
        return getattr(_Adapter.module, name)


reply = _Adapter()


@pytest.fixture(scope='module', autouse=True)
def _loaded_adapter():
    restore = real_langchain_or_skip()
    try:
        _Adapter.module = load_adapter(
            'agent_langchain/langchain.py', '_agent_langchain_reply_parser', LANGCHAIN_SYMBOLS
        )
        yield
    finally:
        # Also when the load raised: the next test module must not find the swapped modules.
        _Adapter.module = None
        restore()


def parse(raw: Any) -> Any:
    return reply._parse_tool_call_envelope(raw)


def answer_of(turn: Any) -> str:
    """The text of a turn that is an answer and carries no tool call."""
    assert turn.tool_calls == []
    return turn.content


def scripted(*replies: Any) -> Tuple[Any, List[str]]:
    """A model that answers with `replies` in order (the last one repeats), and the feedback each call was given."""
    feedback_seen: List[str] = []

    def ask(feedback: str) -> Any:
        feedback_seen.append(feedback)
        return replies[min(len(feedback_seen) - 1, len(replies) - 1)]

    return ask, feedback_seen


# ---------------------------------------------------------------------------
# Premises
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('raw', [BROKEN_FINAL, BROKEN_TOOL_CALL, CUT_OFF_FINAL])
def test_the_broken_payloads_really_are_invalid_json(raw):
    """If one of these ever parses, the tests built on it prove nothing."""
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw)


# ---------------------------------------------------------------------------
# The sentinel
# ---------------------------------------------------------------------------


class TestSentinel:
    def test_an_answer_needs_no_escaping(self):
        answer = 'Here is a table with "EARTH" in it, and a \\ backslash, and {braces}.'

        assert answer_of(parse(FINAL_SENTINEL + answer)) == answer

    def test_a_json_answer_is_delivered_verbatim(self):
        """The structured-output case from #3367: the answer is JSON and arrives as the same JSON."""
        turn = parse(FINAL_SENTINEL + ANSWER_JSON)

        assert turn.content == ANSWER_JSON
        assert json.loads(turn.content) == {'company': 'Acme', 'revenue': 1200}
        assert turn.tool_calls == []

    def test_the_sentinel_wins_over_a_json_object_after_it(self):
        """An answer may quote an envelope. The braces after the marker stay part of the answer."""
        answer = 'The bad output was {"type":"final","content":"..."} and that is the bug.'

        assert parse(FINAL_SENTINEL + answer).content == answer

    def test_a_tool_call_that_quotes_the_sentinel_is_still_a_tool_call(self):
        """The sentinel opens a line. One buried inside a single-line envelope is quoted text."""
        raw = (
            '{"type":"tool_call","name":"crm.note_create",'
            '"args":{"content":"Reply with FINAL>>> when the booking is confirmed"}}'
        )

        turn = parse(raw)

        assert turn.content == ''
        assert turn.tool_calls[0]['name'] == 'crm.note_create'
        assert 'FINAL>>>' in turn.tool_calls[0]['args']['content']

    def test_a_sentinel_after_leading_prose_still_opens_its_own_line(self):
        assert parse('Thinking out loud first.\n\nFINAL>>> Here it is.').content == 'Here it is.'

    def test_the_marker_in_the_middle_of_a_line_is_not_the_sentinel(self):
        """Prose that mentions the marker is prose. Only a line that starts with it announces an answer."""
        assert parse('The marker FINAL>>> mid line') is None

    def test_an_indented_marker_still_opens_its_line(self):
        assert parse('Thinking.\n \tFINAL>>> Done.').content == 'Done.'

    @pytest.mark.parametrize(
        'after',
        [
            '{"type":"final","content":"No org named \\"EARTH\\" was found."}',
            # The same with its escaping still broken, and inside a fence.
            '{"type":"final","content":"No org named "EARTH" was found."}',
            '```json\n{"type":"final","content":"No org named \\"EARTH\\" was found."}\n```',
            # The fence with the envelope on its own line, which the node reads without the marker too.
            '```json {"type":"final","content":"No org named \\"EARTH\\" was found."}\n```',
        ],
    )
    def test_an_envelope_kept_after_the_marker_is_read_as_the_envelope(self, after):
        """
        A model that follows the hint can still write the envelope after the marker. Delivered as
        written, the person would be shown the protocol, which is the complaint in #3367.
        """
        assert answer_of(parse(FINAL_SENTINEL + ' ' + after)) == 'No org named "EARTH" was found.'

    @pytest.mark.parametrize(
        'after',
        [
            '{"type":"final","content":"example"} is the format.',
            '```json\n{"type":"final","content":"example"}\n```\nThat is the format.',
            # A code block and a JSON object are answers like any other, cut off or not.
            '```python\nprint(1)\n```',
            '```json\n{"company":"Acme"}\n```',
            '{"company":"Acme","revenue":12',
        ],
    )
    def test_an_answer_that_only_quotes_an_envelope_is_delivered_as_written(self, after):
        """Unwrapping it would drop the text around the envelope. Only text that is the envelope, whole, is read as one."""
        assert answer_of(parse(FINAL_SENTINEL + ' ' + after)) == after

    def test_an_answer_keeps_the_whitespace_that_means_something(self):
        """Four leading spaces make a markdown code block. Only the one separator comes off."""
        assert parse(FINAL_SENTINEL + '\n    indented = "code"').content == '    indented = "code"'

    @pytest.mark.parametrize(
        'after, expected',
        [
            (' Here it is.', 'Here it is.'),
            ('\tHere it is.', 'Here it is.'),
            ('\nHere it is.', 'Here it is.'),
            ('\r\nHere it is.', 'Here it is.'),
            # A blank first line is the answer's own, so it stays.
            ('\n\nHere it is.', '\nHere it is.'),
        ],
    )
    def test_only_one_separator_after_the_sentinel_is_removed(self, after, expected):
        assert parse(FINAL_SENTINEL + after).content == expected

    @pytest.mark.parametrize('after', ['', '   \n  '])
    def test_an_empty_sentinel_answer_is_not_an_answer(self, after):
        """Returning it would end the turn on an empty success. None sends the model through the retry."""
        assert parse(FINAL_SENTINEL + after) is None

    def test_a_tool_call_with_a_final_line_stacked_after_it_is_still_a_tool_call(self):
        """
        The first object counts. Reading the sentinel first would drop the call and deliver a
        sentence claiming the work was done.
        """
        turn = parse(TOOL_CALL + STACKED_FINAL)

        assert turn.content == ''
        assert [(c['name'], c['args']) for c in turn.tool_calls] == [('crm.create', {'name': 'Acme'})]

    def test_a_broken_tool_call_with_a_final_line_stacked_after_it_is_retried(self):
        """Not delivered as the stacked answer, and the hint asks for the call, not for prose."""
        raw = BROKEN_TOOL_CALL + STACKED_FINAL

        assert parse(raw) is None
        assert reply._parse_failure_hint(raw).endswith(
            'Generate the required tool call from the task and tool schema as one valid JSON object; do not answer in prose.'
        )

    def test_a_tool_call_after_a_line_of_prose_keeps_its_stacked_final_out_too(self):
        """Prose before a call never stopped the call from running, and a stacked final does not change that."""
        turn = parse('Sure, creating it now.\n' + TOOL_CALL + STACKED_FINAL)

        assert turn.content == ''
        assert turn.tool_calls[0]['name'] == 'crm.create'
        assert parse('Sure, creating it now.\n' + BROKEN_TOOL_CALL + STACKED_FINAL) is None

    def test_a_tool_call_on_a_line_of_its_own_is_read_in_any_member_order(self):
        """It parses, so its own type decides. Reading only a type-first call delivered the claim and ran nothing."""
        raw = 'Sure, creating it now.\n{"name":"crm.create","args":{"name":"Acme"},"type":"tool_call"}' + STACKED_FINAL

        assert [(c['name'], c['args']) for c in parse(raw).tool_calls] == [('crm.create', {'name': 'Acme'})]

    @pytest.mark.parametrize(
        'before, after',
        [
            ('Thought: I need to search.\nAction: ', ''),
            ('- ', ''),
            ('> ', ''),
            ('1. ', ''),
            ('`', '`'),
            ('```json5 ', '\n```'),
            ('Here are the calls: [', ']'),
            # A closing, a full stop, emphasis, a markup tag or a comment after it is no word.
            ('Action: ', '}'),
            ('Calling: ', '.'),
            ('Action: **', '**'),
            ('<tool_call>', '</tool_call>'),
            ('Action: ', ' // run it'),
            # Neither is another object that opens after it.
            ('Action: ', ' {"note": "next"}'),
            # And one with no word before it stands whatever comes after it.
            ('', ' is the call I am making.'),
            ('- ', ' is the next step.'),
            # A carriage return ends a line as a newline does.
            ('Note:\r', ' now'),
            ('Action: ', '\rnow'),
        ],
    )
    def test_a_tool_call_that_is_not_quoted_stands(self, before, after):
        """Only a call with a word before it and a word after it on its line is quoted. Read as quoted, its claim was delivered and nothing ran."""
        turn = parse(before + TOOL_CALL + after + STACKED_FINAL)

        assert turn.content == ''
        assert turn.tool_calls[0]['name'] == 'crm.create'

    @pytest.mark.parametrize('before, after', [('{', '} (searching)'), ('{ ', ' } now'), ('{-} ', ' now')])
    def test_a_brace_before_a_tool_call_on_its_line_is_no_word(self, before, after):
        """So the call is not quoted and its claim is not delivered. The reply is read as its first object, which is no envelope."""
        assert parse(before + TOOL_CALL + after + STACKED_FINAL) is None

    def test_a_type_nested_in_the_arguments_does_not_decide_what_the_reply_is(self):
        """The envelope's own "type" does, whatever the key order."""
        raw = '{"args":{"type":"final"},"type":"tool_call","name":"crm.create"}' + STACKED_FINAL

        turn = parse(raw)

        assert turn.content == ''
        assert (turn.tool_calls[0]['name'], turn.tool_calls[0]['args']) == ('crm.create', {'type': 'final'})

    def test_several_calls_with_a_final_line_stacked_after_them_are_not_answered_with_that_line(self):
        """The node does not run the form, and it does not deliver the claim stacked onto it either."""
        raw = PARALLEL_CALLS + STACKED_FINAL

        assert parse(raw) is None
        assert reply._parse_failure_hint(raw).endswith('do not answer in prose.')

    @pytest.mark.parametrize(
        'call',
        [
            'Here is the result:\n{"name":"crm.create","args":{}}',
            # Bad escaping in the arguments does not make it less of a call, and neither does an escape in its name.
            '{"name":"crm.create","args":{"note":"a "quoted" word"}}',
            '{"name":"crm.\\u0063reate","args":{"note":"a "quoted" word"}}',
        ],
    )
    def test_a_final_line_stacked_onto_a_tool_call_that_lost_its_type_is_not_delivered(self, call):
        """A name and its arguments with no "type" is a call that will not run. Its claim is not the answer."""
        raw = call + '\nFINAL>>> Created.'

        assert parse(raw) is None
        assert reply._parse_failure_hint(raw).endswith('do not answer in prose.')

    def test_prose_with_braces_before_the_sentinel_does_not_take_it_away(self):
        assert parse('Use {curly} braces here.\nFINAL>>> Done.').content == 'Done.'

    @pytest.mark.parametrize(
        'before',
        [
            'Previously: {"type":"tool_call","name":"s","args":{}} returned 5.',
            # The same when the quoted call has no "type".
            'Previously: {"name":"s","args":{}} returned 5.',
        ],
    )
    def test_a_tool_call_quoted_inside_a_sentence_does_not_take_the_sentinel_away(self, before):
        """It is prose about a call. Reading it as the call ran the tool again and dropped the answer."""
        assert answer_of(parse(before + '\nFINAL>>> 5')) == '5'

    @pytest.mark.parametrize(
        'before',
        [
            'Thinking about a tool call.',
            'A note such as {"note": "x"} was kept.',
            '{"note": "x"}',
            # A JSON object that does not parse and was never an envelope.
            '{"note": "a "quoted" word"}',
            # A name alone is not a tool call that lost its type.
            '{"name": "crm.create"}',
            # Arguments named after an object are a tool call's only when the object has a name.
            '{"note": "a "quoted" word"}\nThe "args": member was empty.',
            # A block of code with its brace on a line of its own is not an envelope, whatever it holds
            # further in or is followed by.
            'if (x)\n{\n    call(args);\n}',
            'function run()\n{\n  return call({ name: "x", args: { id: 1 } });\n}',
            '    void Run()\n    {\n        Go();\n    }\nCall it with "args": none.',
            # A config with a comment in it does not parse. Its members are not a tool call's:
            # arguments with no name, and a name and arguments one level further in.
            '{\n  "cmd": "run",\n  "args": ["--fast"]  // fast\n}',
            '{\n  "configurations": [\n    {\n      "name": "Launch",\n      "args": ["--verbose"],  // flags\n    }\n  ]\n}',
            # Code that names a name and arguments is not a tool call: a Python dict with a literal JSON does
            # not have, a list of jobs in single quotes, an object literal with no quotes, a sentence about one.
            'payload = {"name": "demo", "enabled": True}\nrequests.post(url, json={"args": payload})',
            "JOBS = [\n    {\n        'name': 'resize',\n        'args': {'w': 100},\n    },\n]",
            '{name: "crm.get_deal", args: {deal_id: 42}}',
            'Use { "name": "Launch", request: "launch" } and set "args": ["--inspect"].',
            '{\n  "name": "Launch",\n  "configurations": [{"args": ["--verbose"]}],  // flags\n}',
            # What is inside an answer that parses is the answer's own: a value that looks like a call, a list of jobs.
            '{\n  "company": "Acme",\n  "last_call": {"type":"tool_call","name":"x","args":{}}\n}',
            '```json\n{\n  "jobs": [\n    {"name": "build", "args": ["-v"]},\n    {"name": "test", "args": []}\n  ]\n}\n```',
            # After an object of another type that never closes, only a tool call counts.
            '{"type":"note","draft":[\n{"type":"final","content":"old"}',
            # What the text names before an object says nothing about it.
            'A call has "type": "tool_call" in it.\n{"note": "a "quoted" word"}',
            # A type with no quotes makes a tool call only with no word before it on its line, and only a tool call's does.
            'In JavaScript the call is {type: "tool_call", name: "s"} and it returned 5.',
            "call = {'type': 'tool_call', 'name': 'search', 'args': {}}",
            # A brace that opens no object is prose, whatever is named after it.
            'Use {curly} braces. A call has "type": "tool_call" in it.',
            # A tool call that parses inside a sentence is quoted, also when it runs over several lines.
            'The call was {\n  "type": "tool_call",\n  "name": "s",\n  "args": {}\n} and it returned 5.',
            # A `final` envelope on a line of its own after prose is not work left undone.
            'The format is:\n{"type":"final","content":"old"}',
            # A name and arguments with no type are a tool call only as the first object or with no word before them.
            CODE_WITH_A_NAME_AND_ARGS,
            # And only when the name is a string.
            'Contact:\n{"name": {"first": "Ada", "last": "Lovelace"}, "args": []}',
        ],
    )
    def test_other_text_before_the_sentinel_does_not_take_it_away(self, before):
        """
        Only an envelope that is not finished keeps the marker from being read: a tool call or a
        broken `final` that is not quoted, or a tool call anywhere that does not parse.
        """
        assert parse(before + '\nFINAL>>> Done.').content == 'Done.'

    def test_code_that_passes_a_name_and_arguments_is_an_answer(self):
        """The object is not the reply's first and has a word before it on its line: it is code, not a tool call that lost its type."""
        ask, _feedback = scripted(CODE_WITH_A_NAME_AND_ARGS)

        assert reply._run_model_turn(ask).content == CODE_WITH_A_NAME_AND_ARGS

    def test_a_marker_with_nothing_after_it_leaves_a_final_envelope_that_parses_as_the_answer(self):
        """Only a `final` envelope: a quoted tool call before a bare marker does not run and is not an answer."""
        assert parse('{"type":"final","content":"42"}\n' + FINAL_SENTINEL).content == '42'
        assert parse('Earlier ' + TOOL_CALL + ' returned 5.\n' + FINAL_SENTINEL) is None

    @pytest.mark.parametrize(
        'before',
        [
            # A tool call that is not the first object does not run, and its claim is not delivered either.
            '{"note":"planning"}\n' + TOOL_CALL,
            # A name and its arguments with no "type" is a call that will not run.
            '{"name":"crm.create","args":{}}',
            'Calling it:\n{"name":"crm.create","args":{"name":"Acme"}}',
            # A call too broken to parse is still one, with its type last or with none.
            '{"name":"notes.save","args":{"text":"He said "hi""},"type":"tool_call"}',
            '{"name":"crm.create","args":{"note":"a "quoted" word"}}',
            # The same pretty-printed, its type last: every line up to the closing brace is the call's.
            PRETTY_BROKEN_TOOL_CALL,
            PRETTY_BROKEN_TOOL_CALL.replace('\n', '\r\n'),
            '{\n"name": "crm.create",\n"args": {"note": "a "quoted" word"}\n}',
            '{"name":"crm.\\u0063reate","args":{"note":"a "quoted" word"}}',
            'Creating.\n{"name":"crm.create","type":"tool_call","args":{"note":"a "b" c"}}',
            # Its first member on the line of its brace, a comment there, or an object among its members.
            '{ "name": "crm.create",\n  "args": {"note": "a "quoted" word"},\n  "type": "tool_call" }',
            '{ // call\n  "name": "crm.create",\n  "args": {"note": "a "quoted" word"},\n  "type": "tool_call"\n}',
            '{\n"meta": {\n"x": 1\n},\n"name": "crm.create",\n"args": {"note": "a "quoted" word"},\n"type": "tool_call"\n}',
            # A call that does not parse is one inside a sentence too, on one line or on several.
            'Creating it now: ' + BROKEN_TOOL_CALL,
            'Calling: ' + PRETTY_BROKEN_TOOL_CALL,
            'Calling: {"name":"crm.create","args":{"note":"a "quoted" word"}}',
            # A stray quote puts the reading out of step. What the text names after it then decides:
            # a tool call's type, or the arguments of an object that has a name and no type.
            '{\n  "name": "crm."create",\n  "args": {"name": "Acme"},\n  "type": "tool_call"\n}',
            '{\n  "name": "crm."create",\n  "args": {"name": "Acme"}\n}',
            '{"args": {"src": "print("}")"}, "name": "code.run", "type": "tool_call"}',
            # Inside a second pair of braces it is still the call.
            '{' + TOOL_CALL + '}',
            # An object of another type that never closes, or has a quote out of place, does not take
            # the call after it with it.
            '{"type":"note","draft":[\n' + TOOL_CALL,
            'Schema: {"type": "object", "properties": {\n' + BROKEN_TOOL_CALL,
            '{"type":"text","text":"use "{" here"}\n' + TOOL_CALL,
            # A brace that opens no object hides nothing after it: a block of code that was never closed,
            # a lone brace, a brace in a sentence with an odd quote in it or with the call behind it.
            '```c\nint main()\n{\n    return 0;\n```\n' + TOOL_CALL,
            '{\n' + TOOL_CALL,
            'Sizes like {12" pipe} are common.\n{"type":"tool_call","name":"grep","args":{"pattern":"^}"}}',
            'The `{` key opens a block. Searching: ' + BROKEN_TOOL_CALL,
            # A call with no type and no word after it stands as written, whatever comes before it on the line.
            'Calling it: {"name":"crm.create","args":{}}',
            # A comment does not make it less of a call, with its type or without.
            '{\n  // create it\n  "name": "crm.create",\n  "args": {"name": "Acme"}\n}',
            # Written as a JavaScript object or a Python dict, its type right after the brace.
            '{type: "tool_call", name: "crm.get_deal", args: {deal_id: 42}}',
            "{'type': 'tool_call', 'name': 'crm.create', 'args': {'name': 'Acme'}}",
            # Wrapped in an object that does not parse for a comment: the wrapper's own text names the call.
            '{\n  "step": 1, // one\n  "call":\n  ' + TOOL_CALL + '\n}',
        ],
    )
    def test_a_claim_after_a_tool_call_that_does_not_run_is_not_delivered(self, before):
        """
        The marker line is a claim about the call: one that is not quoted, or one anywhere that
        does not parse. The reply is retried.
        """
        assert parse(before + '\nFINAL>>> Created.') is None

    def test_a_tool_call_after_another_object_is_asked_for_again(self):
        """The retry must not point that reply at the sentinel: the claim alone would then be delivered."""
        raw = '{"note":"planning"}\n' + TOOL_CALL + '\nFINAL>>> Created.'

        assert reply._parse_failure_hint(raw).endswith('do not answer in prose.')

    @pytest.mark.parametrize('wrapped', ['[' + TOOL_CALL + ']', '```json [' + TOOL_CALL + ']\n```'])
    def test_a_tool_call_in_an_array_keeps_its_stacked_final_out_too(self, wrapped):
        assert parse(wrapped + STACKED_FINAL).tool_calls[0]['name'] == 'crm.create'

    @pytest.mark.parametrize('before', ['{"type":"final","content":"old"}', '{"type":"final","content":"old"} Done.'])
    def test_a_marker_after_a_final_envelope_that_parses_is_still_the_sentinel(self, before):
        """An envelope that parses is finished. Also when the answer after the marker ends the way an envelope does."""
        assert parse(before + '\nFINAL>>> {"company":"Acme"}').content == '{"company":"Acme"}'

    @pytest.mark.parametrize(
        'raw',
        [
            # The line may be the answer's own text ...
            '{"type":"final","content":"Example:\nFINAL>>> sample"}',
            # ... or the sentinel after an envelope that had already closed.
            '{"type":"final","content":"an "old" one"} Done.\nFINAL>>> {"company":"Acme"}',
            '{"type":"final","content":"an "old" one"}\nFINAL>>> Done.',
        ],
    )
    def test_a_marker_line_in_or_after_a_broken_final_envelope_is_retried(self, raw):
        """
        Unescaped content cannot say which quote and brace were the envelope's own, so neither reading
        can be trusted. The hint sends the answer to the marker, where nothing is ambiguous.
        """
        assert parse(raw) is None
        assert reply._salvage_final_content(raw) is None
        assert f'send the answer as {FINAL_SENTINEL}' in reply._parse_failure_hint(raw)

    @pytest.mark.parametrize(
        'raw',
        [
            '{"type":"final","content":"Example:\nFINAL>>> partial',
            # An escaped quote and a brace in the content close nothing.
            '{"type":"final","content":"see {\\"k\\":\\"v\\"} and\nFINAL>>> partial',
            # The same with content that is an object, and with the members the other way round.
            '{"type":"final","content":{"note":"Example:\nFINAL>>> partial',
            '{"content":{"note":"Example:"},"type":"final","more":"x\nFINAL>>> partial',
            # A line of prose before the envelope, or an array around it, changes nothing.
            'Here is the result:\n{"type":"final","content":"Example:\nFINAL>>> partial',
            '[{"type":"final","content":"Example:\nFINAL>>> partial',
        ],
    )
    def test_a_marker_line_inside_an_envelope_that_never_closes_is_not_an_answer(self, raw):
        """The reply is a cut-off envelope, whatever one of its lines starts with."""
        assert parse(raw) is None

    @pytest.mark.parametrize(
        'after',
        [
            '{"type":"final","content":"Acme reported revenue of 12',
            '{"type":"final","content":"a "b" c"} Hope that helps!',
            # Cut off inside content that is an object, and with the members the other way round.
            '{"type":"final","content":{"company":"Acme"',
            '{"content":"Acme reported revenue","type":"final"',
            # A type named inside the content does not make it something else, in either member order.
            '{"type":"final","content":{"type":"tool_call","note":"unfinished',
            '{"content":{"type":"tool_call","note":"unfinished"},"type":"final"',
        ],
    )
    def test_an_envelope_that_was_cut_off_after_the_marker_is_not_an_answer(self, after):
        """It is retried, as the same reply is without the marker. Delivered, it was a partial answer inside the protocol."""
        assert parse(FINAL_SENTINEL + ' ' + after) is None

    def test_a_marker_after_an_object_content_envelope_that_closed_is_still_the_sentinel(self):
        raw = '{"type":"final","content":{"old":true}}\nFINAL>>> {"company":"Acme"}'

        assert answer_of(parse(raw)) == '{"company":"Acme"}'

    @pytest.mark.parametrize(
        'before',
        [
            '{"type":"final","content":"old"}',
            '{"type":"final","content":"old"} Done.',
            '{"type":"final","content":"old","done":true}',
        ],
    )
    def test_a_marker_after_a_final_envelope_that_already_closed_is_still_the_sentinel(self, before):
        """An envelope that parses has closed for certain. Also when the answer after the marker ends the way an envelope does."""
        assert parse(before + '\nFINAL>>> {"company":"Acme"}').content == '{"company":"Acme"}'

    @pytest.mark.parametrize(
        'raw',
        [
            # Closed, with a word of prose after it? Or still open, with a quote and a brace of its own?
            '{"type":"final","content":"an "old" one"} Done.\nFINAL>>> {"company":"Acme"}',
            # The same question when the quote and brace are the last thing before the marker line.
            '{"type":"final","content":"an "old" one"}\nFINAL>>> {"company":"Acme"}',
            '{"type":"final","content":"Example: {"k":"v"}\nFINAL>>> partial',
            '{"type":"final","content":"Example: {"k":"v"} is an object.\nFINAL>>> is the marker"}',
            '{"type":"final","content":"Example: {"k":"v"} and\nFINAL>>> partial',
        ],
    )
    def test_a_marker_after_a_broken_envelope_that_may_have_closed_is_not_read(self, raw):
        """
        Unescaped content cannot say which quote and brace were the envelope's own. Reading the marker
        delivered the tail of a partial answer. Reading the envelope delivered both parts as one. The
        reply is retried, and the hint sends the answer to the marker, where nothing is ambiguous.
        """
        assert parse(raw) is None
        assert f'send the answer as {FINAL_SENTINEL}' in reply._parse_failure_hint(raw)


# ---------------------------------------------------------------------------
# JSON envelopes
# ---------------------------------------------------------------------------


class TestJsonEnvelope:
    def test_several_calls_in_one_reply_are_refused(self):
        """The prompt never offered the form, and the node does not start running calls concurrently because of it."""
        assert parse(PARALLEL_CALLS) is None

    def test_a_well_formed_final_is_still_accepted(self):
        assert answer_of(parse('{"type":"final","content":"All done."}')) == 'All done.'

    def test_a_final_with_an_escaped_json_answer_is_unescaped(self):
        raw = json.dumps({'type': 'final', 'content': ANSWER_JSON})

        assert parse(raw).content == ANSWER_JSON

    def test_a_final_whose_content_is_an_object_comes_back_as_json(self):
        """#3367 case C. It used to come back as Python's repr of the dict, which is not JSON."""
        turn = parse('{"type":"final","content":' + ANSWER_JSON + '}')

        assert turn.content == ANSWER_JSON
        assert json.loads(turn.content) == {'company': 'Acme', 'revenue': 1200}

    def test_a_final_whose_content_is_a_list_comes_back_as_json(self):
        turn = parse('{"type":"final","content":[{"city":"Zürich","ok":true,"note":null}]}')

        assert turn.content == '[{"city": "Zürich", "ok": true, "note": null}]'

    @pytest.mark.parametrize('content, text', [('true', 'true'), ('42', '42'), ('1.5', '1.5'), ('null', '')])
    def test_a_final_whose_content_is_a_scalar_comes_back_as_json(self, content, text):
        """`true` stays `true`, not Python's `True`. A null content is an empty answer, as before."""
        assert parse('{"type":"final","content":' + content + '}').content == text

    def test_a_tool_call_parses(self):
        turn = parse('{"type":"tool_call","name":"srv.tool","args":{"a":1}}')

        assert turn.content == ''
        assert [(c['type'], c['name'], c['args']) for c in turn.tool_calls] == [('tool_call', 'srv.tool', {'a': 1})]

    def test_tool_call_ids_are_opaque_and_distinct(self):
        raw = '{"type":"tool_call","name":"srv.tool","args":{}}'

        first, second = parse(raw).tool_calls[0]['id'], parse(raw).tool_calls[0]['id']

        assert re.fullmatch(r'call_[0-9a-f]{12}', first)
        assert first != second

    def test_tool_call_args_default_to_an_empty_dict(self):
        assert parse('{"type":"tool_call","name":"srv.ping"}').tool_calls[0]['args'] == {}

    def test_null_tool_call_args_are_an_empty_dict(self):
        assert parse('{"type":"tool_call","name":"srv.ping","args":null}').tool_calls[0]['args'] == {}

    @pytest.mark.parametrize(
        'args, expected',
        [
            ('"hello"', {'input': 'hello'}),
            ('[1, 2]', {'input': [1, 2]}),
            # A false, 0 or empty value is still what the model sent, and still reaches the tool.
            ('false', {'input': False}),
            ('0', {'input': 0}),
            ('""', {'input': ''}),
            ('[]', {'input': []}),
        ],
    )
    def test_tool_call_args_that_are_not_an_object_are_wrapped(self, args, expected):
        turn = parse('{"type":"tool_call","name":"srv.echo","args":' + args + '}')

        assert turn.tool_calls[0]['args'] == expected

    @pytest.mark.parametrize(
        'raw, name',
        [
            (
                'I will list the labels first.\n{"type":"tool_call","name":"gmail.label_list","args":{}}',
                'gmail.label_list',
            ),
            ('```json\n{"type":"tool_call","name":"t","args":{}}\n```', 't'),
            # A second object stacked onto the first is a duplicate or a made-up `final`: only the first counts.
            ('{"type":"tool_call","name":"a.one","args":{}}\n{"type":"final","content":"done"}', 'a.one'),
        ],
    )
    def test_a_tool_call_is_found_inside_noise(self, raw, name):
        assert parse(raw).tool_calls[0]['name'] == name

    @pytest.mark.parametrize(
        'raw',
        [
            '[' + TOOL_CALL + ']',
            '[' + TOOL_CALL + ',{"type":"tool_call","name":"b.two","args":{}}]',
            '[' + TOOL_CALL + ',{"type":"tool_call","name":"b.two","args":{}}] Done.',
            'Here are the calls: [' + TOOL_CALL + ',{"type":"tool_call","name":"b.two","args":{}}]',
        ],
    )
    def test_the_first_object_of_an_array_is_the_envelope(self, raw):
        """As it always was in this node, with or without text around the array. Refusing it failed runs that work."""
        assert [c['name'] for c in parse(raw).tool_calls] == ['crm.create']

    def test_a_final_wrapped_in_an_array_is_the_answer(self):
        assert answer_of(parse('[{"type":"final","content":"ok"}]')) == 'ok'

    @pytest.mark.parametrize(
        'raw',
        [
            # The object on the fence's own line.
            '```json ' + TOOL_CALL + '\n```',
            # A fenced note first, then the call.
            '```\nnote\n```\n' + TOOL_CALL,
        ],
    )
    def test_a_tool_call_is_found_whatever_the_fence_looks_like(self, raw):
        assert parse(raw).tool_calls[0]['name'] == 'crm.create'

    def test_a_final_in_a_fence_that_never_closes_keeps_the_fence_in_its_content(self):
        raw = '```json\n{"type":"final","content":"Use:\\n```py\\nprint(1)\\n```"}'

        assert answer_of(parse(raw)) == 'Use:\n```py\nprint(1)\n```'

    @pytest.mark.parametrize(
        'raw, content',
        [
            ('Sure, here is the result:\n{"type":"final","content":"ok"}', 'ok'),
            ('{"type":"final","content":"done"} Here is my explanation.', 'done'),
        ],
    )
    def test_a_final_is_found_inside_noise(self, raw, content):
        assert parse(raw).content == content

    @pytest.mark.parametrize(
        'raw',
        [
            'not json at all',
            '',
            '["array", "not", "object"]',
            '{"type":"unknown","data":"x"}',
            '{"type":"tool_call","name":"","args":{}}',
            '{"type":"tool_call","args":{"a":1}}',
            None,
            42,
        ],
    )
    def test_anything_else_is_refused(self, raw):
        assert parse(raw) is None

    def test_a_bare_json_object_is_refused_not_delivered(self):
        """#3367 case D. It may be a tool call that lost its "type", so it is never taken as the answer."""
        assert parse(ANSWER_JSON) is None


# ---------------------------------------------------------------------------
# Salvage of a `final` envelope that does not parse
# ---------------------------------------------------------------------------


class TestSalvage:
    def test_an_unparseable_final_envelope_gives_its_answer(self):
        turn = parse(BROKEN_FINAL)

        assert turn.content.startswith("Here's what I found:")
        # The escapes that were right are still honoured ...
        assert '\n\n| Contact |' in turn.content
        # ... and the stray quote that broke the envelope survives as itself.
        assert 'no org named "EARTH" found' in turn.content
        assert turn.tool_calls == []

    def test_a_json_answer_with_unescaped_quotes_is_recovered_exactly(self):
        """#3367 case A: the structured answer every model writes with bare quotes."""
        turn = parse('{"type":"final","content":"' + ANSWER_JSON + '"}')

        assert turn.content == ANSWER_JSON

    def test_a_json_answer_pasted_unescaped_keeps_its_own_escapes(self):
        """
        The answer is a JSON document with a quoted word and a line break inside its values, pasted
        into the envelope as it is. Its backslashes are its own. Undoing them delivered invalid JSON.
        """
        answer = {'company': 'Acme Corp', 'quote': 'Its CEO called it a "record" year.', 'note': 'one\ntwo'}
        document = json.dumps(answer)

        turn = parse('{"type":"final","content":"' + document + '"}')

        assert turn.content == document
        assert json.loads(turn.content) == answer

    def test_a_fenced_json_answer_pasted_unescaped_keeps_its_own_escapes(self):
        """The same document in a markdown fence, which is how models like to write JSON."""
        document = json.dumps({'company': 'Acme Corp', 'quote': 'Its CEO called it a "record" year.'})
        fenced = '```json\n' + document + '\n```'

        turn = parse('{"type":"final","content":"' + fenced + '"}')

        assert turn.content == fenced
        assert json.loads(document) == {'company': 'Acme Corp', 'quote': 'Its CEO called it a "record" year.'}

    def test_prose_with_a_stray_quote_still_has_its_escapes_undone(self):
        """Content that is not a JSON document was escaped for the envelope, apart from the quote that broke it."""
        assert (
            parse('{"type":"final","content":"Line one.\\nShe said "no" twice."}').content
            == 'Line one.\nShe said "no" twice.'
        )

    def test_a_literal_line_break_in_the_content_is_kept(self):
        """#3367 case F. JSON forbids a raw line break inside a string."""
        assert parse('{"type":"final","content":"Line one.\nLine two."}').content == 'Line one.\nLine two.'

    def test_whitespace_before_the_closing_brace_is_allowed(self):
        assert parse('{ "type": "final", "content": "a "b" c"\n}\n').content == 'a "b" c'

    @pytest.mark.parametrize(
        'raw',
        [
            CUT_OFF_FINAL,
            # The content's quote closed but the object did not.
            '{"type":"final","content":"Acme reported "revenue" of 1200"',
            # Cut off inside a JSON answer, after an inner object closed.
            '{"type":"final","content":"{"items": [{"name": "x"}, {"name": "y',
        ],
    )
    def test_an_envelope_that_does_not_close_is_not_salvaged(self, raw):
        """#3367 case I. A reply cut off mid-answer is not delivered as a finished one."""
        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None

    def test_a_broken_envelope_with_text_after_it_is_retried_not_salvaged(self):
        """
        The price of telling a cut-off answer from a finished one: in unescaped content, only the end of
        the reply says which `"}` is the envelope's own. The retry is pointed at the sentinel.
        """
        raw = '{"type":"final","content":"No org named "EARTH" was found."} Hope that helps!'

        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None
        assert f'send the answer as {FINAL_SENTINEL}' in reply._parse_failure_hint(raw)

    def test_a_reply_cut_exactly_after_an_inner_closing_still_reads_as_closed(self):
        """The known limit of the same check, pinned so a change to it is a decision and not an accident."""
        assert parse('{"type":"final","content":"Here: {"a":"b"}').content == 'Here: {"a":"b'

    def test_a_reply_cut_off_after_an_escaped_quote_and_a_brace_is_not_closed(self):
        """The closing quote is never escaped, so this one is the answer's own and the reply was cut off there."""
        raw = '{"type":"final","content":"The result is {\\"a\\": \\"b\\"}'

        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None

    def test_an_escaped_backslash_before_the_closing_quote_still_closes(self):
        assert parse('{"type":"final","content":"a "b" path C:\\\\"}').content == 'a "b" path C:\\'

    @pytest.mark.parametrize(
        'raw',
        [
            '{"type":"final","content":"a "b"","note":"z"}',
            '{"type":"final","content":"a "b" c", "confidence": "high"}',
            '{"type":"final","content":"a "b"","note":"z "w""}',
            '{"type":"final","content":"a "b"","note":"z "w"","extra":"other"}',
        ],
    )
    def test_a_member_after_the_content_is_not_delivered_with_the_answer(self, raw):
        """The content ended before the reply did. Reading on to the last quote and brace delivered the other member too."""
        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None
        assert f'send the answer as {FINAL_SENTINEL}' in reply._parse_failure_hint(raw)

    @pytest.mark.parametrize(
        'answer',
        [
            # The structured answer of #3367 with a fence or a lead-in, and one with text after it.
            '```json\n{"company":"Acme","stage":"won"}\n```',
            'Result: {"company": "Acme", "revenue": 1200}',
            '[{"a":"x","b":"y"}] is the list.',
            # A list of quoted words, and a quoted word before a colon.
            'Say "yes", "no" or "maybe".',
            'Either "yes", "no": pick one.',
        ],
    )
    def test_json_and_quoted_words_inside_the_answer_are_not_taken_for_a_member(self, answer):
        """Only text that reads as the envelope's other members, up to its closing brace, ends the content early."""
        assert parse('{"type":"final","content":"' + answer + '"}').content == answer

    def test_a_fenced_envelope_is_recovered_like_a_bare_one(self):
        """Models fence JSON whatever the prompt says. The fence is not part of the answer."""
        raw = '```json\n{"type":"final","content":"No org named "EARTH" was found."}\n```'

        assert answer_of(parse(raw)) == 'No org named "EARTH" was found.'

    def test_a_fenced_envelope_that_was_cut_off_is_not_salvaged(self):
        raw = '```json\n{"type":"final","content":"Acme reported "revenue" of 12'

        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None

    @pytest.mark.parametrize(
        'second',
        [
            '{"type":"final","content":"second"}',
            '{"content":"second","type":"final"}',
            '{"type":"final"}',
            # Its type decides wherever it comes, also after content that is no string.
            '{"content":42,"type":"final"}',
            '{"content":{"a":1},"note":true,"type":"final"}',
        ],
    )
    def test_a_second_envelope_stacked_after_a_broken_one_is_not_its_content(self, second):
        """Its closing would otherwise be taken for the first one's, and the person shown both envelopes."""
        raw = '{"type":"final","content":"a "b" c"}\n' + second

        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None

    def test_an_envelope_quoted_later_in_the_answer_does_not_make_the_object_before_it_one(self):
        """The object right after the closing decides. Reading on to a later example refused a finished answer."""
        raw = '{"type":"final","content":"Before {"a":"b"} {"c":"d"}; schema {"type":"final"}; done."}'

        assert parse(raw).content == 'Before {"a":"b"} {"c":"d"}; schema {"type":"final"}; done.'

    def test_an_object_that_is_no_envelope_after_a_closing_is_part_of_the_answer(self):
        """Only a second envelope makes a reply two envelopes. An answer may hold one JSON object after another."""
        raw = '{"type":"final","content":"Before {"a":"b"} {"c":"d"} after "it"."}'

        assert parse(raw).content == 'Before {"a":"b"} {"c":"d"} after "it".'

    @pytest.mark.parametrize(
        'text, at, escaped',
        [('a"', 1, False), ('a\\"', 2, True), ('a\\\\"', 3, False), ('\\\\\\"', 3, True), ('"', 0, False)],
    )
    def test_a_quote_is_escaped_by_an_odd_number_of_backslashes(self, text, at, escaped):
        assert reply._is_escaped(text, at) is escaped

    def test_a_malformed_tool_call_is_never_salvaged(self):
        """Rescuing one would turn work the agent meant to do into a sentence saying it was done."""
        assert reply._salvage_final_content(BROKEN_TOOL_CALL) is None
        assert parse(BROKEN_TOOL_CALL) is None

    def test_ordinary_prose_is_left_alone(self):
        assert reply._salvage_final_content('I could not do that.') is None

    def test_unescaping_handles_the_escapes_that_were_right(self):
        assert reply._unescape_json_string_body('a\\nb\\tc\\"d\\\\e\\u00e9') == 'a\nb\tc"d\\eé'

    def test_unescaping_joins_a_surrogate_pair_into_one_character(self):
        """JSON spells an emoji as two escapes. Decoded apart they are lone surrogates, which do not encode."""
        assert reply._unescape_json_string_body('\\uD83D\\uDE00') == '😀'
        recovered = reply._unescape_json_string_body('all done \\uD83D\\uDE00, shipping')
        assert recovered == 'all done 😀, shipping'
        assert recovered.encode('utf-8').decode('utf-8') == recovered

    def test_unescaping_preserves_a_lone_high_surrogate_as_escape_text(self):
        assert reply._unescape_json_string_body('\\uD83Dx') == '\\uD83Dx'

    def test_unescaping_passes_through_what_it_does_not_recognise(self):
        """A lone backslash is far likelier to be a Windows path than a mistake."""
        assert reply._unescape_json_string_body('C:\\Users\\x') == 'C:\\Users\\x'

    @pytest.mark.parametrize(
        'body', ['bad \\u-001 here', 'bad \\u+1f4 here', 'bad \\u 041 here', 'bad \\u1_00 here', 'cut \\u00']
    )
    def test_unescaping_takes_only_four_hex_digits_as_a_unicode_escape(self, body):
        """`int(x, 16)` also takes a sign, a space and an underscore: one raised, the others decoded a character nobody wrote."""
        assert reply._unescape_json_string_body(body) == body

    def test_unescaping_keeps_a_high_surrogate_apart_from_a_malformed_low_one(self):
        assert reply._unescape_json_string_body('\\uD83D\\u+E00') == '\\uD83D\\u+E00'

    def test_a_malformed_unicode_escape_does_not_end_the_turn(self):
        """It raised out of the parser, so the turn failed on the first reply with no retry."""
        ask, feedback = scripted('{"type":"final","content":"a "b" \\u-001 c"}')

        assert reply._run_model_turn(ask).content == 'a "b" \\u-001 c'
        assert len(feedback) == 1


# ---------------------------------------------------------------------------
# The retry hint
# ---------------------------------------------------------------------------


class TestRetryHint:
    def test_names_the_break_and_points_a_broken_answer_at_the_sentinel(self):
        hint = reply._parse_failure_hint(BROKEN_FINAL)

        assert 'not valid JSON' in hint
        assert 'at character' in hint
        # It quotes the text at the break, so the model can see the stray quote.
        assert 'EARTH' in hint
        assert f'send the answer as {FINAL_SENTINEL}' in hint

    @pytest.mark.parametrize('raw', ['', '   ', None])
    def test_an_empty_reply_is_called_empty(self, raw):
        assert reply._parse_failure_hint(raw) == 'Your last output was empty.'

    def test_a_bare_json_object_is_asked_for_after_the_sentinel(self):
        """#3367 case D. The hint used to say only that the shape was wrong, with no way to answer."""
        hint = reply._parse_failure_hint(ANSWER_JSON)

        assert 'not one of the allowed shapes' in hint
        assert f'write {FINAL_SENTINEL} followed by the JSON' in hint
        # It may have been a tool call that lost its "type", so that way out is named too.
        assert '{"type":"tool_call","name":"server.tool","args":{...}}' in hint

    @pytest.mark.parametrize('raw', ['{"type":"task","description":"..."}', '[' + ANSWER_JSON + ']'])
    def test_other_valid_json_gets_the_same_two_ways_out(self, raw):
        hint = reply._parse_failure_hint(raw)

        assert 'not one of the allowed shapes' in hint
        assert FINAL_SENTINEL in hint

    def test_a_broken_tool_call_is_told_to_repair_the_tool_call(self):
        """The hint must not talk the model out of the work: no sentinel for a broken call."""
        hint = reply._parse_failure_hint(BROKEN_TOOL_CALL)

        assert 'Generate the required tool call' in hint
        assert 'do not answer in prose' in hint
        assert FINAL_SENTINEL not in hint

    def test_a_broken_tool_call_with_a_bare_marker_after_it_is_told_to_repair_the_call(self):
        """The parser does not read a marker stacked onto a call, so the hint must not ask for an answer after it."""
        hint = reply._parse_failure_hint(BROKEN_TOOL_CALL + '\n' + FINAL_SENTINEL)

        assert 'not valid JSON' in hint
        assert hint.endswith(
            'Generate the required tool call from the task and tool schema as one valid JSON object; do not answer in prose.'
        )
        assert 'Write the answer after' not in hint

    @pytest.mark.parametrize(
        'text, kind',
        [
            # The type the envelope opens with, whatever its members hold.
            ('{"type":"final","content":{"type":"tool_call","note":"unfin', 'final'),
            ('Sure.\n{"type":"tool_call","name":"t","args":{"a":"x "y" z"}}', 'tool_call'),
            # Read as JSON would read it, escapes included.
            ('{"type":"tool\\u005fcall","name":"t","args":{"a":"x "y" z"}}', 'tool_call'),
            ('{"type":"fin\\u0061l","content":"cut off', 'final'),
            # A type that is no envelope's is none, whatever is nested under it.
            ('{"type":"task","args":{"type":"tool_call","x":"a "b" c"}}', None),
            # Text that mentions a type with no object opening on it is not an attempt.
            ('Answer: set "type": "final" in config.', None),
            # The object's own type, wherever it comes among its members.
            ('{"content":{"type":"tool_call","note":"x"},"type":"final"', 'final'),
            ('{"args":{"type":"final","note":"a "quoted" word"},"type":"tool_call","name":"crm.create"}', 'tool_call'),
            ('{"name":"crm.create","type":"tool_call","args":{"type":"final","note":"a "quoted" word"}}', 'tool_call'),
            # A tool call written as a JavaScript object, its keys unquoted, is one by the type right after its brace.
            ('{type: "tool_call", name: "crm.get_deal", args: {deal_id: 42}}', 'tool_call'),
            ('{type: "tool_call", name: "crm.get_deal"}', 'tool_call'),
            # With no type it is an object literal, as code has them.
            ('{name: "crm.get_deal", args: {deal_id: 42}}', None),
            # An unquoted type that names no envelope, and the word args in a sentence, are prose.
            ('{type: "object"} is the JSON Schema root.', None),
            ('{type: "final", content: "cut off', 'final'),
            ('{x} is a set. Its args: none.', None),
            ('{x} is a set, args: none.', None),
            # An unquoted type that is no tool call's does not hide the broken call after it.
            (
                'The field is {type: "string"}. Calling: {"type":"tool_call","name":"t","args":{"a":"x "y" z"}}',
                'tool_call',
            ),
            # A `final` named in an object inside a sentence is prose.
            ('Set msg = {"type": "final", "content": text} before returning.', None),
            # A broken tool call is one in any member order, on a line of its own or inside a sentence.
            ('Calling: {"name":"crm.create","args":{"note":"a "b" c"},"type":"tool_call"}', 'tool_call'),
            ('Calling: {"name":"crm.create","args":{"note":"a "b" c"}}', 'tool_call'),
            # A stray quote puts the reading out of step, and the types named after it decide: a tool call's first.
            ('{"args":{"type":"final","note":"5" tall"},"type":"tool_call","name":"crm.create"}', 'tool_call'),
            ('{"content":"5" tall","type":"final"}', 'final'),
            # A name that is no string is not a tool's, with arguments or without.
            ('{"name": {"first": "x"}, "args": ["a "b" c"]}', None),
            ('Sure.\n{"name":"crm.create","type":"tool_call","args":{"note":"a "b" c"}}', 'tool_call'),
            ('{"name":"crm.create","args":{"note":"a "quoted" word"}}', 'tool_call'),
            (PRETTY_BROKEN_TOOL_CALL, 'tool_call'),
            # A broken tool call is one wherever it sits, and in a Python dict's quotes too.
            ('Creating it now: {"type":"tool_call","name":"t","args":{"a":"x "y" z"}}', 'tool_call'),
            ("{'type': 'tool_call', 'name': 'crm.create', 'args': {'name': 'Acme'}}", 'tool_call'),
            ("{'name': 'crm.create', 'args': {'name': 'Acme'}, 'type': 'tool_call'}", None),
            # The first object the reply parses to counts wherever it sits, as the parser reads it.
            ('The format is {"type":"final","content":"x"} ok', 'final'),
            # A broken `final` that ends its line stands, and a call behind a brace that opens nothing is still one.
            ('Our API returns {\n  "type": "final",\n  "content": "text",\n}', 'final'),
            ('{\n{"type":"tool_call","name":"t","args":{"a":"x "y" z"}}', 'tool_call'),
            # An object that parses apart from a literal JSON does not have is read by what it holds, not by what follows it.
            ('The config {"name": "demo", "debug": tru} is wrong. Set "args": [] and "type": "tool_call".', None),
            # With a word before it on its line, an object in JavaScript's or Python's spelling is code.
            ('Creating it: {type: "tool_call", name: "crm.get_deal", args: {deal_id: 42}}', None),
            ("call = {'type': 'tool_call', 'name': 'search', 'args': {}}", None),
            # A call that parses and is quoted after another object is prose.
            ('Plan: {"note": 1} then {"type":"tool\\u005fcall","name":"t","args":{}} runs.', None),
            # Arguments with no name are not a tool call's, and neither are unquoted keys inside a sentence.
            ('{\n  "cmd": "run",\n  "args": ["--fast"]  // fast\n}', None),
            ('{name: "build", args: ["--fast"]}', None),
            ('Call run({name: "build", args: {fast: true}}) to start.', None),
            # A broken `final` on a line of its own after braces that are prose.
            ('Use {curly} here.\n{"content":"a "b" c","type":"final"', 'final'),
            # An envelope on a later line is, when the first object is none.
            ('{"note":"first"}\n{"type":"tool_call","name":"t","args":{"a":"x "y" z"}}', 'tool_call'),
            ('{"content":"abc', None),
            ('no braces at all', None),
            # The type right after the brace, with its colon missing or miswritten, or its key in curly
            # quotes or without its closing quote. Also after a word on its line.
            ('{"type" "tool_call", "name": "search", "args": {"q": "weather"}}', 'tool_call'),
            ('Action: {"type"="tool_call","name":"s","args":{}}', 'tool_call'),
            ('{"type"："tool_calls","calls":[]}', 'tool_calls'),
            ('Action: {“type”: "tool_call","name":"s","args":{}}', 'tool_call'),
            ('{"type: "tool_call","name":"s","args":{}}', 'tool_call'),
            # A key that lost its colon, or a comment's quoted word, before the type.
            ('Action: {"name" "s","type":"tool_call","args":{"q":"a"}}', 'tool_call'),
            ('{ /* "search" */ "type":"tool_call","name":"s","args":{"q":"a"}}', 'tool_call'),
            # A name and arguments with no type, on a line of their own after a brace that is prose.
            ('Use {curly} here.\n{"name":"crm.create","args":{}}', 'tool_call'),
            # Its own type decides, whatever is nested in its members.
            ('{"args":[{"type":"final"}],"type":"tool_calls","calls":[{"name":"a "b""}]}', 'tool_calls'),
            ('{"note":"x "y z","args":{"type":"tool_call"', 'tool_call'),
            (
                '{"note":"x "y z","content":{"type":"final"},"args":{"type":"tool_call"},"calls":{"type":"tool_calls"',
                'tool_call',
            ),
        ],
    )
    def test_what_an_unparsed_reply_set_out_to_be(self, text, kind):
        assert reply._attempted_kind(text) == kind

    @pytest.mark.parametrize(
        'text, members, rest, stray',
        [
            # Its own members, with the values that are strings. Not the ones nested in a value.
            (
                '{"type":"tool_call","name":"t","args":{"type":"final","n":[1]}} and more',
                {'type': 'tool_call', 'name': 't', 'args': None},
                ' and more',
                False,
            ),
            # Read as JSON reads them, escapes included.
            ('{"ty\\u0070e":"tool\\u005fcall","name":"a\\"b"}', {'type': 'tool_call', 'name': 'a"b'}, '', False),
            # A literal JSON does not have, comments and a trailing comma put no quote out of place.
            (
                '{ // a job\n"name": "demo", // its name\n"on": True, /* yes */ "z": "q" // end\n,}',
                {'name': 'demo', 'on': None, 'z': 'q'},
                '',
                False,
            ),
            # An object that never closes has no end. A string that never ends takes the rest with it.
            ('{"a": {"b": 1}', {'a': None}, None, False),
            ('{"a": 1, "b": "cut off }', {'a': None, 'b': None}, None, False),
            # A quote out of place: a string that is not followed, or not preceded, by what JSON has there.
            ('{"name": "crm."create", "args": {}}', {'name': 'crm.'}, None, True),
            ('{"args": {"src": "print("}")"}, "name": "x"}', {'args': None}, ', "name": "x"}', True),
            ('{"a": {"note": "5" tall"}, "b": 1}', {'a': None}, None, True),
            ('{"a": "b" c}', {'a': 'b'}, '', True),
            # A comment that never ends is cut off where it starts, like one that does.
            ('{"a": 1, /* never closed\n"b": 2}', {'a': None, 'b': None}, '', False),
            # A brace that is not followed by a key opens no object, and nothing more of it is read.
            ('{x} is a set', {}, ' is a set', False),
            ('{12" pipe} and {"type":"tool_call"}', {}, None, True),
            ('{\n{"type":"tool_call","name":"s","args":{}}', {}, None, False),
            ('{name: "x", args: {}}', {}, None, False),
            ('{"a", "b"}', {}, '', True),
            # A key that lost its colon is still the opening of an object. More than three strings are not.
            ('{"type" "tool_call", "name": "s", "args": {}}', {'name': 's', 'args': None}, '', True),
            ('{"a" "b" "c" "d" "name": "s"}', {}, None, False),
        ],
    )
    def test_the_members_an_object_carries_itself(self, text, members, rest, stray):
        """How an object that does not parse is still read, and what is no object at all."""
        found, end, out_of_place = reply._own_members(text, 0)

        assert found == members
        assert (None if end is None else text[end:]) == rest
        assert out_of_place is stray

    def test_a_cut_off_final_is_asked_for_as_an_answer_whatever_its_content_names(self):
        """The envelope's own type decides the hint. A tool call named inside the content asked for a tool call."""
        hint = reply._parse_failure_hint('FINAL>>> {"type":"final","content":{"type":"tool_call","note":"unfinished')

        assert 'Generate the required tool call' not in hint
        assert hint.endswith(f'send the answer as {FINAL_SENTINEL} followed by plain text.')

    def test_a_broken_envelope_after_the_marker_is_diagnosed_without_the_marker(self):
        """The envelope is what did not parse. Diagnosed with the marker in front of it, it broke at character 0."""
        hint = reply._parse_failure_hint(FINAL_SENTINEL + ' {"type":"final","content":"a "b" c"} Hope that helps!')

        assert 'at character 0' not in hint
        assert '"content":"a "b' in hint

    @pytest.mark.parametrize(
        'raw',
        ['{"name":"crm.create","args":{}}', 'Here is the result:\n{"name":"crm.create","args":{}}'],
    )
    def test_a_tool_call_that_lost_its_type_is_asked_for_again_as_a_tool_call(self, raw):
        """Pointing it at the sentinel would trade the work for a sentence about it."""
        hint = reply._parse_failure_hint(raw)

        assert 'not one of the allowed shapes' in hint
        assert hint.endswith(
            'Generate the required tool call from the task and tool schema as {"type":"tool_call","name":"server.tool","args":{...}}.'
        )
        assert FINAL_SENTINEL not in hint

    def test_a_claim_after_a_tool_call_that_lost_its_type_is_not_asked_for_as_an_answer(self):
        """Followed, that hint would deliver the claim on the next attempt."""
        hint = reply._parse_failure_hint('Calling it:\n{"name":"crm.create","args":{}}\nFINAL>>> Created.')

        assert hint.endswith('do not answer in prose.')
        assert 'send the answer as' not in hint

    def test_a_tool_call_of_the_wrong_shape_is_asked_for_again_as_a_tool_call(self):
        """Valid JSON, but it names no tool."""
        hint = reply._parse_failure_hint('{"type":"tool_call","name":"","args":{}}')

        assert 'not one of the allowed shapes' in hint
        assert 'Generate the required tool call from the task and tool schema as {"type":"tool_call"' in hint
        assert FINAL_SENTINEL not in hint

    @pytest.mark.parametrize(
        'raw', [PARALLEL_CALLS, '{"type":"tool_calls","calls":[]}', '{"calls":[],"type":"tool_calls"}']
    )
    def test_several_calls_in_one_reply_are_asked_for_one_at_a_time(self, raw):
        hint = reply._parse_failure_hint(raw)

        assert 'Send one tool call per reply, as {"type":"tool_call"' in hint
        assert FINAL_SENTINEL not in hint

    def test_a_bare_marker_line_at_the_end_of_a_cut_off_answer_is_not_asked_for_text_after_it(self):
        """The parser reads that line as part of the answer. Asking for text after it would lose what came before."""
        hint = reply._parse_failure_hint('{"type":"final","content":"Here is the long answer so far\n' + FINAL_SENTINEL)

        assert 'with no answer after it' not in hint
        assert 'not valid JSON' in hint
        assert hint.endswith(f'send the answer as {FINAL_SENTINEL} followed by plain text.')

    @pytest.mark.parametrize('raw', [FINAL_SENTINEL, 'Let me think.\n' + FINAL_SENTINEL + '  '])
    def test_a_sentinel_with_nothing_after_it_is_named_as_that(self, raw):
        """Not as invalid JSON at character 0, which tells a model that did write the marker nothing."""
        assert reply._parse_failure_hint(raw) == (
            f'Your last output ended at {FINAL_SENTINEL} with no answer after it. Write the answer after {FINAL_SENTINEL}.'
        )

    @pytest.mark.parametrize(
        'raw',
        [
            '```json\n' + BROKEN_TOOL_CALL + '\n```',
            'Sure, let me do that.\n' + BROKEN_TOOL_CALL,
            'Creating it now: ' + BROKEN_TOOL_CALL,
        ],
    )
    def test_the_break_is_found_inside_a_fence_and_after_a_line_of_prose(self, raw):
        """The position is the one in the JSON, where the model can see the stray quote, not character 0."""
        hint = reply._parse_failure_hint(raw)

        assert hint == reply._parse_failure_hint(BROKEN_TOOL_CALL)
        assert 'at character 67' in hint
        assert '"content":"a "quoted' in hint

    @pytest.mark.parametrize('raw', [CUT_OFF_FINAL, 'I think the answer is "42", probably.'])
    def test_a_cut_off_answer_and_plain_prose_are_pointed_at_the_sentinel(self, raw):
        assert FINAL_SENTINEL in reply._parse_failure_hint(raw)

    @pytest.mark.parametrize(
        'text, lost',
        [
            ('{"name":"crm.create","args":{}}', True),
            ('Sure.\n{"name":"crm.create","args":{"note":"a "quoted" word"}}', True),
            # A name written with a JSON escape is still a name.
            ('{"name":"crm.\\u0063reate","args":{"note":"a "quoted" word"}}', True),
            ('{"n\\u0061me":"crm.create","args":{"note":"a "quoted" word"}}', True),
            # With its type it is an ordinary tool call, and a name alone is not a call.
            ('{"type":"tool_call","name":"crm.create","args":{}}', False),
            ('{"args":{"note":"a "quoted" word"},"type":"tool_call","name":"crm.create"}', False),
            ('{"name":"crm.create"}', False),
            ('{"name":{"first":"x"},"args":{}}', False),
            # Members nested in a value are not the object's own.
            ('{"answer":{"name":"crm.create","args":{}},"note":"a "quoted" word"}', False),
        ],
    )
    def test_a_tool_call_that_lost_its_type_is_told_by_its_own_members(self, text, lost):
        assert reply._tool_call_without_type(text) is lost

    def test_a_broken_tool_call_stays_one_when_final_is_named_first(self):
        """A "type":"final" inside the arguments, ahead of the envelope's own type, does not turn the call into an answer."""
        raw = '{"args":{"type":"final","note":"a "quoted" word"},"type":"tool_call","name":"crm.create"}'

        hint = reply._parse_failure_hint(raw)

        assert 'Generate the required tool call' in hint
        assert FINAL_SENTINEL not in hint


def test_an_envelope_is_recognised_inside_a_markdown_fence():
    assert reply._looks_like_envelope('```json\n{"type":"tool_call"')
    assert reply._looks_like_envelope('  {"type":"tool_calls"')
    assert not reply._looks_like_envelope('I could not do that.')
    assert not reply._looks_like_envelope('{curly} braces are used in sets.')
    assert not reply._looks_like_envelope('{"a", "b"} is a set literal in Python.')
    assert reply._looks_like_envelope('{}')
    assert reply._looks_like_envelope("{'type': 'tool_call'}")
    assert reply._looks_like_envelope('{"customer\'s name": "Acme"}')
    assert not reply._looks_like_envelope('{a: 1} is an object literal in JavaScript.')
    assert not reply._looks_like_envelope('{name: value} pairs are written like this.')
    assert not reply._looks_like_envelope('[' + ANSWER_JSON + ']')
    assert not reply._looks_like_envelope('')
    assert not reply._looks_like_envelope(None)


# ---------------------------------------------------------------------------
# One model turn: the retry loop and what it ends on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('prefix, suffix', [('', ''), ('Working.\n', ''), ('Calling: ', ''), ('```json\n', '\n```')])
@pytest.mark.parametrize(
    'broken',
    [
        '{"name: "crm.get_deal", "type":"tool_call", "args":{"deal_id":42}}',
        '{name": "crm.get_deal", "type":"tool_call", "args":{"deal_id":42}}',
        '{""type": "tool_call", "name":"crm.get_deal", "args":{"deal_id":42}}',
        '{"args": "deal_id": 42}, "type":"tool_call", "name":"crm.get_deal"}',
        '{args": {"note":"a \\"quoted\\" word"}, "type":"tool_call", "name":"crm.get_deal"}',
        '{"args: {"note":"a \\"quoted\\" word"}, "type":"tool_call", "name":"crm.get_deal"}',
    ],
)
def test_a_damaged_first_key_or_early_closing_cannot_turn_a_call_into_a_claim(broken, prefix, suffix):
    """The adapter requests the same call again, then either run the repaired call or fail without its claim."""
    raw = prefix + broken + suffix + '\nFINAL>>> Deal 42 is won.'
    assert reply._parse_tool_call_envelope(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts'):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'Generate the required tool call' in feedback[1]
    repaired = '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}'
    ask, feedback = scripted(raw, repaired)
    turn = reply._run_model_turn(ask)
    assert turn.content == ''
    assert [(call['name'], call['args']) for call in turn.tool_calls] == [('crm.get_deal', {'deal_id': 42})]
    assert len(feedback) == 2


@pytest.mark.parametrize('raw', ['{type: "final", content: "Answer"}', "{'type': 'final', 'content': 'Answer'}"])
@pytest.mark.parametrize(
    'prefix, suffix', [('', ''), ('```json\n', '\n```'), ('FINAL>>> ', ''), ('', '\nFINAL>>> Done.')]
)
def test_a_final_with_unquoted_or_single_quoted_keys_is_retried(raw, prefix, suffix):
    """An invalid final is protocol, including after a marker; its raw envelope is not prose to deliver."""
    ask, feedback = scripted(prefix + raw + suffix)
    with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts'):
        reply._run_model_turn(ask)
    assert len(feedback) == 3


class TestRunModelTurn:
    def test_a_reply_that_parses_costs_one_call(self):
        ask, feedback = scripted(FINAL_SENTINEL + 'Done.')

        assert answer_of(reply._run_model_turn(ask)) == 'Done.'
        assert feedback == ['']

    def test_a_salvaged_answer_costs_one_call(self):
        """#3367 cases A, E and F took three calls and then gave up."""
        ask, feedback = scripted('{"type":"final","content":"' + ANSWER_JSON + '"}')

        assert reply._run_model_turn(ask).content == ANSWER_JSON
        assert len(feedback) == 1

    def test_the_second_attempt_can_follow_the_first_hint(self):
        """A broken tool call, the hint, the same call repaired: the turn ends in the call, in two attempts."""
        ask, feedback = scripted(BROKEN_TOOL_CALL, REPAIRED_TOOL_CALL)

        turn = reply._run_model_turn(ask)

        assert turn.tool_calls[0]['name'] == 'crm.note_create'
        assert turn.tool_calls[0]['args'] == {'content': 'a "quoted" note'}
        assert feedback == ['', '\n\nsystem: ' + reply._parse_failure_hint(BROKEN_TOOL_CALL)]
        assert FINAL_SENTINEL not in feedback[1]

    def test_a_bare_json_answer_recovers_once_the_hint_is_followed(self):
        """#3367 case D with a model that reads the hint: the JSON arrives, after the sentinel, on attempt two."""
        ask, feedback = scripted(ANSWER_JSON, FINAL_SENTINEL + ANSWER_JSON)

        assert reply._run_model_turn(ask).content == ANSWER_JSON
        assert len(feedback) == 2
        assert f'write {FINAL_SENTINEL} followed by the JSON' in feedback[1]

    def test_each_failed_attempt_adds_its_hint(self):
        ask, feedback = scripted('', 'Some prose.', FINAL_SENTINEL + 'Done.')

        assert reply._run_model_turn(ask).content == 'Done.'
        assert feedback[1] == '\n\nsystem: Your last output was empty.'
        assert feedback[2] == feedback[1] + '\n\nsystem: ' + reply._parse_failure_hint('Some prose.')

    def test_a_reply_is_read_without_its_surrounding_whitespace(self):
        """After the marker everything is the answer, so this is where the trimming of the reply shows."""
        ask, _ = scripted('\n  FINAL>>> Done.  \n')

        assert reply._run_model_turn(ask).content == 'Done.'

    def test_an_envelope_kept_after_the_hint_is_followed_is_still_unwrapped(self):
        """Attempt one has text after a broken envelope, so it is retried. Attempt two puts the envelope after the marker."""
        ask, feedback = scripted(
            '{"type":"final","content":"No org named "EARTH" was found."} Hope that helps!',
            'FINAL>>> {"type":"final","content":"No org named \\"EARTH\\" was found."}',
        )

        assert answer_of(reply._run_model_turn(ask)) == 'No org named "EARTH" was found.'
        assert len(feedback) == 2

    @pytest.mark.parametrize(
        'text, said',
        [
            (BROKEN_TOOL_CALL, 'not valid JSON'),
            (ANSWER_JSON, 'not one of the allowed shapes'),
            (CUT_OFF_FINAL, 'Unterminated string'),
            ('{"type":"tool_call","name":""}', 'not one of the allowed shapes'),
            ('', 'The last reply was empty.'),
            (None, 'The last reply was empty.'),
            # A tool call that never parsed is work that never ran, also after a line of prose and before a claim.
            ('Sure, let me do that.\n' + BROKEN_TOOL_CALL, 'not valid JSON'),
            (BROKEN_TOOL_CALL + STACKED_FINAL, 'not valid JSON'),
            ('Sure, let me do that.\n' + BROKEN_TOOL_CALL + STACKED_FINAL, 'not valid JSON'),
            # A cut-off answer is not prose to deliver either, with or without a line before it.
            ('Here is the answer:\n' + CUT_OFF_FINAL, 'Unterminated string'),
            # An envelope on a line of its own counts, also when the first object parses and is no envelope.
            ('Two objects.\n{"note":"first"}\n' + BROKEN_TOOL_CALL, 'not valid JSON'),
            # A member after the content: where the answer ended cannot be told, so it is not recovered.
            ('{"type":"final","content":"a "b"","note":"z"}', 'not valid JSON'),
            # An envelope the reply parses to counts wherever it sits. The error names the text after it.
            ('I will call {"name":"","type":"tool_call"} now.', 'not valid JSON'),
            # A broken tool call inside a sentence, and one written as a Python dict, are work that never ran.
            ('Creating it now: ' + BROKEN_TOOL_CALL, 'not valid JSON'),
            ("{'type': 'tool_call', 'name': 'crm.create', 'args': {'name': 'Acme'}}", 'not valid JSON'),
            # A tool call that lost its "type" is work that never ran, and a claim after it is not an answer.
            ('Here is the result:\n{"name":"crm.create","args":{}}', 'named a tool and its arguments with no "type"'),
            (
                'Calling it:\n{"name":"crm.create","args":{}}\nFINAL>>> Created.',
                'named a tool and its arguments with no "type"',
            ),
            (
                'Here is the result:\n{"name":"crm.create","args":{}}\nFINAL>>> Created.',
                'named a tool and its arguments with no "type"',
            ),
            # A tool call whose type lost its colon is work that never ran, with a claim after it or not.
            (
                '{"type" "tool_call", "name": "search", "args": {"q": "weather"}}',
                'named a tool and its arguments with no "type"',
            ),
            (
                '{"type" "tool_call", "name": "search", "args": {"q": "weather"}}\nFINAL>>> It is sunny.',
                'named a tool and its arguments with no "type"',
            ),
            ('Sure.\n{"name":"crm.create","type":"tool_call","args":{"note":"a "b" c"}}', 'not valid JSON'),
            # A tool call with unquoted keys is work that never ran, not prose.
            ('{type: "tool_call", name: "crm.get_deal", args: {deal_id: 42}}', 'not valid JSON'),
            ('{type: "tool_call", name: "crm.get_deal"}', 'not valid JSON'),
            # A reply that was cut off right after its brace is not prose.
            ('{', 'not valid JSON'),
            ('```json\n{', 'not valid JSON'),
            # A pretty-printed broken tool call is work that never ran, and the claim after it is not an answer.
            (PRETTY_BROKEN_TOOL_CALL + '\nFINAL>>> Created.', 'not valid JSON'),
            # A key with an apostrophe in it is still a key.
            ('{"customer\'s name": "Acme"}', 'not one of the allowed shapes'),
            # The marker alone is protocol text, not an answer.
            (FINAL_SENTINEL, f'ended at {FINAL_SENTINEL} with no answer after it'),
            ('Let me think.\n' + FINAL_SENTINEL, f'ended at {FINAL_SENTINEL} with no answer after it'),
        ],
    )
    def test_a_turn_with_nothing_to_deliver_fails(self, text, said):
        """
        The run then ends as an error. A broken tool call (work that never ran), a bare object, a
        cut-off answer and an empty reply are not answers, and neither is a sentence about giving up.
        """
        ask, feedback = scripted(text)

        with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts') as failure:
            reply._run_model_turn(ask)

        message = str(failure.value)
        assert said in message
        assert len(feedback) == reply._MAX_ATTEMPTS == 3
        # The error is read by a person, or by a parent agent's model as a tool result. It says what
        # was wrong and carries none of the instructions written for this model.
        assert 'The last reply ' in message
        for instruction in ('Your last output', 'Send ', 'Do not retype', 'To call a tool', 'Write the answer'):
            assert instruction not in message
        # It is logged and returned to the caller, so it quotes nothing of the reply either.
        assert 'It broke here' not in message

    @pytest.mark.parametrize(
        'text, asked_for, said',
        [
            (
                'Sure, creating it now.\n'
                '{"type":"tool\\u005fcall","name":"crm.create","args":{"note":"a "quoted" word"}}',
                'Generate the required tool call',
                'not valid JSON',
            ),
            (
                'Here is the answer:\n{"type":"fin\\u0061l","content":"Acme reported revenue of 12',
                f'send the answer as {FINAL_SENTINEL} followed by plain text',
                'Unterminated string',
            ),
        ],
    )
    def test_an_envelope_whose_type_is_spelled_with_an_escape_is_not_prose_to_deliver(self, text, asked_for, said):
        """
        Each hint took the reply for the envelope it is: the call was asked for again, the answer was
        asked for after the marker. The third copy fails the turn like the plain spelling does.
        """
        ask, feedback = scripted(text)

        with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts') as failure:
            reply._run_model_turn(ask)

        assert said in str(failure.value)
        assert len(feedback) == reply._MAX_ATTEMPTS == 3
        assert feedback[2].count(asked_for) == 2

    def test_the_text_around_the_break_goes_to_the_model_and_not_into_the_error(self):
        ask, feedback = scripted('{"type":"final","content":"Card 4111 belongs to Jane Roe, and')

        with pytest.raises(ValueError) as failure:
            reply._run_model_turn(ask)

        assert 'Card 4111' in feedback[1]
        assert 'Card 4111' not in str(failure.value)
        assert 'Unterminated string starting at, at character 26.' in str(failure.value)

    def test_the_last_reply_decides_what_an_unparsed_turn_ends_on(self):
        """Readable prose on the earlier attempts does not rescue a turn whose last reply is empty."""
        ask, _ = scripted('Some prose.', 'Some prose.', '')

        with pytest.raises(ValueError, match='The last reply was empty.'):
            reply._run_model_turn(ask)

    def test_a_cut_off_envelope_with_a_marker_line_in_it_is_retried_and_then_fails(self):
        """Three attempts, then an error. The text after the marker line is never the answer."""
        ask, feedback = scripted('{"type":"final","content":"Example:\nFINAL>>> partial')

        with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts'):
            reply._run_model_turn(ask)
        assert len(feedback) == 3

    def test_a_reply_whose_envelope_may_have_closed_is_answered_on_the_retry(self):
        ask, feedback = scripted(
            '{"type":"final","content":"an "old" one"} Done.\nFINAL>>> {"company":"Acme"}',
            'FINAL>>> {"company":"Acme"}',
        )

        assert answer_of(reply._run_model_turn(ask)) == '{"company":"Acme"}'
        assert len(feedback) == 2

    def test_a_cut_off_envelope_after_the_marker_is_retried_and_then_fails(self):
        ask, feedback = scripted('FINAL>>> {"type":"final","content":"Acme reported revenue of 12')

        with pytest.raises(ValueError, match='Unterminated string'):
            reply._run_model_turn(ask)
        assert len(feedback) == 3
        assert f'send the answer as {FINAL_SENTINEL} followed by plain text' in feedback[1]

    def test_a_stacked_final_does_not_replace_the_tool_call_it_follows(self):
        ask, feedback = scripted(TOOL_CALL + STACKED_FINAL)

        assert reply._run_model_turn(ask).tool_calls[0]['name'] == 'crm.create'
        assert len(feedback) == 1

    @pytest.mark.parametrize(
        'text',
        [
            'I could not find that organization.',
            '[' + ANSWER_JSON + ']',
            # Prose with a JSON object in it or after it is still something a person can read.
            'Here is the JSON you asked for:\n' + ANSWER_JSON,
            'The config is {"debug": true} by default, and that is fine.',
            'The tool is {"name":"crm.create"} and it takes no arguments.',
            # Prose that starts with a brace, mentions a type, or shows an object with no type is still prose.
            '{curly} braces are used in sets.',
            '{"a", "b"} is a set literal in Python.',
            '{a: 1} is an object literal in JavaScript.',
            '{name: value} pairs are written like this.',
            '{type: "object"} is the JSON Schema root.',
            '{x} is a set. Its args: none.',
            '{x} is a set, args: none.',
            'Answer: set "type": "final" in config.',
            "Set msg = {'type': 'final', 'content': text} before returning.",
        ],
    )
    def test_prose_that_skipped_the_sentinel_is_still_the_answer(self, text):
        """#3367 cases G and H. The model said something readable, so it is delivered once the retries are spent."""
        ask, feedback = scripted(text)

        assert answer_of(reply._run_model_turn(ask)) == text
        assert len(feedback) == 3

    def test_several_calls_in_one_reply_never_run(self):
        ask, feedback = scripted(PARALLEL_CALLS)
        with pytest.raises(ValueError, match='not one of the allowed shapes'):
            reply._run_model_turn(ask)
        assert len(feedback) == 3

    def test_a_final_with_a_member_after_its_content_is_answered_on_the_retry(self):
        ask, feedback = scripted('{"type":"final","content":"a "b"","note":"z"}', 'FINAL>>> a "b"')

        assert answer_of(reply._run_model_turn(ask)) == 'a "b"'
        assert len(feedback) == 2
        assert f'send the answer as {FINAL_SENTINEL}' in feedback[1]

    def test_a_marker_after_an_envelope_that_closed_costs_one_call(self):
        ask, feedback = scripted('{"type":"final","content":"old"}\nFINAL>>> {"company":"Acme"}')

        assert answer_of(reply._run_model_turn(ask)) == '{"company":"Acme"}'
        assert len(feedback) == 1

    def test_a_tool_call_that_lost_its_type_runs_once_the_hint_is_followed(self):
        """The claim stacked onto it is not delivered. The hint asks for the call, and the repaired call is the turn."""
        ask, feedback = scripted(
            'Here is the result:\n{"name":"crm.create","args":{"name":"Acme"}}\nFINAL>>> Created.',
            TOOL_CALL,
        )

        turn = reply._run_model_turn(ask)

        assert [(c['name'], c['args']) for c in turn.tool_calls] == [('crm.create', {'name': 'Acme'})]
        assert len(feedback) == 2
        assert FINAL_SENTINEL not in feedback[1].split('It broke here')[0]


@pytest.mark.parametrize(
    'make_reply, count',
    [
        pytest.param(lambda n: '{' * n, 5000, id='braces_that_open_nothing'),
        pytest.param(lambda n: '{"a":\n' * n, 9000, id='objects_that_never_close'),
        pytest.param(lambda n: '{"a": x}\n' * n, 30000, id='objects_that_do_not_parse'),
        pytest.param(lambda n: '{"a": "b" c}\n' * n, 12000, id='objects_with_a_quote_out_of_place'),
        pytest.param(
            lambda n: ('{"a": "' + 'x' * 4000 + '",\n"b":\n') * n + '1' + '}' * n,
            400,
            id='objects_inside_each_other',
        ),
        pytest.param(
            lambda n: FINAL_SENTINEL + ' ```python\n' + ' ' * n + 'x = 1', 60000, id='a_fence_that_never_closes'
        ),
        pytest.param(lambda n: '{"a": 1, ' + '/* ' * n + '\n"b": 2}', 20000, id='comments_that_never_close'),
        pytest.param(
            lambda n: '{"type":"final","content":"a "b" c' + '"}{"k":["x' * n + '"}',
            4000,
            id='objects_after_closings',
        ),
    ],
)
def test_a_long_reply_is_read_in_linear_time(make_reply, count):
    def read(raw):
        ask, _feedback = scripted(raw)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_time(read, make_reply(count // 4), make_reply(count))


@pytest.mark.parametrize('prefix', ['Sets look like {1, 2}.\n', 'Example: {"x": 1}\n', '{curly} braces.\n'])
@pytest.mark.parametrize('envelope', [TOOL_CALL, '{"type":"final","content":"done"}'])
def test_a_preamble_object_does_not_hide_a_standing_envelope(prefix, envelope):
    ask, feedback = scripted(prefix + envelope)
    turn = reply._run_model_turn(ask)
    if 'tool_call' in envelope:
        assert [(c['name'], c['args']) for c in turn.tool_calls] == [('crm.create', {'name': 'Acme'})]
    else:
        assert answer_of(turn) == 'done'
    assert len(feedback) == 1


@pytest.mark.parametrize(
    'raw',
    [
        '{"data":' + TOOL_CALL + '}',
        '{' + TOOL_CALL + '}',
        '{\n' + TOOL_CALL + '\n}',
        'Example: {"x":1}\nPreviously ' + TOOL_CALL + ' returned successfully.',
        'Example: {"x":1}\n' + BROKEN_TOOL_CALL + '\n' + TOOL_CALL,
    ],
)
def test_finding_a_later_envelope_does_not_execute_nested_quoted_or_blocked_calls(raw):
    assert parse(raw) is None


@pytest.mark.parametrize('body', [TOOL_CALL, '```json\n' + TOOL_CALL + '\n```', PARALLEL_CALLS])
def test_a_whole_tool_envelope_after_the_marker_is_retried(body):
    raw = FINAL_SENTINEL + '\n' + body
    assert parse(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'tool call' in feedback[1]
    assert 'To give this JSON as your answer' not in feedback[1]
    ask, feedback = scripted(raw, TOOL_CALL)
    assert reply._run_model_turn(ask).tool_calls[0]['name'] == 'crm.create'
    assert len(feedback) == 2


def test_the_marker_can_still_introduce_prose_explaining_a_tool_envelope():
    answer = 'For example, use ' + TOOL_CALL + ' to create a record.'
    assert answer_of(parse(FINAL_SENTINEL + '\n' + answer)) == answer


@pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL, PARALLEL_CALLS])
def test_a_final_followed_by_pending_work_is_retried(call):
    raw = '{"type":"final","content":"Created."}\n' + call
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'do not answer in prose' in feedback[1]


def test_a_final_can_be_followed_by_a_quoted_call_example():
    raw = '{"type":"final","content":"Done."}\nFor example, ' + TOOL_CALL + ' creates a record.'
    assert answer_of(parse(raw)) == 'Done.'


@pytest.mark.parametrize(
    'body',
    [
        '{"type":"tool_call","name":"crm.create","args":{"name":"Ac',
        # The same in a fence that never closes, a call whose escaping is broken, and the parallel form cut off.
        '```json\n{"type":"tool_call","name":"crm.create","args":{"name":"Ac',
        BROKEN_TOOL_CALL,
        '{"type":"tool_calls","calls":[{"name":"a.one","args":{}',
    ],
)
def test_a_tool_envelope_that_does_not_parse_after_the_marker_is_retried(body):
    """Delivered as written, the person was shown a call that never ran. It is retried as a whole one is."""
    raw = FINAL_SENTINEL + ' ' + body
    assert parse(raw) is None
    ask, feedback = scripted(raw, TOOL_CALL)
    assert reply._run_model_turn(ask).tool_calls[0]['name'] == 'crm.create'
    assert len(feedback) == 2
    assert 'tool call' in feedback[1]


@pytest.mark.parametrize(
    'after',
    [
        '{"a": 1}',
        '{"company":"Acme","revenue":12',
        # A broken object of another type, and text that only names a tool call.
        '{"note": "a "quoted" word"}',
        '{"note": "it stopped at {"type":"tool_call"',
        'The call {"type":"tool_call","name":"crm.create","args":{"name":"Ac',
    ],
)
def test_an_answer_that_is_not_a_tool_envelope_is_still_delivered_after_the_marker(after):
    """Only text that opens with an object whose own type is a tool call's is retried."""
    assert answer_of(parse(FINAL_SENTINEL + ' ' + after)) == after


@pytest.mark.parametrize(
    'body',
    [
        # The type's colon missing, an equals sign in its place, and the key and value in curly quotes.
        '{"type" "tool_call","name":"crm.create","args":{}}',
        '{"type"= "tool_call","name":"crm.create","args":{}}',
        '{“type”: “tool_call”, "name":"crm.create","args":{}}',
    ],
)
def test_a_tool_envelope_with_its_type_key_miswritten_after_the_marker_is_retried(body):
    """It is a tool call that does not parse, like one cut off, whether or not its first key has its colon."""
    raw = FINAL_SENTINEL + ' ' + body
    assert parse(raw) is None
    ask, feedback = scripted(raw, TOOL_CALL)
    assert reply._run_model_turn(ask).tool_calls[0]['name'] == 'crm.create'
    assert len(feedback) == 2
    assert 'tool call' in feedback[1]


@pytest.mark.parametrize(
    'after',
    [
        # A key that is not the type, JSON that parses with a type of its own, and prose before the object.
        '{"types" "tool_call"}',
        '{"kind" "tool_call","name":"crm.create"}',
        '{"type":"tool_call_result","ok":true}',
        'Use {"type" "tool_call"} like that.',
    ],
)
def test_a_near_miss_of_a_miswritten_tool_envelope_is_still_delivered_after_the_marker(after):
    assert answer_of(parse(FINAL_SENTINEL + ' ' + after)) == after


@pytest.mark.parametrize('number', ['1e400', '-1e400', 'NaN', 'Infinity', '-Infinity'])
@pytest.mark.parametrize(
    'shape', ['{"type":"final","content":%s}', '{"type":"final","content":{"value":[1,{"x":%s}]}}']
)
def test_a_final_with_a_number_that_is_not_finite_is_retried(number, shape):
    """Written back, such a number is ``Infinity`` or ``NaN``, which is not JSON. The envelope is not read."""
    raw = shape % number
    assert parse(raw) is None
    assert parse(FINAL_SENTINEL + ' ' + raw) is None
    assert parse(raw + '\n' + FINAL_SENTINEL) is None
    assert reply._salvage_final_content(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    ask, feedback = scripted(raw, '{"type":"final","content":"done"}')
    assert answer_of(reply._run_model_turn(ask)) == 'done'
    assert len(feedback) == 2


@pytest.mark.parametrize(
    'raw, expected',
    [
        ('{"type":"final","content":{"value":1e300}}', '{"value": 1e+300}'),
        ('{"type":"final","content":-1e-400}', '-0.0'),
        ('{"type":"final","content":"Infinity"}', 'Infinity'),
        # After the marker the answer is the model's own text, delivered as written.
        (FINAL_SENTINEL + ' {"value": 1e400}', '{"value": 1e400}'),
    ],
)
def test_a_final_with_finite_numbers_or_the_word_infinity_is_delivered(raw, expected):
    assert answer_of(parse(raw)) == expected


@pytest.mark.parametrize('middle', ['', BROKEN_MIDDLE_FINAL + '\n'])
@pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL, PARALLEL_CALLS])
def test_a_broken_final_between_a_final_and_pending_work_does_not_hide_the_work(middle, call):
    """With or without the broken final in the middle, it is the same reply: a claim and work that has not run."""
    raw = '{"type":"final","content":"Created."}\n' + middle + call
    assert parse(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'do not answer in prose' in feedback[1]


@pytest.mark.parametrize('after', ['', '\nThat is all.', '\n```json\n' + TOOL_CALL + '\n```'])
def test_a_broken_final_after_a_final_with_no_work_after_it_keeps_the_answer(after):
    """The first envelope is the turn. A broken final and a closed fenced example after it are not pending work."""
    raw = '{"type":"final","content":"Created."}\n' + BROKEN_MIDDLE_FINAL + after
    assert answer_of(parse(raw)) == 'Created.'


@pytest.mark.parametrize('loose', LOOSE_FINALS)
def test_a_closed_loose_final_between_a_final_and_pending_work_does_not_hide_the_work(loose):
    """A final with unquoted or single-quoted keys in the middle is read past like a broken one."""
    raw = '{"type":"final","content":"Created."}\n' + loose + '\n' + TOOL_CALL
    assert parse(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'do not answer in prose' in feedback[1]


@pytest.mark.parametrize('after', ['', '\nThat is all.'])
@pytest.mark.parametrize('loose', LOOSE_FINALS)
def test_a_loose_final_after_a_final_with_no_work_after_it_keeps_the_answer(loose, after):
    raw = '{"type":"final","content":"Created."}\n' + loose + after
    assert answer_of(parse(raw)) == 'Created.'


@pytest.mark.parametrize('label', ['json', 'json5', 'c++', 'objective-c'])
def test_fence_labels_with_digits_or_punctuation_allow_final_recovery(label):
    raw = '```' + label + '\n{"type":"final","content":"a "b" c"}\n```'
    assert answer_of(parse(raw)) == 'a "b" c'
    assert parse('FINAL>>>\n' + raw).content == 'a "b" c'
    assert parse('```' + label + '\n' + CUT_OFF_FINAL) is None
    assert parse('FINAL>>>\n```' + label + '\n' + TOOL_CALL + '\n```') is None


@pytest.mark.parametrize('separator', ['\r', '\r\n', '\n'])
def test_a_marker_line_separator_is_removed_once(separator):
    assert answer_of(parse(FINAL_SENTINEL + separator + '  hello')) == '  hello'


def test_a_retry_does_not_pretend_the_model_has_its_previous_full_reply():
    raw = '{"type":"tool_call","name":"crm.create","args":{"note":"' + 'x' * 150 + ' a "b" c"}}'
    ask, feedback = scripted(raw, TOOL_CALL)
    assert reply._run_model_turn(ask).tool_calls
    assert raw not in feedback[1]
    assert 'from the task and tool schema' in feedback[1]
    assert 'SAME' not in feedback[1]


@pytest.mark.parametrize('body', ['{"type":"final","content":"done"}', '[{"name":"example"}]'])
def test_an_inline_fence_without_a_language_keeps_its_json(body):
    raw = 'FINAL>>> ```' + body + '```'
    expected = 'done' if '"type":"final"' in body else '```' + body + '```'
    assert answer_of(parse(raw)) == expected


def test_a_standing_final_that_cannot_be_unwrapped_is_not_delivered_as_protocol():
    ask, feedback = scripted('Example: {"x":1} {"type":"final","content":"done"}')
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3


class TestNihalFollowup:
    @pytest.mark.parametrize('fence', ['```json', '````json5', '~~~json'])
    @pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL, PARALLEL_CALLS])
    def test_a_closed_fenced_example_after_a_final_is_not_pending_work(self, fence, call):
        closing = fence.rstrip('json5')
        raw = '{"type":"final","content":"Here is how to call it."}\n\n' + fence + '\n' + call + '\n' + closing
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == 'Here is how to call it.'
        assert len(feedback) == 1

    @pytest.mark.parametrize('prefix', ['', '```json\n'])
    def test_an_unclosed_example_fence_does_not_hide_pending_work(self, prefix):
        final = '{"type":"final","content":"Done."}'
        final = prefix + final + ('\n```' if prefix else '')
        ask, feedback = scripted(final + '\n```json\n' + TOOL_CALL)
        with pytest.raises(ValueError):
            reply._run_model_turn(ask)
        assert len(feedback) == 3

    @pytest.mark.parametrize('example', [TOOL_CALL, BROKEN_TOOL_CALL])
    @pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL])
    def test_a_fenced_example_does_not_hide_a_later_unfenced_call(self, example, call):
        raw = '{"type":"final","content":"Done."}\n```json\n' + example + '\n```\n' + call
        ask, feedback = scripted(raw)
        with pytest.raises(ValueError):
            reply._run_model_turn(ask)
        assert len(feedback) == 3
        assert 'tool call' in feedback[1]

    @pytest.mark.parametrize('statement', ['return ', 'yield ', 'result = ', 'run('])
    def test_the_first_dict_in_code_is_not_a_typeless_call(self, statement):
        raw = 'Use this helper:\n\ndef f():\n    ' + statement + '{"name": "x", "args": [1]}'
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == raw
        assert len(feedback) == 3

    @pytest.mark.parametrize('line_end', ['\r', '\n', '\r\n'])
    def test_a_marker_after_a_line_end_delivers_only_its_answer(self, line_end):
        ask, feedback = scripted('Thinking' + line_end + ' \tFINAL>>> ok')
        assert answer_of(reply._run_model_turn(ask)) == 'ok'
        assert len(feedback) == 1

    @pytest.mark.parametrize('prefix', ['I looked at {x}.\n', 'Example: {"x": 1}\n'])
    def test_the_hint_locates_the_broken_envelope_after_a_preamble(self, prefix):
        with pytest.raises(json.JSONDecodeError) as error:
            json.loads(BROKEN_TOOL_CALL)
        hint = reply._parse_failure_hint(prefix + BROKEN_TOOL_CALL)
        assert f'at character {error.value.pos}.' in hint
        assert '{x}' not in hint
        assert 'tool call' in hint

    @pytest.mark.parametrize('escape', [r'\ud800', r'\udfff', r'\uD83D\u0041', r'\ud800\ud800', r'\udc00\ud800'])
    def test_recovered_unpaired_surrogates_can_be_encoded(self, escape):
        raw = '{"type":"final","content":"bad ' + escape + ' "x""}'
        ask, feedback = scripted(raw)
        answer = answer_of(reply._run_model_turn(ask))
        assert answer.encode('utf-8').decode('utf-8') == answer
        assert '\\u' in answer
        assert len(feedback) == 1


class TestCodeDictionariesAndUnicodeFinals:
    @pytest.mark.parametrize(
        'expression',
        ['Calling crm.create({call})', 'Tool call = {call}', 'Action: invoke(crm, {call})', 'return {call}'],
    )
    @pytest.mark.parametrize('claim', ['FINAL>>> Created.', '{"type":"final","content":"Created."}'])
    def test_code_shaped_pending_work_with_a_claim_is_refused(self, expression, claim):
        raw = expression.format(call='{"name":"crm.create","args":{"n":1}}') + '\n' + claim
        ask, feedback = scripted(raw)
        with pytest.raises(ValueError, match='after 3 attempts'):
            reply._run_model_turn(ask)
        assert len(feedback) == 3
        # The repair must request the missing call, never teach the model to drop it for a claim.
        for hint in feedback[1:]:
            assert 'Generate the required tool call' in hint
            assert 'do not answer in prose' in hint
            assert 'send the answer as FINAL>>>' not in hint

    @pytest.mark.parametrize(
        'prefix',
        [
            'client.run("crm", ',
            'client.run("crm", 1, ',
            'client.run(get_name("crm"), ',
            'client.run(")", ',
            "client.run(')', ",
            'client.run(`)`, ',
            r'client.run("quoted \" )", ',
            'const f = () => ',
            'const f = async () => ',
        ],
    )
    def test_later_arguments_and_arrow_function_dictionaries_are_answer_text(self, prefix):
        raw = 'Call it like this:\n\n' + prefix + '{"name": "x", "args": [1]})'
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == raw
        assert len(feedback) == 3

    @pytest.mark.parametrize(
        'prefix',
        [
            'Calling: ',
            'Calling, ',
            'Calling (crm), ',
            'Calling "(", ',
            "Calling '(', ",
            'Calling `(`, ',
            'Calling ("open, ',
        ],
    )
    def test_prose_and_quoted_parentheses_do_not_hide_typeless_pending_work(self, prefix):
        raw = prefix + '{"name":"crm.create","args":{"name":"Acme"}}' + STACKED_FINAL
        ask, feedback = scripted(raw)
        with pytest.raises(ValueError):
            reply._run_model_turn(ask)
        assert len(feedback) == 3

    @pytest.mark.parametrize('wrapper', ['{}', 'FINAL>>> {}', '```json\n{}\n```', '[{}]'])
    @pytest.mark.parametrize(
        ('content', 'expected'),
        [
            ('bad \ud800', r'bad \ud800'),
            ('bad \udfff', r'bad \udfff'),
            ('\ud800\ud800', r'\ud800\ud800'),
            ('\udc00\ud800', r'\udc00\ud800'),
            ('\ud800A', r'\ud800A'),
            ('\U0001f600 caf\u00e9', '\U0001f600 caf\u00e9'),
            (r'literal \ud800', r'literal \ud800'),
            ({'\ud800': ['\udfff', '\U0001f600']}, '{"\\ud800": ["\\udfff", "\U0001f600"]}'),
        ],
    )
    def test_valid_final_content_always_encodes_as_utf8(self, wrapper, content, expected):
        raw = wrapper.format(json.dumps({'type': 'final', 'content': content}))
        ask, feedback = scripted(raw)
        answer = answer_of(reply._run_model_turn(ask))
        assert answer == expected
        assert answer.encode('utf-8').decode('utf-8') == answer
        assert len(feedback) == 1


# ---------------------------------------------------------------------------
# A finished answer, answers that never close, then a tool call
# ---------------------------------------------------------------------------

FINISHED_ANSWER = '{"type":"final","content":"I created the Acme record."}'
#: A second answer that breaks off, in each way a model writes one
NEVER_CLOSING_FINALS = [
    CUT_OFF_FINAL,
    '{"type":"final","content":"done"',
    '{type: "final", content: "Acme reported',
    "{'type': 'final', 'content': 'Acme reported",
    '{"content":"Acme reported","type":"final"',
    '{\n  "type": "final",\n  "content": "Acme reported',
]
#: Two more that break off, opening with neither their type nor their content
NUMBERED_FINAL = '{"id":7,"type":"final","content":"Acme reported'
NESTED_FINAL = '{"meta":{"id":7},"type":"final","content":"Acme reported'
CUT_OFF_TOOL_CALL = '{"type":"tool_call","name":"crm.create","args":{"name":"Ac'
#: Calls whose arguments hold JSON text or a brace of their own
CALL_WITH_JSON_TEXT = '{"type":"tool_call","name":"crm.create","args":{"body":"{\\"a\\":1}"}}'
CALL_WITH_A_BRACE = '{"type":"tool_call","name":"crm.create","args":{"text":"a } b"}}'
UNTYPED_CALL = '{"name":"crm.create","args":{"name":"Acme"}}'


def assert_asked_again(raw):
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3


def assert_answer_delivered(raw):
    ask, feedback = scripted(raw)
    assert answer_of(reply._run_model_turn(ask)) == 'I created the Acme record.'
    assert len(feedback) == 1


@pytest.mark.parametrize(
    'call', [TOOL_CALL, BROKEN_TOOL_CALL, CUT_OFF_TOOL_CALL, PARALLEL_CALLS, CALL_WITH_JSON_TEXT, CALL_WITH_A_BRACE]
)
@pytest.mark.parametrize('broken', NEVER_CLOSING_FINALS + [NUMBERED_FINAL, NESTED_FINAL])
@pytest.mark.parametrize('times', [1, 3])
def test_a_tool_call_behind_an_answer_that_never_closes_is_pending_work(broken, call, times):
    """The bug: the claim that the work was done was delivered, and the call it came with was lost."""
    raw = FINISHED_ANSWER + '\n' + (broken + '\n') * times + call
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert 'do not answer in prose' in feedback[1]

    ask, feedback = scripted(raw, TOOL_CALL)
    assert [c['name'] for c in reply._run_model_turn(ask).tool_calls] == ['crm.create']
    assert len(feedback) == 2


@pytest.mark.parametrize('broken', NEVER_CLOSING_FINALS + [NUMBERED_FINAL, NESTED_FINAL])
@pytest.mark.parametrize('first', ['', CUT_OFF_FINAL + '\n', NUMBERED_FINAL + '\n'])
@pytest.mark.parametrize('call', [UNTYPED_CALL, "{'type':'tool_call','name':'crm.create','args':{}}"])
def test_a_call_written_another_way_is_pending_behind_several_broken_answers(first, broken, call):
    assert_asked_again(FINISHED_ANSWER + '\n' + first + broken + '\n' + call)


@pytest.mark.parametrize(
    'call',
    [
        TOOL_CALL,
        UNTYPED_CALL,
        '{"name":"crm.create","args":{"name":"Ac',
        '{type:"tool_call",name:"crm.create",args:{}}',
        "{'type':'tool_call','name':'crm.create','args':{}}",
        '{"type":"tool\\u005fcall","name":"crm.create","args":{}}',
    ],
)
@pytest.mark.parametrize(
    'broken',
    [NESTED_FINAL, '{"type":"final","content":[1,{"text":"Acme reported', '{type:"final",content:{"id":7,'],
)
@pytest.mark.parametrize('times', [1, 8, 9, 10, 20])
def test_a_call_is_pending_behind_any_number_of_broken_answers_with_objects(times, broken, call):
    """A part of a broken answer that never closes does not hide the call, nor does the limit on reading them."""
    assert_asked_again(FINISHED_ANSWER + '\n' + (broken + '\n') * times + call)


@pytest.mark.parametrize('times', [1, 8, 9, 10, 20])
def test_any_number_of_broken_answers_with_objects_and_no_call_keep_the_answer(times):
    assert_answer_delivered(FINISHED_ANSWER + '\n' + (NESTED_FINAL + '\n') * times + 'Let me know {if} this helps.')


@pytest.mark.parametrize('call', [TOOL_CALL, UNTYPED_CALL])
@pytest.mark.parametrize(
    'after',
    [CALL_WITH_JSON_TEXT, '{"type":"final","content":"said \\"hi\\" {x}"}', '{"log": "a } b"} is the log.'],
)
@pytest.mark.parametrize('join', ['\n', ' '])
def test_a_brace_in_the_text_after_a_call_does_not_close_the_broken_answer(call, after, join):
    """The open quote of the broken answer puts the braces that follow it out of step."""
    assert_asked_again(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n' + call + join + after)


@pytest.mark.parametrize(
    ('broken', 'call'),
    [
        ('{"type":"final","content":"see {x', UNTYPED_CALL),
        ('{"content":"Acme","type":"final"\n{"type":"final","content":"see {x', UNTYPED_CALL),
    ],
)
def test_a_quote_left_open_on_one_line_does_not_hide_a_call_on_the_next(broken, call):
    assert_asked_again(FINISHED_ANSWER + ' ' + broken + '\n' + call)


@pytest.mark.parametrize(
    'broken', ['{"type":"final","content":"it says \\"hi ', '{type: "final", content: "Acme reported ']
)
def test_a_cut_off_call_inside_an_open_quote_is_not_pending_work(broken):
    """An escaped quote does not close the text, and unquoted keys do not change what is inside it."""
    assert_answer_delivered(FINISHED_ANSWER + '\n' + broken + CUT_OFF_TOOL_CALL)


@pytest.mark.parametrize(
    'call',
    [
        '{"type:"tool_call","name":"crm.create","args":{"name":"Acme"}}',
        '{type:"tool_call",name:"crm.create",args:{text:"a } b"}}',
    ],
)
@pytest.mark.parametrize('broken', [CUT_OFF_FINAL, '{"type":"final","content":"done"'])
def test_a_call_whose_members_cannot_be_read_does_not_close_the_broken_answer(broken, call):
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n' + call)


@pytest.mark.parametrize('rest', [' 5" pipe', ' \n'])
def test_a_call_after_a_broken_answer_that_closes_on_its_line_is_still_pending(rest):
    """As before: a quote in that answer's own text does not hide the call."""
    assert_asked_again(FINISHED_ANSWER + '\n{"type":"final","content":"{"a":"x } y"}' + rest + '"} ' + TOOL_CALL)


@pytest.mark.parametrize(
    'broken',
    ["{'type':'final','content':'cut", '{"type":"final","content":"cut', '{type:"final",content:"cut'],
)
def test_a_brace_left_over_after_a_call_on_its_own_line_does_not_close_the_broken_answer(broken):
    """The closing after the call belongs to the text that follows it, not to the answer that broke off."""
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n' + TOOL_CALL + '\nUse set() not {}.}')


@pytest.mark.parametrize('before', ['', '- ', '  * '])
@pytest.mark.parametrize('broken', ["{'type':'final','content':'cut", '{"type":"final","content":"cut'])
def test_a_call_with_no_word_before_it_on_a_later_line_of_the_broken_answer_is_pending(broken, before):
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n' + before + TOOL_CALL + '\nUse set() not {}.}')


def test_a_call_after_a_word_on_the_broken_answer_line_does_not_end_it_early():
    """Only a call with no word before it on its line may come after the end of the answer that broke off."""
    assert_answer_delivered(
        FINISHED_ANSWER + '\n{"type":"final","content":"5" {x} ' + TOOL_CALL + '}\nI sent ' + TOOL_CALL + ' before.'
    )


def test_a_quote_left_open_on_a_later_line_of_the_broken_answer_hides_a_call_on_that_line():
    """Each line of the text that broke off is read on its own: a quote opened on it hides what follows on it."""
    assert_answer_delivered(FINISHED_ANSWER + '\n{"type":"final","content":"cut\nThe 5" pipe: ' + TOOL_CALL)


def test_a_call_at_the_start_of_a_later_line_of_the_broken_answer_is_pending():
    assert_asked_again(FINISHED_ANSWER + '\n{"type":"final","content":"cut\nThe 5" pipe:\n' + TOOL_CALL)


@pytest.mark.parametrize('broken', [NUMBERED_FINAL, NESTED_FINAL])
def test_a_call_is_pending_behind_more_broken_answers_than_are_read(broken):
    assert_asked_again(FINISHED_ANSWER + '\n' + (broken + '\n') * 12 + TOOL_CALL)


@pytest.mark.parametrize('second', [CUT_OFF_FINAL, CUT_OFF_FINAL.replace('"type"', 'type', 1)])
@pytest.mark.parametrize('join', ['\n', ' '])
def test_a_doubted_closing_does_not_open_the_quote_of_a_later_broken_answer(join, second):
    """The call stands in the text of the second broken answer, whatever the first one's closing was."""
    data = '\n{"note":"a } b"}' + join
    assert_answer_delivered(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + data + second + ' ' + TOOL_CALL)


@pytest.mark.parametrize(
    'whole',
    [
        '{"type":"final","content":' + TOOL_CALL + '}',
        '{\n  "type": "final",\n  "content": [\n    ' + TOOL_CALL + '\n  ]\n}',
        '{"id":7,"type":"final","content":[' + TOOL_CALL + ']}',
        '{"type":"final","content":[1,\n' + TOOL_CALL + ']}',
        '{"type":"final","content":["x",\n' + TOOL_CALL + ']}',
        '{"type":"final","content":' + ' ' * 81 + '\n' + TOOL_CALL + '}',
        '{type:"final",content:[1,\n' + TOOL_CALL + ']}',
        '{type:"final",content:\n' + TOOL_CALL + '}',
        "{'type':'final','content':\n" + TOOL_CALL + '}',
    ],
)
@pytest.mark.parametrize('between', ['', CUT_OFF_FINAL + '\n'])
def test_a_call_that_is_the_content_of_a_whole_answer_is_not_pending_work(whole, between):
    assert_answer_delivered(FINISHED_ANSWER + '\n' + between + whole)


def test_text_after_a_call_does_not_make_it_an_answer():
    """The call's own type is written with an escape, and only the sentence after it names a `final`."""
    call = '{"type":"tool\\u005fcall","name":"crm.create","args":null}'
    assert_asked_again(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n' + call + '\nExample: "type":"final"')


def test_a_call_behind_an_answer_whose_listed_content_breaks_off_is_pending():
    assert_asked_again(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n{"type":"final","content":{"a":1,\n' + TOOL_CALL)


@pytest.mark.parametrize('between', ['', CUT_OFF_FINAL + '\n'])
def test_data_out_of_step_does_not_hide_an_untyped_call(between):
    """Only an answer's closing is doubted: data is read past to its own, as before."""
    data = '{"note":"a "b" c\n{"text":"x } y"}\n'
    assert_asked_again(FINISHED_ANSWER + '\n' + between + data + UNTYPED_CALL)


@pytest.mark.parametrize(
    'data',
    [
        '{"args":{}}',
        '{"args":{"name":"Acme"}}',
        '{"name":"Acme"}',
        '{"name":7,"args":{}}',
        '{"type":"record","name":"Acme","args":{}}',
        '{"record":\n{"name":"Acme","args":{}}}',
        'Example: {"name":"crm.create","args":{}}',
        '{"args":{"text":"' + 'x' * 600 + '"}}',
        '{"name":"Acme","note":"' + 'x' * 600 + '"}',
        '{"args":{"text":"' + 'x' * 600 + '","name":"Acme"}}',
        '{"args":{"text":"' + 'x' * 600 + '"}}\n{"name":"Acme"}',
        '{"args":{"text":"' + 'x' * 600 + '"},"name":"Acme","type":"record"}',
        '{"name":"Acme","args":{"text":"' + 'x' * 600 + '"},"type":"record"}',
        '{"args":{"text":"' + 'x' * 600 + '"},"name":7}',
        '{"type":"record","note":"' + 'x' * 600 + '","name":"Acme","args":{}}',
        'Example: {"args":{"text":"' + 'x' * 600 + '"},"name":"crm.create"}',
    ],
)
@pytest.mark.parametrize('broken', [NESTED_FINAL, '{"type":"final","content":[', '{type:"final",content:["cut'])
@pytest.mark.parametrize('times', [1, 8, 9, 12])
def test_data_behind_any_number_of_broken_answers_is_not_a_call(times, broken, data):
    """With no type, a call needs both a name and arguments, and stands at the start of its line."""
    assert_answer_delivered(FINISHED_ANSWER + '\n' + (broken + '\n') * times + data)


@pytest.mark.parametrize(
    'call',
    [
        '{"name":"crm.create","args":{"text":"' + 'x' * 2000 + '"}}',
        '{"name":"crm.create","args":{"text":"' + 'a } b ' * 200 + '"}}',
        '{"type":"tool\\u005fcall","name":"crm.create","args":{"text":"' + 'x' * 2000 + '"}}',
        '{"note":"' + 'x' * 2000 + '","type":"tool_call","name":"crm.create","args":{}}',
        'Then {"note":"' + 'x' * 2000 + '","type":"tool_call","name":"crm.create","args":{}}',
        '{"note":"' + 'x' * 2000 + '","type":"tool_call","name":"crm.create"}',
        '{"args":{"text":"' + 'x' * 2000 + '"},"name":"crm.create"}',
        '{"note":"' + 'x' * 2000 + '","name":"crm.create","args":{}}',
        '{"note":{"text":"' + 'x' * 2000 + '"},"args":{},"name":"crm.create"}',
        '{"args":{"text":"' + 'x' * 2000 + '"},"n\\u0061me":"crm.create"}',
        '{"args":{"text":"' + 'x' * 2000 + '"},"name":"crm.create"',
        ('{"rows":["' + 'x' * 600 + '"]}\n') * 12 + '{"args":{"text":"' + 'x' * 600 + '"},"name":"crm.create"}',
        ('{"rows":["' + 'x' * 600 + '\n') * 12 + '{"args":{"text":"' + 'x' * 600 + '"},"name":"crm.create"}',
    ],
)
def test_a_long_call_is_pending_behind_more_broken_answers_than_are_read(call):
    assert_asked_again(FINISHED_ANSWER + '\n' + (NESTED_FINAL + '\n') * 12 + call)


@pytest.mark.parametrize(
    ('tail', 'pending'),
    [
        ('{"type":"final","content":[' + TOOL_CALL + ']}', False),
        ('{type:"final",content:[' + TOOL_CALL + ']}', False),
        ('{"note":{"type":"tool_call"}}', False),
        ('{"note":{"type":"tool_call","text":"' + 'x' * 600 + '"}}', False),
        ('{"args":{"type":"tool_call"},"name":"Acme","type":"record"}', False),
        ('{"name":"crm.create","args":{"text":"' + 'x' * 600, True),
        ('{"type":"final","content":"' + 'x' * 600 + '\n' + TOOL_CALL, True),
        ('{type:"tool_call",name:"crm.create"', True),
    ],
)
@pytest.mark.parametrize('broken', [NESTED_FINAL, '{"type":"final","content":[', '{type:"final",content:["cut'])
@pytest.mark.parametrize('times', [1, 2, 8, 9, 10, 30])
def test_the_number_of_broken_answers_before_it_changes_nothing(times, broken, tail, pending):
    raw = FINISHED_ANSWER + '\n' + (broken + '\n') * times + tail
    (assert_asked_again if pending else assert_answer_delivered)(raw)


@pytest.mark.parametrize(
    'call',
    [
        TOOL_CALL,
        UNTYPED_CALL,
        '{type:"tool_call",name:"crm.create"',
        '{"args":{"a":1},"name":"crm.create","x":"' + 'x' * 600,
    ],
)
def test_a_call_is_pending_behind_any_number_of_objects_that_break_off(call):
    data = '{"rows":["' + 'x' * 600 + '\n'
    assert_asked_again(FINISHED_ANSWER + '\n' + (NESTED_FINAL + '\n') * 12 + data * 12 + call)


@pytest.mark.parametrize(('times', 'tail'), [(12, '{"name":"Acme"}'), (8, '{"args":{}}')])
def test_data_that_closes_behind_many_objects_that_break_off_is_not_a_call(times, tail):
    data = '{"rows":["' + 'x' * 600 + '\n'
    assert_answer_delivered(FINISHED_ANSWER + '\n' + (NESTED_FINAL + '\n') * 12 + data * times + tail)


@pytest.mark.parametrize('text', ['a } b', 'a }} b', 'a ]} b', 'a ]}}} b', '{', '{[', "it's ]}"])
@pytest.mark.parametrize(
    'call',
    [
        '{"type":"tool_call","name":"crm.create","args":{"text":"%s"}}',
        '{"name":"crm.create","args":{"text":"%s"}}',
        '{"name":"crm.create","args":{"text":"%s"},"type":"tool_call"}',
        '{type:"tool_call",name:"crm.create",args:{text:"%s"}}',
        '{"type":"tool\\u005fcall","name":"crm.create","args":{"text":"say \\"hi\\" %s"}}',
        '{"type":"tool_call","name":"crm.create","args":{"text":"%s',
        "{'type':'tool_call','name':'crm.create','args':{'text':'%s'}}",
    ],
    ids=['typed', 'untyped', 'type_last', 'loose', 'escaped', 'cut_off', 'single_quotes'],
)
@pytest.mark.parametrize(
    'broken',
    [
        '{type:"final",content:["cut',
        '{type:"final",content:{"a":"cut',
        '{type:"final",content:[1,',
        "{'type':'final','content':['cut",
        '{"type":"final","content":["cut',
        '{"type":"final","content":[{"a":"x } y"},"cut',
    ],
)
def test_braces_in_the_text_of_a_call_do_not_close_the_broken_answer(broken, call, text):
    """A `}` or `]` there looks like the end of the list or the object that broke off."""
    call = call % (text.replace("'", "\\'") if call.startswith("{'") else text)
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n' + call)
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n' + call + '\n{"log":"a ]} b"} is the log.')


@pytest.mark.parametrize('text', ['Acme', '{', '{[', 'a ]}}} b'])
@pytest.mark.parametrize(
    'call',
    [
        '{"type":"tool_call","name":"crm.create","args":{"text":"%s"}}',
        '{"name":"crm.create","args":{"text":"%s"}}',
        "{'type':'tool_call','name':'crm.create','args':{'text':'%s'}}",
    ],
)
@pytest.mark.parametrize(
    'whole',
    ['{type:"final",content:[1,\n%s]}', "{'type':'final','content':[\n%s]}", '{type:"final",content:{"a":\n%s}}'],
)
def test_a_call_with_braces_inside_a_whole_answer_with_loose_keys_is_its_content(whole, call, text):
    assert_answer_delivered(FINISHED_ANSWER + '\n' + whole % (call % text))


@pytest.mark.parametrize(
    'data', ['{"note":"a "b" c\n{"text":"x } y"}\n', '{"log":["cut\n', '{"log":{"a":"cut\n', '{"note":"a \'b"} c\n']
)
@pytest.mark.parametrize('call', [CALL_WITH_A_BRACE, '{"name":"crm.create","args":{"text":"a ]}}} b"}}'])
def test_data_that_breaks_off_behind_a_broken_answer_does_not_hide_a_call(data, call):
    assert_asked_again(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n' + data + call)


@pytest.mark.parametrize('call', [TOOL_CALL, "{'type':'tool_call','name':'crm.create','args':{'text':'a ]}}} b'}}"])
def test_a_call_behind_a_broken_answer_on_the_line_of_a_closed_one_is_pending(call):
    line = '{type:"final",content:"extra"} {type:"final",content:{"id":7,'
    assert_asked_again(FINISHED_ANSWER + '\n' + line + '\n' + call)


def test_an_object_inside_the_broken_answer_is_read_to_its_own_closing():
    """A brace in its single-quoted text, or a later object that closes, is not the end of that one."""
    broken = "{'type':'final','content':[{'a':'x ]} y'}, {type:\"final\",\"content\":{\"id\":7,\n"
    call = "{'type':'tool_call','name':'crm.create','args':{'text':'a ]}}} b'}}"
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '{"log":\n{"name":"x","args":{}}}\n' + call)


def test_data_out_of_step_inside_a_broken_answer_that_closes_does_not_cut_it_off():
    data = '{"x":"d "e" f"} {"x":"d "e" f"}\n'
    assert_answer_delivered(FINISHED_ANSWER + '\n{"type":"final","content":"a "b" c\n' + data + TOOL_CALL + '\n"}')


@pytest.mark.parametrize(
    'broken',
    [
        "{'type':'final','content':{'a':'cut {type:\"final\",content:[\"a\",\"cut ",
        '{"type":"final","content":[1,{"b":"cut\n{"id":7,"type":"final","content":[{"a":"x } y"},"cut ',
    ],
)
def test_a_call_in_the_open_quote_of_the_last_broken_answer_is_its_text(broken):
    call = '{"type":"tool\\u005fcall","name":"crm.create","args":{"text":"{\\"a\\":[1]}}"}}'
    assert_answer_delivered(FINISHED_ANSWER + '\n' + broken + call)


@pytest.mark.parametrize('call', [TOOL_CALL, CUT_OFF_TOOL_CALL])
def test_an_open_quote_on_the_line_of_the_finished_answer_does_not_hide_a_call(call):
    """As before: that second answer is not at the start of a line."""
    assert_asked_again(FINISHED_ANSWER + ' {type: "final", content: "Acme reported ' + call)


def test_a_whole_answer_with_loose_keys_on_the_line_of_the_finished_one_reads_as_before():
    assert_asked_again(FINISHED_ANSWER + ' {type:"final",content:[' + TOOL_CALL + ']}')


def test_a_call_inside_a_broken_answer_that_closes_is_still_its_text():
    assert_answer_delivered(FINISHED_ANSWER + '\n{"type":"final","content":"a "b" c\n' + TOOL_CALL + '\n"}')


@pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL, CUT_OFF_TOOL_CALL])
@pytest.mark.parametrize(
    'between',
    [
        '{"type":"final","content":"done"} ',
        '{"type":"final","content":"a \\"b\\" c"',
        '{"type":"final","content":"it says \\"hi\\""  ',
    ],
)
def test_a_call_on_the_same_line_counts_once_the_quotes_before_it_are_closed(between, call):
    raw = FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n' + between + call
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3


@pytest.mark.parametrize(
    ('broken', 'times'),
    [(broken, times) for broken in NEVER_CLOSING_FINALS + [NUMBERED_FINAL] for times in (1, 2, 12)]
    + [(NESTED_FINAL, times) for times in (1, 2, 8, 9, 12)],
)
@pytest.mark.parametrize(
    'rest',
    [
        '',
        '\nLet me know if you need more.',
        '\n{"a": 1} is the record.',
        # Shown, not sent
        '\n```json\n' + TOOL_CALL + '\n```',
        '\n```json\n' + BROKEN_TOOL_CALL + '\n```\nThat is the shape.',
        '\nI sent ' + TOOL_CALL + ' before.',
    ],
    ids=['nothing', 'prose', 'data', 'closed_fence', 'closed_fence_broken_call', 'sentence'],
)
def test_a_finished_answer_without_pending_work_is_still_delivered(broken, times, rest):
    """As before: an answer that broke off after a finished one is trailing text."""
    ask, feedback = scripted(FINISHED_ANSWER + ('\n' + broken) * times + rest)
    assert answer_of(reply._run_model_turn(ask)) == 'I created the Acme record.'
    assert len(feedback) == 1


@pytest.mark.parametrize(
    'rest',
    ['', '\nDone.', '\n```json\n' + TOOL_CALL + '\n```', '\n```json\n' + TOOL_CALL + '\n```\nThat is the shape.'],
    ids=['nothing', 'prose', 'closed_fence', 'closed_fence_then_prose'],
)
def test_an_answer_whose_content_object_breaks_off_is_still_delivered(rest):
    """A call in a closed markdown block is an example, also after an answer whose content is an object."""
    assert_answer_delivered(FINISHED_ANSWER + '\n{"type":"final","content":{"a":1,' + rest)


@pytest.mark.parametrize('data', ['{"rows":[\n', '{"type":"record","rows":[\n'], ids=['untyped', 'typed'])
@pytest.mark.parametrize('data_times', [1, 8, 9, 12, 30])
@pytest.mark.parametrize('final_times', [0, 1, 12])
def test_a_markdown_block_after_data_objects_that_never_close_quotes_the_call(final_times, data_times, data):
    """Also past the objects read to the end, a closed markdown block after data that never closes quotes an example."""
    raw = (
        FINISHED_ANSWER
        + '\n'
        + (NESTED_FINAL + '\n') * final_times
        + data * data_times
        + '```json\n'
        + TOOL_CALL
        + '\n```'
    )
    assert_answer_delivered(raw)
    if final_times:
        # After a broken answer a call after the block is not quoted by it. With none, data that never closes holds
        # the rest of the reply, as before.
        assert_asked_again(raw + '\n' + TOOL_CALL)


@pytest.mark.parametrize(
    'data', ['{"a":1,', '{"rows":[', '{"type":"record","rows":['], ids=['untyped', 'list', 'typed']
)
def test_a_call_in_the_block_of_the_finished_answer_stays_pending_behind_data_that_never_closes(data):
    """A block that opened before the data quotes nothing that follows the data: the call shares the answer's block."""
    assert_asked_again('```json\n' + FINISHED_ANSWER + '\n' + data + '\n' + TOOL_CALL + '\n```')


@pytest.mark.parametrize(
    'cut_off',
    ['{"name":"crm.create","note":"cut', '{"name":"crm.create", "x":"a "b" c'],
    ids=['open_quote', 'quotes_out_of_place'],
)
def test_arguments_in_a_block_opened_inside_an_open_quote_still_make_a_call(cut_off):
    """The block may be that quote's text, so the arguments in it are the cut-off call's own."""
    assert_asked_again(FINISHED_ANSWER + '\n' + cut_off + '\n```json\n{"args":{"name":"Acme"}}\n```')


@pytest.mark.parametrize('call', [TOOL_CALL, '- ' + TOOL_CALL], ids=['alone', 'bullet'])
@pytest.mark.parametrize(
    'data',
    ['{"a":1,', 'Here is data: {"rows": [1, 2', '{"type":"record","rows":['],
    ids=['untyped', 'after_words', 'typed'],
)
@pytest.mark.parametrize('between', ['\n', ' '], ids=['own_line', 'same_line'])
def test_a_call_after_the_markdown_block_behind_data_that_never_closes_is_pending(between, data, call):
    """The block quotes the call in it, not the one on its own line after it: that call is not lost."""
    assert_asked_again(FINISHED_ANSWER + between + data + '\n```json\n' + TOOL_CALL + '\n```\n' + call)


@pytest.mark.parametrize(
    'broken',
    [
        '{"type":"final","content":"5" {\n"}',
        '{"type":"final","content":"{"a":"x } y"} 5" { \n"}',
        '{"type":"final","content":"5" } { "b" 5""}',
        '{"type":"final","content":{"a":it\'s a "b""}',
    ],
)
def test_a_markdown_block_that_may_be_text_of_a_broken_object_does_not_quote_the_call(broken):
    """A quote left open before the block, or a damaged object, may hold its opening: the call after it counts."""
    assert_asked_again(FINISHED_ANSWER + '\n' + broken + '\n```json\n' + TOOL_CALL + '\n```')


def test_a_call_inside_the_text_that_broke_off_is_not_pending_work():
    """The quote of the broken answer is still open on that line."""
    ask, feedback = scripted(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + ' by sending ' + TOOL_CALL)
    assert answer_of(reply._run_model_turn(ask)) == 'I created the Acme record.'
    assert len(feedback) == 1


def test_a_whole_call_in_the_middle_of_a_sentence_after_both_answers_is_only_shown():
    raw = FINISHED_ANSWER + '\n{"type":"final","content":"done"\nI sent ' + TOOL_CALL + ' before.'
    ask, feedback = scripted(raw)
    assert answer_of(reply._run_model_turn(ask)) == 'I created the Acme record.'
    assert len(feedback) == 1


@pytest.mark.parametrize('call', [TOOL_CALL, BROKEN_TOOL_CALL])
def test_the_marker_before_any_json_answer_still_decides(call):
    """A reply whose FINAL marker comes first reads the same with and without the cut-off answer."""
    raw = f'{FINAL_SENTINEL} Created.\n' + CUT_OFF_FINAL + '\n' + call
    ask, feedback = scripted(raw)
    turn = reply._run_model_turn(ask)
    assert answer_of(turn).startswith('Created.')
    assert len(feedback) == 1


#: What the string alternative of ``_TOKEN`` or ``_LOOSE_TOKEN`` reads at a quote before it fails, when that
#: quote comes back as a token alone: in double quotes to the end of the text, in single quotes to the line's end
_FAILED_STRING = {
    '"': re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*', re.S),
    "'": re.compile(r"'[^'\\\r\n]*(?:\\.[^'\\\r\n]*)*", re.S),
}
#: A quote a scan may try a string at
_ANY_QUOTE = re.compile('["\']')
#: How many characters before a quote a pattern's look-behind may need
_LOOK_BEHIND = 8


class _CountingPattern:
    """A compiled pattern of the reader that adds to a tally the characters each of its scans covers."""

    def __init__(self, pattern: 're.Pattern[str]', tally: List[int], strings: bool):
        self._pattern, self._tally, self._strings = pattern, tally, strings

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pattern, name)

    def search(self, text: str, pos: int = 0, endpos: int = sys.maxsize) -> Any:
        found = self._pattern.search(text, pos, endpos)
        # A search that finds nothing has looked at every character up to the end
        self._tally[0] += max(1, (found.end() if found else min(len(text), endpos)) - pos)
        return found

    def match(self, text: str, pos: int = 0, endpos: int = sys.maxsize) -> Any:
        found = self._pattern.match(text, pos, endpos)
        self._tally[0] += max(1, found.end() - pos) if found else 1
        return found

    def fullmatch(self, text: str, pos: int = 0, endpos: int = sys.maxsize) -> Any:
        found = self._pattern.fullmatch(text, pos, endpos)
        self._tally[0] += max(1, found.end() - pos) if found else 1
        return found

    def _strings_given_up(self, text: str, start: int, stop: int) -> int:
        """
        What the scan read at quotes from `start` to `stop` where it found nothing: a string it tried there and gave up.

        The pattern tries a string at a quote and fails where ``_FAILED_STRING`` stops. Whether it tries one at all is
        asked of the pattern itself: given that text with the quote closed, does it read it as one string.
        """
        work = 0
        for quote in _ANY_QUOTE.finditer(text, start, stop):
            at, mark = quote.start(), quote.group()
            reach = _FAILED_STRING[mark].match(text, at).end()
            before = max(0, at - _LOOK_BEHIND)
            probe = text[before:reach] + mark
            tried = self._pattern.match(probe, at - before)
            if tried and tried.end() == len(probe):
                work += reach - at
        return work

    def finditer(self, text: str, pos: int = 0, endpos: int = sys.maxsize) -> Iterator[Any]:
        read_to = pos
        for found in self._pattern.finditer(text, pos, endpos):
            self._tally[0] += max(1, found.end() - read_to)
            if self._strings:
                self._tally[0] += self._strings_given_up(text, read_to, found.start())
                if found.group() in _FAILED_STRING:
                    # A quote alone: the string that opens there was read to where it fails first
                    self._tally[0] += _FAILED_STRING[found.group()].match(text, found.start()).end() - found.start()
            read_to = found.end()
            yield found
        # Run to its end: the scan looked at the rest of the range. A walk that stops early reads no further.
        end = min(len(text), endpos)
        self._tally[0] += max(0, end - read_to)
        if self._strings:
            self._tally[0] += self._strings_given_up(text, read_to, end)


class _CountingJson:
    """The ``json`` module as the reader sees it, adding to the tally the length of each text it parses."""

    def __init__(self, tally: List[int]):
        self._tally = tally

    def __getattr__(self, name: str) -> Any:
        return getattr(json, name)

    def loads(self, text: str, **kwargs: Any) -> Any:
        self._tally[0] += len(text)
        return json.loads(text, **kwargs)

    def JSONDecoder(self) -> Any:
        tally = self._tally

        class _Decoder(json.JSONDecoder):
            def raw_decode(self, text: str, idx: int = 0) -> Any:
                tally[0] += len(text) - idx
                return super().raw_decode(text, idx)

        return _Decoder()


def characters_read(call: Callable[[], Any]) -> int:
    """
    How many characters the reply reader in ``langchain.py`` reads while `call` runs: a count, not a time.

    Every compiled pattern of the module and its ``json`` are swapped for ones that count. A search counts the
    characters up to the end of what it finds, or to the end of its range; a walk over matches counts as far
    as it is taken, plus what a string that never closes made the walk read before it gave up, also at a quote where
    the walk then found nothing (as at an escaped quote, if the pattern tried a string there); an anchored match
    counts what it matched; a parse counts the text it is given. Reading the same characters again counts again,
    so a reader that goes back over the reply shows as a count that grows faster than the reply. Plain string
    methods (``find``, slicing) are not counted.
    """
    module, tally = _Adapter.module, [0]
    patterns = {name: value for name, value in vars(module).items() if isinstance(value, re.Pattern)}
    real_json = module.json
    try:
        for name, pattern in patterns.items():
            setattr(module, name, _CountingPattern(pattern, tally, strings=name in ('_TOKEN', '_LOOSE_TOKEN')))
        module.json = _CountingJson(tally)
        call()
    finally:
        for name, pattern in patterns.items():
            setattr(module, name, pattern)
        module.json = real_json
    return tally[0]


def assert_linear_work(read: Callable[[Any], Any], small: Any, large: Any) -> None:
    """
    Fail when ``read(large)`` reads the reply close to quadratically more than ``read(small)``.

    ``large`` is four times ``small``. Linear reading counts about 4x the characters, quadratic about 16x; the
    bound is 8x, as for ``assert_linear_time``. The count is the same on every machine and every run.
    """
    small_work = characters_read(lambda: read(small))
    large_work = characters_read(lambda: read(large))
    assert large_work < 8 * small_work, (small_work, large_work, large_work / small_work)


@pytest.mark.parametrize(
    ('broken', 'join', 'end'),
    [
        (CUT_OFF_FINAL, '\n', TOOL_CALL),
        (CUT_OFF_FINAL, ' ', ''),
        ('{"content":"Acme reported","type":"final"', '\n', CUT_OFF_TOOL_CALL),
        ('{type:"final" {"a":', ' ', ''),
        ('{"type":"final","content":"a "b" c\\" \\\\" {', ' ', TOOL_CALL),
        (NUMBERED_FINAL, '\n', TOOL_CALL),
        (NESTED_FINAL, '\n', TOOL_CALL),
        ('{\'type\':\'final\',"m":{"a":1},"content":"x', '\n', TOOL_CALL),
        ('{type:"final",content:{"a":1,', '\n', TOOL_CALL),
        ('{"type":"final","content":[', ' ', TOOL_CALL),
        (CUT_OFF_FINAL + '\n{"a":"x} y', '\n', CALL_WITH_JSON_TEXT),
        ('{type:"final",content:["cut\n{"a":"b" c} {"d":"e" f}', '\n', TOOL_CALL),
        (NESTED_FINAL + '\n{"name":"Acme","note":"x', '\n', TOOL_CALL),
    ],
    ids=[
        'cut_off',
        'on_one_line',
        'type_last',
        'loose_keys',
        'quotes_out_of_place',
        'number_first',
        'nested_first',
        'loose_nested',
        'loose_content_object',
        'content_list',
        'braces_in_text',
        'data_out_of_step',
        'data_past_the_limit',
    ],
)
def test_thousands_of_answers_that_never_close_are_read_in_linear_time(broken, end, join):
    def read(count):
        raw = FINISHED_ANSWER + '\n' + (broken + join) * count + '\n' + end
        ask, _feedback = scripted(raw)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 500, 2000)


@pytest.mark.parametrize('end', ['"]}', ''], ids=['closed', 'cut_off'])
def test_long_data_behind_many_broken_answers_is_read_in_linear_time(end):
    def read(count):
        raw = FINISHED_ANSWER + '\n' + (NESTED_FINAL + '\n{"rows":["' + 'x' * 600 + end + '\n') * count
        ask, _feedback = scripted(raw + TOOL_CALL)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 64, 256)


def test_objects_out_of_step_inside_one_another_in_a_broken_answer_are_read_in_linear_time():
    def read(count):
        raw = '{"type":"final","content":["a "b" c\n' + '{"a":"b" c ' * count + '}' * count + '\n]}'
        ask, _feedback = scripted(FINISHED_ANSWER + '\n' + raw)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 500, 2000)


def test_the_work_count_sees_a_string_tried_at_every_escaped_quote(monkeypatch):
    """
    A token pattern that tries a string at each escaped quote reads to the end of the line each time; the count shows it.

    Such work stays inside one search of ``re``, so it is counted from what the pattern itself reads at each quote.
    """
    module = _Adapter.module
    real = module._LOOSE_TOKEN.pattern
    broken = real.replace("|(?<!\\\\)'[^", "|'[^", 1)
    assert broken != real

    def work(count: int) -> int:
        return characters_read(lambda: list(module._LOOSE_TOKEN.finditer("'" + "\\'" * count)))

    assert work(2000) < 8 * work(500)
    monkeypatch.setattr(module, '_LOOSE_TOKEN', re.compile(broken, re.S))
    assert work(2000) > 8 * work(500)


@pytest.mark.parametrize('end', ['', '\n' + TOOL_CALL, "'"])
def test_a_string_in_single_quotes_that_never_closes_is_read_in_linear_time(end):
    def read(count):
        ask, _feedback = scripted(FINISHED_ANSWER + '\n{type:"final",content:\'' + "\\'" * count + end)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 500, 2000)


@pytest.mark.parametrize('end', ['', TOOL_CALL])
@pytest.mark.parametrize('escaped', ['{\\"a\\":1,', '{\\n  \\"a\\": 1,', '{\\\\\\"a\\\\\\":1,'])
def test_escaped_json_after_an_answer_that_never_closes_is_read_in_linear_time(escaped, end):
    def read(count):
        ask, _feedback = scripted(FINISHED_ANSWER + '\n' + CUT_OFF_FINAL + '\n' + escaped * count + '\n' + end)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 250, 1000)


#: A tool call in a closed markdown block, as a model shows or sends one
FENCED_CALL = '\n```json\n' + TOOL_CALL + '\n```'


@pytest.mark.parametrize(
    'before',
    ['Here is data: {"rows": [1, 2', '{"note":"x "y" z","name":"a"}', 'Sure.\n{"type":"note","text":"cut'],
    ids=['data_cut_off', 'data_with_a_name', 'typed_data_cut_off'],
)
def test_a_closed_block_does_not_hide_a_call_when_no_answer_came_before(before):
    """With no finished answer, a closed block is not a place for examples: the reply is asked for a tool call again."""
    ask, feedback = scripted(before + FENCED_CALL)
    with pytest.raises(ValueError):
        reply._run_model_turn(ask)
    assert len(feedback) == 3
    assert all('Generate the required tool call' in hint for hint in feedback[1:])


@pytest.mark.parametrize('end', ['', '\nUse set() not {}.}', '\nUse "x"}'], ids=['nothing', 'closing', 'quote_closing'])
def test_a_long_line_with_no_word_before_many_calls_is_read_in_linear_time(end):
    def read(count):
        raw = FINISHED_ANSWER + "\n{'type':'final','content':'cut\n" + '-' * (60 * count) + ' x ' + TOOL_CALL * count
        ask, _feedback = scripted(raw + '}' + end)
        try:
            reply._run_model_turn(ask)
        except ValueError:
            pass

    assert_linear_work(read, 200, 800)


@pytest.mark.parametrize('end', ['\nUse set() not {}.}', '\nUse "x"}'], ids=['closing', 'quote_closing'])
def test_known_limit_a_python_answer_cut_off_before_a_call_and_a_stray_closing_is_delivered(end):
    """
    Known limit: after a cut-off answer written as a Python dict, a call on its own line and a later stray
    closing end the answer, so the finished answer is delivered and the call is lost. The double-quoted and
    JavaScript forms are asked again.
    """
    raw = FINISHED_ANSWER + "\n{'type':'final','content':'cut\nNext: " + TOOL_CALL + end
    assert_answer_delivered(raw)
    for cut in ['{"type":"final","content":"cut', '{type:"final",content:"cut']:
        assert_asked_again(FINISHED_ANSWER + '\n' + cut + '\nNext: ' + TOOL_CALL + end)


def test_known_limit_a_call_in_a_sentence_after_an_object_answer_that_broke_off_is_asked_again():
    """
    Known limit: after an answer whose content object broke off, a whole call in the middle of a sentence is
    still taken for pending work. After a string answer that broke off it is only shown.
    """
    sentence = '\nI would send ' + TOOL_CALL + ' next.'
    assert_asked_again(FINISHED_ANSWER + '\n{"type":"final","content":{"a":1,' + sentence)
    assert_answer_delivered(FINISHED_ANSWER + '\n{"type":"final","content":"done"' + sentence)
