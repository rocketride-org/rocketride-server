# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""``verify_app_source`` refuses every app the server's deploy door refuses.

Each case is an app the deploy door (``ai.account.app_deploy.handle_app_add``) refuses:
a listing field of the wrong type, an unknown ``mode``, a pipe without its format
marker, more files or more bytes than the door takes, or a file name holding ``:``.
"""

import json
import os

import pytest

from rocketride import _app_pack

# A manifest the server accepts, as the scaffold writes it
_GOOD = {
    'id': 'clock',
    'name': 'Clock',
    'description': 'Clock - a RocketRide app',
    'categories': ['custom'],
    'mode': 'free',
    'authenticated': True,
}


def _write_app(ws, manifest, files=None):
    """Write ws/apps/clock with the given appManifest and extra files (app-relative path -> text)."""
    folder = os.path.join(ws, 'apps', 'clock')
    os.makedirs(os.path.join(folder, 'src'))
    with open(os.path.join(folder, 'package.json'), 'w', encoding='utf-8') as f:
        json.dump({'name': 'clock', 'version': '0.1.0', 'appManifest': manifest}, f)
    with open(os.path.join(folder, 'src', 'App.tsx'), 'w', encoding='utf-8') as f:
        f.write('export default () => null;\n')
    for rel, text in (files or {}).items():
        path = os.path.join(folder, *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    return folder


def _failed(report):
    """The failing checks, id -> note."""
    return {check.id: check.note for check in report.checks if not check.ok}


def test_a_manifest_the_server_takes_is_ready(tmp_path):
    """The baseline: the scaffold's own manifest shape passes."""
    _write_app(str(tmp_path), _GOOD)

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok, _failed(report)


@pytest.mark.parametrize(
    'field, value, named',
    [
        ('categories', 'custom', 'appManifest.categories'),
        ('authenticated', 'true', 'appManifest.authenticated'),
        ('public', 1, 'appManifest.public'),
        ('description', 42, 'appManifest.description'),
        ('icon', 5, 'appManifest.icon'),
        ('shells', ['saas', 3], 'appManifest.shells.1'),
        ('requiredPermissions', 'task.read', 'appManifest.requiredPermissions'),
        ('configuration', [], 'appManifest.configuration'),
        ('mode', 'paid', 'appManifest.mode'),
    ],
)
def test_a_listing_field_the_server_refuses_is_not_ready(tmp_path, field, value, named):
    """Each field the deploy door holds to its declared type fails verify, named by its manifest path."""
    _write_app(str(tmp_path), {**_GOOD, field: value})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok is False
    assert named in _failed(report).get('manifest-fields', '')


def test_settings_in_a_contributes_block_are_held_to_the_same_type(tmp_path):
    """With a contributes block the door reads configuration from it alone."""
    _write_app(str(tmp_path), {**_GOOD, 'contributes': {'configuration': 'x'}})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert 'appManifest.contributes.configuration' in _failed(report).get('manifest-fields', '')


def test_a_field_set_to_null_counts_as_left_out(tmp_path):
    """The door reads a null field as absent, so verify does too."""
    _write_app(str(tmp_path), {**_GOOD, 'description': None, 'categories': None})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok, _failed(report)


def test_a_pipe_without_its_format_marker_is_not_ready(tmp_path):
    """A runnable pipe (it names a project_id) with no ``schema: 2`` is refused at the door, naming the file."""
    pipe = json.dumps({'pipeline': {'project_id': 'p1', 'components': []}})
    _write_app(str(tmp_path), _GOOD, {'pipes/ingest.pipe': pipe})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok is False
    note = _failed(report).get('pipes', '')
    assert 'apps/clock/pipes/ingest.pipe' in note
    assert '"schema": 2' in note


@pytest.mark.parametrize(
    ('raw', 'words'),
    [
        ('not json', 'is not valid JSON'),
        (json.dumps([{'project_id': 'p1', 'schema': 2}]), 'holds no pipeline object'),
        (json.dumps({'schema': 2, 'components': []}), 'names no "project_id"'),
    ],
)
def test_a_file_that_is_no_runnable_pipe_is_refused_naming_it(tmp_path, raw, words):
    """The door refuses a .pipe that could never run, as the deploy does, beside a marked pipe that passes."""
    files = {
        'pipes/ingest.pipe': json.dumps({'project_id': 'p1', 'schema': 2, 'components': []}),
        'pipes/notes.pipe': raw,
    }
    _write_app(str(tmp_path), _GOOD, files)

    note = _failed(_app_pack.verify_app_source(str(tmp_path), 'apps/clock')).get('pipes', '')

    assert 'apps/clock/pipes/notes.pipe' in note and words in note


def test_a_true_marker_is_no_number(tmp_path):
    """``schema: true`` is not the marker: the door checks for a number, and a bool is none."""
    _write_app(str(tmp_path), _GOOD, {'a.pipe': json.dumps({'project_id': 'p1', 'schema': True})})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert 'pipes' in _failed(report)


@pytest.mark.parametrize('marker', ['2', '3', '10', '2.0', '2e0', '2.0e0', '2.00', '20e-1', '0.2e1', '3.0'])
def test_a_number_with_an_integer_value_of_at_least_2_is_the_marker(tmp_path, marker):
    """The door takes a number with an integer value of at least 2: ``2.0`` is the JSON number 2.

    The text is written as a person would, since ``json.dumps`` writes the float 2.0 one way only.
    """
    _write_app(str(tmp_path), _GOOD, {'a.pipe': '{"project_id":"p","schema":' + marker + ',"components":[]}'})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok, _failed(report)


@pytest.mark.parametrize(
    'marker',
    [
        '2.5',
        '1.9',
        '1.0',
        '1',
        '0',
        '-2',
        'false',
        'NaN',
        'Infinity',
        '-Infinity',
        '1e400',
        '2' + '0' * 400,
        '"2"',
        'null',
    ],
)
def test_a_marker_that_is_no_integer_value_of_at_least_2_is_no_marker(tmp_path, marker):
    """A fraction, a number below 2, a non-finite number, a bool, a string or null is refused at the door.

    ``1e400`` reads as an infinity, and an integer too large for a double is one to the engine and
    ``JSON.parse``. This is the server's own reader and rule; the case pins the verdict the TypeScript
    verify is held to.
    """
    _write_app(str(tmp_path), _GOOD, {'a.pipe': '{"project_id":"p","schema":' + marker + '}'})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert 'apps/clock/a.pipe' in _failed(report).get('pipes', '')


def test_a_marked_pipe_holding_floats_elsewhere_passes(tmp_path):
    """Floats, NaN and infinities outside the marker do not touch the verdict."""
    pipe = '{"pipeline":{"project_id":"p","schema":2,"rate":0.5,"cap":1e3,"gap":NaN,"top":-Infinity,"note":"NaN 2.0"}}'
    _write_app(str(tmp_path), _GOOD, {'a.pipe': pipe})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok, _failed(report)


def test_a_pipe_nested_too_deeply_to_decode_is_refused(tmp_path):
    """A .pipe the JSON decoder gives up on could never run, as at the door, and verify still reports.

    The decoder raises RecursionError, which is neither OSError nor ValueError, so it must be caught
    by name for ``verify_app_source`` to return a report instead of raising.
    """
    depth = 100000
    _write_app(str(tmp_path), _GOOD, {'deep.pipe': '[' * depth + ']' * depth})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert 'apps/clock/deep.pipe' in _failed(report).get('pipes', '')


def test_a_selection_over_the_size_cap_is_refused_without_reading_its_pipes(tmp_path, monkeypatch):
    """Over a cap the size alone refuses: no .pipe is opened, however large it is.

    The pipe scan loads each file whole, so reading them first would load the oversized
    ``big.pipe`` here for a verify that refuses it on its size anyway.
    """
    folder = _write_app(str(tmp_path), _GOOD, {'small.pipe': json.dumps({'project_id': 'p1'})})
    with open(os.path.join(folder, 'big.pipe'), 'wb') as f:
        # Only the size is read: truncate sets it without writing the bytes
        f.truncate(100 * 1024 * 1024 + 1)
    opened = []
    real_open = open

    def recording_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr('builtins.open', recording_open)

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    monkeypatch.undo()
    assert [name for name in opened if name.endswith('.pipe')] == []
    assert '100 MB' in _failed(report).get('pack', '')
    # The pack check says why the app is refused; the pipes were not judged
    assert 'pipes' not in _failed(report)


def test_an_unmarked_pipe_within_the_caps_is_still_refused_beside_the_pack_check(tmp_path):
    """Within the caps the pipes are judged as before, and the pack check still passes after it."""
    _write_app(str(tmp_path), _GOOD, {'small.pipe': json.dumps({'project_id': 'p1'})})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert [check.id for check in report.checks][-2:] == ['pipes', 'pack']
    assert list(_failed(report)) == ['pipes']


def test_more_files_than_the_door_takes_is_not_ready(tmp_path):
    """The door refuses a zip of more than 2000 entries."""
    _write_app(str(tmp_path), _GOOD, {f'assets/f{i}.txt': 'x' for i in range(2000)})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok is False
    assert '2000' in _failed(report).get('pack', '')


def test_a_pack_of_more_files_than_the_door_takes_is_refused_before_upload(tmp_path):
    """The pack itself refuses what the door would, with the words verify uses, so a deploy never uploads it."""
    _write_app(str(tmp_path), _GOOD, {f'assets/f{i}.txt': 'x' for i in range(2000)})
    verify_note = _failed(_app_pack.verify_app_source(str(tmp_path), 'apps/clock')).get('pack', '')

    with pytest.raises(ValueError) as refusal:
        _app_pack.pack_app_source(str(tmp_path), 'apps/clock')

    assert str(refusal.value) == verify_note


def test_more_bytes_than_the_door_unpacks_is_not_ready(tmp_path):
    """The door refuses a zip that unpacks past 100 MB, so verify measures the source against that cap."""
    folder = _write_app(str(tmp_path), _GOOD)
    with open(os.path.join(folder, 'big.bin'), 'wb') as f:
        # Only the size is read: truncate sets it without writing the bytes
        f.truncate(100 * 1024 * 1024 + 1)

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert report.ok is False
    assert '100 MB' in _failed(report).get('pack', '')


@pytest.mark.skipif(os.name == 'nt', reason="Windows file names cannot hold ':'")
def test_a_file_name_holding_a_colon_is_not_ready(tmp_path):
    """The door refuses an entry name holding ``:``."""
    _write_app(str(tmp_path), _GOOD, {'assets/a:b.txt': 'x'})

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')

    assert 'apps/clock/assets/a:b.txt' in _failed(report).get('pack', '')
