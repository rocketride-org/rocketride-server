# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Tests for ai.egress.doors.agtype_json: a graph row's JSON written from its agtype text, byte for byte.

Every case is answered twice: by the old path (``decode_row``, then
``encode_rows``, then ``_raw_row``) and by the door's row shaping as it is
now (``graph._collect_rows``, which writes from the text and falls back to
the old path when not sure). The two answers, the reply's bytes or the
error's type and words, are equal for every case. Each fallback trigger has
its own test showing it takes the old path; the corpus's normal shapes take
none.
"""

from __future__ import annotations

import json
import random
from types import SimpleNamespace
from typing import Any, List, Optional, Sequence, Tuple

import pytest

from ai.common.graph.age import decode_row
from ai.common.graph.age.decode import MAX_AGTYPE_VALUE_BYTES
from ai.egress.doors import RawJSON, agtype_json, graph
from ai.egress.doors.backend import MAX_RESULT_BYTES
from ai.egress.doors.values import encode_rows


def _vertex(vid: int, label: str = 'Person', props: str = '{"name": "Ann", "age": 30}') -> str:
    return f'{{"id": {vid}, "label": "{label}", "properties": {props}}}::vertex'


def _edge(eid: int, start: int, end: int) -> str:
    return f'{{"id": {eid}, "label": "KNOWS", "end_id": {end}, "start_id": {start}, "properties": {{"since": 2020}}}}::edge'


#: Plain values as AGE prints them (", " and ": "), and the forms at the edges of each type
_PLAIN = [
    '1',
    '0',
    '-0',
    '-1',
    '9223372036854775807',
    '-9223372036854775808',
    '123456789012345678901234567890' * 10,
    '1.0',
    '1.50',
    '-0.0',
    '0.1',
    '1e308',
    '1E-7',
    '1e+5',
    '1e400',
    '-1e400',
    '2.5e-324',
    '1.7976931348623157e308',
    'NaN',
    'Infinity',
    '-Infinity',
    'true',
    'false',
    'null',
    '"a"',
    '""',
    '"a::b"',
    '"say \\"hi\\""',
    '"a\\nb\\tc\\rd\\be\\ff\\\\g\\/h"',
    '"\\u0000\\u0001\\u001f\\u007f"',
    '"\\u00e9 é \\u4e2d 中"',
    '"\\ud83d\\ude00 😀 \U0001f600"',
    '"  \x7f"',
    '"' + 'x' * 70000 + '"',
    '[]',
    '{}',
    '[[]]',
    '[{}]',
    '[[], {}]',
    '{"a": []}',
    '{"a": {}}',
    '[1, 2, 3]',
    '[1, -0, 2, -0]',
    '[-0]',
    '[1.0, 2, 3e5]',
    '[1, 2.5, -0.0]',
    '[0, 1, 2, 3, 4, 5, 6, 7, 8, 9]',
    '[' + ', '.join(str(i) for i in range(20000)) + ']',
    '[' + ', '.join(f'{i}.5' for i in range(3000)) + ']',
    '["a", "b", "c"]',
    '[true, null, NaN, -Infinity, Infinity, false]',
    '[1, [2, 3], 4, [5, [6]]]',
    '{"a": [1, 2, {"b": null}], "c": "d"}',
    '{"k::": "v::vertex", "x": "::path"}',
    '{"$bytes": "AA=="}',
    '{"$object": 1}',
    '{"$date": "x", "b": 1}',
    '[{"$ts": "t"}, {"$time": "u"}]',
    '{"$decimal": {"$time": "x"}}',
    '{"a": {"$object": {"b": 2}}}',
    '{"$other": 1}',
    '  [ 1 ,2 , 3 ]  ',
    '\n{"a" :\t1 ,\r"b":[ ]}\r\n',
    '{"": ""}',
    '{"a": {"b": {"c": {"d": [1, {"e": "f"}]}}}}',
    '{' + ', '.join(f'"k{i}": {i}' for i in range(5000)) + '}',
    '{"a": -0, "b": "x y: z, w", "c": true, "d": null, "e": "-0", "f": "\u00e9"}',
    '{"b": 1, "a": 2, "c": 3}',
    '[{"a": 1, "b": 2}, {"a": -0, "b": "-0"}]',
    '{' + ', '.join(f'"key {i}": "value, {i}: v"' for i in range(3000)) + '}',
    '{' + ', '.join(f'"ключ{i}": "значение {i}"' for i in range(3000)) + '}',
    '{' + ', '.join(f'"k{i}": ' + ('2.5' if i == 100 else str(i)) for i in range(300)) + '}',
    '{"a": 1, "b": {"c": 2, "d": 3}, "e": [4, 5], "f": 6, "g": 7}',
    # A string, key or value, whose text begins with what an integer -0 value looks like between strings
    '{"a": ":-0,x", "b": 1}',
    '{"a": 1, "b": ":-0, and more"}',
    '{"a": 1, "b": ":-0"}',
    '{"a": "x", ":-0,y": 1}',
    '{"a": "x", ":-0": -0}',
    '{"a": -0, "b": ":-0", "c": -0}',
    '{"a":\t":-0,x",\n"b": -0}',
    '[{"a": ":-0}", "b": "-0"}, ":-0,"]',
]

#: Annotated values: graph entities, ::numeric, unknown annotations, and the annotated cap
_ANNOTATED = [
    _vertex(844424930131969),
    _vertex(1, props='{}'),
    _vertex(1, props='null'),
    _vertex(1, props='[1, 2]'),
    _vertex(1, props='0'),
    '{"id": 1}::vertex',
    '{"label": "L", "properties": {"a": 1.5::numeric}}::vertex',
    '{"id": 7::numeric, "label": "L", "properties": {}}::vertex',
    '{"id": 1, "id": 2, "label": "dup"}::vertex',
    _edge(1125899906842625, 844424930131969, 844424930131970),
    '{"id": 3}::edge',
    '[' + ', '.join([_vertex(1), _edge(2, 1, 3), _vertex(3)]) + ']::path',
    '[' + ', '.join(_vertex(i) for i in range(50)) + ']',
    '[]::path',
    '123.456::numeric',
    '-0::numeric',
    '1e400::numeric',
    'NaN::numeric',
    '-Infinity::numeric',
    '10::numeric',
    '[1, 2::numeric, 3]',
    '{"a": 1.5::numeric, "b": [2.25::numeric]}',
    '1::foo',
    '{"a": 1}::foo',
    '"s"::unknown',
    '[1, 2]::list',
    '{"$bytes": "x"}::foo',
    '{"p": {"$date": "d"}}::vertex',
    '"\\u00e9::"',
    '{"s": "a::b"}::vertex',
    _vertex(1, props='{"a": ":-0,x", "b": 1, "c": -0}'),
    _vertex(1, props='{"bio": "' + 'z' * (MAX_AGTYPE_VALUE_BYTES - 100) + '"}'),
    _vertex(1, props='{"bio": "' + 'z' * (MAX_AGTYPE_VALUE_BYTES + 100) + '"}'),
]


def _cases() -> List[Tuple[str, List[str], List[Optional[str]]]]:
    cases = [(f'plain {index}', ['c'], [text]) for index, text in enumerate(_PLAIN)]
    cases += [(f'annotated {index}', ['v'], [text]) for index, text in enumerate(_ANNOTATED)]
    cases += [
        ('several columns', ['a', 'b', 'c'], ['1', None, '"x"']),
        ('null only', ['n'], [None]),
        ('more values than names', ['a'], ['1', '2', '[3]']),
        ('a column named as a tag', ['$bytes'], ['"x"']),
        ('a column named as the escape', ['$object'], ['{"a": 1}']),
        ('two columns, one tag-named', ['$bytes', 'b'], ['1', '2']),
        ('a column name with escapes', ['na"me\n'], ['1']),
        ('mixed', ['n', 'e', 'p'], [_vertex(1), _edge(2, 1, 3), '[1, 2, 3]']),
    ]
    return cases


#: The fallback triggers: each takes the old path, which answers it
_FALLBACKS = {
    'malformed: truncated list': ['[1, 2,'],
    'malformed: a key without a value': ['{"a"}'],
    'malformed: a leading zero': ['01'],
    'malformed: a bad escape': ['"bad \\x escape"'],
    'malformed: empty': [''],
    'malformed: two values': ['1 2'],
    'malformed: a raw control character': ['"a\x01b"'],
    'a repeated key': ['{"a": 1, "a": 2}'],
    'a repeated key, nested': ['[{"b": 1, "c": 2, "b": 3}]'],
    'a large map out of order': ['{' + ', '.join(f'"k{i}": {i}' for i in range(200, 0, -1)) + '}'],
    'a large map out of order, repeating a key past those held': [
        '{' + ', '.join(f'"k{i:03d}": {i}' for i in range(100)) + ', "k000": 0}'
    ],
    'an integer past the digit limit': ['1' * 4301],
    'an integer past the digit limit, in a run': ['[1, ' + '2' * 4301 + ', 3]'],
    'an integer past the digit limit, in a pair run': ['{"a": 1, "b": ' + '2' * 4301 + ', "c": 3}'],
    'a lone surrogate': ['"\\ud800"'],
    'a lone surrogate, low': ['["a", "\\udc00"]'],
    'an annotation on a scalar': ['1::vertex'],
    'an annotation on a list': ['[1]::vertex'],
    'an annotation on a map': ['{"a": 1}::path'],
    '::numeric on a string': ['"x"::numeric'],
    '::numeric on a map': ['{"a": 1}::numeric'],
    'two annotations': ['{"a": 1}::vertex::edge'],
    'nesting past json': ['[' * 600 + ']' * 600],
    'a repeated column name': None,
}


def _plan(columns: Sequence[str]) -> Any:
    return SimpleNamespace(columns=list(columns))


def _answer(call) -> Tuple[str, Any]:
    """A call's answer: ('reply', bytes) or ('error', type name, words)."""
    try:
        return ('reply', bytes(call()))
    except Exception as exc:  # noqa: BLE001 - the error is the answer compared
        return ('error', type(exc).__name__, str(exc))


def _old(columns: Sequence[str], values: Sequence[Optional[str]]) -> Tuple[str, Any]:
    """The old path: every value parsed into Python objects, written in the reply's form, dumped."""
    return _answer(lambda: graph._raw_row(encode_rows([decode_row(_plan(columns), list(values))])[0]))


def _door(columns: Sequence[str], values: Sequence[Optional[str]]) -> Tuple[str, Any]:
    """The door's row shaping as it is now (graph._collect_rows, raw rows), one row."""

    def collect():
        fed = [tuple(values) + (False,)]

        def fetch(count):
            taken, fed[:] = fed[:count], fed[count:]
            return taken

        rows, _ = graph._collect_rows(fetch, _plan(columns), 10, raw=True)
        (row,) = rows
        return row

    return _answer(collect)


def _fast(columns: Sequence[str], values: Sequence[Optional[str]]) -> Any:
    """The new path alone: its JSON, or the Fallback it raised."""
    try:
        return agtype_json.row_json(
            list(columns),
            list(values),
            grow=lambda more: None,
            room=MAX_RESULT_BYTES,
            over=graph._over_bytes,
            bound=graph._text_bound,
        )
    except agtype_json.Fallback as fallback:
        return fallback


@pytest.mark.parametrize('name,columns,values', _cases(), ids=[case[0] for case in _cases()])
def test_a_row_is_written_byte_for_byte_as_the_old_path_writes_it(name, columns, values):
    old = _old(columns, values)
    assert _door(columns, values) == old, name
    fast = _fast(columns, values)
    if isinstance(fast, RawJSON):
        assert old == ('reply', bytes(fast)), name


def test_the_corpus_takes_no_fallback_but_the_annotated_cap():
    # The fallback rate on the corpus: normal shapes take none; the one annotated value over its cap takes the old
    # path, whose refusal (before any parse) is the answer
    fell = [name for name, columns, values in _cases() if isinstance(_fast(columns, values), agtype_json.Fallback)]
    print(f'fallback rate: {len(fell)} of {len(_cases())} ({fell})')
    assert fell == [f'annotated {len(_ANNOTATED) - 1}']


@pytest.mark.parametrize('trigger', sorted(_FALLBACKS))
def test_each_fallback_trigger_takes_the_old_path_with_its_answer(trigger):
    columns, values = (['a', 'a'], ['1', '2']) if _FALLBACKS[trigger] is None else (['c'], _FALLBACKS[trigger])
    fast = _fast(columns, values)
    assert isinstance(fast, agtype_json.Fallback), (trigger, fast)
    assert _door(columns, values) == _old(columns, values), trigger


def test_a_row_over_the_reply_cap_is_refused_before_its_copy():
    # The reply cap is checked on the output as it is written, and exactly before the copy: the overflow's words
    text = '"' + 'y' * 2000 + '"'
    with pytest.raises(type(graph._over_bytes())) as info:
        agtype_json.row_json(
            ['c'], [text], grow=lambda more: None, room=1000, over=graph._over_bytes, bound=graph._text_bound
        )
    assert str(info.value) == str(graph._over_bytes())


def test_a_value_whose_text_passes_the_room_but_whose_reply_fits_is_answered():
    # A 350-digit integer annotated ::numeric is written by the old path as Infinity (14 bytes for the row). The
    # writer's first, plain pass wrote the digits and was refused at the reply cap before it read the annotation; that
    # pass is now tentative, and the cap is checked on what the value is written as
    text = '1' * 350 + '::numeric'
    row = agtype_json.row_json(
        ['c'], [text], grow=lambda more: None, room=100, over=graph._over_bytes, bound=graph._text_bound
    )
    assert _old(['c'], [text]) == ('reply', bytes(row)) == ('reply', b'{"c":Infinity}')
    # The mutation pair: a value written as long as its text (a string holding "::") is still refused at the cap
    with pytest.raises(type(graph._over_bytes())) as info:
        agtype_json.row_json(
            ['c'], ['"' + 'a::' * 100 + '"'], grow=lambda more: None, room=100, over=graph._over_bytes,
            bound=graph._text_bound,
        )  # fmt: skip
    assert str(info.value) == str(graph._over_bytes())


@pytest.mark.parametrize(
    'text',
    [
        '[' + ', '.join(str(i) for i in range(100_000)) + ']',
        '{' + ', '.join(f'"k{i:06d}": {i}' for i in range(100_000)) + '}',
    ],
    ids=['a list of numbers', 'a map of simple pairs'],
)
def test_a_value_of_long_runs_checks_the_deadline_between_its_runs(text):
    # One run token holds up to 8,193 numbers (or 513 pairs), and the deadline was checked every 1,024 tokens: a list
    # of 100,000 numbers made 15 tokens and was never checked. A run now counts each number (or pair) it holds, so two
    # checks are never more than 1,024 counted apart plus one run: at least 100,000 / (1,024 + the longest run) checks
    checks: List[int] = []
    agtype_json.row_json(
        ['c'], [text], grow=lambda more: None, room=MAX_RESULT_BYTES, over=graph._over_bytes,
        bound=graph._text_bound, check=lambda: checks.append(1),
    )  # fmt: skip
    longest = (agtype_json._RUN if text.startswith('[') else agtype_json._PAIR_RUN) + 1
    least = 100_000 // (agtype_json._CHECK_EVERY + longest + 1)
    assert len(checks) >= least, (len(checks), least)


def test_the_annotated_parse_checks_the_deadline_when_a_two_token_step_passes_the_checkpoint():
    # -Infinity counts two tokens: after the bracket and 511 "0," pairs (1,023 tokens) it takes the count to 1,025,
    # past the checkpoint at 1,024 that the check waited for exactly. The check now runs once the count reaches it
    text = '[' + '0, ' * 511 + '-Infinity, 1::numeric]'
    checks: List[int] = []
    value = agtype_json._annotated(text, lambda: checks.append(1), 0)
    assert len(value) == 513 and checks == [1]


def test_growth_is_reserved_before_the_output_passes_it():
    # Every step is asked for before the output written passes what was reserved: at least three times the output (a
    # value being written beside what was before it, the chunks and their join, the join and its UTF-8)
    asked: List[int] = []
    text = '[' + ', '.join(f'{i}e5' for i in range(20000)) + ']'
    row = agtype_json.row_json(
        ['c'], [text], grow=asked.append, room=MAX_RESULT_BYTES, over=graph._over_bytes, bound=graph._text_bound
    )
    assert sum(asked) >= 3 * len(row) and len(row) > len(text)


def _tag_maps(count: int) -> str:
    """A list of ``count`` maps of one key that reads as a tag, each wrapped in the escape when written."""
    return '[' + ', '.join(['{"$date": 1}'] * count) + ']'


def test_a_long_list_of_one_key_tag_maps_is_written_byte_for_byte_as_the_old_path_writes_it():
    # Each one-key tag map is wrapped at its close, inside what is already written: a large row of them (about a
    # megabyte of output) is the old path's bytes
    values = [_tag_maps(40000)]
    fast = _fast(['c'], values)
    assert isinstance(fast, RawJSON)
    assert _old(['c'], values) == ('reply', bytes(fast))


def test_wrapping_one_key_tag_maps_looks_at_a_few_chunks_per_map(monkeypatch):
    # The wrap of a map finds where the map began by looking back from the end of what is written, so a row of tag
    # maps is written in linear time: twice the maps look at about twice the chunks, never four times
    looked = [0]

    class Walked(list):
        """The writer's chunk list, counting every chunk looked at by index or by iteration."""

        def __getitem__(self, index):
            looked[0] += 1
            return super().__getitem__(index)

        def __iter__(self):
            for chunk in super().__iter__():
                looked[0] += 1
                yield chunk

    class Counted(agtype_json._Out):
        """The writer's output with its chunk list counted."""

        __slots__ = ()

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._chunks = Walked()

    monkeypatch.setattr(agtype_json, '_Out', Counted)

    def walked(count: int) -> int:
        looked[0] = 0
        assert isinstance(_fast(['c'], [_tag_maps(count)]), RawJSON)
        return looked[0]

    once, twice = walked(1000), walked(2000)
    assert twice < 3 * once, (once, twice)
    assert once < 10 * 1000, once


#: Rows of tag maps in the shapes a walk back from the end could go wrong on, each of about ``count`` tag maps
_WALK_SHAPES = {
    'a list of tag maps': _tag_maps,
    'tag maps nested in tag maps': lambda count: (
        '[' + ', '.join(['{"$date": ' * 100 + '1' + '}' * 100] * (count // 100)) + ']'
    ),
    'tag maps after a long plain string': lambda count: '["' + 'x' * (1024 * 1024) + '", ' + _tag_maps(count)[1:],
    'a last chunk that is huge': lambda count: _tag_maps(count)[:-1] + ', {"$date": "' + 'y' * (1024 * 1024) + '"}]',
    'many small chunks after each map starts': lambda count: (
        '[' + ', '.join(['{"$date": [' + ', '.join(['"a"'] * 50 + ['{"$ts": 1}'] * 5) + ']}'] * (count // 6)) + ']'
    ),
    'one tag map around many': lambda count: '{"$date": ' + _tag_maps(count) + '}',
}


@pytest.mark.parametrize('shape', sorted(_WALK_SHAPES))
def test_each_wrap_walks_only_the_chunks_its_own_map_was_written_in(monkeypatch, shape):
    # The wrap of a map finds where the map began by walking back from the end of what is written. In each shape (tag
    # maps nested in tag maps, after a long string, before a huge last chunk, with many small chunks after a map's
    # start, one tag map around many) a wrap walks no more than the chunks its own map's text lies in (one more: the
    # gathering of small chunks), and twice the maps walk about twice the chunks: counted on the chunk list, not timed
    looked = [0]

    class Walked(list):
        """The writer's chunk list, counting every chunk looked at by index."""

        def __getitem__(self, index):
            looked[0] += 1
            return super().__getitem__(index)

    worst: List[int] = [0, 0]

    class Counted(agtype_json._Out):
        """The writer's output, each wrap's walk counted against the chunks its map's text lies in."""

        __slots__ = ()

        def insert(self, at: int, piece: str) -> None:
            self._flush()
            if not isinstance(self._chunks, Walked):
                self._chunks = Walked(self._chunks)
            # The map's own chunks: from the end back to the one holding its start, counted past the counting list
            own, covered, chunks = 0, 0, self._chunks
            while covered < self.length - at:
                own += 1
                covered += len(list.__getitem__(chunks, len(chunks) - own))
            own = max(own, 1)
            before = looked[0]
            super().insert(at, piece)
            walked = looked[0] - before
            assert walked <= own + 1, (shape, walked, own)
            worst[0], worst[1] = max(worst[0], walked), max(worst[1], own)

    monkeypatch.setattr(agtype_json, '_Out', Counted)

    def walk(count: int) -> int:
        looked[0] = 0
        assert isinstance(_fast(['c'], [_WALK_SHAPES[shape](count)]), RawJSON)
        return looked[0]

    once, twice = walk(5000), walk(10000)
    print(f'{shape}: {once} chunks walked for 5,000 maps, {twice} for 10,000; one wrap {worst[0]} of {worst[1]}')
    assert twice <= 2.2 * once, (shape, once, twice)


def test_the_wraps_after_a_long_string_never_copy_the_string_again(monkeypatch):
    # The pending pieces were joined into a chunk by their count only, so a long string and the deep nest of tag maps
    # after it shared one chunk, and each map's wrap split that chunk again, copying the string each time (200 wraps
    # after a 2 MiB string copied about 420 million characters). The pieces are now joined at _GATHERED characters too
    # and a longer piece is a chunk of its own, which a wrap never copies (a map starts between pieces): a split copies
    # at most _GATHERED characters, and the reply is the old path's bytes
    depth = 200
    text = '["' + 'x' * (2 * 1024 * 1024) + '", ' + '{"$date": ' * depth + '1' + '}' * depth + ']'
    copied = [0, 0]

    class Counted(agtype_json._Out):
        """The writer's output, the characters each wrap's split copies counted (a cut at a chunk's edge copies none)."""

        __slots__ = ()

        def insert(self, at: int, piece: str) -> None:
            self._flush()
            offset = self.length
            for chunk in reversed(self._chunks):
                offset -= len(chunk)
                if offset <= at:
                    if 0 < at - offset < len(chunk):
                        copied[0] += len(chunk)
                        copied[1] = max(copied[1], len(chunk))
                    break
            super().insert(at, piece)

    monkeypatch.setattr(agtype_json, '_Out', Counted)
    fast = _fast(['c'], [text])
    print(f'{copied[0]} characters copied by {depth} wraps, at most {copied[1]} by one')
    assert isinstance(fast, RawJSON)
    assert copied[1] <= agtype_json._GATHERED, copied
    assert copied[0] <= depth * agtype_json._GATHERED, copied
    assert _old(['c'], [text]) == ('reply', bytes(fast))


def test_a_value_read_again_as_annotated_after_its_chunks_were_gathered_is_the_old_paths_bytes(monkeypatch):
    # An annotated value whose plain pass wrapped enough tag maps to gather its chunks (about 85 wraps make 256
    # chunks) is cut back to where it began, inside what was gathered, and read again; the columns before and after
    # it gather too. The cut leaves the gathered mark within the chunks kept, and the row is the old path's bytes
    maps = ', '.join(['{"$date": 1}'] * 200)
    columns, values = ['a', 'b', 'c'], ['[' + maps + ']', '[' + maps + ', 1::numeric]', '[' + maps + ']']
    gathers, cuts = [0], [0]

    class Counted(agtype_json._Out):
        """The writer's output, its gatherings counted and each cut checked against its gathered mark."""

        __slots__ = ()

        def _gather(self) -> None:
            gathers[0] += 1
            super()._gather()

        def truncate(self, at: int) -> None:
            assert gathers[0], 'nothing was gathered before the cut'
            super().truncate(at)
            cuts[0] += 1
            assert self._gathered <= len(self._chunks), (self._gathered, len(self._chunks))

    monkeypatch.setattr(agtype_json, '_Out', Counted)
    fast = _fast(columns, values)
    assert isinstance(fast, RawJSON)
    assert cuts == [1] and gathers[0] >= 3, (cuts, gathers)
    assert _old(columns, values) == ('reply', bytes(fast))


@pytest.mark.parametrize('refusal', ['too large to shape', 'a wait that ran out'])
def test_a_split_in_gathered_chunks_is_reserved_first_and_its_refusal_gives_the_rows_reservation_back(
    monkeypatch, refusal
):
    # One tag map around many: its own wrap splits a chunk gathered while the many were written, which keeps two more
    # strs to the row's end, so they are asked for first (2 * _CHUNK_BYTES). Refused there, the writer's row is
    # dropped, all it was granted is given back in one step (a settle of one byte more, keeping that byte), and the
    # old path answers the row. Enough maps that the writer's steps up to the split stay within the old path's bound,
    # past which it asks for nothing (200 maps' bound is under its 64 KiB growth step)
    text = '{"$date": ' + _tag_maps(1000) + '}'
    step = 2 * agtype_json._CHUNK_BYTES
    asked: List[int] = []
    row = agtype_json.row_json(
        ['c'], [text], grow=asked.append, room=MAX_RESULT_BYTES, over=graph._over_bytes, bound=graph._text_bound
    )
    assert step in asked, asked
    old = _old(['c'], [text])
    assert old == ('reply', bytes(row))

    calls: List[Tuple[int, int]] = []

    def shaping(bound: int, kept: int, cost: int) -> None:
        calls.append((bound, cost))
        if not cost and bound == step:
            if refusal == 'too large to shape':
                raise graph._too_large_to_shape()
            raise graph.PoolWaitFailure('busy', 'the pool is busy')

    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    fed = [(text, False)]

    def fetch(count: int) -> list:
        taken, fed[:] = fed[:count], fed[count:]
        return taken

    rows, _ = graph._collect_rows(fetch, _plan(['c']), 10, raw=True, shaping=shaping)
    refused = calls.index((step, 0))
    granted = sum(bound for bound, _ in calls[:refused])
    assert all(cost == 0 for _, cost in calls[:refused]) and calls[refused + 1] == (granted + 1, 1), calls
    assert decoded == [1] and ('reply', bytes(rows[0])) == old


# ==== Memory: what the writer reserves covers what it holds, and passes the old path's bound only for a wider reply ====

MIB = 1024 * 1024


def _reserved_and_held(columns: Sequence[str], values: Sequence[Optional[str]]) -> Tuple[int, int, RawJSON]:
    """What the writer reserves for a row (its grow calls) and the most it holds over the call (tracemalloc)."""
    import gc
    import tracemalloc

    asked: List[int] = []
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        row = agtype_json.row_json(
            list(columns), list(values), grow=asked.append, room=MAX_RESULT_BYTES, over=graph._over_bytes,
            bound=graph._text_bound,
        )  # fmt: skip
        held = tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()
    return sum(asked), held, row


_ASCII_4 = '"' + 'a' * (4 * MIB) + '"'

#: Rows whose output is wider than most of it: what it is joined into is one str of the widest character's kind
_MIXED = {
    'an ASCII value beside an emoji value': (['c', 'e'], [_ASCII_4, '"\U0001f600"']),
    'an ASCII value under an emoji alias': (['\U0001f600'], [_ASCII_4]),
    'an ASCII value under a CJK alias': (['\u4e2d'], [_ASCII_4]),
    'an ASCII value beside a CJK value': (['c', 'e'], [_ASCII_4, '"\u4e2d"']),
    'an ASCII value beside a Latin-1 value': (['c', 'e'], [_ASCII_4, '"\xe9"']),
    'an ASCII value beside an escaped emoji': (['c', 'e'], [_ASCII_4, '"\\ud83d\\ude00"']),
    'an ASCII string in a pair run': (['c'], ['{"a": "' + 'a' * (4 * MIB) + '", "b": 1}']),
    'an escaped ASCII string in a list': (['c'], ['["' + 'a' * (4 * MIB) + '\\n"]']),
    'Latin-1 text': (['c'], ['"' + '\xe9' * (2 * MIB) + '"']),
    'CJK text': (['c'], ['"' + '\u4e2d' * MIB + '"']),
    'emoji text': (['c'], ['"' + '\U0001f600' * MIB + '"']),
    'ASCII text with a surrogate pair escape': (['c'], ['"' + 'a' * MIB + '\\ud83d\\ude00"']),
}


@pytest.mark.parametrize('shape', sorted(_MIXED))
def test_what_a_row_holds_is_reserved_at_its_widest_character(shape):
    # Before, each value was charged at its own width and the column names not at all, while the row is joined into one
    # str at its widest character's width: a long ASCII value beside one emoji (or under an emoji alias) held three
    # times what was reserved. Charged at its widest, the row holds no more than it reserved (tracemalloc)
    columns, values = _MIXED[shape]
    reserved, held, row = _reserved_and_held(columns, values)
    assert held <= reserved + 64 * 1024, (shape, reserved, held)
    assert _old(columns, values) == ('reply', bytes(row))


@pytest.mark.parametrize('shape', ['a list of tag maps', 'tag maps nested in tag maps'])
def test_a_row_of_many_one_key_tag_maps_holds_no_more_than_it_reserved(shape):
    # Each wrap splits the chunk its map began in and adds the wrap's own str: a row of 100,000 one-key tag maps kept
    # about three small strs a map alive to the end of the row, 2.4 times what it reserved. The small chunks are now
    # gathered as they pile up, so what the row holds (tracemalloc) stays within what it reserved
    text = _WALK_SHAPES[shape](100_000)
    reserved, held, row = _reserved_and_held(['c'], [text])
    assert held <= reserved + 64 * 1024, (shape, reserved, held)
    assert bytes(row).startswith(b'{"c":[{"$object":{"$date":')


#: Maps of one long key beside a short one: a map keeps its first keys to its end (to find a repeated one) and its last
#: key's UTF-8 (AGE's order)
_LONG_KEYS = {
    'a short key, then a long ASCII key': '{"a": 1, "' + 'k' * (4 * MIB) + '": 2}',
    'a long ASCII key, then a short key': '{"' + 'k' * (4 * MIB) + '": 1, "b": 2}',
    'a short key, then a long CJK key': '{"a": 1, "' + '中' * MIB + '": 2}',
    'one long CJK key': '{"' + '中' * MIB + '": [1]}',
    'a long ASCII key with an escape': '{"' + 'k' * (4 * MIB) + '\\"": 1}',
}


@pytest.mark.parametrize('shape', sorted(_LONG_KEYS))
def test_a_long_key_in_a_map_holds_no_more_than_was_reserved(shape):
    # A pair run's text, its pieces and their join were reserved (three times its text), while the run's long key was
    # also kept by its map and its UTF-8 too: {"a": 1, "<8 MiB key>": 2} held 40 MiB on 24 reserved. A key past
    # _PAIR_KEY is now written as a token of its own, and a key's UTF-8 is reserved beside its text and its kept value
    # (a CJK key held 7 bytes a character on 6 reserved). A long key with an escape held five copies of itself on three
    # reserved (its text, its kept value, its UTF-8, a second value and that written again): it now takes the old path
    text = _LONG_KEYS[shape]
    try:
        reserved, held, row = _reserved_and_held(['c'], [text])
    except agtype_json.Fallback:
        assert '\\' in text, shape
        assert _door(['c'], [text]) == _old(['c'], [text])
        return
    assert held <= reserved + 64 * 1024, (shape, reserved, held)
    assert _old(['c'], [text]) == ('reply', bytes(row))


@pytest.mark.parametrize(
    'text,widths',
    [
        ('"a"', agtype_json._ASCII),
        ('"C:\\\\users"', agtype_json._ASCII),
        ('"\\u0041\\u007f"', agtype_json._ASCII),
        ('"C:\\\\u00e9 C:\\\\u4e2d C:\\\\ud83d"', agtype_json._ASCII),
        ('"\\u00e9"', agtype_json._LATIN1),
        ('"\\\\\\u00e9"', agtype_json._LATIN1),
        ('"\xe9"', agtype_json._LATIN1),
        ('"\\u4e2d"', agtype_json._BMP),
        ('"\\u0100"', agtype_json._BMP),
        ('"\u4e2d"', agtype_json._BMP),
        ('"\xe9\\u4e2d"', agtype_json._BMP),
        ('"\\ud83d\\ude00"', agtype_json._ASTRAL),
        ('"\U0001f600"', agtype_json._ASTRAL),
        ('"\u4e2d\\ud83d\\ude00"', agtype_json._ASTRAL),
        ('"' + 'C:\\\\u00e9 ' * 100 + '"', agtype_json._LATIN1),
    ],
)
def test_the_output_widths_come_from_the_characters_and_the_escapes_that_make_them(text, widths):
    # The widest character of what a value is written as: its text's own, or one a \u escape decodes to. An escaped
    # backslash before a u (C:\\users, C:\\u00e9) is no escape; past 64 look-alikes one is taken to be there (wider)
    assert agtype_json._widths(text) == widths


#: One value each, of the shapes the old path answers: the writer's reservation is never more than the old path's
#: bound for them (measured before: 8 bytes a character for any non-ASCII text, or any with the two characters \u)
_BOUNDED = {
    'ASCII': '"' + 'a' * MIB + '"',
    'ASCII with one C:\\\\users': '"' + 'a' * MIB + ' C:\\\\users"',
    'ASCII, dense C:\\\\users': '"' + 'C:\\\\users ' * (MIB // 10) + '"',
    'ASCII with \\u escapes to ASCII': '"' + '\\u0041' * (MIB // 6) + '"',
    'Latin-1': '"' + '\xe9' * MIB + '"',
    'Latin-1 escapes in Latin-1 text': '"\xe9' + '\\u00e9' * (MIB // 6) + '"',
    'CJK': '"' + '\u4e2d' * MIB + '"',
    'emoji': '"' + '\U0001f600' * (MIB // 4) + '"',
    'a pair run': '{' + ', '.join(f'"k{i}": "v{i}"' for i in range(MIB // 16)) + '}',
    'a list of ints': '[' + ', '.join(str(i) for i in range(MIB // 8)) + ']',
}


@pytest.mark.parametrize('shape', sorted(_BOUNDED))
def test_the_writer_never_reserves_more_than_the_old_path_bound_for_one_value(shape):
    # Before, the writer refused (too large) what the old path answers when it reserved more than the old path's bound,
    # as it did for any text with \u in it (C:\\users) or any non-ASCII character. For one value whose escapes do
    # not widen it, what it reserves is now within the old path's bound, and holds what it writes
    text = _BOUNDED[shape]
    reserved, held, row = _reserved_and_held(['c'], [text])
    assert reserved <= graph._shaping_bound([text]), (shape, reserved, graph._shaping_bound([text]))
    assert held <= reserved + 64 * 1024, (shape, reserved, held)
    assert _old(['c'], [text]) == ('reply', bytes(row))


class _Ceiling:
    """
    A row's shaping held as the door's gate holds it (``GraphBackend._shape_row``), at a ceiling of its own.

    A step that would pass the ceiling is refused as too large to shape;
    a row kept gives back all but what it costs.
    """

    def __init__(self, ceiling: int) -> None:
        self.ceiling = ceiling
        self.held = 0

    def __call__(self, bound: int, kept: int, cost: int) -> None:
        if not cost:
            if self.held + bound > self.ceiling:
                raise graph._too_large_to_shape()
            self.held += bound
            return
        self.held = max(0, self.held - bound + cost)


class _Busy(_Ceiling):
    """A row's shaping held at a ceiling past which the pool's wait runs out (busy), never refused as too large."""

    def __call__(self, bound: int, kept: int, cost: int) -> None:
        if not cost and self.held + bound > self.ceiling:
            raise graph.PoolWaitFailure('busy', 'the pool is busy')
        super().__call__(bound, kept, cost)


def _collect_under(
    ceiling: int, columns: Sequence[str], values: Sequence[Optional[str]], monkeypatch, gate: type = _Ceiling
) -> Tuple:
    """The door's row shaping under a ceiling: its answer, and how many times the old path decoded the row."""
    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))

    def collect():
        fed = [tuple(values) + (False,)]

        def fetch(count):
            taken, fed[:] = fed[:count], fed[count:]
            return taken

        rows, _ = graph._collect_rows(fetch, _plan(columns), 10, raw=True, shaping=gate(ceiling))
        return rows[0]

    return _answer(collect), len(decoded)


def test_a_value_the_old_path_bound_fits_is_answered_by_the_writer(monkeypatch):
    # ASCII text holding C:\\users, at a small scale, under a ceiling its old-path bound
    # just fits. The writer reserved 8 bytes a character for it (the two characters \u) and refused it; it is now
    # answered by the writer itself, nothing decoded the old way
    text = '"' + 'a' * MIB + ' C:\\\\users"'
    answer, decoded = _collect_under(graph._shaping_bound([text]), ['c'], [text], monkeypatch)
    assert answer == _old(['c'], [text]) and answer[0] == 'reply'
    assert decoded == 0


def test_a_value_the_writer_cannot_hold_but_the_old_path_bound_fits_is_answered_the_old_way(monkeypatch):
    # A value whose escape widens its reply (an ASCII text with one emoji escaped: four bytes a character once
    # decoded) is charged more by the writer than by the old path's bound. Refused for its size, the writer leaves it
    # to the old path (OverBound), whose bound fits: answered, the old path's bytes
    text = '"' + 'a' * MIB + '\\ud83d\\ude00"'
    old_bound = graph._shaping_bound([text])
    reserved, _, _ = _reserved_and_held(['c'], [text])
    assert reserved > old_bound + 64 * 1024
    answer, decoded = _collect_under(old_bound + 64 * 1024, ['c'], [text], monkeypatch)
    assert answer == _old(['c'], [text]) and answer[0] == 'reply'
    assert decoded == 1


def test_a_value_neither_path_can_hold_is_refused_as_too_large_before_it_is_decoded(monkeypatch):
    # The mutation pair: under a ceiling neither bound fits, the writer's refusal goes to the old path, which refuses
    # the row in the usual words (too large to shape), before decoding it
    text = '"' + 'a' * MIB + '\\ud83d\\ude00"'
    answer, decoded = _collect_under(graph._shaping_bound([text]) // 2, ['c'], [text], monkeypatch)
    refusal = graph._too_large_to_shape()
    assert answer == ('error', type(refusal).__name__, str(refusal))
    assert decoded == 0


def test_a_wait_that_runs_out_for_the_writers_larger_reservation_leaves_the_row_to_the_old_paths_bound(monkeypatch):
    # The writer charges an ASCII text with one emoji escaped more than the old path's bound. When the pool grants the
    # old path's bound but the wait for the writer's runs out (busy), the row was refused busy; it now goes to the old
    # path, which is granted its own bound and answers, as it did before the writer
    text = '"' + 'a' * MIB + '\\ud83d\\ude00"'
    old_bound = graph._shaping_bound([text])
    reserved, _, _ = _reserved_and_held(['c'], [text])
    assert reserved > old_bound + 64 * 1024
    answer, decoded = _collect_under(old_bound + 64 * 1024, ['c'], [text], monkeypatch, gate=_Busy)
    assert answer == _old(['c'], [text]) and answer[0] == 'reply'
    assert decoded == 1


@pytest.mark.parametrize('at_once', [True, False], ids=['granted at once', 'not granted at once'])
def test_the_writer_never_waits_for_more_than_the_old_paths_bound(monkeypatch, at_once):
    # The writer charges an ASCII text with one emoji escaped more than the old path's bound. It asked the pool for its
    # larger reservation and waited for it to the operation's deadline, spending time the old path's bound did not
    # need: a row the old path answered at once could then be refused. It now waits only within the old path's bound;
    # a step past it is asked of the pool at once (shaping_now), never waited for. Granted, the writer writes the
    # row; not granted, the old path asks for its own bound, as it did before the writer
    text = '"' + 'a' * MIB + '\\ud83d\\ude00"'
    old_bound = graph._shaping_bound([text])
    reserved, _, _ = _reserved_and_held(['c'], [text])
    assert reserved > old_bound
    waited: List[Tuple[int, int]] = []
    now: List[int] = []
    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    fed = [(text, False)]

    def fetch(count: int) -> list:
        taken, fed[:] = fed[:count], fed[count:]
        return taken

    def shaping_now(bound: int, kept: int) -> bool:
        now.append(bound)
        return at_once

    rows, _ = graph._collect_rows(
        fetch, _plan(['c']), 10, raw=True, shaping=lambda b, k, c: waited.append((b, c)), shaping_now=shaping_now
    )
    assert now and ('reply', bytes(rows[0])) == _old(['c'], [text])
    # What was waited for before the row was written or given back stays within the old path's bound
    asks = [bound for bound, cost in waited if not cost]
    if at_once:
        assert decoded == [] and sum(asks) + sum(now) == reserved and sum(asks) <= old_bound, (waited, now)
        return
    # The writer's steps, the settle that gives them all back, then the old path's bound
    settled = [index for index, (_, cost) in enumerate(waited) if cost == 1]
    assert settled and sum(bound for bound, _ in waited[: settled[0]]) <= old_bound, waited
    assert waited[settled[0] + 1] == (old_bound, 0), waited
    assert decoded == [1]


def test_a_row_the_old_path_bound_fits_exactly_is_answered_once_the_writer_gives_back_all_it_held(monkeypatch):
    # The writer's fallback gave back all it was granted but a byte, so a pool with exactly the old path's bound free
    # refused the row the old path answers. It now gives it all back first
    text = '"' + 'a' * MIB + '\\ud83d\\ude00"'
    answer, decoded = _collect_under(graph._shaping_bound([text]), ['c'], [text], monkeypatch)
    assert answer == _old(['c'], [text]) and answer[0] == 'reply'
    assert decoded == 1


def test_a_wait_that_runs_out_is_never_taken_for_a_value_too_large(monkeypatch):
    # A wait for the pool that runs out (busy) for the writer and again for the old path's bound is the answer as it
    # is, never a value too large, nothing decoded the old way
    def busy(bound: int, kept: int, cost: int) -> None:
        if not cost:
            raise graph.PoolWaitFailure('busy', 'the pool is busy')

    decoded: List[int] = []
    real = graph.decode_row
    monkeypatch.setattr(graph, 'decode_row', lambda *a, **k: decoded.append(1) or real(*a, **k))
    fed = [('"a"', False)]
    with pytest.raises(graph.PoolWaitFailure):
        graph._collect_rows(lambda count: fed, _plan(['c']), 10, raw=True, shaping=busy)
    assert decoded == []


# ==== The differential: the whole writer against the old path, on generated agtype ======

#: Pieces of a generated string's text, as agtype writes it (escaped): what the writer's patterns and its pair runs
#: key on (colons, ``-0``, commas, digits, brackets, quotes), every escape (``\\u`` ones decoding to ASCII, Latin-1,
#: the BMP and a surrogate pair), escaped backslashes before a ``u`` (``C:\\users``), raw non-ASCII and non-BMP
#: characters, annotations' words and the tag keys
_PIECES = (
    ':', '-0', ',', '0', '7', '-', ' ', '{', '}', '[', ']', ':-0,', ':-0', ':-0}', ' : ', ', ', '::', '::vertex',
    '::path', 'a', 'x', '$bytes', '$object', 'true', 'null', '1.5', '-0.0', 'é', '中', '\U0001f600',
    '\\"', '\\\\', '\\\\\\"', 'a\\\\', '\\\\u', 'C:\\\\users', '\\u005c', '\\u0041', '\\u0075', '\\u00e9',
    '\\u4e2d', '\\u0000', '\\ud83d\\ude00', '\\ud83d\\ude00x', '\\n', '\\t', '\\/', '\\":', '\\"a\\":',
)  # fmt: skip

#: The pieces without a backslash: a string of them only is a simple one, which pair runs are made of
_SIMPLE_PIECES = tuple(piece for piece in _PIECES if '\\' not in piece)

_NUMBERS = ('0', '-0', '1', '-12', '10', '1.5', '-0.0', '1e5', '2E-3', '-0e0', '123456789012345678901234567890')
_CONSTANTS = ('true', 'false', 'null', 'NaN', 'Infinity', '-Infinity')
_TAG_KEYS = ('$bytes', '$object', '$date', '$ts', '$time', '$decimal', '$other', 'id', 'label', 'properties')

#: Generated rows, and the seed: the same rows every run
_GENERATED_ROWS = 2000
_SEED = 56


class _Agtype:
    """A seeded generator of agtype texts: plain values, nested maps and lists, and annotated values."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        # Set while a large map is made: its strings hold no '::', so the plain writer (not the annotated parse) has it
        self.plain_only = False

    def string(self) -> str:
        """A string's text: half of them simple (no backslash), so pair runs form."""
        rng = self.rng
        pool = _SIMPLE_PIECES if rng.random() < 0.5 else _PIECES
        text = ''.join(rng.choice(pool) for _ in range(rng.randrange(0, 7)))
        while self.plain_only and '::' in text:
            text = text.replace('::', ':')
        return f'"{text}"'

    def space(self) -> str:
        """What follows a separator: AGE's single space mostly, else none, tabs and line breaks."""
        return self.rng.choice((' ', ' ', ' ', '', '\t', '\n ', '  '))

    def scalar(self) -> str:
        rng = self.rng
        pick = rng.random()
        if pick < 0.45:
            return self.string()
        return rng.choice(_NUMBERS) if pick < 0.8 else rng.choice(_CONSTANTS)

    def key(self) -> str:
        return f'"{self.rng.choice(_TAG_KEYS)}"' if self.rng.random() < 0.1 else self.string()

    def mapping(self, depth: int) -> str:
        rng = self.rng
        comma, colon = ',' + self.space(), ':' + self.space()
        pairs = []
        for _ in range(rng.randrange(0, 6)):
            before = '' if rng.random() < 0.7 else self.space()
            pairs.append(self.key() + before + colon + self.value(depth + 1))
        return '{' + comma.join(pairs) + '}'

    def listing(self, depth: int) -> str:
        comma = ',' + self.space()
        return '[' + comma.join(self.value(depth + 1) for _ in range(self.rng.randrange(0, 6))) + ']'

    def numbers(self) -> str:
        """A list of numbers only: the writer's number runs."""
        comma = ',' + self.space()
        return '[' + comma.join(self.rng.choice(_NUMBERS) for _ in range(self.rng.randrange(2, 40))) + ']'

    def large_map(self, depth: int) -> str:
        """A map of 60 to 200 keys, in AGE's order (UTF-8 length, then bytes) or now and then shuffled."""
        rng = self.rng
        self.plain_only = rng.random() < 0.7
        keys = {self.string() for _ in range(rng.randrange(60, 200))}

        def order(key: str) -> Tuple[int, bytes]:
            raw = json.loads(key).encode('utf-8', 'surrogatepass')
            return (len(raw), raw)

        ordered = sorted(keys, key=order)
        if rng.random() < 0.1:
            rng.shuffle(ordered)
        nested = rng.random() < 0.3
        comma, colon = ',' + self.space(), ':' + self.space()
        values = [self.value(depth + 2) if nested and rng.random() < 0.1 else self.scalar() for _ in ordered]
        self.plain_only = False
        return '{' + comma.join(key + colon + value for key, value in zip(ordered, values)) + '}'

    def vertex(self, depth: int) -> str:
        return (
            f'{{"id": {self.rng.randrange(1, 10**15)}, "label": {self.string()}, '
            f'"properties": {self.mapping(depth + 1)}}}::vertex'
        )

    def edge(self, depth: int) -> str:
        return (
            f'{{"id": {self.rng.randrange(1, 10**15)}, "label": {self.string()}, "end_id": 3, "start_id": 1, '
            f'"properties": {self.mapping(depth + 1)}}}::edge'
        )

    def value(self, depth: int = 0) -> str:
        rng = self.rng
        pick = rng.random()
        if depth < 2 and pick < 0.02:
            return self.large_map(depth)
        if pick < 0.08:
            return self.numbers()
        if depth >= 4 or pick < 0.4:
            text = self.scalar()
            if text[0] in '-0123456789' and rng.random() < 0.1:
                text += '::numeric'
            return text
        if pick < 0.7:
            return self.mapping(depth)
        if pick < 0.85:
            return self.listing(depth)
        if pick < 0.92:
            return self.vertex(depth)
        if pick < 0.96:
            return self.edge(depth)
        return f'[{self.vertex(depth)}, {self.edge(depth)}, {self.vertex(depth)}]::path'

    def row(self) -> Tuple[List[str], List[Optional[str]]]:
        """One row: 1 to 3 columns (names with escapes, non-ASCII, tags), a value or a NULL in each."""
        rng = self.rng
        count = rng.randrange(1, 4)
        columns = [
            rng.choice(('c', 'é', '\U0001f600', '$bytes', 'a"b', 'x')) + str(index)
            if rng.random() < 0.8
            else rng.choice(('$bytes', '$object'))
            for index in range(count)
        ]
        return columns, [self.value() if rng.random() > 0.05 else None for _ in range(count)]


def test_generated_rows_are_written_byte_for_byte_as_the_old_path_writes_them():
    # The whole writer against the old path (decode_row, encode_rows, its JSON), on seeded generated rows whose
    # strings hold every piece the writer's patterns key on, at every position: each row the writer answers is the
    # old path's bytes exactly, and each it is not sure of (Fallback) the door gives the old path's answer for
    generated = _Agtype(_SEED)
    mismatched: List[Tuple[List[str], List[Optional[str]], Any, Any]] = []
    fell = 0
    for _ in range(_GENERATED_ROWS):
        columns, values = generated.row()
        old = _old(columns, values)
        fast = _fast(columns, values)
        if isinstance(fast, agtype_json.Fallback):
            fell += 1
            assert _door(columns, values) == old, (columns, values)
            continue
        if old != ('reply', bytes(fast)):
            mismatched.append((columns, values, old, bytes(fast)))
    assert not mismatched, (len(mismatched), mismatched[:2])
    # The generated rows mostly take the writer: the fallbacks are repeated column names and repeated keys
    assert fell < _GENERATED_ROWS // 10, fell


@pytest.mark.parametrize(
    'text',
    [
        '{"a": ":-0,x", "b": 1}',
        '{"a": 1, "b": ":-0, and more"}',
        '{"a": "x", ":-0,y": 1}',
        '{"a": -0, "b": ":-0", "c": -0}',
    ],
)
def test_a_string_that_begins_like_a_negative_zero_value_is_written_as_it_is(text):
    # A pair run's integer -0 is written 0 from the run's structure (what lies between its strings), never by a
    # pattern over its text: a key or a string value whose text begins ':-0,' keeps its '-'
    row = _fast(['c'], [text])
    assert isinstance(row, RawJSON)
    assert _old(['c'], [text]) == ('reply', bytes(row))
    written = json.loads(bytes(row))['c']
    assert list(written) == list(json.loads(text))
    assert all(value == expected for value, expected in zip(written.values(), json.loads(text).values()))
