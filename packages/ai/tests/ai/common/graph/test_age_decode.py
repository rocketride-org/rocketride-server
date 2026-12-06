# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
agtype decoding (Doors Audit H2): the json path's parity with the grammar, and the parsed path's bounds.

A plain value decodes with ``json.loads``; it must give exactly what the
vendored ANTLR decoder gives for the same text (types, the sign of a zero,
NaN, key order). An annotated value goes to the grammar, refused over the
byte bound before it and over the token budget inside it, stopped by the
caller's check as it runs, and nothing it built is left for the gc.
"""

import gc
import json
import math
import random

import pytest
from antlr4 import CommonTokenStream, InputStream

from ai.common.graph.age import decode as agedecode
from ai.common.graph.age._agtype.builder import ResultVisitor
from ai.common.graph.age._agtype.gen.AgtypeLexer import AgtypeLexer
from ai.common.graph.age._agtype.gen.AgtypeParser import AgtypeParser
from ai.common.graph.age.decode import AgtypeTooLarge, decode_agtype
from ai.common.graph.age.errors import AgeTranslationError


def _antlr(text):
    """The grammar's value for ``text``, as decode_agtype gave it before the json path."""
    return agedecode._to_plain(agedecode._parse_agtype_strict(text))


def _same(a, b):
    """Equal with the same types all the way down: a float's sign of zero, NaN as NaN, a map's key order."""
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        if math.isnan(a) or math.isnan(b):
            return math.isnan(a) and math.isnan(b)
        return a == b and math.copysign(1.0, a) == math.copysign(1.0, b)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    return a == b


# Plain values as AGE 1.8.0 printed them (captured live: RETURN <expr> through cypher(); scratchpad age_forms.py),
# and the edge forms of the grammar's number, string and container rules.
PLAIN_CORPUS = [
    # integers (int8out)
    '0',
    '42',
    '-7',
    '9223372036854775807',
    '-9223372036854775808',
    '-0',
    # floats (float8out, ".0" added to an integral one)
    '0.0',
    '-0.0',
    '1.0',
    '1.5',
    '-2.25',
    '0.1',
    '0.3333333333333333',
    '1e+300',
    '1e-300',
    '2.5e-05',
    '1.2345678901234568e+17',
    '1e+16',
    '1000000000000000.0',
    'NaN',
    'Infinity',
    '-Infinity',
    # exponent forms the grammar takes that AGE does not print
    '1E5',
    '1e5',
    '-1.5E-3',
    '1e400',
    '-1e400',
    '0e0',
    # strings (escape_agtype: \" \\ \b \f \n \r \t, \u00XX below space, the rest raw)
    '""',
    '"plain"',
    '"q\\"q"',
    '"a\\\\b"',
    '"tab\\tnl\\nret\\rbs\\b ff\\f"',
    '"\\u0001 ctl \\u001f"',
    '"slash/"',
    '"esc \\/ slash"',
    '"café 中 \U0001f600"',
    '"\\u00e9 \\u4e2d \\ud83d\\ude00"',
    '"lone \\ud800"',
    '"x::vertex"',
    '"::"',
    '"{\\"id\\": 1}::vertex"',
    '"a::edge]::path"',
    '" spaced "',
    # booleans and null
    'true',
    'false',
    'null',
    # containers, as AGE separates them (", " and ": ") and as the grammar also takes them
    '[]',
    '{}',
    '[1, 2.5, "s", null, true, [], {}]',
    '{"a": 1, "b": [1, {"c": "x"}], "d": null}',
    '{"a": 2, "mm": 3, "zz": 1}',
    '{"k::v": 1}',
    '[{"a": 1.0}, [[-0.0]]]',
    '[1,2,3]',
    '{"a":1,"b":2}',
    ' [ 1 ,\t2 ,\n3\r] ',
    '{"dup": 1, "other": 2, "dup": 3}',
    '[[[[[[[[[[1]]]]]]]]]]',
    '{"id": 844424930131969, "label": "P", "properties": {"s": "\\"::edge\\"", "name": "a::vertex"}}',
]


@pytest.mark.parametrize('text', PLAIN_CORPUS)
def test_a_plain_value_decodes_by_json_to_exactly_the_grammars_value(text):
    """Every plain form: json.loads takes it, and its value is the grammar's, type for type."""
    fast = json.loads(text)
    assert _same(fast, _antlr(text)), (text, fast, _antlr(text))
    assert _same(decode_agtype(text), fast)


def _random_value(rng, depth=0):
    """A random plain agtype value: AGE's scalar kinds, nested lists and maps."""
    kinds = ['int', 'float', 'str', 'bool', 'null'] + (['list', 'map'] * 2 if depth < 4 else [])
    kind = rng.choice(kinds)
    if kind == 'int':
        return rng.choice([0, -1, 1, rng.randint(-(2**63), 2**63 - 1), rng.randint(-1000, 1000)])
    if kind == 'float':
        return rng.choice(
            [
                0.0,
                -0.0,
                float('nan'),
                float('inf'),
                float('-inf'),
                rng.uniform(-1e6, 1e6),
                rng.random() * 10 ** rng.randint(-300, 300),
                float(rng.randint(-(10**6), 10**6)),
            ]
        )
    if kind == 'str':
        alphabet = 'ab:"\\/\b\f\n\r\t\x00\x01\x1f é中\U0001f600{}[],'
        return ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
    if kind == 'bool':
        return rng.random() < 0.5
    if kind == 'null':
        return None
    if kind == 'list':
        return [_random_value(rng, depth + 1) for _ in range(rng.randint(0, 5))]
    return {
        ''.join(rng.choice('ab:é') for _ in range(rng.randint(0, 4))): _random_value(rng, depth + 1)
        for _ in range(rng.randint(0, 5))
    }


def _agtype_text(value):
    """A value printed as AGE prints a plain value: JSON with ", " and ": ", floats by repr (".0" kept)."""
    return json.dumps(value, ensure_ascii=bool(random.Random(len(repr(value))).random() < 0.5))


@pytest.mark.parametrize('seed', range(20))
def test_random_plain_values_decode_by_json_to_exactly_the_grammars_value(seed):
    """Seeded random nested values (every scalar kind, escapes, unicode, NaN, -0.0): the two paths agree."""
    rng = random.Random(seed)
    for _ in range(25):
        text = _agtype_text(_random_value(rng))
        assert _same(json.loads(text), _antlr(text)), text
        assert _same(decode_agtype(text), _antlr(text)), text


ANNOTATED = {
    '{"id": 1, "label": "P", "properties": {"a": 3, "name": "x::edge"}}::vertex': {
        'id': 1,
        'label': 'P',
        'properties': {'a': 3, 'name': 'x::edge'},
    },
    '{"id": 5, "label": "K", "end_id": 2, "start_id": 1, "properties": {"w": 2}}::edge': {
        'id': 5,
        'label': 'K',
        'start_id': 1,
        'end_id': 2,
        'properties': {'w': 2},
    },
    '[{"id": 1, "label": "P", "properties": {}}::vertex, {"id": 5, "label": "K", "end_id": 2, "start_id": 1, '
    '"properties": {}}::edge, {"id": 2, "label": "P", "properties": {}}::vertex]::path': [
        {'id': 1, 'label': 'P', 'properties': {}},
        {'id': 5, 'label': 'K', 'start_id': 1, 'end_id': 2, 'properties': {}},
        {'id': 2, 'label': 'P', 'properties': {}},
    ],
    '1.5::numeric': 1.5,
    '2::numeric': 2.0,
    '[1, "a::b", {"n": 3::numeric}]': [1, 'a::b', {'n': 3.0}],
}


@pytest.mark.parametrize('text', list(ANNOTATED))
def test_an_annotated_value_is_refused_by_json_and_decoded_by_the_grammar(text):
    """A '::' suffix outside a string is never JSON: the value goes to the grammar, entities flattened as before."""
    with pytest.raises(ValueError):
        json.loads(text)
    assert _same(decode_agtype(text), ANNOTATED[text])


@pytest.mark.parametrize('text', ['"a::vertex"', '{"k::v": "x::edge"}', '["::path", {"a": "1::numeric"}]'])
def test_a_double_colon_inside_a_string_stays_on_the_json_path(text, monkeypatch):
    """A '::' in a string value or key is read as the string it is, never taken for an annotation."""

    def no_grammar(*args, **kwargs):
        raise AssertionError('the grammar was asked for a plain value')

    monkeypatch.setattr(agedecode, '_parse_agtype_strict', no_grammar)
    assert decode_agtype(text) == json.loads(text)


@pytest.mark.parametrize('text', ['[1, 2', '{"a" 1}', '1::', '[1] 2', '"unterminated', "'single'", '01', '-NaN'])
def test_text_that_is_not_agtype_still_fails_loud(text):
    """Neither path accepts what the grammar rejects."""
    with pytest.raises(AgeTranslationError):
        decode_agtype(text)


def test_a_value_nested_deeper_than_json_goes_fails_in_words():
    """Json's C parser stops at the recursion limit; the grammar goes less deep, so the value is refused."""
    with pytest.raises(AgeTranslationError, match='nested too deeply'):
        decode_agtype('[' * 100_000 + ']' * 100_000)


def test_sql_null_and_python_values_pass_through():
    """SQL NULL is None; a value an adapter decoded already is flattened as before."""
    assert decode_agtype(None) is None
    assert decode_agtype([1, {'a': 2}]) == [1, {'a': 2}]


# ---- The parsed path's bounds -----------------------------------------------------------------------------------


def _vertices(count, pad=''):
    """A list of ``count`` vertices: annotated text the grammar must parse."""
    return (
        '['
        + ', '.join(f'{{"id": {i}, "label": "P", "properties": {{"name": "n{i}{pad}"}}}}::vertex' for i in range(count))
        + ']'
    )


def test_an_annotated_value_over_the_byte_bound_is_refused_before_the_parse(monkeypatch):
    """Over MAX_AGTYPE_VALUE_BYTES: refused in words, and the grammar never sees it."""
    text = _vertices(200)
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_VALUE_BYTES', len(text) - 1)

    def no_grammar(*args, **kwargs):
        raise AssertionError('the grammar parsed a value over the bound')

    monkeypatch.setattr(agedecode, '_parse_agtype_strict', no_grammar)
    with pytest.raises(AgtypeTooLarge, match='too large to decode.*nodes, relationships or paths'):
        decode_agtype(text)


def test_the_byte_bound_counts_utf8_bytes_not_characters(monkeypatch):
    """A text under the bound in characters but over it in UTF-8 bytes is over it."""
    text = '[{"id": 1, "label": "P", "properties": {"name": "' + '中' * 100 + '"}}::vertex]'
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_VALUE_BYTES', len(text) + 50)
    with pytest.raises(AgtypeTooLarge):
        decode_agtype(text)
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_VALUE_BYTES', len(text.encode()))
    assert decode_agtype(text)[0]['properties']['name'] == '中' * 100


def test_a_plain_value_is_not_held_to_the_byte_bound(monkeypatch):
    """The json path takes a plain value of any size the result cap let through."""
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_VALUE_BYTES', 16)
    assert decode_agtype(json.dumps(list(range(10_000)))) == list(range(10_000))


def test_a_value_over_the_token_budget_is_stopped_inside_the_parse(monkeypatch):
    """Over MAX_AGTYPE_TOKENS: the parse stops as the lexer hands over the token past it, refused in words."""
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_TOKENS', 2048)
    fetched = []
    fetch = agedecode._BoundedTokenStream.fetch

    def counting(self, n):
        fetched.append(n)
        return fetch(self, n)

    monkeypatch.setattr(agedecode._BoundedTokenStream, 'fetch', counting)
    with pytest.raises(AgtypeTooLarge, match='over 2,048 agtype tokens'):
        decode_agtype(_vertices(1000))
    # Stopped within one check of the budget, not at the end of the value's ~16,000 tokens
    assert len(fetched) <= 2048 + agedecode._CHECK_EVERY + 1


def test_the_token_budget_is_two_bytes_a_token_of_the_byte_bound():
    """One constant sets both: the budget follows the byte bound."""
    assert agedecode.MAX_AGTYPE_TOKENS == agedecode.MAX_AGTYPE_VALUE_BYTES // 2
    assert agedecode.MAX_AGTYPE_VALUE_BYTES == 1024 * 1024


class _TimeOver(Exception):
    """The caller's deadline, as a check raises it."""


def test_the_callers_check_stops_the_parse_and_its_exception_is_raised_as_it_is():
    """The check runs inside the parse (every _CHECK_EVERY tokens); what it raises comes out unwrapped."""
    calls = []
    over = _TimeOver('the graph operation ran over its timeout')

    def check():
        calls.append(1)
        if len(calls) == 3:
            raise over

    with pytest.raises(_TimeOver) as raised:
        decode_agtype(_vertices(1000), check=check)
    assert raised.value is over
    assert len(calls) == 3


def test_the_check_runs_in_the_visit_too(monkeypatch):
    """A value the parse finished is still checked as it is built: every _CHECK_EVERY values of the visit."""
    # The parse's own checks off, so every call counted is the visit's
    monkeypatch.setattr(agedecode._BoundedTokenStream, 'fetch', agedecode.CommonTokenStream.fetch)
    calls = []
    agedecode._parse_agtype_strict(_vertices(1000), agedecode._Guard(lambda: calls.append(1)))
    # 5,001 values: the list, and per vertex itself, its id, label, properties and name
    assert len(calls) == 5001 // agedecode._CHECK_EVERY


def test_nested_maps_are_built_once_a_level_not_twice(monkeypatch):
    """The vendored visitPair built each map value twice (2**depth visits); each value is visited once now."""
    depth = 40
    text = '[' + '{"a": ' * depth + '1' + '}' * depth + ', {"id": 1, "label": "P", "properties": {}}::vertex]'
    visits = []
    visit = agedecode._CheckedVisitor.visitAgValue

    def counting(self, ctx):
        visits.append(1)
        return visit(self, ctx)

    monkeypatch.setattr(agedecode._CheckedVisitor, 'visitAgValue', counting)
    value = decode_agtype(text)
    inner = value[0]
    for _ in range(depth):
        inner = inner['a']
    assert inner == 1
    # The list, the 40 maps, the 1, and the vertex with its id, label and properties
    assert len(visits) == 1 + depth + 1 + 4


@pytest.mark.parametrize('text', ['{"a": 1::numeric}', '[{"a": {"b": [1, {"c": 2::numeric}]}}]'])
def test_a_map_entry_decodes_as_the_vendored_visitor_decoded_it(text):
    """The one-build visitPair gives the vendored visitor's value."""
    tree = AgtypeParser(CommonTokenStream(AgtypeLexer(InputStream(text)))).agType()
    vendored = agedecode._to_plain(tree.accept(ResultVisitor(None)))
    assert _same(agedecode._to_plain(agedecode._parse_agtype_strict(text)), vendored)


def test_a_check_that_never_raises_changes_nothing():
    """With time left, the value is the grammar's own."""
    text = _vertices(300)
    assert decode_agtype(text, check=lambda: None) == _antlr(text)


# ---- Nothing left for the gc (Doors Audit H2: the parse tree was cyclic) ---------------------------------------


def _parse_objects(objects):
    """The ones a parse makes: the antlr4 runtime's, the vendored parser's, a str or list of the input's."""
    return [o for o in objects if type(o).__module__.startswith(('antlr4', 'ai.common.graph.age'))]


def _cyclic_garbage_after(run):
    """
    The parse's objects a full collection finds unreachable after ``run``.

    Only the parse's own: another thread (a backend an earlier test left
    open) may make cyclic garbage of its own meanwhile.
    """
    gc.collect()
    enabled = gc.isenabled()
    gc.disable()
    gc.set_debug(gc.DEBUG_SAVEALL)
    try:
        try:
            run()
        except Exception:
            pass
        gc.collect()
        return len(_parse_objects(gc.garbage))
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        if enabled:
            gc.enable()


def test_a_decode_leaves_no_cyclic_garbage():
    """A parse's tree, tokens, input and recognizers are freed by reference counting when it returns."""
    text = _vertices(300)
    decode_agtype(text)  # the class-level ATN caches, once
    assert _cyclic_garbage_after(lambda: decode_agtype(text)) == 0


def test_a_stopped_or_failed_parse_leaves_no_cyclic_garbage(monkeypatch):
    """Nor does a parse stopped by the deadline or the budget, or one that failed on a syntax error."""
    text = _vertices(300)
    decode_agtype(text)

    def over():
        raise _TimeOver('time')

    assert _cyclic_garbage_after(lambda: decode_agtype(text, check=over)) == 0
    assert _cyclic_garbage_after(lambda: decode_agtype(text[:-1])) == 0
    monkeypatch.setattr(agedecode, 'MAX_AGTYPE_TOKENS', 1024)
    assert _cyclic_garbage_after(lambda: decode_agtype(text)) == 0
