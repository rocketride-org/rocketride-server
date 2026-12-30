# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Review regressions: ambiguous execution and complete parallel batches (#3494)."""

import json

import pytest

from ai.common.agent._internal import protocol

from .test_protocol import scripted

CALLS = [
    {'type': 'tool_call', 'name': 'crm.get', 'args': {'id': 1}},
    {'type': 'tool_call', 'name': 'crm.list', 'args': {}},
]
BATCH = json.dumps({'type': 'tool_calls', 'calls': CALLS})
ARRAY = json.dumps(CALLS)


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('newline', ['\n', '\r', '\r\n'])
@pytest.mark.parametrize('call', [json.dumps(CALLS[0]), BATCH])
def test_a_call_cancelled_by_later_prose_does_not_run(parallel, newline, call):
    raw = newline.join(['I could run', call, 'but it is not needed.', 'FINAL>>> Nothing to do.'])
    ask, feedback = scripted(raw)
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=parallel)
    assert len(feedback) == 3
    assert 'surrounding prose' in feedback[1]
    ask, feedback = scripted(raw, 'FINAL>>> Nothing to do.')
    answer = protocol.run_model_turn(ask, allow_parallel=parallel)
    assert answer.content == 'Nothing to do.'
    assert answer.tool_calls == []
    assert len(feedback) == 2


@pytest.mark.parametrize('pretty', [False, True])
@pytest.mark.parametrize('wrapper', ['{}', '```json\n{}\n```', 'Here are the calls: {}', '{}\nFINAL>>> Done.'])
def test_call_arrays_run_all_entries_only_with_parallel_support(wrapper, pretty):
    raw = wrapper.format(json.dumps(CALLS, indent=2) if pretty else ARRAY)
    answer = protocol.parse_reply(raw, allow_parallel=True)
    assert [(call['name'], call['args']) for call in answer.tool_calls] == [('crm.get', {'id': 1}), ('crm.list', {})]
    assert len({call['id'] for call in answer.tool_calls}) == 2
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask)
    assert len(feedback) == 3
    assert 'one tool call per reply' in feedback[1]


@pytest.mark.parametrize(
    'bad',
    [
        None,
        'bad',
        {},
        {'args': {'id': 2}},
        {'name': ''},
        {'name': None},
        {'name': 2},
        {'type': 'final', 'name': 'crm.get'},
    ],
)
@pytest.mark.parametrize('array', [False, True])
@pytest.mark.parametrize('index', [0, 1, 2])
def test_invalid_batches_are_retried_atomically_with_the_bad_index(bad, array, index):
    entries = CALLS.copy()
    entries.insert(index, bad)
    raw = json.dumps(entries if array else {'type': 'tool_calls', 'calls': entries})
    assert protocol.parse_reply(raw, allow_parallel=True) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=True)
    assert len(feedback) == 3
    assert f'index {index}' in feedback[1]
    ask, feedback = scripted(raw, BATCH)
    repaired = protocol.run_model_turn(ask, allow_parallel=True)
    assert len(repaired.tool_calls) == 2
    assert len(feedback) == 2


@pytest.mark.parametrize('raw', ['[' + json.dumps(CALLS[0]) + ',', ARRAY[:-1]])
@pytest.mark.parametrize('wrapper', ['{}', 'Here are the calls: {}', '```json\n{}\n```'])
def test_a_truncated_array_never_dispatches_its_first_complete_call(raw, wrapper):
    raw = wrapper.format(raw)
    assert protocol.parse_reply(raw, allow_parallel=True) is None
    assert protocol.parse_reply(raw) is None


@pytest.mark.parametrize('calls', [BATCH, ARRAY])
def test_calls_after_a_marker_retry_with_both_parallel_shapes(calls):
    raw = 'FINAL>>> ' + calls
    assert protocol.parse_reply(raw, allow_parallel=True) is None
    ask, feedback = scripted(raw, BATCH)
    assert len(protocol.run_model_turn(ask, allow_parallel=True).tool_calls) == 2
    assert '"type":"tool_call"' in feedback[1]
    assert '"type":"tool_calls"' in feedback[1]
    assert 'without FINAL>>>' in feedback[1]


@pytest.mark.parametrize('tail', ['', '\nFINAL>>> Done.', '\n```'])
def test_combined_final_and_pending_call_is_diagnosed_before_extra_data(tail):
    raw = '{"type":"final","content":"Done."}\n' + json.dumps(CALLS[0]) + tail
    problem, _excerpt, remedy = protocol._diagnose(raw, allow_parallel=True)
    assert problem == 'combined a final answer with a pending tool call.'
    assert 'Generate the required tool call' in remedy
    assert 'do not answer in prose' in remedy


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('wrapper', ['{}', '```json\n{}\n```'])
@pytest.mark.parametrize('kind', ['tool_call', 'tool_calls'])
@pytest.mark.parametrize('opening', ['{"type":', '{"type" ', '{type:', '{\n// call\n"type":'])
def test_a_broken_call_after_the_marker_retries_instead_of_becoming_an_answer(parallel, wrapper, kind, opening):
    broken = '{"type":"tool_call","name":"crm.create","args":{"note":"a "quoted" word"}}'
    if kind == 'tool_calls':
        broken = '{"type":"tool_calls","calls":[' + broken + ']}'
    broken = broken.replace('{"type":', opening, 1)
    raw = 'FINAL>>> ' + wrapper.format(broken)
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=parallel)
    assert len(feedback) == 3
    ask, feedback = scripted(raw, json.dumps(CALLS[0]))
    result = protocol.run_model_turn(ask, allow_parallel=parallel)
    assert [call['name'] for call in result.tool_calls] == ['crm.get']
    assert len(feedback) == 2
    assert 'without FINAL>>>' in feedback[1]
    quoted = 'The malformed example is ' + broken + ' and needs escaping.'
    assert protocol.parse_reply('FINAL>>> ' + quoted).content == quoted


@pytest.mark.parametrize('wrapper', ['{}', '```json\n{}\n```', '[{}]', 'FINAL>>> {}', '{}\nFINAL>>>'])
@pytest.mark.parametrize('value', ['1e400', '-1e400', 'NaN', 'Infinity', '-Infinity'])
@pytest.mark.parametrize('content', ['{}', '{{"estimate":{}}}', '[{}]'])
def test_non_finite_final_content_retries_without_emitting_invalid_json(wrapper, value, content):
    raw = wrapper.format('{"type":"final","content":' + content.format(value) + '}')
    assert protocol.parse_reply(raw) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask)
    assert len(feedback) == 3
    assert 'finite JSON numbers' in feedback[1]
    ask, feedback = scripted(raw, '{"type":"final","content":{"estimate":1e300}}')
    result = protocol.run_model_turn(ask)
    assert json.loads(result.content) == {'estimate': 1e300}
    assert len(feedback) == 2


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'comment', ['// example wrapper', '/* example wrapper */', '// } closes only the comment', '/* { [ ] } */']
)
def test_comments_cannot_authorize_calls_nested_in_an_object_wrapper(parallel, comment):
    raw = '{\n  ' + comment + '\n  ' + json.dumps(CALLS[0]) + '\n}'
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=parallel)
    assert len(feedback) == 3
    # A closed ordinary object does not hide a later, independent call.
    result = protocol.parse_reply('Example: {"x":1}\n' + json.dumps(CALLS[0]), allow_parallel=parallel)
    assert [call['name'] for call in result.tool_calls] == ['crm.get']


FINAL_THEN_A_BROKEN_FINAL = '{"type":"final","content":"Done."}\n{"type":"final","content":"bad "quote" here"}'


@pytest.mark.parametrize('parallel', [False, True])
def test_a_broken_final_after_a_valid_final_does_not_hide_pending_work(parallel):
    raw = FINAL_THEN_A_BROKEN_FINAL + '\n' + json.dumps(CALLS[0])
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=parallel)
    assert len(feedback) == 3


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'tail', ['', '\nFINAL>>> Claimed.', '\n```json\n' + json.dumps(CALLS[0]) + '\n```'], ids=['end', 'marker', 'fenced']
)
def test_a_broken_final_after_a_valid_final_with_no_work_after_it_keeps_the_answer(parallel, tail):
    """The first envelope is the turn, for both adapters."""
    raw = FINAL_THEN_A_BROKEN_FINAL + tail
    assert protocol.parse_reply(raw, allow_parallel=parallel).content == 'Done.'
    first, broken = FINAL_THEN_A_BROKEN_FINAL.split('\n')
    quoted = first + '\n```json\n' + broken + '\n' + json.dumps(CALLS[0]) + '\n```'
    assert protocol.parse_reply(quoted, allow_parallel=parallel).content == 'Done.'


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('calls', [ARRAY, json.dumps([CALLS[0]]), ARRAY[:-1]], ids=['two', 'one', 'cut_off'])
def test_an_answer_that_ends_in_an_example_call_array_is_delivered_after_the_marker(parallel, calls):
    """As an answer that ends in one example call is. Only text that opens with the array is a misplaced batch."""
    answer = 'Send the calls like this:\n' + calls
    assert protocol.parse_reply('FINAL>>> ' + answer, allow_parallel=parallel).content == answer
    for opens_with_it in (calls, '```json\n' + calls, '```json\n' + calls + '\n```'):
        assert protocol.parse_reply('FINAL>>> ' + opens_with_it, allow_parallel=parallel) is None


@pytest.mark.parametrize(
    'prefix',
    ['Note [1].\n', 'Example: {"x":1}\n', 'Note [1] and [2].\n', 'See https://example.test: ', '[{"x":1}]\n'],
)
@pytest.mark.parametrize('parallel', [False, True])
def test_a_preamble_cannot_bypass_complete_call_array_validation(prefix, parallel):
    raw = prefix + json.dumps([CALLS[0], {'args': {}}])
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    ask, feedback = scripted(raw)
    with pytest.raises(ValueError, match='after 3 attempts'):
        protocol.run_model_turn(ask, allow_parallel=parallel)
    assert len(feedback) == 3
    result = protocol.parse_reply(prefix + ARRAY, allow_parallel=parallel)
    if parallel:
        assert [call['name'] for call in result.tool_calls] == ['crm.get', 'crm.list']
    else:
        assert result is None
    single = protocol.parse_reply(prefix + json.dumps([CALLS[0]]), allow_parallel=parallel)
    assert [call['name'] for call in single.tool_calls] == ['crm.get']
    assert protocol.parse_reply(prefix + ARRAY[:-1], allow_parallel=parallel) is None


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'prose',
    [
        'See [https://a.com](https://a.com) first.\n',
        'Source: [https://a.com/api]\n',
        'Plan [see https://a.com/x]: ',
        'The range is [0, 1).\n',
        'Checking [src/*] now.\n',
        '[//]: # (a comment)\n',
        '\x1b[32mcalling\x1b[0m\n',
        'Steps: [a, b\n',
        'It said [{\\"id\\":\\"7\\"},\n',
        'Files {src/*} and {https://a.com/b}.\n',
    ],
)
def test_a_bracket_in_prose_is_not_the_array_around_a_call(prose, parallel):
    """A link, a range, a glob or a colour code before a call leaves a bracket open, or seems to."""
    call = json.dumps(CALLS[0])
    result = protocol.parse_reply(prose + call, allow_parallel=parallel)
    assert [(entry['name'], entry['args']) for entry in result.tool_calls] == [('crm.get', {'id': 1})]


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'prose',
    [
        'The tool returned {\\"id\\":\\"7\\"} for "Acme".\n',
        'Reading {src//lib}.\n',
        "x = '{'\n",
        'function f() {\n  x\n',
    ],
    ids=['escaped_json', 'path', 'quoted_brace', 'open_code_block'],
)
def test_a_brace_in_prose_is_not_an_object_around_an_envelope(prose, parallel):
    """Escaped JSON, a path or a block of code before an envelope leaves a brace open, or seems to."""
    call = protocol.parse_reply(prose + json.dumps(CALLS[0]), allow_parallel=parallel)
    assert [(entry['name'], entry['args']) for entry in call.tool_calls] == [('crm.get', {'id': 1})]
    final = protocol.parse_reply(prose + '{"type":"final","content":"Done."}', allow_parallel=parallel)
    assert final.content == 'Done.'
    batch = protocol.parse_reply(prose + ARRAY, allow_parallel=parallel)
    assert len(batch.tool_calls) == 2 if parallel else batch is None


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'opening',
    ['[https://a.com](https://a.com) shows it', '[0, 1) is the range', '[src/*] holds it', '[1] and [0, 1) show it'],
)
@pytest.mark.parametrize('example', ['{}', '```json\n{}\n```', '```json\n{}\n```\n\nSend it as is.', '[{}]'])
@pytest.mark.parametrize('call', [json.dumps(CALLS[0]), '{"name":"web","args":["--port","80"]}'])
def test_an_answer_that_opens_with_a_bracket_and_shows_a_call_is_delivered(opening, example, call, parallel):
    answer = opening + ':\n\n' + example.format(call)
    assert protocol.parse_reply('FINAL>>> ' + answer, allow_parallel=parallel).content == answer


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('wrapper', ['{}', '```json\n{}\n```'])
@pytest.mark.parametrize(
    'array',
    [
        '[{"name":"web","args":["--port","80"]}]',
        '[{"name":"web","args":["--port","80"]},{"name":"db","args":[]}]',
        '[{"name":"web","args":["--port","80"]},',
    ],
    ids=['one', 'two', 'cut_off'],
)
def test_an_array_of_objects_with_a_name_and_args_is_an_answer_after_the_marker(array, wrapper, parallel):
    """As the same object with no array around it is. Only a tool call's type makes a misplaced batch of it."""
    answer = wrapper.format(array)
    assert protocol.parse_reply('FINAL>>> ' + answer, allow_parallel=parallel).content == answer


@pytest.mark.parametrize('parallel', [False, True])
def test_guard_an_array_with_a_call_inside_one_of_its_objects_is_an_answer(parallel):
    """Guard: only the array's own entries make it a batch."""
    answer = json.dumps([{'example': CALLS[0]}])
    assert protocol.parse_reply('FINAL>>> ' + answer, allow_parallel=parallel).content == answer


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'raw',
    [
        '5" pipe:\n["x", ' + ARRAY[1:],
        '5" pipe:\n[\n{"x":1},\n' + ARRAY[1:],
        '5" pipe:\n[\n// one ] of two\n{"x":1},\n' + ARRAY[1:],
    ],
)
def test_a_stray_quote_does_not_let_the_first_call_of_an_array_run_alone(raw, parallel):
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'raw',
    [
        '[Call 1: ' + json.dumps(CALLS[0]) + ', Call 2: ' + json.dumps(CALLS[1]) + ']',
        "['x', " + ARRAY[1:],
        '[// first\n' + ARRAY[1:],
        '[ // first\n' + ARRAY[1:],
        '[\n{"note": oops},\n' + ARRAY[1:],
        'The range is [0, 1).\n["x", ' + ARRAY[1:-1],
        'See [https://a.com](https://a.com).\n' + ARRAY[:-1],
    ],
)
def test_guard_a_list_of_calls_that_is_not_json_never_runs_in_part(raw, parallel):
    """Guard for the rule above: telling a bracket in prose from an array must not let one call of several run."""
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    whole = protocol.parse_reply('The range is [0, 1).\n' + ARRAY, allow_parallel=parallel)
    assert whole is None or len(whole.tool_calls) == 2


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'entry',
    [
        '{"args":{}}',
        '\nCall 2: {"args":{}}',
        '{"name":"crm.list","args":{}}',
        ' Call 2: {"name":"crm.list"}',
        '\nCall 2: {"name":"crm.list","arguments":{}}',
        '"x"',
        ' null',
    ],
)
def test_a_labelled_list_with_an_invalid_entry_does_not_run_its_first_call(entry, parallel):
    """As the same list without the label. The label only stops it from being JSON."""
    call = json.dumps(CALLS[0])
    assert protocol.parse_reply(f'[Call 1: {call},{entry}]', allow_parallel=parallel) is None


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    ('before', 'after'),
    [
        ('The range is [0, 1).\n', ', then I will answer.'),
        ('Note [1].\n', ', "then" I will answer.'),
        ('Note [1].\n', ',\n{"type":"final","content":"Answer."}'),
        ('Note [1].\n', ',\nExample arguments: {"args":{"x":1}}'),
        ('The range is [0, 1).\n', ', "then" I will answer.'),
        ('The range is [0, 1).\n', ', {"x":1} is what I pass.'),
    ],
)
def test_guard_a_comma_after_a_call_does_not_make_a_list(before, after, parallel):
    """Guard: it takes another call, or a call that is labelled as the first entry of a list. A citation or a range is prose."""
    raw = before + json.dumps(CALLS[0]) + after
    assert len(protocol.parse_reply(raw, allow_parallel=parallel).tool_calls) == 1


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize('cut_off', ['{"type":"final","content":"cut off\n', "{type:'final',content:'cut off\n"])
@pytest.mark.parametrize(
    'call',
    [
        json.dumps(CALLS[0]),
        json.dumps(CALLS[0], indent=2),
        BATCH,
        ARRAY,
        json.dumps(CALLS, indent=2),
        '```json\n' + json.dumps(CALLS[0]),
        '{"name":"crm.get","args":{},"type":"tool_call"}',
        '{"name":"crm.get","args":{}}',
        'Next: ' + json.dumps(CALLS[0]),
        '{"type":"tool_call","name":"crm.get","args":{"q":"a "b" c"}}',
    ],
    ids=['one', 'pretty', 'batch', 'array', 'pretty_array', 'open_fence', 'type_last', 'no_type', 'labelled', 'broken'],
)
def test_a_final_that_never_closes_does_not_hide_a_call_after_it(call, cut_off, parallel):
    raw = '{"type":"final","content":"Answer."}\n' + cut_off + call
    assert protocol.parse_reply(raw, allow_parallel=parallel) is None
    problem, _excerpt, _remedy = protocol._diagnose(raw, allow_parallel=parallel)
    assert problem == 'combined a final answer with a pending tool call.'


@pytest.mark.parametrize('parallel', [False, True])
@pytest.mark.parametrize(
    'rest',
    [
        '',
        ' and more.\nThen a line.',
        ' as in {"type":"tool_call","name":"x","args":{}}',
        '\n```json\n{"type":"tool_call","name":"x","args":{}}\n```',
        '\n```json\n[{"type":"tool_call","name":"x","args":{}}]\n```\nThat is how.',
        '\n{"type":"metadata","example":{"type":"tool_call","name":"x","args":{}}}',
        '\n{"type":"metadata","example":\n{"type":"tool_call","name":"x","args":{}}}',
    ],
)
def test_guard_a_final_that_never_closes_leaves_the_first_answer_standing(rest, parallel):
    """Guard: no call is pending after it: none at all, or one on its own line, in a closed block or in other data."""
    raw = '{"type":"final","content":"Answer."}\n{"type":"final","content":"cut off' + rest
    assert protocol.parse_reply(raw, allow_parallel=parallel).content == 'Answer.'


@pytest.mark.parametrize('kind', ['function', None])
def test_a_batch_entry_with_a_type_of_its_own_runs(kind):
    """The list already says its entries are calls. Models copy ``"type":"function"`` from other tool formats."""
    calls = [{'type': kind, 'name': 'crm.get', 'args': {'id': 1}}, {'name': 'crm.list', 'args': {}}]
    result = protocol.parse_reply(json.dumps({'type': 'tool_calls', 'calls': calls}), allow_parallel=True)
    assert [(call['name'], call['args']) for call in result.tool_calls] == [('crm.get', {'id': 1}), ('crm.list', {})]


@pytest.mark.parametrize('kind', ['final', 'tool_calls'])
def test_the_message_about_a_named_entry_of_another_envelope_type_is_true(kind):
    raw = json.dumps({'type': 'tool_calls', 'calls': [CALLS[0], {'type': kind, 'name': 'crm.list', 'args': {}}]})
    assert protocol.parse_reply(raw, allow_parallel=True) is None
    problem, _excerpt, _remedy = protocol._diagnose(raw, allow_parallel=True)
    assert problem == 'has an invalid call at index 1; each entry must be a tool call that names its tool.'
