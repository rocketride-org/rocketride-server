"""
Every ``[FAIL]`` and ``[install-failed]`` row also goes to the file CI makes its warnings from.

The builder puts a prefix before each line the checker prints, so CI cannot
find the rows in its log. The checker writes them, one per line, to the file
``CHECK_EXTERNALS_ROWS_FILE`` names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from contract_checks import cli
from contract_checks.trees import Tree


@pytest.fixture
def rows_file(tmp_path, monkeypatch):
    """A rows file CI names, not there yet."""
    path = tmp_path / 'rows.txt'
    monkeypatch.setenv(cli.ROWS_FILE_ENV, str(path))
    return path


def test_only_failures_go_to_the_rows_file(rows_file, capsys):
    """Each failed row goes there as it is printed; an OK or SKIP row does not."""
    for status in ('ok', 'fail', 'skip', 'fail'):
        cli._emit('t/node/pkg', 'pkg', status, 'message', True)

    row = '[FAIL] t/node/pkg: pkg: message\n'
    assert rows_file.read_text(encoding='utf-8') == row * 2
    assert capsys.readouterr().out.count(row) == 2


def test_without_the_variable_rows_are_only_printed(tmp_path, monkeypatch, capsys):
    """A local run writes no file."""
    monkeypatch.delenv(cli.ROWS_FILE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)

    cli._emit('t/node/pkg', '', 'fail', 'message', False)

    assert capsys.readouterr().out == '[FAIL] t/node/pkg: message\n'
    assert list(tmp_path.iterdir()) == []


def test_a_rows_file_that_cannot_be_written_does_not_stop_the_run(tmp_path, monkeypatch, capsys):
    """The file is only for the report: without it the rows are still printed, and the run goes on."""
    path = tmp_path / 'missing' / 'rows.txt'
    monkeypatch.setenv(cli.ROWS_FILE_ENV, str(path))

    for _ in range(2):
        cli._emit('t/node/pkg', '', 'fail', 'message', False)

    printed = capsys.readouterr()
    assert printed.out == '[FAIL] t/node/pkg: message\n' * 2
    assert printed.err.count('cannot write') == 1
    assert str(path) in printed.err


def test_a_row_with_line_breaks_is_one_line(rows_file, capsys):
    """No part of a third-party text can start a line, which GitHub could read as a workflow command."""
    cli._emit('t/node\n::notice::x/pkg', '', 'fail', 'first\r\nsecond', False)

    row = '[FAIL] t/node\\n::notice::x/pkg: first\\nsecond\n'
    assert capsys.readouterr().out == row
    assert rows_file.read_text(encoding='utf-8') == row


def test_an_install_failure_goes_to_the_rows_file_of_a_run_that_exits_0(rows_file, tmp_path, monkeypatch, capsys):
    """The run passes, so the builder prints no tail of its output: the file is the only place CI finds the row."""
    component = tmp_path / 'tree' / 'node'
    component.mkdir(parents=True)
    (component / 'node.py').write_text('', encoding='utf-8')
    requirements = component / 'requirements.txt'
    requirements.write_text('pkg\n', encoding='utf-8')
    monkeypatch.setattr(cli, 'SCANNED_TREES', [Tree(name='t', root=tmp_path / 'tree', internal_packages=frozenset())])
    monkeypatch.setattr(cli, 'ensure_constraints', lambda *args: None)

    def no_wheel(path, shared=True):
        raise RuntimeError('no wheel\nfor this platform')

    monkeypatch.setattr(cli, 'depends', no_wheel)

    assert cli.main([]) == 0

    row = f'[install-failed] {requirements.resolve()}: RuntimeError: no wheel\\nfor this platform\n'
    assert capsys.readouterr().err == row
    assert rows_file.read_text(encoding='utf-8') == row


def test_a_process_of_its_own_adds_its_rows_to_the_same_file(rows_file, tmp_path, monkeypatch):
    """The process a run starts for one file inherits the variable, and keeps the rows already there."""
    entry = tmp_path / 'entry.py'
    entry.write_text(
        'import sys\n'
        f'sys.path.insert(0, {str(Path(cli.__file__).resolve().parents[1])!r})\n'
        'from contract_checks import cli\n'
        "cli._emit('t/own/pkg', '', 'fail', 'from the process', False)\n",
        encoding='utf-8',
    )
    monkeypatch.setattr(cli, '_ENTRY_SCRIPT', entry)
    cli._emit('t/node/pkg', '', 'fail', 'from the run', False)

    cli._check_in_own_process(tmp_path / 'requirements.txt', [])

    rows = rows_file.read_text(encoding='utf-8').splitlines()
    assert rows[:2] == ['[FAIL] t/node/pkg: from the run', '[FAIL] t/own/pkg: from the process']
    # The stand-in wrote no counts: the run's own row about that comes after
    assert len(rows) == 3 and rows[2].endswith('without counts')
