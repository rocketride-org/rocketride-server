# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Sample-window tests for agent_rocketride structural summaries (#2032).

Tool results are injected into the planning prompt as a structural summary. For a
list of dicts that summary showed a fixed two rows, so a find-by-name task over a
larger result could never see its target: the planner re-ran the search, saw two
of N again, and looped to max_waves. One observed run made 26 drive.file_search
calls and burned roughly 400k tokens without converging.

The window is now driven by a character budget, so narrow rows are listed in full
while wide rows still stop at two, and the header reports a partial sample so the
planner knows to peek rather than search again.

executor.py is loaded from source with rocketlib and ai.common.* stubbed, so no
engine, model or key is involved.
"""

import importlib.util
import os
import random
import re
import sys
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_NODE_DIR = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'agent_rocketride')
_PKG = 'agent_rocketride'


def _load_executor():
    """Load the node's executor module with its engine dependencies stubbed.

    Returns:
        The executor module. sys.modules is left as it was found.
    """
    stubs = {
        'rocketlib': types.ModuleType('rocketlib'),
        'ai': types.ModuleType('ai'),
        'ai.common': types.ModuleType('ai.common'),
        'ai.common.agent': types.ModuleType('ai.common.agent'),
        'ai.common.egress_chat': types.ModuleType('ai.common.egress_chat'),
        'ai.common.schema': types.ModuleType('ai.common.schema'),
    }
    stubs['rocketlib'].debug = lambda *a, **kw: None
    stubs['rocketlib'].error = lambda *a, **kw: None
    # A failed tool call's text passes through the sanitizer; no test here reads it
    stubs['ai.common.egress_chat'].sanitize_provider_message = lambda text, **kw: text
    stubs['ai.common.agent'].AgentBase = type('AgentBase', (), {})
    stubs['ai.common.agent'].AgentContext = type('AgentContext', (), {})
    stubs['ai.common.schema'].Question = type('Question', (), {})

    saved = {name: sys.modules.get(name) for name in stubs}
    saved_pkg = {k: v for k, v in sys.modules.items() if k == _PKG or k.startswith(_PKG + '.')}
    sys.modules.update(stubs)

    try:
        pkg_spec = importlib.util.spec_from_file_location(
            _PKG, os.path.join(_NODE_DIR, '__init__.py'), submodule_search_locations=[_NODE_DIR]
        )
        # Registered but not executed: the relative imports only need the package to exist.
        sys.modules[_PKG] = importlib.util.module_from_spec(pkg_spec)

        for sub in ('formatters', 'run_state', 'executor'):
            spec = importlib.util.spec_from_file_location(f'{_PKG}.{sub}', os.path.join(_NODE_DIR, f'{sub}.py'))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[f'{_PKG}.{sub}'] = mod
            spec.loader.exec_module(mod)

        return sys.modules[f'{_PKG}.executor']
    finally:
        for name in stubs:
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]
        for mod_name in [k for k in sys.modules if k == _PKG or k.startswith(_PKG + '.')]:
            sys.modules.pop(mod_name, None)
        sys.modules.update(saved_pkg)


def test_ordinary_nesting_is_untouched_by_the_cap():
    """The cap must not truncate the shapes real results actually have."""
    executor = _load_executor()

    summary = executor._describe([{'id': 'x', 'meta': {'name': 'y', 'tags': ['a']}}])

    assert '...' not in summary
    assert '"y"' in summary


class _RecordingMemory:
    """Memory channel that records what was stored, mirroring the {ok} contract."""

    def __init__(self):
        self.store = {}

    def put(self, key, value):
        self.store[key] = value
        return {'ok': True}


class _FakeContext:
    def __init__(self):
        self.memory = _RecordingMemory()


class _FakeAgent:
    def __init__(self):
        self.seen_results = {}


def test_a_cyclic_result_is_not_reported_as_an_error():
    """A cycle survived the summary but was still lost when it reached the fingerprint.

    memory.put has already succeeded by then, so raising here would tell the planner
    the tool failed while its result sat in memory, unreachable.
    """
    executor = _load_executor()
    result = {'rows': [{'a': 1}]}
    result['self'] = result
    context, agent = _FakeContext(), _FakeAgent()

    entry = executor._store_and_preview('drive.list', 'wave-0.r0', result, context, agent.seen_results)

    assert 'error' not in entry
    assert entry['key'] == 'wave-0.r0'
    assert 'rows' in entry['summary']
    assert context.memory.store['wave-0.r0'] is result
    assert agent.seen_results == {}, 'an unfingerprintable result must not claim a slot'


def test_a_nested_dict_does_not_pay_for_its_short_fields_twice():
    """Its short fields are paid for once, by its parent, so its rows keep the room they had."""
    executor = _load_executor()
    metadata = {f'meta{i:02d}': 'm' * 70 for i in range(20)}
    rows = [{'id': i, 'name': str(i) + 'n' * 69} for i in range(10)]

    summary = executor._describe({'result': metadata | {'rows': rows}})

    assert '(showing' not in summary, 'every row fits'
    assert 'id: 9' in summary


def test_a_list_cut_to_its_header_says_it_shows_no_rows():
    """When the room ends before the first row, the header counts none, and the stdout beside the list keeps its share."""
    executor = _load_executor()
    row = {f'k{i:02d}': 'x' * 80 for i in range(28)}
    result = {'rows': [row] * 3, 'stdout': 'o' * 10_000 + 'END', 'exit_code': 1}

    summary = executor._describe(result)

    assert '(showing 0 of 3)' in summary
    assert 'row[' not in summary
    assert 'END' in summary
    assert 'exit_code: 1' in summary


def test_the_walk_for_hidden_fields_is_bounded_in_a_wide_dict():
    """One dict wider than the bound: the walk remembers the bound's worth of fields and that there were more."""
    executor = _load_executor()
    omitted = executor._Omitted()

    executor._collect_short({f'k{i}': i for i in range(100_000)}, (), 1, omitted)

    assert len(omitted.fields) == executor._SUMMARY_MISSING_FIELDS
    assert omitted.more


def test_a_cut_list_counts_only_its_own_rows():
    """Rows of a list nested in a row do not count as rows of the outer list."""
    executor = _load_executor()
    result = {f'out{i:02d}': 'x' * 81 for i in range(40)}
    result['rows'] = [{'meta': [{'a': 1}]}] * 300

    summary = executor._describe(result)

    shown = int(re.search(r"300 items, fields: \['meta'\] \(showing (\d+) of 300\)", summary).group(1))
    assert 0 < shown < 300
    assert len(re.findall(r'^    row\[\d+\]:$', summary, flags=re.M)) == shown


def test_a_status_survives_any_mix_of_long_fields():
    """Seeded random results: long texts, wide rows, MCP blocks and nested dicts around one status.

    However the budget is split, the exit code (at the top or in a status dict) is
    shown and the summary stays within the cap.
    """
    executor = _load_executor()
    rnd = random.Random(2072)

    def text():
        return rnd.choice(['x' * rnd.randint(0, 200), 'y' * rnd.randint(81, 400), 'z' * rnd.randint(400, 20_000)])

    def rows():
        row = {f'k{i:02d}': 'd' * rnd.choice([10, 80, 300]) for i in range(rnd.randint(1, 40))}
        return [dict(row) for _ in range(rnd.randint(1, 30))]

    def value(depth):
        kind = rnd.choice(['text', 'rows', 'plist', 'mcp', 'many'] + (['dict'] if depth < 3 else []))
        if kind == 'text':
            return text()
        if kind == 'rows':
            return rows()
        if kind == 'plist':
            return [text() for _ in range(rnd.randint(1, 5))]
        if kind == 'mcp':
            return [{'type': 'text', 'text': text()}]
        if kind == 'many':
            return {f'o{i:02d}': 'x' * rnd.randint(81, 300) for i in range(rnd.randint(10, 80))}
        return {f'f{i}': value(depth + 1) for i in range(rnd.randint(1, 6))}

    statuses = [
        {'exit_code': 7},
        {'status': {'exit_code': 7}},
        {'status': {'stderr': 'Permission denied', 'exit_code': 7}},
        {'status': {'stderr': 'e' * 70, 'exit_code': 7}},
        {'status': {'exit_code': 7, 'details': rows()}},
        {'payload': {'stderr': 'e' * 70, 'status': {'exit_code': 7}}},
        {'payload': {'run': {'log': text(), 'status': {'exit_code': 7, 'details': rows()}}}},
        {'status': [{'stdout': 'o' * 70, 'exit_code': 7}]},
        {'result': {'meta': 'm' * 70, 'runs': [{'log': text(), 'exit_code': 7}]}},
    ]
    for case in range(300):
        result = {f'f{i}': value(1) for i in range(rnd.randint(1, 8))}
        result.update(rnd.choice(statuses))
        keys = list(result)
        rnd.shuffle(keys)

        summary = executor._describe({k: result[k] for k in keys})

        assert 'exit_code: 7' in summary, f'case {case} lost the exit code'
        assert len(summary) <= executor._SUMMARY_HARD_CAP


def test_long_text_fields_share_the_budget():
    """Two long outputs split the budget, so the fields after them are still shown."""
    executor = _load_executor()
    result = {'stdout': 'o' * 10_000, 'stderr': 'e' * 10_000, 'exit_code': 1}

    summary = executor._describe(result)

    assert 'exit_code: 1' in summary
    assert 'o' * 1000 in summary, 'stdout got no share of the budget'
    assert 'e' * 1000 in summary, 'stderr got no share of the budget'
    assert len(summary) <= executor._SUMMARY_HARD_CAP


@pytest.mark.parametrize('count', [100])
def test_many_long_text_fields_stay_within_the_cap(count):
    """Long fields split what is left of the budget once every key and notice is paid for.

    So the field after them still shows. Sixty fields used to get at least 80 characters
    each, and the hard cap then cut exit_code. From about sixty on, each gets too little to
    show any text, so each shows its length instead.
    """
    executor = _load_executor()
    result = {f'out{i:02d}': chr(97 + i % 26) * 5_000 for i in range(count)}
    result['exit_code'] = 1

    summary = executor._describe(result)

    assert 'exit_code: 1' in summary
    assert 'peek the key for the rest' not in summary, 'every field is shown, at least as a length note'
    assert len(summary) <= executor._SUMMARY_HARD_CAP


def test_hundreds_of_long_fields_cannot_push_out_a_short_one():
    """Past a few hundred long fields even their length notes pass the cap.

    The fields that fit are kept whole, exit_code before any length note, and the
    notice says how many were left out; nothing is cut mid-field.
    """
    executor = _load_executor()
    result = {f'out{i:03d}': 'x' * 5_000 for i in range(300)}
    result['exit_code'] = 1

    summary = executor._describe(result)

    assert 'exit_code: 1\n' in summary
    assert 'out000: (5000 chars, peek the key to read it)' in summary
    assert re.search(r'^\.\.\. \(showing \d+ of 301 fields, peek the key for the rest\)$', summary, flags=re.M)
    shown = len(re.findall(r'^out\d+: ', summary, flags=re.M)) + 1
    assert shown == int(re.search(r'showing (\d+) of 301', summary).group(1))
    assert len(summary) <= executor._SUMMARY_HARD_CAP


# ---------------------------------------------------------------------------
# Regressions from the final review of #2517. Each container keeps to its room by
# leaving out whole fields or rows, and what it leaves out is recorded by path.
# ---------------------------------------------------------------------------

# Enough long fields that their length notes alone pass the cap, so later fields are left out.
_OVERFLOW = {f'out{i:03d}': 'x' * 81 for i in range(140)}


def _hidden(fields):
    """A status dict behind a long stdout, two levels down."""
    return {'padding': 'p' * 70, 'run': dict(fields, stdout='x' * 10_000)}


def _last_line(summary):
    return summary.splitlines()[-1]


def test_a_dict_past_the_cap_keeps_whole_fields_and_its_status():
    """Finding 1: the cap cut "exit_code: 127" to "exit_code: 1" and then listed 127 as hidden.

    Fields are now left out whole, status names last, so the status is shown once, right.
    """
    executor = _load_executor()
    result = (
        {f'k{i:02d}': 'x' * 80 for i in range(62)}
        | {'padding__': 'p' * 75, 'exit_code': 127}
        | {f'end{i}': 'z' * 80 for i in range(10)}
    )

    summary = executor._describe(result)

    assert 'exit_code: 127' in summary
    assert not re.search(r'exit_code: 1\b', summary)
    assert 'peek the key for the rest' in summary
    assert re.search(r'end\d: "zzz', _last_line(summary)), 'a short field left out is listed on the last line'
    assert re.search(r'; and \d+ more\)$', _last_line(summary))
    assert len(summary) <= executor._SUMMARY_HARD_CAP


@pytest.mark.parametrize('kind', ['datetime', 'cycle'])
def test_a_plain_list_that_json_cannot_encode_is_summarised_rather_than_lost(kind):
    """Finding 10: json.dumps raised on a datetime or a cycle, and the stored result was reported as an error."""
    import datetime

    executor = _load_executor()
    result = [datetime.datetime(2026, 1, 1)]
    if kind == 'cycle':
        result = []
        result.append(result)
    agent = _FakeAgent()
    agent.call_tool = lambda *args: result
    # rocketlib is stubbed here, so a plain pool stands in for the node's self.process
    process = types.SimpleNamespace(new_executor=ThreadPoolExecutor)

    entries = executor.execute_wave(
        [{'tool': 'test', 'args': {}}], agent_base=agent, context=_FakeContext(), process=process
    )

    assert 'error' not in entries[0]
    assert '1 items' in entries[0]['summary']


def test_a_plain_list_inside_a_row_is_cut_at_the_row_width():
    """Finding 10: a plain list's JSON sample showed a 1,000-character string inside a sampled row."""
    executor = _load_executor()
    rows = [{'name': f'Doc {i}', 'tags': ['x' * 1000]} for i in range(10)]

    summary = executor._describe(rows)

    assert max(map(len, re.findall('x+', summary))) == executor._ROW_TEXT_CHARS
    assert 'Doc 9' in summary


def test_a_huge_string_in_a_plain_list_is_not_copied():
    """Finding 10: json.dumps serialised the whole item before the cut, 22 MB for a 10 MB string."""
    import tracemalloc

    executor = _load_executor()
    result = ['x' * 10_000_000]

    tracemalloc.start()
    summary = executor._describe(result)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(summary) <= executor._SUMMARY_HARD_CAP
    assert 'middle omitted' in summary
    assert peak < 100_000


def test_a_key_with_a_colon_or_a_dot_is_quoted_on_the_last_line():
    """Finding 14: "HTTP: status: 503" was split at the first colon, and job.part and job > part read the same."""
    executor = _load_executor()
    colon = _OVERFLOW | {'current': _hidden({'HTTP: status': 503})}
    dotted = _OVERFLOW | {
        'job.part': _hidden({'exit_code': 7}),
        'job': {'padding': 'p' * 70, 'part': {'run': {'exit_code': 9, 'stdout': 'x' * 10_000}}},
    }

    colon_line = _last_line(executor._describe(colon))
    dotted_line = _last_line(executor._describe(dotted))

    assert 'current.run."HTTP: status": 503' in colon_line
    assert '"job.part".run.exit_code: 7' in dotted_line
    assert 'job.part.run.exit_code: 9' in dotted_line


# Characters the executor's regexes may scan per field of a flat dict: the field name is all they should see.
_SCANNED_CHARS_PER_FIELD = 64


class _ScanCounter:
    """Counts the characters the executor's regexes are asked to scan."""

    def __init__(self):
        self.chars = 0

    def note(self, args):
        """Add the length of the string arguments to the total.

        Args:
            args (tuple): Positional arguments of a regex call; every str or bytes one counts.
        """
        self.chars += sum(len(arg) for arg in args if isinstance(arg, (str, bytes)))


class _CountingPattern:
    """Stands in for a compiled pattern and counts the characters each call scans."""

    _SCANNERS = ('search', 'match', 'fullmatch', 'findall', 'finditer', 'sub', 'subn', 'split')

    def __init__(self, pattern, counter: _ScanCounter):
        """Wrap a compiled pattern.

        Args:
            pattern (re.Pattern): The pattern to forward calls to.
            counter (_ScanCounter): Receives the length of every scanned string.
        """
        self._pattern = pattern
        self._counter = counter

    def __getattr__(self, name):
        """Forward an attribute; the scanning methods count first.

        Args:
            name (str): Attribute of the wrapped pattern.

        Returns:
            The attribute, wrapped when it scans a string.
        """
        target = getattr(self._pattern, name)
        if name not in self._SCANNERS:
            return target

        def counted(*args, **kwargs):
            self._counter.note(args)
            return target(*args, **kwargs)

        return counted


def _count_scanned_chars(executor, monkeypatch) -> _ScanCounter:
    """Route every regex the executor module can reach through a character counter.

    Wraps each compiled pattern held in the executor's globals, and the scanning
    functions of the `re` module it uses.

    Args:
        executor (module): The loaded executor module.
        monkeypatch (pytest.MonkeyPatch): Restores everything at test end.

    Returns:
        _ScanCounter: The running total.
    """
    counter = _ScanCounter()
    for name, value in list(vars(executor).items()):
        if isinstance(value, re.Pattern):
            monkeypatch.setattr(executor, name, _CountingPattern(value, counter))
    for fn_name in _CountingPattern._SCANNERS:
        original = getattr(executor.re, fn_name)

        def counted(*args, _original=original, **kwargs):
            # The first argument is the pattern; the strings after it are what gets scanned.
            counter.note(args[1:])
            return _original(*args, **kwargs)

        monkeypatch.setattr(executor.re, fn_name, counted)
    return counter


def test_a_wide_flat_dict_costs_a_bounded_walk(monkeypatch):
    """Finding 15: a regex per short field over the whole summary took 0.8 s for 5,000 fields."""
    executor = _load_executor()

    # The summary is capped, so 500 fields already fill it and a run time cannot see a per-field rescan of it.
    # Count what the regexes scan instead: a regex per short field over the whole summary is about
    # 5,000 x _SUMMARY_HARD_CAP characters; a bounded walk scans only the field names.
    fields = 5000
    counter = _count_scanned_chars(executor, monkeypatch)
    summary = executor._describe({f'k{i:06d}': i for i in range(fields)})

    assert len(summary) <= executor._SUMMARY_HARD_CAP
    assert 'k000000: 0' in summary
    assert counter.chars <= fields * _SCANNED_CHARS_PER_FIELD, (
        f'regexes scanned {counter.chars} characters for {fields} fields'
    )


def test_a_list_given_all_it_wants_shows_a_last_row_shorter_than_the_notice():
    """Each row reserved room for "(showing k of n)", so a trailing null left rows out of a list that fit."""
    executor = _load_executor()
    rows = [{'k': 'v' * 50}, {'k': 'v' * 50}, None]
    _, _, want = executor._cost(rows, 0, False, executor._SUMMARY_HARD_CAP)

    rendered = executor._render(rows, 0, want)

    assert len(rendered) == want
    assert 'showing' not in rendered
    assert executor._describe({'rows': rows, 'ok': True}).count('row[') == 3


def test_a_list_of_very_wide_records_is_cut_at_the_cap():
    """A list's field names are written in full, so 1,500 keys per record go past any room; the cap still holds."""
    executor = _load_executor()
    result = [{f'field_{i:04d}': i for i in range(1500)} for _ in range(3)]

    summary = executor._describe(result)

    assert len(summary) == executor._SUMMARY_HARD_CAP
    assert summary.endswith(executor._SUMMARY_TRUNCATED)


def test_the_cap_keeps_the_line_of_hidden_short_fields():
    """The field names fill the room, so neither row is shown; the cut keeps the line that lists the exit code."""
    executor = _load_executor()
    result = [{f'field_{i:04d}': i for i in range(1500)}, {'exit_code': 127}]

    summary = executor._describe(result)

    assert len(summary) <= executor._SUMMARY_HARD_CAP
    assert executor._SUMMARY_TRUNCATED in summary
    assert '[1].exit_code: 127' in _last_line(summary)


def _sheet(columns, rows, cell):
    """A Google Sheets values_get result: a header row of column names, then rows of cells."""
    header = [f'Column {c:02d} name' for c in range(columns)]
    return {
        'range': f'Sheet1!A1:Z{rows + 1}',
        'majorDimension': 'ROWS',
        'values': [header] + [[cell(r, c) for c in range(columns)] for r in range(rows)],
    }


def test_a_row_too_wide_for_its_room_shows_the_cells_that_fit():
    """Rows wider than their share show their first cells in order and end in "...", within the room."""
    executor = _load_executor()
    result = _sheet(400, 50, lambda r, c: f'cell {r}-{c}')

    summary = executor._describe(result)

    assert '"Column 00 name", "Column 01 name"' in summary
    assert '"Column 399 name"' not in summary
    assert summary.count(', ...]') == 3, 'each of the three rows says it was cut'
    assert len(summary) <= executor._SUMMARY_HARD_CAP


def test_every_container_keeps_to_the_room_it_is_given():
    """The invariant behind the review's design: a container given at least its least room never passes it.

    Seeded random results at random rooms. A parent relies on this, so no parent cuts a child again.
    """
    executor = _load_executor()
    rnd = random.Random(2517)

    def text():
        return rnd.choice(['x' * rnd.randint(0, 200), 'y' * rnd.randint(81, 400), 'z' * rnd.randint(400, 20_000)])

    def value(depth):
        kind = rnd.choice(['text', 'rows', 'plist', 'grid', 'mcp', 'many', 'num'] + (['dict'] if depth < 4 else []))
        if kind == 'text':
            return text()
        if kind == 'num':
            return rnd.randint(0, 9)
        if kind == 'rows':
            row = {f'k{i:02d}': 'd' * rnd.choice([10, 80, 300]) for i in range(rnd.randint(1, 40))}
            return [dict(row) for _ in range(rnd.randint(1, 30))]
        if kind == 'plist':
            return [text() for _ in range(rnd.randint(1, 5))]
        if kind == 'grid':
            width = rnd.randint(1, 300)
            return [[rnd.choice([text(), rnd.randint(0, 999)]) for _ in range(width)] for _ in range(rnd.randint(1, 5))]
        if kind == 'mcp':
            return [{'type': 'text', 'text': text()} for _ in range(rnd.randint(1, 2))]
        if kind == 'many':
            return {f'o{i:02d}': 'x' * rnd.randint(81, 300) for i in range(rnd.randint(10, 80))}
        return {f'f{i}': value(depth + 1) for i in range(rnd.randint(1, 6))}

    for case in range(300):
        result = value(1)
        room = rnd.randint(60, 6000)
        least, floor, want = executor._cost(result, 0, False, room)

        rendered = executor._render(result, 0, room)

        if room >= least:
            assert len(rendered) <= room, f'case {case}: {len(rendered)} chars in a room of {room}'
        if room >= want:
            assert len(rendered) == want, f'case {case}: the full rendering is {len(rendered)}, not {want} as costed'
