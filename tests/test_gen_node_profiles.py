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

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / 'scripts' / 'gen-node-profiles.py'
SPEC = importlib.util.spec_from_file_location('gen_node_profiles', SCRIPT)
GEN = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(GEN)

VALIDATOR = GEN.load_validator()
NODES = Path(__file__).parents[1] / 'nodes' / 'src' / 'nodes'

MARKED = f"""# Demo

## What it does

Text.

## Profiles

{GEN.START}
{GEN.END}

Hand-written note.

## Configuration

Text.
"""


def make_node(tmp_path, branches, default, class_type=('image',), readme=MARKED):
    node = tmp_path / 'demo'
    node.mkdir()
    service = {
        'title': 'Demo',
        'protocol': 'demo://',
        'classType': list(class_type),
        'properties': [{'name': 'model', 'type': 'string', 'default': default, 'enum': branches}],
    }
    (node / 'services.json').write_text(json.dumps(service), encoding='utf-8')
    (node / 'README.md').write_text(readme, encoding='utf-8', newline='')
    return node


def branch(title, **extra):
    deprecated = extra.pop('deprecated', False)
    body = {'title': title, 'properties': [{'name': k, 'type': 'constant', 'default': v} for k, v in extra.items()]}
    if deprecated:
        body['deprecated'] = True
    return body


def test_table_follows_services_json(tmp_path):
    node = make_node(
        tmp_path,
        {'m-new': branch('New', modelTotalTokens=1000), 'm-old': branch('Old', modelTotalTokens=500, deprecated=True)},
        'm-new',
    )
    assert GEN.main([str(node)]) == 0
    text = (node / 'README.md').read_text(encoding='utf-8')
    assert 'Default: **New** (`m-new`).' in text
    assert '| New **(default)** | `m-new` | 1000 |  |' in text
    assert '| Old | `m-old` | 500 | deprecated |' in text
    assert 'Hand-written note.' in text


def test_validator_accepts_the_generated_table(tmp_path):
    node = make_node(
        tmp_path,
        {'m-new': branch('New', modelOutputTokens=64), 'm-old': branch('Old', deprecated=True)},
        'm-new',
    )
    GEN.main([str(node)])
    svc = VALIDATOR.load_services(node)
    results = VALIDATOR.profile_results(svc, (node / 'README.md').read_text(encoding='utf-8'))
    assert results
    assert [r for r in results if r[0] == 'FAIL'] == []


def test_second_run_changes_nothing_and_check_reports_drift(tmp_path):
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a')
    assert GEN.main(['--check', str(node)]) == 1
    assert (node / 'README.md').read_text(encoding='utf-8') == MARKED
    assert GEN.main([str(node)]) == 0
    assert GEN.main(['--check', str(node)]) == 0


def test_a_changed_model_list_changes_the_table(tmp_path):
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a')
    GEN.main([str(node)])
    service = json.loads((node / 'services.json').read_text(encoding='utf-8'))
    service['properties'][0]['enum']['c'] = branch('C')
    (node / 'services.json').write_text(json.dumps(service), encoding='utf-8')
    assert GEN.main(['--check', str(node)]) == 1
    GEN.main([str(node)])
    assert '| C | `c` |' in (node / 'README.md').read_text(encoding='utf-8')


def test_crlf_readme_keeps_its_line_endings(tmp_path):
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a', readme=MARKED.replace('\n', '\r\n'))
    GEN.main([str(node)])
    raw = (node / 'README.md').read_bytes()
    assert b'\r\n' in raw and b'\n' not in raw.replace(b'\r\n', b'')


def test_mixed_line_endings_outside_the_block_are_kept(tmp_path):
    mixed = MARKED.replace('\n', '\r\n', 1)
    start = mixed.index('<!-- ROCKETRIDE:GENERATED:PROFILES START -->')
    mixed = mixed[:start] + mixed[start:].replace('\r\n', '\n')
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B'), 'c': branch('C')}, 'a', readme=mixed)
    before = (node / 'README.md').read_bytes()
    GEN.main([str(node)])
    after = (node / 'README.md').read_bytes()
    head = before[: before.index(b'<!-- ROCKETRIDE:GENERATED:PROFILES START -->')]
    assert after.startswith(head) and head.count(b'\r\n') == 1
    assert after[len(head) :].count(b'\r\n') == 0


def test_readme_without_markers_is_left_alone(tmp_path):
    node = make_node(
        tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a', readme='# Demo\n\n## Profiles\n\nhand table\n'
    )
    assert GEN.main([str(node)]) == 0
    assert (node / 'README.md').read_text(encoding='utf-8') == '# Demo\n\n## Profiles\n\nhand table\n'


def test_large_llm_layout_is_refused(tmp_path, capsys):
    branches = {f'm{i}': branch(f'M{i}') for i in range(7)}
    node = make_node(tmp_path, branches, 'm0', class_type=('llm',))
    assert GEN.main([str(node)]) == 1
    assert 'two-table layout' in capsys.readouterr().err
    assert (node / 'README.md').read_text(encoding='utf-8') == MARKED


def test_broken_markers_are_an_error(tmp_path, capsys):
    node = make_node(
        tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a', readme=f'## Profiles\n\n{GEN.END}\n{GEN.START}\n'
    )
    assert GEN.main([str(node)]) == 1
    assert 'markers' in capsys.readouterr().err


def test_every_marked_readme_in_the_repo_is_current():
    assert GEN.main(['--check']) == 0


def test_titles_the_validator_cannot_map_back_use_the_key(tmp_path):
    branches = {
        'm1': branch('Dup'),
        'm2': branch('Dup'),
        'm3': branch('Star *x*'),
        'm4': branch('Pipe | name'),
        'm5': branch('Fine'),
    }
    node = make_node(tmp_path, branches, 'm5')
    assert GEN.main([str(node)]) == 0
    text = (node / 'README.md').read_text(encoding='utf-8')
    assert '| `m1` |' in text and '| `m2` |' in text and '| `m3` |' in text and '| `m4` |' in text
    assert '| Fine **(default)** |' in text


def test_check_never_writes(tmp_path):
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a')
    before = (node / 'README.md').stat().st_mtime_ns
    assert GEN.main(['--check', str(node)]) == 1
    assert (node / 'README.md').stat().st_mtime_ns == before


def test_titles_with_markup_use_the_key(tmp_path):
    bad = [
        '[Gemini](https://evil.example)',
        'Plain <b>x</b>',
        'See https://evil.example',
        'www.evil.example',
        '![i](u)',
        '**bold**',
    ]
    branches = {f'm{i}': branch(t) for i, t in enumerate(bad)}
    branches['ok'] = branch('Plain Title (deprecated)')
    node = make_node(tmp_path, branches, 'ok')
    assert GEN.main([str(node)]) == 0
    text = (node / 'README.md').read_text(encoding='utf-8')
    assert 'evil.example' not in text and '<b>' not in text
    assert '| Plain Title (deprecated)' in text and '| `m0` |' in text


def test_markers_outside_the_profiles_section_are_refused(tmp_path, capsys):
    no_heading = MARKED.replace('## Profiles', '## Overview')
    other = MARKED.replace('## Profiles', '## Overview') + '\n## Profiles\n\nhand table\n'
    for readme in (no_heading, other):
        base = tmp_path / str(len(readme))
        base.mkdir()
        node = make_node(base, {'a': branch('A'), 'b': branch('B')}, 'a', readme=readme)
        assert GEN.main([str(node)]) == 1
        assert 'must sit under the first "## Profiles" heading' in capsys.readouterr().err
        assert (node / 'README.md').read_text(encoding='utf-8') == readme


def test_non_plain_default_title_or_code_breaking_ids_are_refused(tmp_path, capsys):
    cases = [
        {'a': branch('Use [A](https://x.example)'), 'b': branch('B')},
        {'a': branch('A'), 'b': branch('B')} | {'c`d': branch('C')},
    ]
    for i, branches in enumerate(cases):
        base = tmp_path / str(i)
        base.mkdir()
        node = make_node(base, branches, 'a')
        before = (node / 'README.md').read_text(encoding='utf-8')
        assert GEN.main([str(node)]) == 1
        assert capsys.readouterr().err
        assert (node / 'README.md').read_text(encoding='utf-8') == before


def test_end_marker_below_the_profiles_section_is_refused_before_any_write(tmp_path, capsys):
    readme = MARKED.replace(GEN.END + '\n', '').replace('## Configuration', '## Configuration\n\nSettings.\n' + GEN.END)
    node = make_node(tmp_path, {'a': branch('A'), 'b': branch('B')}, 'a', readme=readme)
    assert GEN.main([str(node)]) == 1
    assert (node / 'README.md').read_text(encoding='utf-8') == readme


def test_ampersand_in_a_default_title_is_allowed(tmp_path):
    node = make_node(tmp_path, {'a': branch('R&D Model'), 'b': branch('B')}, 'a')
    assert GEN.main([str(node)]) == 0
    assert 'Default: **R&D Model**' in (node / 'README.md').read_text(encoding='utf-8')
