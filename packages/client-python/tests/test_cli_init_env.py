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

"""``rocketride init`` leaves the workspace ``.env`` holding the development pair it validated.

The server is stubbed: the connection the credential step opens succeeds, and the
services request that follows fails, so each case stops right after the credential step.
``init`` saves a validated pair only into a ``.env`` with no development pair at all; a
``.env`` holding another pair, or one tracked by git, is left byte for byte.
"""

import importlib
import os
import shutil
import stat
import subprocess

import pytest

from rocketride import RocketRideClient
from rocketride.cli.commands import auth
from rocketride_common import env as env_module
from rocketride_common.env import load_dot_env

cli_main = importlib.import_module('rocketride.cli.main')

# The four connection variables init reads and writes
_PAIR_KEYS = ('ROCKETRIDE_URI', 'ROCKETRIDE_APIKEY', 'ROCKETRIDE_DEPLOY_URI', 'ROCKETRIDE_DEPLOY_APIKEY')

URI = 'http://rr.example:5565'
KEY = 'rr_test_key'


class _StubClient:
    """A connected client whose services request fails, ending init after its credential step."""

    async def get_services(self):
        """Fail the provisioning half: these cases are about the credential half only."""
        raise RuntimeError('no services in this test')

    async def disconnect(self):
        """Nothing to close."""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A bare folder as the working directory, with no connection variable in the environment."""
    monkeypatch.chdir(tmp_path)
    for key in _PAIR_KEYS:
        # setenv first so teardown restores the variable's original state, whatever init sets
        monkeypatch.setenv(key, 'placeholder')
        monkeypatch.delenv(key)
    connected = []

    async def connect(uri, apikey='', on_event=None):
        connected.append((uri, apikey))
        return _StubClient()

    monkeypatch.setattr(auth, 'connect_client', connect)
    return tmp_path


def _args(*argv):
    """
    Parse ``rocketride init <argv>`` with the CLI's own parser.

    The parser takes its ``--uri``/``--apikey`` defaults from the environment as
    it stands when it is built, so a case sets its environment first.

    Args:
        *argv: The arguments after ``init``.

    Returns:
        The namespace main.py hands ``run_init``.
    """
    return cli_main.setup_parser().parse_args(['init', *argv])


def _env_lines(folder):
    """The workspace .env as lines, or [] when init wrote none."""
    path = folder / '.env'
    return path.read_text(encoding='utf-8').splitlines() if path.exists() else []


def _git(folder, *argv):
    """Run git in ``folder``; the case is skipped when git is not on PATH."""
    if shutil.which('git') is None:
        pytest.skip('git is not on PATH')
    subprocess.run(['git', *argv], cwd=folder, check=True, capture_output=True)


async def test_init_saves_the_pair_it_was_given_on_the_command_line(workspace):
    """``init --uri --apikey`` in a bare folder leaves a .env the next command can connect with."""
    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    lines = _env_lines(workspace)
    assert f'ROCKETRIDE_URI={URI}' in lines
    assert f'ROCKETRIDE_APIKEY={KEY}' in lines
    # Only the development pair: init never writes the deployment pair for a pair it reuses
    assert not any(line.startswith('ROCKETRIDE_DEPLOY_') for line in lines)


async def test_init_leaves_a_different_pair_in_the_env_as_it_is(workspace, monkeypatch, capsys):
    """A valid key exported in the shell wins for this run, but never replaces the pair ``.env`` holds."""
    original = (
        f'ROCKETRIDE_URI={URI}\nROCKETRIDE_APIKEY=rr_file_key\n'
        f'ROCKETRIDE_DEPLOY_URI={URI}\nROCKETRIDE_DEPLOY_APIKEY=rr_deploy_key\n'
    )
    (workspace / '.env').write_text(original, encoding='utf-8')
    # The shell's key, then the .env loaded under it, as main() does before parsing
    monkeypatch.setenv('ROCKETRIDE_APIKEY', KEY)
    load_dot_env(str(workspace))

    await auth.run_init(_args())

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    printed = capsys.readouterr().out
    assert 'rocketride login' in printed
    assert 'Saved' not in printed


async def test_init_reads_a_repeated_key_as_the_loader_does(workspace, monkeypatch, capsys):
    """The first assignment of a key is the one every command loads, so the pair it makes is already saved."""
    original = f'ROCKETRIDE_URI={URI}\nROCKETRIDE_APIKEY={KEY}\nROCKETRIDE_APIKEY=rr_later_key\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    load_dot_env(str(workspace))

    await auth.run_init(_args())

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'Saved' not in capsys.readouterr().out


async def test_init_fills_a_pair_left_blank_in_the_env(workspace):
    """A blank ``ROCKETRIDE_URI=``/``ROCKETRIDE_APIKEY=`` is a placeholder, loaded as unset: init fills it."""
    (workspace / '.env').write_text('ROCKETRIDE_URI=\nROCKETRIDE_APIKEY=\n', encoding='utf-8')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert _env_lines(workspace) == [f'ROCKETRIDE_URI={URI}', f'ROCKETRIDE_APIKEY={KEY}']


async def test_init_writes_no_key_into_an_env_tracked_by_git(workspace, capsys):
    """A key written into a tracked ``.env`` goes out with the next commit, so it is not written."""
    original = 'OTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _git(workspace, 'init', '-q')
    _git(workspace, 'add', '.env')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'tracked by git' in capsys.readouterr().err


async def test_login_writes_no_key_into_an_env_tracked_by_git(workspace, monkeypatch, capsys):
    """``login`` saves through the same path, and refuses a tracked ``.env`` the same way."""
    original = 'OTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _git(workspace, 'init', '-q')
    _git(workspace, 'add', '.env')

    async def server_info(uri, timeout=None):
        return {'capabilities': [], 'version': 'test'}

    monkeypatch.setattr(RocketRideClient, 'get_server_info', staticmethod(server_info))
    args = cli_main.setup_parser().parse_args(['login', '--uri', URI, '--apikey', KEY])

    code = await auth.run_login(args)

    assert code != 0
    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'tracked by git' in capsys.readouterr().err


def _stub_git(monkeypatch, inside, listed):
    """
    Answer the two git questions of the tracked-.env check from the case, never from a real git.

    Args:
        monkeypatch: The case's monkeypatch fixture.
        inside: ``git rev-parse --is-inside-work-tree``: ``(exit code, stdout)``, or the exception it raises.
        listed: ``git ls-files --error-unmatch -- .env``: ``(exit code, stdout)``, or the exception it raises.
    """
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        # Anything but git runs for real; each git question gets the case's answer
        if not argv or argv[0] != 'git':
            return real_run(argv, *args, **kwargs)
        answer = inside if argv[1] == 'rev-parse' else listed
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, answer[0], stdout=answer[1], stderr='')

    monkeypatch.setattr(env_module.subprocess, 'run', run)


_TIMEOUT = subprocess.TimeoutExpired(['git'], 10)


@pytest.mark.parametrize(
    ('inside', 'listed'),
    [
        ((0, 'true\n'), (1, '')),
        (FileNotFoundError('git'), FileNotFoundError('git')),
        ((128, ''), (128, '')),
        ((0, 'false\n'), (128, '')),
    ],
    ids=['not-tracked', 'git-missing', 'not-a-repository', 'inside-the-git-folder'],
)
async def test_init_writes_the_key_when_git_says_the_env_is_untracked_or_there_is_no_repository(
    workspace, monkeypatch, inside, listed
):
    """Exit 1 from ls-files, no git, or no work tree: nothing will commit the file, so the key is written."""
    _stub_git(monkeypatch, inside, listed)

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert f'ROCKETRIDE_APIKEY={KEY}' in _env_lines(workspace)


@pytest.mark.parametrize(
    ('listed', 'said'),
    [((0, '.env\n'), 'tracked by git'), ((128, ''), 'could not ask git'), (_TIMEOUT, 'could not ask git')],
    ids=['tracked', 'other-exit-code', 'timeout'],
)
async def test_init_writes_no_key_when_git_says_tracked_or_cannot_answer(workspace, monkeypatch, capsys, listed, said):
    """Inside a work tree, any answer but exit 1 from ls-files leaves the .env as it is."""
    original = 'OTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _stub_git(monkeypatch, (0, 'true\n'), listed)

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert said in capsys.readouterr().err


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permission bits; Windows ACLs are left as they are')
async def test_a_new_env_is_readable_by_its_owner_only(workspace):
    """The ``.env`` init creates to hold a key is created owner-only (0600)."""
    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert stat.S_IMODE(os.stat(workspace / '.env').st_mode) == 0o600


async def test_init_saves_a_pair_from_the_shell_into_a_workspace_without_one(workspace, monkeypatch):
    """A pair exported in the shell, valid but in no .env, is written so the workspace stands alone."""
    monkeypatch.setenv('ROCKETRIDE_URI', URI)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', KEY)

    await auth.run_init(_args('--no-deploy'))

    lines = _env_lines(workspace)
    assert f'ROCKETRIDE_URI={URI}' in lines
    assert f'ROCKETRIDE_APIKEY={KEY}' in lines
    # --no-deploy keeps the deployment pair unwritten
    assert not any(line.startswith('ROCKETRIDE_DEPLOY_') for line in lines)


async def test_init_writes_nothing_when_the_env_already_holds_the_pair(workspace, monkeypatch):
    """The documented reuse: a working pair already in .env is used and the file is left byte for byte."""
    original = f'# mine\nROCKETRIDE_URI={URI}\nROCKETRIDE_APIKEY={KEY}\nOTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    monkeypatch.setenv('ROCKETRIDE_URI', URI)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', KEY)

    await auth.run_init(_args())

    assert (workspace / '.env').read_text(encoding='utf-8') == original


async def test_init_keeps_every_other_line_of_an_existing_env(workspace):
    """Saving the pair rewrites only its own keys: comments and unrelated variables stay."""
    (workspace / '.env').write_text('# mine\nOTHER=1\n', encoding='utf-8')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY, '--no-deploy'))

    lines = _env_lines(workspace)
    assert lines[:2] == ['# mine', 'OTHER=1']
    assert f'ROCKETRIDE_APIKEY={KEY}' in lines
