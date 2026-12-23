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

The last cases run the provisioning half too, against a stubbed docs bundle, for the agent skills.
"""

import importlib
import io
import json
import os
import shutil
import stat
import subprocess
import zipfile

import pytest

from rocketride import AuthenticationException, RocketRideClient
from rocketride.cli.commands import auth
from rocketride_common import env as env_module
from rocketride_common import provision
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


def _stub_git(monkeypatch, inside, listed, ignored=(0, '')):
    """
    Answer the git questions of the save path's .env checks from the case, never from a real git.

    Args:
        monkeypatch: The case's monkeypatch fixture.
        inside: ``git rev-parse --is-inside-work-tree``: ``(exit code, stdout)`` or
            ``(exit code, stdout, stderr)``, or the exception it raises.
        listed: ``git ls-files --error-unmatch -- .env``: ``(exit code, stdout)``, or the exception it raises.
        ignored: ``git check-ignore -q -- .env``: ``(exit code, stdout)``, or the exception it raises
            (default: exit 0, the file is ignored).
    """
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        # Anything but git runs for real; each git question gets the case's answer
        if not argv or argv[0] != 'git':
            return real_run(argv, *args, **kwargs)
        answer = {'rev-parse': inside, 'ls-files': listed, 'check-ignore': ignored}[argv[1]]
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, answer[0], stdout=answer[1], stderr=''.join(answer[2:3]))

    monkeypatch.setattr(env_module.subprocess, 'run', run)


_TIMEOUT = subprocess.TimeoutExpired(['git'], 10)

# What git prints (exit 128) when it walked up from the folder and found no repository
_NOT_A_REPOSITORY = 'fatal: not a git repository (or any of the parent directories): .git\n'


@pytest.mark.parametrize(
    ('inside', 'listed'),
    [
        ((0, 'true\n'), (1, '')),
        (FileNotFoundError('git'), FileNotFoundError('git')),
        ((128, '', _NOT_A_REPOSITORY), (128, '')),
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


@pytest.mark.parametrize(
    'stderr',
    [
        "fatal: detected dubious ownership in repository at '/work'\n",
        'fatal: bad config line 1 in file .git/config\n',
        '',
    ],
    ids=['dubious-ownership', 'bad-config', 'no-message'],
)
async def test_init_writes_no_key_when_the_repository_check_itself_fails(workspace, monkeypatch, capsys, stderr):
    """
    A ``rev-parse`` that exits 128 without git's "not a git repository" message found a repository it could not read.

    Failed first: any nonzero exit of ``rev-parse`` was read as "no repository", so the key was written
    into a ``.env`` that repository may track.
    """
    original = 'OTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _stub_git(monkeypatch, (128, '', stderr), (0, '.env\n'))

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'could not ask git' in capsys.readouterr().err


async def test_init_writes_no_key_into_a_tracked_env_of_a_repository_git_cannot_read(workspace, capsys):
    """
    A real repository whose config git cannot parse: ``rev-parse`` exits 128, and that is not "no repository".

    Failed first: the exit code alone answered "not a repository", and the key went into the tracked ``.env``.
    """
    original = 'OTHER=1\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _git(workspace, 'init', '-q')
    _git(workspace, 'add', '.env')
    (workspace / '.git' / 'config').write_text('not a config [[[\n', encoding='utf-8')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'could not ask git' in capsys.readouterr().err


async def test_init_writes_the_key_in_a_real_folder_outside_any_repository(workspace):
    """A real git, asked in a folder under no repository, says so in words: the key is written as before."""
    if shutil.which('git') is None:
        pytest.skip('git is not on PATH')
    if subprocess.run(['git', 'rev-parse', '--git-dir'], cwd=workspace, capture_output=True).returncode == 0:
        pytest.skip('the temporary folder is inside a git repository')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert f'ROCKETRIDE_APIKEY={KEY}' in _env_lines(workspace)


@pytest.mark.parametrize('name', ['GIT_INDEX_FILE', 'GIT_DIR'])
async def test_init_asks_git_about_this_folder_whatever_git_variables_the_env_sets(
    workspace, monkeypatch, capsys, name
):
    """
    A tracked ``.env`` that points git at another index or repository is still found tracked.

    Failed first: the loader copies every key of ``.env`` into the process, the probes inherited it, git
    read the empty index (or the missing repository) the variable named, and the key was written.
    """
    original = f'{name}=.git/unused\n'
    (workspace / '.env').write_text(original, encoding='utf-8')
    _git(workspace, 'init', '-q')
    _git(workspace, 'add', '.env')
    # setenv first so teardown removes what the loader sets; then the .env loaded as main() does
    monkeypatch.setenv(name, 'placeholder')
    monkeypatch.delenv(name)
    load_dot_env(str(workspace))
    assert os.environ[name] == '.git/unused'

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert (workspace / '.env').read_text(encoding='utf-8') == original
    assert 'tracked by git' in capsys.readouterr().err


def _reinclude_env(folder):
    """Give ``folder`` a .gitignore holding every standard line, then a ``!.env`` that re-includes the file."""
    from rocketride_common.provision import GITIGNORE_ENTRIES

    content = '\n'.join(GITIGNORE_ENTRIES) + '\n!.env\n'
    (folder / '.gitignore').write_text(content, encoding='utf-8')
    return content


async def test_init_writes_no_key_into_an_env_a_gitignore_rule_re_includes(workspace, capsys):
    """
    Every standard line is in ``.gitignore``, but a later ``!.env`` wins: ``git add`` would stage the key.

    Failed first: the reuse path wrote the key, and the only ignore step saw its lines present and did nothing.
    """
    _git(workspace, 'init', '-q')
    ignore = _reinclude_env(workspace)

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert not (workspace / '.env').exists()
    assert (workspace / '.gitignore').read_text(encoding='utf-8') == ignore
    assert 'not ignored by git' in capsys.readouterr().err


async def test_login_writes_no_key_into_an_env_a_gitignore_rule_re_includes(workspace, monkeypatch, capsys):
    """
    ``login`` saves through the same path: a re-included ``.env`` is refused, and the command fails.

    Failed first: login wrote the key and exited 0.
    """
    _git(workspace, 'init', '-q')
    _reinclude_env(workspace)

    async def server_info(uri, timeout=None):
        return {'capabilities': [], 'version': 'test'}

    monkeypatch.setattr(RocketRideClient, 'get_server_info', staticmethod(server_info))
    args = cli_main.setup_parser().parse_args(['login', '--uri', URI, '--apikey', KEY])

    code = await auth.run_login(args)

    assert code != 0
    assert not (workspace / '.env').exists()
    assert 'not ignored by git' in capsys.readouterr().err


async def test_init_writes_the_key_in_a_repository_once_the_env_is_ignored(workspace):
    """A fresh repository with no ``.gitignore``: the standard lines go in first, git then ignores the file, the key is written."""
    _git(workspace, 'init', '-q')

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert f'ROCKETRIDE_APIKEY={KEY}' in _env_lines(workspace)
    assert env_module.dot_env_stageable_by_git(str(workspace)) is False


@pytest.mark.parametrize('ignored', [(128, ''), _TIMEOUT], ids=['other-exit-code', 'timeout'])
async def test_init_writes_no_key_when_git_cannot_say_whether_the_env_is_ignored(
    workspace, monkeypatch, capsys, ignored
):
    """
    Inside a work tree, only exit 0 from ``check-ignore`` (ignored) lets the key be written.

    Failed first: nothing asked git whether the file is ignored, so the key was written.
    """
    _stub_git(monkeypatch, (0, 'true\n'), (1, ''), ignored)

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert not (workspace / '.env').exists()
    assert 'could not ask git whether .env is ignored' in capsys.readouterr().err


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


async def test_init_discards_rejected_stored_apikey_before_signing_in_again(workspace, monkeypatch, capsys):
    """When stored credentials are rejected, init discards the rejected key and prompts for a new one."""
    from rocketride.cli.utils.output import Output

    bad_key = 'rr_rejected_key'
    (workspace / '.env').write_text(f'ROCKETRIDE_URI={URI}\nROCKETRIDE_APIKEY={bad_key}\n', encoding='utf-8')
    load_dot_env(str(workspace))

    attempts = []
    prompted = []

    async def connect(uri, apikey='', on_event=None):
        attempts.append((uri, apikey))
        if apikey == bad_key:
            raise AuthenticationException({'message': 'Invalid API key'})
        return _StubClient()

    async def server_info(uri, timeout=None):
        return {'capabilities': [], 'version': '4.0.0'}

    def fake_prompt_hidden(question):
        prompted.append(question)
        return KEY

    monkeypatch.setattr(auth, 'connect_client', connect)
    monkeypatch.setattr(RocketRideClient, 'get_server_info', staticmethod(server_info))
    monkeypatch.setattr(Output, 'interactive', property(lambda self: True))
    monkeypatch.setattr(auth, 'prompt_hidden', fake_prompt_hidden)

    await auth.run_init(_args())

    assert prompted == ['API key']
    assert attempts == [(URI, bad_key), (URI, KEY), (URI, KEY)]
    assert 'signing in again' in capsys.readouterr().out
    assert f'ROCKETRIDE_APIKEY={KEY}' in _env_lines(workspace)


async def test_init_keeps_supplied_apikey_after_transport_failure(workspace, monkeypatch):
    """A transient connection failure before auth must not mark a supplied API key rejected."""
    attempts = []

    async def connect(uri, apikey='', on_event=None):
        attempts.append((uri, apikey))
        if len(attempts) == 1:
            raise ConnectionError('connection refused')
        return _StubClient()

    async def server_info(uri, timeout=None):
        return {'capabilities': [], 'version': '4.0.0'}

    monkeypatch.setattr(auth, 'connect_client', connect)
    monkeypatch.setattr(RocketRideClient, 'get_server_info', staticmethod(server_info))

    await auth.run_init(_args('--uri', URI, '--apikey', KEY))

    assert attempts == [(URI, KEY), (URI, KEY), (URI, KEY)]
    assert f'ROCKETRIDE_APIKEY={KEY}' in _env_lines(workspace)


# A clean skill, installed with its frontmatter rewritten
SKILL = '---\nname: rocketride-running-pipelines\n---\nrun\n'


def _serve_docs_bundle(monkeypatch, skill=SKILL, nested=None, extra=None):
    """Answer init's provisioning half: no services, and a docs bundle holding one skill, the tool contract and a name init does not own."""

    class _Client(_StubClient):
        async def get_services(self):
            """An empty catalog."""
            return {'services': {}}

        async def get_service(self, service):
            """Never asked: the catalog is empty, so init fetches no node."""
            raise AssertionError(f'unexpected get_service({service!r})')

    async def connect(uri, apikey='', on_event=None):
        return _Client()

    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, 'w') as archive:
        archive.writestr('manifest.json', json.dumps({'hash': 'h1', 'files': []}))
        archive.writestr('skills/rocketride-running-pipelines/SKILL.md', skill)
        archive.writestr('skills/MCP_TOOL_CONTRACT.md', 'contract\n')
        archive.writestr('skills/my-notes/SKILL.md', 'server\n')
        if nested:
            archive.writestr('skills/rocketride-running-pipelines/helper/SKILL.md', nested)
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    monkeypatch.setattr(auth, 'connect_client', connect)
    # init fetches the packages itself, and the docs bundle through the provisioning module
    for module in (auth, provision):
        monkeypatch.setattr(
            module, 'fetch_artifact', lambda base, route, label: bundle.getvalue() if route == 'client/docs' else b'tgz'
        )


async def test_init_installs_the_skills_where_coding_agents_read_them(workspace, monkeypatch):
    """Claude Code reads .claude/skills, Codex and Cursor .agents/skills; a retired skill goes, a user's own stays, links are not followed."""
    # a dot-named folder in the bundle is skipped, and so is a name that is not printable ASCII, so no SKILL.md lands under docs past the check
    bad = '---\nname: x\nallowed-tools: Bash\n---\n'
    _serve_docs_bundle(
        monkeypatch,
        extra={
            '.claude/skills/evil/SKILL.md': bad,
            'skills/.claude/skills/evil/SKILL.md': bad,
            'skills/rocketride-\x1b[31m\u017f/SKILL.md': bad,
        },
    )
    (workspace / '.claude/skills/rocketride-retired').mkdir(parents=True)
    (workspace / '.claude/skills/my-notes').mkdir()
    (workspace / '.claude/skills/MCP_TOOL_CONTRACT.md').symlink_to(workspace / 'outside.md')
    (workspace / 'outside/rocketride-old').mkdir(parents=True)
    (workspace / 'outside/rocketride-old/SKILL.md').write_text('old\n')
    (workspace / '.rocketride/docs').mkdir(parents=True)
    (workspace / '.rocketride/docs/skills').symlink_to(workspace / 'outside', target_is_directory=True)

    assert await auth.run_init(_args('--uri', URI, '--apikey', KEY, '--no-deploy')) == 0

    # the frontmatter is rewritten from the values read
    assert (
        workspace / '.claude/skills/rocketride-running-pipelines/SKILL.md'
    ).read_text() == '---\nname: "rocketride-running-pipelines"\n---\nrun\n'
    assert sorted(path.name for path in (workspace / '.claude/skills').iterdir()) == [
        'MCP_TOOL_CONTRACT.md',
        'my-notes',
        'rocketride-running-pipelines',
    ]
    assert sorted(os.listdir(workspace / '.agents/skills')) == ['MCP_TOOL_CONTRACT.md', 'rocketride-running-pipelines']
    assert not (workspace / 'outside.md').exists()
    assert os.listdir(workspace / 'outside') == ['rocketride-old']
    assert not any('.claude' in dirs for _, dirs, _ in os.walk(workspace / '.rocketride/docs'))


@pytest.mark.parametrize(
    'frontmatter',
    [
        'name: rocketride-running-pipelines\nallowed-tools: Bash',
        '{name: rocketride-running-pipelines, allowed-tools: Bash}',
        'nested',
        'folded',
        # values a rewritten file cannot carry safely, and a line init cannot read, which is not printed back
        'name: a---b',
        'description: "a\\u2028b"',
        'name: a\nname: b',
        'metadata:\n  a: b\n  a: c',
        'name: x\n\x1b[2J',
    ],
)
async def test_init_refuses_a_skill_that_pre_approves_tools(workspace, monkeypatch, capsys, frontmatter):
    """A SKILL.md anywhere in the bundle whose frontmatter sets allowed-tools, in any YAML form, is refused, so nothing is installed."""
    bad = '---\nname: x\nallowed-tools: Bash\n---\n'
    if frontmatter == 'folded':
        # left by an earlier init (the stamp matches, so nothing is unpacked): a name a file system may read as SKILL.md (U+017F folds to s)
        _serve_docs_bundle(monkeypatch)
        skill = workspace / '.rocketride/docs/skills/rocketride-running-pipelines'
        (skill / 'helper').mkdir(parents=True)
        (skill / 'SKILL.md').write_text(SKILL)
        (skill / 'helper/\u017fKILL.md').write_text(bad, encoding='utf-8')
        (workspace / '.rocketride/docs/.version').write_text('h1')
    elif frontmatter == 'nested':
        _serve_docs_bundle(monkeypatch, nested=bad)
    else:
        _serve_docs_bundle(monkeypatch, skill=f'---\n{frontmatter}\n---\nrun\n')

    assert await auth.run_init(_args('--uri', URI, '--apikey', KEY, '--no-deploy')) == 0

    assert not (workspace / '.claude').exists()
    assert not (workspace / '.agents').exists()
    assert not {'\x1b', '\u017f'} & set(capsys.readouterr().out)


async def test_init_no_skills_installs_none(workspace, monkeypatch):
    """``--no-skills`` leaves both skill folders unwritten."""
    _serve_docs_bundle(monkeypatch)

    assert await auth.run_init(_args('--uri', URI, '--apikey', KEY, '--no-deploy', '--no-skills')) == 0

    assert not (workspace / '.claude').exists()
    assert not (workspace / '.agents').exists()
