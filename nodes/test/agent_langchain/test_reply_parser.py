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
from typing import Any, List, Tuple

import pytest

from .._real_langchain import LANGCHAIN_SYMBOLS, load_adapter, real_langchain_or_skip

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
CUT_OFF_FINAL = '{"type":"final","content":"Acme reported revenue of 12'
# Closed `final` envelopes written as a JavaScript object and as a Python dict.
LOOSE_FINALS = ['{type:"final",content:"extra"}', "{'type': 'final', 'content': 'extra'}"]
TOOL_CALL = '{"type":"tool_call","name":"crm.create","args":{"name":"Acme"}}'
# Text a model stacks onto a call: an answer about the result of work that has not run yet.
STACKED_FINAL = '\nFINAL>>> I created the Acme record.'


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
# The sentinel
# ---------------------------------------------------------------------------


class TestSentinel:
    @pytest.mark.parametrize(
        'after',
        [
            '{"type":"final","content":"example"} is the format.',
            '{"company":"Acme","revenue":12',
        ],
    )
    def test_an_answer_that_only_quotes_an_envelope_is_delivered_as_written(self, after):
        """Unwrapping it would drop the text around the envelope. Only text that is the envelope, whole, is read as one."""
        assert answer_of(parse(FINAL_SENTINEL + ' ' + after)) == after

    @pytest.mark.parametrize(
        'before',
        [
            '{\n  "name": "Launch",\n  "configurations": [{"args": ["--verbose"]}],  // flags\n}',
            # After an object of another type that never closes, only a tool call counts.
            '{"type":"note","draft":[\n{"type":"final","content":"old"}',
        ],
    )
    def test_other_text_before_the_sentinel_does_not_take_it_away(self, before):
        """
        Only an envelope that is not finished keeps the marker from being read: a tool call or a
        broken `final` that is not quoted, or a tool call anywhere that does not parse.
        """
        assert parse(before + '\nFINAL>>> Done.').content == 'Done.'

    def test_a_marker_with_nothing_after_it_leaves_a_final_envelope_that_parses_as_the_answer(self):
        """Only a `final` envelope: a quoted tool call before a bare marker does not run and is not an answer."""
        assert parse('{"type":"final","content":"42"}\n' + FINAL_SENTINEL).content == '42'
        assert parse('Earlier ' + TOOL_CALL + ' returned 5.\n' + FINAL_SENTINEL) is None

    @pytest.mark.parametrize(
        'before',
        [
            '{\n  "name": "crm."create",\n  "args": {"name": "Acme"}\n}',
            # A comment does not make it less of a call, with its type or without.
            '{\n  // create it\n  "name": "crm.create",\n  "args": {"name": "Acme"}\n}',
            "{'type': 'tool_call', 'name': 'crm.create', 'args': {'name': 'Acme'}}",
        ],
    )
    def test_a_claim_after_a_tool_call_that_does_not_run_is_not_delivered(self, before):
        """
        The marker line is a claim about the call: one that is not quoted, or one anywhere that
        does not parse. The reply is retried.
        """
        assert parse(before + '\nFINAL>>> Created.') is None

    @pytest.mark.parametrize(
        'before, after',
        [
            # A closing, a full stop, emphasis, a markup tag or a comment after it is no word.
            ('Action: ', ' // run it'),
            # Neither is another object that opens after it.
            ('Action: ', ' {"note": "next"}'),
            # And one with no word before it stands whatever comes after it.
            ('- ', ' is the next step.'),
            # A carriage return ends a line as a newline does.
            ('Action: ', '\rnow'),
        ],
    )
    def test_a_tool_call_that_is_not_quoted_stands(self, before, after):
        """Only a call with a word before it and a word after it on its line is quoted. Read as quoted, its claim was delivered and nothing ran."""
        turn = parse(before + TOOL_CALL + after + STACKED_FINAL)

        assert turn.content == ''
        assert turn.tool_calls[0]['name'] == 'crm.create'


# ---------------------------------------------------------------------------
# JSON envelopes
# ---------------------------------------------------------------------------


class TestJsonEnvelope:
    @pytest.mark.parametrize('content, text', [('null', '')])
    def test_a_final_whose_content_is_a_scalar_comes_back_as_json(self, content, text):
        """`true` stays `true`, not Python's `True`. A null content is an empty answer, as before."""
        assert parse('{"type":"final","content":' + content + '}').content == text

    def test_tool_call_ids_are_opaque_and_distinct(self):
        raw = '{"type":"tool_call","name":"srv.tool","args":{}}'

        first, second = parse(raw).tool_calls[0]['id'], parse(raw).tool_calls[0]['id']

        assert re.fullmatch(r'call_[0-9a-f]{12}', first)
        assert first != second

    def test_tool_call_args_default_to_an_empty_dict(self):
        assert parse('{"type":"tool_call","name":"srv.ping"}').tool_calls[0]['args'] == {}

    @pytest.mark.parametrize(
        'args, expected',
        [
            ('"hello"', {'input': 'hello'}),
        ],
    )
    def test_tool_call_args_that_are_not_an_object_are_wrapped(self, args, expected):
        turn = parse('{"type":"tool_call","name":"srv.echo","args":' + args + '}')

        assert turn.tool_calls[0]['args'] == expected

    @pytest.mark.parametrize(
        'raw',
        [
            None,
        ],
    )
    def test_anything_else_is_refused(self, raw):
        assert parse(raw) is None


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

    def test_an_escaped_backslash_before_the_closing_quote_still_closes(self):
        assert parse('{"type":"final","content":"a "b" path C:\\\\"}').content == 'a "b" path C:\\'

    @pytest.mark.parametrize(
        'raw',
        [
            '{"type":"final","content":"a "b"","note":"z "w""}',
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
            '[{"a":"x","b":"y"}] is the list.',
        ],
    )
    def test_json_and_quoted_words_inside_the_answer_are_not_taken_for_a_member(self, answer):
        """Only text that reads as the envelope's other members, up to its closing brace, ends the content early."""
        assert parse('{"type":"final","content":"' + answer + '"}').content == answer

    @pytest.mark.parametrize(
        'second',
        [
            '{"content":{"a":1},"note":true,"type":"final"}',
        ],
    )
    def test_a_second_envelope_stacked_after_a_broken_one_is_not_its_content(self, second):
        """Its closing would otherwise be taken for the first one's, and the person shown both envelopes."""
        raw = '{"type":"final","content":"a "b" c"}\n' + second

        assert reply._salvage_final_content(raw) is None
        assert parse(raw) is None

    @pytest.mark.parametrize(
        'text, at, escaped',
        [
            ('\\\\\\"', 3, True),
        ],
    )
    def test_a_quote_is_escaped_by_an_odd_number_of_backslashes(self, text, at, escaped):
        assert reply._is_escaped(text, at) is escaped

    def test_unescaping_joins_a_surrogate_pair_into_one_character(self):
        """JSON spells an emoji as two escapes. Decoded apart they are lone surrogates, which do not encode."""
        assert reply._unescape_json_string_body('\\uD83D\\uDE00') == '😀'
        recovered = reply._unescape_json_string_body('all done \\uD83D\\uDE00, shipping')
        assert recovered == 'all done 😀, shipping'
        assert recovered.encode('utf-8').decode('utf-8') == recovered

    def test_a_malformed_unicode_escape_does_not_end_the_turn(self):
        """It raised out of the parser, so the turn failed on the first reply with no retry."""
        ask, feedback = scripted('{"type":"final","content":"a "b" \\u-001 c"}')

        assert reply._run_model_turn(ask).content == 'a "b" \\u-001 c'
        assert len(feedback) == 1


# ---------------------------------------------------------------------------
# The retry hint
# ---------------------------------------------------------------------------


class TestRetryHint:
    @pytest.mark.parametrize(
        'text, kind',
        [
            # A type that is no envelope's is none, whatever is nested under it.
            ('{"type":"task","args":{"type":"tool_call","x":"a "b" c"}}', None),
            ('{type: "tool_call", name: "crm.get_deal"}', 'tool_call'),
            # A `final` named in an object inside a sentence is prose.
            ('Set msg = {"type": "final", "content": text} before returning.', None),
            ('Calling: {"name":"crm.create","args":{"note":"a "b" c"}}', 'tool_call'),
            # A stray quote puts the reading out of step, and the types named after it decide: a tool call's first.
            ('{"args":{"type":"final","note":"5" tall"},"type":"tool_call","name":"crm.create"}', 'tool_call'),
            ('{"content":"5" tall","type":"final"}', 'final'),
            # A name and arguments with no type, on a line of their own after a brace that is prose.
            ('Use {curly} here.\n{"name":"crm.create","args":{}}', 'tool_call'),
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
            ('{"a": 1, "b": "cut off }', {'a': None, 'b': None}, None, False),
            ('{name: "x", args: {}}', {}, None, False),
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

    @pytest.mark.parametrize(
        'raw',
        [
            '{"name":"crm.create","args":{}}',
        ],
    )
    def test_a_tool_call_that_lost_its_type_is_asked_for_again_as_a_tool_call(self, raw):
        """Pointing it at the sentinel would trade the work for a sentence about it."""
        hint = reply._parse_failure_hint(raw)

        assert 'not one of the allowed shapes' in hint
        assert hint.endswith(
            'Generate the required tool call from the task and tool schema as {"type":"tool_call","name":"server.tool","args":{...}}.'
        )
        assert FINAL_SENTINEL not in hint

    @pytest.mark.parametrize(
        'raw',
        [
            '```json\n' + BROKEN_TOOL_CALL + '\n```',
        ],
    )
    def test_the_break_is_found_inside_a_fence_and_after_a_line_of_prose(self, raw):
        """The position is the one in the JSON, where the model can see the stray quote, not character 0."""
        hint = reply._parse_failure_hint(raw)

        assert hint == reply._parse_failure_hint(BROKEN_TOOL_CALL)
        assert 'at character 67' in hint
        assert '"content":"a "quoted' in hint


# ---------------------------------------------------------------------------
# One model turn: the retry loop and what it ends on
# ---------------------------------------------------------------------------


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


@pytest.mark.parametrize('prefix, suffix', [('```json\n', '\n```')])
@pytest.mark.parametrize(
    'broken',
    [
        '{"name: "crm.get_deal", "type":"tool_call", "args":{"deal_id":42}}',
        '{name": "crm.get_deal", "type":"tool_call", "args":{"deal_id":42}}',
        '{"args": "deal_id": 42}, "type":"tool_call", "name":"crm.get_deal"}',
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


class TestRunModelTurn:
    def test_each_failed_attempt_adds_its_hint(self):
        ask, feedback = scripted('', 'Some prose.', FINAL_SENTINEL + 'Done.')

        assert reply._run_model_turn(ask).content == 'Done.'
        assert feedback[1] == '\n\nsystem: Your last output was empty.'
        assert feedback[2] == feedback[1] + '\n\nsystem: ' + reply._parse_failure_hint('Some prose.')

    @pytest.mark.parametrize(
        'text, said',
        [
            # An envelope the reply parses to counts wherever it sits. The error names the text after it.
            ('I will call {"name":"","type":"tool_call"} now.', 'not valid JSON'),
            # A reply that was cut off right after its brace is not prose.
            ('{', 'not valid JSON'),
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
        'text',
        [
            '{"a", "b"} is a set literal in Python.',
        ],
    )
    def test_prose_that_skipped_the_sentinel_is_still_the_answer(self, text):
        """#3367 cases G and H. The model said something readable, so it is delivered once the retries are spent."""
        ask, feedback = scripted(text)

        assert answer_of(reply._run_model_turn(ask)) == text
        assert len(feedback) == 3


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
    """Four times the input must not approach quadratic (16x) CPU growth.

    Alternate sizes on the same worker and compare medians. Thread CPU time excludes
    scheduling delays from other CI workers; a generous 8x ratio allows normal noise.
    Batch enough calls to span several Windows CPU-clock ticks (which can be 15.6 ms),
    using the same repetition count for both sizes. Pytest's suite timeout remains
    the watchdog for a parser that never returns.
    """
    from statistics import median
    from time import thread_time

    def measure(raw, repetitions):
        started = thread_time()
        for _ in range(repetitions):
            ask, _feedback = scripted(raw)
            try:
                reply._run_model_turn(ask)
            except ValueError:
                pass
        return thread_time() - started

    replies = [make_reply(count // 4), make_reply(count)]
    for raw in replies:
        measure(raw, 1)
    repetitions = 1
    while measure(replies[0], repetitions) < 0.125:
        repetitions *= 2
    samples = [[], []]
    for _ in range(3):
        for index, raw in enumerate(replies):
            samples[index].append(measure(raw, repetitions))
    small, large = (median(sample) for sample in samples)
    assert large < 8 * small, (small, large)


@pytest.mark.parametrize(
    'body',
    [
        # The same in a fence that never closes, a call whose escaping is broken, and the parallel form cut off.
        '```json\n{"type":"tool_call","name":"crm.create","args":{"name":"Ac',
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
    'body',
    [
        # The type's colon missing, an equals sign in its place, and the key and value in curly quotes.
        '{"type" "tool_call","name":"crm.create","args":{}}',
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


@pytest.mark.parametrize('raw', ["{'type': 'final', 'content': 'Answer'}"])
@pytest.mark.parametrize('prefix, suffix', [('FINAL>>> ', '')])
def test_a_final_with_unquoted_or_single_quoted_keys_is_retried(raw, prefix, suffix):
    """An invalid final is protocol, including after a marker; its raw envelope is not prose to deliver."""
    ask, feedback = scripted(prefix + raw + suffix)
    with pytest.raises(ValueError, match='No valid tool call or final answer after 3 attempts'):
        reply._run_model_turn(ask)
    assert len(feedback) == 3


@pytest.mark.parametrize(
    'number',
    [
        '1e400',
    ],
)
@pytest.mark.parametrize(
    'shape',
    [
        '{"type":"final","content":%s}',
    ],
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


@pytest.mark.parametrize(
    'label',
    [
        'c++',
    ],
)
def test_fence_labels_with_digits_or_punctuation_allow_final_recovery(label):
    raw = '```' + label + '\n{"type":"final","content":"a "b" c"}\n```'
    assert answer_of(parse(raw)) == 'a "b" c'
    assert parse('FINAL>>>\n' + raw).content == 'a "b" c'
    assert parse('```' + label + '\n' + CUT_OFF_FINAL) is None
    assert parse('FINAL>>>\n```' + label + '\n' + TOOL_CALL + '\n```') is None


@pytest.mark.parametrize(
    'separator',
    [
        '\r\n',
    ],
)
def test_a_marker_line_separator_is_removed_once(separator):
    assert answer_of(parse(FINAL_SENTINEL + separator + '  hello')) == '  hello'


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
    @pytest.mark.parametrize(
        'example',
        [
            TOOL_CALL,
        ],
    )
    @pytest.mark.parametrize('call', [BROKEN_TOOL_CALL])
    def test_a_fenced_example_does_not_hide_a_later_unfenced_call(self, example, call):
        raw = '{"type":"final","content":"Done."}\n```json\n' + example + '\n```\n' + call
        ask, feedback = scripted(raw)
        with pytest.raises(ValueError):
            reply._run_model_turn(ask)
        assert len(feedback) == 3
        assert 'tool call' in feedback[1]

    @pytest.mark.parametrize('fence', ['~~~json'])
    @pytest.mark.parametrize('call', [TOOL_CALL])
    def test_a_closed_fenced_example_after_a_final_is_not_pending_work(self, fence, call):
        closing = fence.rstrip('json5')
        raw = '{"type":"final","content":"Here is how to call it."}\n\n' + fence + '\n' + call + '\n' + closing
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == 'Here is how to call it.'
        assert len(feedback) == 1

    @pytest.mark.parametrize('statement', ['return ', 'yield ', 'result = ', 'run('])
    def test_the_first_dict_in_code_is_not_a_typeless_call(self, statement):
        raw = 'Use this helper:\n\ndef f():\n    ' + statement + '{"name": "x", "args": [1]}'
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == raw
        assert len(feedback) == 3

    @pytest.mark.parametrize(
        'escape',
        [
            r'\udfff',
        ],
    )
    def test_recovered_unpaired_surrogates_can_be_encoded(self, escape):
        raw = '{"type":"final","content":"bad ' + escape + ' "x""}'
        ask, feedback = scripted(raw)
        answer = answer_of(reply._run_model_turn(ask))
        assert answer.encode('utf-8').decode('utf-8') == answer
        assert '\\u' in answer
        assert len(feedback) == 1


class TestCodeDictionariesAndUnicodeFinals:
    @pytest.mark.parametrize(
        'prefix',
        [
            'client.run(get_name("crm"), ',
            r'client.run("quoted \" )", ',
        ],
    )
    def test_later_arguments_and_arrow_function_dictionaries_are_answer_text(self, prefix):
        raw = 'Call it like this:\n\n' + prefix + '{"name": "x", "args": [1]})'
        ask, feedback = scripted(raw)
        assert answer_of(reply._run_model_turn(ask)) == raw
        assert len(feedback) == 3

    @pytest.mark.parametrize('expression', ['return {call}'])
    @pytest.mark.parametrize('claim', ['FINAL>>> Created.'])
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
        'wrapper',
        [
            '```json\n{}\n```',
        ],
    )
    @pytest.mark.parametrize(
        ('content', 'expected'),
        [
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
