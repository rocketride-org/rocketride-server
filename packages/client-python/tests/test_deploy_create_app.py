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

"""deploy.create_app defaults the developer id from the account; deploy.add_app forwards the working copy's projectId without stamping it and refuses a .env file (TS twin parity)."""

import io
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from rocketride import _app_pack, _app_scaffold
from rocketride.deploy import DeployApi
from linear_time import assert_linear_time


class _FakeClient:
    """Just enough client for create_app: connection info and the cached login result."""

    def __init__(self, account_info):
        self._account_info = account_info

    def get_connection_info(self):
        return {'uri': ''}

    def get_account_info(self):
        return self._account_info


@pytest.fixture
def captured(monkeypatch):
    """Capture the keyword arguments create_app hands to the scaffold."""
    calls = {}

    def fake_create_app_workspace(workspace_root, slug, **kwargs):
        calls['kwargs'] = kwargs
        return {'appId': slug}

    monkeypatch.setattr(_app_scaffold, 'create_app_workspace', fake_create_app_workspace)
    return calls


@pytest.mark.parametrize(
    'account_info', [None, {}, {'organization': {'developerId': 'acme'}}, {'organization': {'developerId': None}}]
)
async def test_create_app_never_hands_a_developer_id_to_the_scaffold(captured, account_info):
    """The files carry the slug only; the deploying organization attaches its developer id."""
    created = await DeployApi(_FakeClient(account_info)).create_app('clock', install=False)

    assert 'developer_id' not in captured['kwargs']
    assert created['appId'] == 'clock'


async def test_create_app_accepts_and_ignores_a_typed_developer_id(captured):
    """``developer_id`` is the SDK 1.x argument: old callers still run, and nothing they type reaches the files."""
    created = await DeployApi(_FakeClient({})).create_app('clock', developer_id='acme', install=False)

    assert 'developer_id' not in captured['kwargs']
    assert created['appId'] == 'clock'


def _write_app(ws, manifest, legacy_marker=None):
    """Write a minimal app folder under ws/apps/clock."""
    folder = os.path.join(ws, 'apps', 'clock')
    os.makedirs(os.path.join(folder, 'src'))
    with open(os.path.join(folder, 'package.json'), 'w', encoding='utf-8') as f:
        json.dump({'name': 'clock', 'appManifest': manifest}, f)
    with open(os.path.join(folder, 'src', 'App.tsx'), 'w', encoding='utf-8') as f:
        f.write('export default () => null;\n')
    if legacy_marker is not None:
        with open(os.path.join(folder, 'clock.rrapp'), 'w', encoding='utf-8') as f:
            json.dump(legacy_marker, f)
    return folder


@pytest.fixture
def sent(monkeypatch):
    """Capture the metadata add_app sends instead of calling a server."""
    calls = {}

    async def fake_add(self, **kwargs):
        calls.update(kwargs)
        return {'artifact': {}}

    monkeypatch.setattr(DeployApi, 'add', fake_add)
    return calls


@pytest.mark.parametrize(
    ('manifest', 'legacy_marker', 'expected'),
    [
        ({'id': 'acme.clock', 'projectId': 'manifest-guid'}, None, 'manifest-guid'),
        ({'id': 'acme.clock'}, {'id': 'acme.clock', 'projectId': 'legacy-guid'}, 'legacy-guid'),
    ],
)
async def test_add_app_forwards_the_working_copy_project_id(sent, tmp_path, manifest, legacy_marker, expected):
    _write_app(str(tmp_path), manifest, legacy_marker)

    await DeployApi(_FakeClient({})).add_app('apps/clock', workspace_root=str(tmp_path))

    assert sent['metadata'] == {'projectId': expected, 'appRoot': 'apps/clock'}


async def test_add_app_never_stamps_a_missing_project_id(sent, tmp_path):
    folder = _write_app(str(tmp_path), {'id': 'acme.clock'})
    with open(os.path.join(folder, 'package.json'), encoding='utf-8') as f:
        before = f.read()

    await DeployApi(_FakeClient({})).add_app('apps/clock', workspace_root=str(tmp_path))

    assert sent['metadata'] == {'appRoot': 'apps/clock'}
    with open(os.path.join(folder, 'package.json'), encoding='utf-8') as f:
        assert f.read() == before


async def test_add_app_caller_project_id_wins(sent, tmp_path):
    _write_app(str(tmp_path), {'id': 'acme.clock', 'projectId': 'manifest-guid'})

    await DeployApi(_FakeClient({})).add_app(
        'apps/clock', workspace_root=str(tmp_path), metadata={'projectId': 'caller-guid'}
    )

    assert sent['metadata']['projectId'] == 'caller-guid'


# The .env refusal (R456): the TS twin's isEnvFile / packAppSource cases, mirrored


def _env_refusal(path):
    """The refusal the packer and the server's deploy door both word."""
    return (
        f'{path} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections; public build-time settings do not come from .env files; '
        "put them in the app's own source (a config module)."
    )


@pytest.mark.parametrize(
    'path',
    [
        '.env',
        '.env.local',
        '.env.production',
        '.ENV',
        '.env ',
        '.env.',
        'prod.env',
        '.flaskenv',
        '.envrc',
        '.env-production',
        '.env_local',
        '.env~',
        'apps/clock/.env.local',
        'apps\\clock\\.env',
        'cfg/.env/x',
        'cfg/.env/.env.example',
        # The credentials files beside them (R469): exact names, any case, trailing dots/spaces trimmed
        'apps/clock/.Dev.Vars ',
        '.netrc.',
    ],
)
def test_is_env_file_names_every_spelling_of_a_env_file(path):
    assert _app_pack.is_env_file(path) is True


@pytest.mark.parametrize(
    'path',
    [
        # A token-free .npmrc is legitimate registry config, not refused by name (R469)
        '.npmrc',
        '.env.example',
        '.env.sample',
        '.ENV.TEMPLATE',
        'apps/clock/.env.example',
        '.environment',
        '.envoy.yaml',
        'environment.ts',
        'src/env.ts',
        '',
    ],
)
def test_is_env_file_allows_the_templates_and_lookalikes(path):
    assert _app_pack.is_env_file(path) is False


# The one table every env-file predicate is tested against (the TS packer, the agent's predicate and the
# server's deploy door too), so the copies cannot drift: NTFS stream suffixes and 8.3 short names (R464)
_ENV_FILE_CASES = json.loads(
    (Path(__file__).resolve().parents[3] / 'testdata' / 'contracts' / 'env_file_cases.json').read_text(encoding='utf-8')
)['cases']


def test_the_shared_env_file_table_is_read():
    """The table loads and is not trimmed to nothing."""
    assert len(_ENV_FILE_CASES) > 50


@pytest.mark.parametrize('case', _ENV_FILE_CASES, ids=lambda case: repr(case['path']))
def test_is_env_file_answers_the_shared_table(case):
    """is_env_file and is_credentials_file give the table's answer for every path (R464)."""
    assert _app_pack.is_env_file(case['path']) is case['refused']
    assert _app_pack.is_credentials_file(case['path']) is case['credentials']


@pytest.mark.parametrize('path', ['apps/clock/.Dev.Vars ', '.netrc.', '.netrc'])
def test_a_credentials_file_is_refused_as_what_it_is(path):
    """``.dev.vars`` and ``.netrc`` are refused by name, but the refusal never calls them .env files (R469)."""
    assert _app_pack.env_file_refusal(path) == (
        f'{path} is a credentials file: uploads never include it. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections.'
    )
    assert _app_pack.env_file_refusal('.env.local') == _env_refusal('.env.local')


@pytest.mark.parametrize('name', ['.env', '.env.local', '.env.production', 'prod.env', '.flaskenv', 'cfg/.env/x'])
async def test_add_app_refuses_a_env_file_before_anything_is_sent(sent, tmp_path, name):
    """The pack refuses naming the file, add never runs, and verify reports the same refusal."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    target = os.path.join(folder, *name.split('/'))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write('OPENAI_API_KEY=sk-secret\n')

    with pytest.raises(ValueError) as refused:
        await DeployApi(_FakeClient({})).add_app('apps/clock', workspace_root=str(tmp_path))

    assert str(refused.value) == _env_refusal(f'apps/clock/{name}')
    assert sent == {}
    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    assert report.ok is False
    assert any(c.id == 'env-files' and not c.ok and c.note == _env_refusal(f'apps/clock/{name}') for c in report.checks)


def test_pack_refuses_a_env_file_an_include_entry_carries(tmp_path):
    """An env file pulled in by an ``appManifest.include`` entry is refused like one under the app root."""
    _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', 'include': ['shared']})
    os.makedirs(os.path.join(str(tmp_path), 'shared'))
    with open(os.path.join(str(tmp_path), 'shared', '.ENV'), 'w', encoding='utf-8') as f:
        f.write('SECRET=1\n')

    with pytest.raises(ValueError) as refused:
        _app_pack.pack_app_source(str(tmp_path), 'apps/clock')

    assert str(refused.value) == _env_refusal('shared/.ENV')
    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    assert any(c.id == 'env-files' and not c.ok and c.note == _env_refusal('shared/.ENV') for c in report.checks)


def test_pack_carries_the_template_and_a_gitignored_env_stays_out(tmp_path):
    """A .env file the .gitignore drops never reaches the pack, so nothing is refused; .env.example packs."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    with open(os.path.join(str(tmp_path), '.gitignore'), 'w', encoding='utf-8') as f:
        f.write('.env\n.env.*\n!.env.example\n')
    for name, content in (('.env.local', 'OPENAI_API_KEY=sk-secret'), ('.env.example', 'OPENAI_API_KEY=')):
        with open(os.path.join(folder, name), 'w', encoding='utf-8') as f:
            f.write(content)

    packed = _app_pack.pack_app_source(str(tmp_path), 'apps/clock')

    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        names = archive.namelist()
    assert 'apps/clock/.env.example' in names
    assert 'apps/clock/.env.local' not in names


# The one table of .npmrc contents every copy of the content check is tested against (the TS packer and the
# server's deploy door too), so the copies cannot drift: quoted keys, Unicode whitespace, array keys, comments,
# environment references
_NPMRC_CASES = json.loads(
    (Path(__file__).resolve().parents[3] / 'testdata' / 'contracts' / 'npmrc_content_cases.json').read_text(
        encoding='utf-8'
    )
)['cases']

# The table's contents that hold a credential, and those that do not
_NPMRC_WITH_TOKEN = [case['content'] for case in _NPMRC_CASES if case['refused']]
_NPMRC_WITHOUT_TOKEN = [case['content'] for case in _NPMRC_CASES if not case['refused']]


def _npmrc_refusal(path):
    """The refusal the packer and the server's deploy door both word for a token-bearing .npmrc."""
    return (
        f'{path} holds a registry credential (_authToken, _auth or _password): uploads never include one. '
        'Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.'
    )


def _write_npmrc(folder, content):
    """Write an .npmrc into the app folder, byte for byte (no newline translation)."""
    with open(os.path.join(folder, '.npmrc'), 'wb') as f:
        f.write(content.encode('utf-8'))


def test_the_shared_npmrc_table_is_read():
    """The table loads, holds both answers, and is not trimmed to nothing."""
    assert len(_NPMRC_CASES) > 40
    assert _NPMRC_WITH_TOKEN and _NPMRC_WITHOUT_TOKEN


@pytest.mark.parametrize('case', _NPMRC_CASES, ids=lambda case: repr(case['content']))
def test_npmrc_holds_token_answers_the_shared_table(case):
    """npmrc_holds_token gives the table's answer for every content, read as npm's ini parser reads it."""
    assert _app_pack.npmrc_holds_token(case['content'].encode('utf-8')) is case['refused']


@pytest.mark.parametrize(
    ('make', 'holds'),
    [(lambda size: b';' * size, False), (lambda size: b'x;' * (size // 2) + b'_authToken=npm_old', True)],
    ids=['markers only', 'a credential behind them'],
)
@pytest.mark.full
def test_npmrc_holds_token_reads_a_4_mb_line_of_comment_markers_in_linear_time(make, holds):
    """Text behind any number of comment markers is read in one pass (linear_time.py); a 4 MB line gets its answer."""
    assert_linear_time(_app_pack.npmrc_holds_token, make(25_000), make(100_000))
    assert _app_pack.npmrc_holds_token(make(4_000_000)) is holds


@pytest.mark.parametrize(
    ('path', 'expected'),
    [
        ('.npmrc', True),
        ('apps/clock/.NPMRC. ', True),
        ('NPMRC~1', True),
        ('npmrc', False),
        ('.npmrc.bak', False),
        ('NPMRC~1.TXT', False),
    ],
)
def test_is_npmrc_file_reads_the_name_as_the_env_rule_does(path, expected):
    """Any case, trailing dots and spaces dropped, and the 8.3 short name."""
    assert _app_pack.is_npmrc_file(path) is expected


@pytest.mark.parametrize('content', _NPMRC_WITH_TOKEN, ids=repr)
async def test_add_app_refuses_an_npmrc_holding_a_registry_credential(sent, tmp_path, content):
    """The pack refuses naming the .npmrc, add never runs, and verify reports the same refusal."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    _write_npmrc(folder, content)

    with pytest.raises(ValueError) as refused:
        await DeployApi(_FakeClient({})).add_app('apps/clock', workspace_root=str(tmp_path))

    assert str(refused.value) == _npmrc_refusal('apps/clock/.npmrc')
    assert sent == {}
    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    assert report.ok is False
    assert any(
        c.id == 'env-files' and not c.ok and c.note == _npmrc_refusal('apps/clock/.npmrc') for c in report.checks
    )


@pytest.mark.parametrize('content', _NPMRC_WITHOUT_TOKEN, ids=repr)
def test_pack_carries_an_npmrc_without_a_credential(tmp_path, content):
    """A token-free .npmrc packs like any source file, and verify raises no env-files check."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    _write_npmrc(folder, content)

    packed = _app_pack.pack_app_source(str(tmp_path), 'apps/clock')

    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        assert 'apps/clock/.npmrc' in archive.namelist()
    assert not any(c.id == 'env-files' for c in _app_pack.verify_app_source(str(tmp_path), 'apps/clock').checks)


# ---------------------------------------------------------------------------
# Containment: nothing outside the workspace is packed, however it is reached
# ---------------------------------------------------------------------------


_SECRET = 'ssh-rsa AAAA-not-yours'


def _secret_outside(tmp_path):
    """A file next to the workspace, standing in for anything the workspace must not carry."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    secret = outside / 'id_rsa'
    secret.write_text(_SECRET, encoding='utf-8')
    return outside, secret


def _link(target, where):
    """Point where at target, by whatever means this process is allowed to use.

    A directory SYMLINK needs SeCreateSymbolicLinkPrivilege on Windows, which a test process
    usually does not hold -- the first version of these tests asked for one and skipped, so they
    reported success while reading nothing. A JUNCTION needs no privilege, and it is the better
    subject anyway: os.path.islink() answers **False** for one, so the walk's own
    is-this-a-link check never saw a junction at all, while realpath resolves straight
    through it. It is exactly the reparse point a containment check has to be asked of rather
    than inferred.

    Branching on the PLATFORM first, and not on whether ``cmd`` happened to work: the first version
    ran ``cmd /c mklink`` before looking at ``os.name``, and on Linux and macOS there is no ``cmd``
    at all, so ``subprocess.run`` raised FileNotFoundError out of the helper and the three cases
    using it ERRORED rather than reaching the os.symlink path written for them.
    """
    target, where = str(target), str(where)
    is_dir = os.path.isdir(target)
    if is_dir and os.name == 'nt':
        made = subprocess.run(['cmd', '/c', 'mklink', '/J', where, target], capture_output=True, text=True, check=False)
        if made.returncode == 0:
            return
        pytest.skip(f'a junction could not be made: {made.stderr.strip() or made.stdout.strip()}')
    try:
        os.symlink(target, where, target_is_directory=is_dir)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip(f'a {"directory" if is_dir else "file"} symlink is not available to this process')


def _zip_bytes(packed):
    """Every byte the archive carries, so a secret can be looked for rather than inferred."""
    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        return b''.join(archive.read(name) for name in archive.namelist()), archive.namelist()


def test_an_include_entry_that_leads_outside_the_workspace_is_refused(tmp_path):
    """A plain relative include entry may still be a link to anywhere, and was followed.

    The entry's TEXT was held to a workspace-relative path with no ``..`` and no drive letter,
    which says nothing about where it leads. ``data`` as a link to another directory passed that
    check, existed, and was walked from there -- so the pack carried files from outside the
    workspace and verify reported the app ready to deploy.
    """
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    _, secret = _secret_outside(tmp_path)
    _write_app(str(workspace), {'id': 'clock', 'name': 'Clock', 'include': ['data']})
    _link(secret.parent, workspace / 'data')

    with pytest.raises(ValueError, match='leads outside the workspace'):
        _app_pack.pack_app_source(str(workspace), 'apps/clock')

    report = _app_pack.verify_app_source(str(workspace), 'apps/clock')
    assert report.ok is False, 'verify called an app ready to deploy whose include leaves the workspace'


def test_a_file_inside_the_app_that_symlinks_outside_is_not_packed(tmp_path):
    """Its bytes are not in the archive -- asserted on the archive, not on a file list."""
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    _, secret = _secret_outside(tmp_path)
    folder = _write_app(str(workspace), {'id': 'clock', 'name': 'Clock'})
    # A single file, so this one needs a real symlink and skips without the privilege; the
    # directory case below runs everywhere and covers the same escape.
    _link(secret, Path(folder) / 'src' / 'key.txt')

    packed = _app_pack.pack_app_source(str(workspace), 'apps/clock')
    carried, names = _zip_bytes(packed)

    assert _SECRET.encode() not in carried, f'the archive carries a file from outside: {names}'

    # The control: the same assertion, on an archive that really does carry those bytes. Without
    # it this test would pass for any reason at all -- including a byte search that cannot search.
    (Path(folder) / 'src' / 'carried.txt').write_text(_SECRET, encoding='utf-8')
    control, _ = _zip_bytes(_app_pack.pack_app_source(str(workspace), 'apps/clock'))
    assert _SECRET.encode() in control, 'the byte search finds nothing even when the bytes are there'


def test_a_directory_link_inside_the_app_carries_nothing_from_outside(tmp_path):
    """The same for a whole directory reached through a link, not only a single file."""
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    outside, _ = _secret_outside(tmp_path)
    folder = _write_app(str(workspace), {'id': 'clock', 'name': 'Clock'})
    _link(outside, Path(folder) / 'src' / 'shared')

    packed = _app_pack.pack_app_source(str(workspace), 'apps/clock')
    carried, names = _zip_bytes(packed)

    assert _SECRET.encode() not in carried, f'the archive carries a directory from outside: {names}'

    # The control, as above: the same search, on an archive that does carry the bytes
    (Path(folder) / 'src' / 'carried.txt').write_text(_SECRET, encoding='utf-8')
    control, _ = _zip_bytes(_app_pack.pack_app_source(str(workspace), 'apps/clock'))
    assert _SECRET.encode() in control, 'the byte search finds nothing even when the bytes are there'


def test_pack_and_verify_say_which_paths_were_left_out(tmp_path):
    """Not packing them is right; not SAYING so is what bites.

    On Windows an app with a junction to a shared folder used to pack it, and now ships without
    it while verify still reports ready -- so the first sign is a server build failing on files
    nobody mentioned. The pack still succeeds: this is a report, not a refusal.
    """
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    outside, _ = _secret_outside(tmp_path)
    folder = _write_app(str(workspace), {'id': 'clock', 'name': 'Clock'})
    _link(outside, Path(folder) / 'src' / 'shared')

    progress: list = []
    packed = _app_pack.pack_app_source(str(workspace), 'apps/clock', on_progress=progress.append)

    assert packed.file_count > 0, 'the pack should still succeed -- leaving a path out is not a refusal'
    assert 'left out "apps/clock/src/shared" - it resolves outside the workspace' in progress

    report = _app_pack.verify_app_source(str(workspace), 'apps/clock')
    note = next((c for c in report.checks if c.id == 'left-out'), None)
    assert note is not None, 'verify said nothing about the path it left out'
    assert 'apps/clock/src/shared' in note.note
    assert report.ok is True, 'a path left out is a warning, not a failure'

    # The control: an app with nothing left out gets no such line and no such check
    plain = tmp_path / 'plain'
    plain.mkdir()
    _write_app(str(plain), {'id': 'clock', 'name': 'Clock'})
    quiet: list = []
    _app_pack.pack_app_source(str(plain), 'apps/clock', on_progress=quiet.append)
    assert [line for line in quiet if line.startswith('left out')] == []
    # The --verbose lines are TypeScript's, em dash included
    assert quiet[-1].startswith('pack complete — '), quiet[-1]
    assert (
        next((c for c in _app_pack.verify_app_source(str(plain), 'apps/clock').checks if c.id == 'left-out'), None)
        is None
    )


def test_a_path_left_out_is_named_once_even_when_two_roots_reach_it(tmp_path):
    """An include under the app folder makes two roots whose walks both meet the same link.

    Each walk skips it, so without deduplication the one path is announced twice and verify counts
    two. A report that invents a second problem misleads as surely as one that hides the first.
    """
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    outside, _ = _secret_outside(tmp_path)
    folder = _write_app(str(workspace), {'id': 'clock', 'name': 'Clock', 'include': ['apps/clock/src']})
    _link(outside, Path(folder) / 'src' / 'shared')

    progress: list = []
    _app_pack.pack_app_source(str(workspace), 'apps/clock', on_progress=progress.append)

    assert [line for line in progress if line.startswith('left out')] == [
        'left out "apps/clock/src/shared" - it resolves outside the workspace'
    ]
    note = next(
        (c for c in _app_pack.verify_app_source(str(workspace), 'apps/clock').checks if c.id == 'left-out'), None
    )
    assert note is not None
    assert '1 path(s) left out' in note.note


def test_an_app_folder_that_is_itself_a_link_out_of_the_workspace_is_refused(tmp_path):
    """The one escape the walk's own link handling cannot see: the link IS the root it starts at.

    That handling resolves links it meets WHILE walking, so it is never asked about the folder the
    walk begins in -- every byte under it was packed, and verify called the app ready to deploy.
    This is why containment is asked of each named root and not only of what a walk runs into.

    Refused by name rather than skipped: skipping the root packs nothing, and the caller then
    reads 'Nothing to pack ... is the folder empty or fully ignored?', which sends them looking
    for an ignore rule. The TypeScript client refuses it with the same words.
    """
    workspace = tmp_path / 'ws'
    (workspace / 'apps').mkdir(parents=True)
    outside, _ = _secret_outside(tmp_path)

    # The app's own files live outside; only the name `apps/clock` is inside the workspace
    real_app = Path(outside) / 'clock'
    (real_app / 'src').mkdir(parents=True)
    (real_app / 'package.json').write_text(
        json.dumps({'name': 'x', 'appManifest': {'id': 'clock', 'name': 'Clock'}}), encoding='utf-8'
    )
    (real_app / 'clock.rrapp').write_text('{}\n', encoding='utf-8')
    (real_app / 'src' / 'id_rsa').write_text(_SECRET, encoding='utf-8')
    _link(real_app, workspace / 'apps' / 'clock')

    with pytest.raises(ValueError, match='leads outside the workspace'):
        _app_pack.pack_app_source(str(workspace), 'apps/clock')

    # And verify must not call it ready to deploy -- 'verify said ready' was the defect
    assert _app_pack.verify_app_source(str(workspace), 'apps/clock').ok is False

    # The control: a refusal packs nothing, and so does a pack that has stopped working. Without
    # this the case would pass for a pack that raised for any reason at all. In a workspace of its
    # own, because `apps/clock` in this one is the link under test.
    plain = tmp_path / 'plain'
    plain.mkdir()
    folder = _write_app(str(plain), {'id': 'clock', 'name': 'Clock'})
    (Path(folder) / 'src' / 'id_rsa').write_text(_SECRET, encoding='utf-8')
    control, _ = _zip_bytes(_app_pack.pack_app_source(str(plain), 'apps/clock'))
    assert _SECRET.encode() in control, 'the byte search finds nothing even when the bytes are there'


# ---------------------------------------------------------------------------
# A DECLARED ICON OR README IS A FILE INSIDE THE APP FOLDER
# ---------------------------------------------------------------------------


def _asset_check(ws, key, declared):
    """Verify an app whose manifest declares that path, and return the icon or readme check."""
    _write_app(ws, {'id': 'clock', 'name': 'Clock', key: declared})
    report = _app_pack.verify_app_source(ws, 'apps/clock')
    return next(c for c in report.checks if c.id == key)


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_outside_the_app_folder_is_refused(key, tmp_path):
    """A real file, one step up: it exists, and the pack leaves it behind.

    Existence was the whole test, so this passed and the app was published without the asset its
    manifest promises -- the one failure a verify is there to prevent.
    """
    os.makedirs(os.path.join(str(tmp_path), 'apps'), exist_ok=True)
    with open(os.path.join(str(tmp_path), 'apps', 'outside.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    check = _asset_check(str(tmp_path), key, '../outside.png')

    assert check.ok is False, 'an asset outside the app folder passed'
    # Refused one step earlier than it used to be, and so with a sharper reason: the `..` is
    # refused as the SERVER refuses it, before the path is resolved, rather than by the
    # containment check afterwards. The refusal itself is what this case is for, and is unchanged
    assert check.note == (
        f'{key} "../outside.png" has a ".." segment, which the server refuses, so the asset would be dropped'
    )


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_absolute_asset_path_is_refused(key, tmp_path):
    """``os.path.join`` discards the folder when the second part is absolute.

    So the check asked about a file on the developer's machine that has nothing to do with this
    app, and passed wherever that file happened to exist -- on their machine, never on anyone
    else's, and never in the pack.
    """
    elsewhere = os.path.join(str(tmp_path), 'elsewhere.png')
    with open(elsewhere, 'w', encoding='utf-8') as f:
        f.write('x')

    check = _asset_check(str(tmp_path), key, elsewhere)

    assert check.ok is False, 'an absolute path outside the app folder passed'
    # Also refused before resolution now: the server refuses an absolute declaration wherever it
    # points, so pointing outside the folder is no longer the part that matters
    assert 'is an absolute path' in check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_a_folder_is_not_an_asset(key, tmp_path):
    """A folder exists. It is not a file, and nothing can read it as one."""
    check = _asset_check(str(tmp_path), key, 'src')

    assert check.ok is False, 'a folder passed as an asset'
    assert check.note == f'{key} "src" is a folder, not a file'


@pytest.mark.parametrize('declared', ['icon.png', './icon.png', 'assets/icon.png'])
def test_a_file_inside_the_app_folder_passes(declared, tmp_path):
    """The control: the three refusals above must not have narrowed what an asset may be.

    A leading ``./`` and a path through a subfolder are both ordinary ways to write one.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', 'icon': declared})
    target = os.path.join(folder, *declared.removeprefix('./').split('/'))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == 'icon')

    assert check.ok is True, check.note
    assert check.note == f'icon "{declared}" exists'


def test_a_missing_asset_still_says_it_is_missing(tmp_path):
    """The message this check already gave is the one it still gives."""
    check = _asset_check(str(tmp_path), 'icon', 'icon.png')

    assert check.ok is False
    assert check.note == 'icon "icon.png" does not exist in the app folder'


# ---------------------------------------------------------------------------
# A declaration the server will not carry is refused here, where it can be fixed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_whose_traversal_collapses_onto_a_real_file_is_refused(key, tmp_path):
    """``missing/../icon.png``, with ``icon.png`` really there.

    Lexical resolution collapses the ``..`` away, so the resolved path is a file that does exist
    inside the app folder and the check passed. What travels in the pack is the declaration as the
    manifest wrote it, and the server refuses that for its ``..`` segment and SKIPS the asset
    without a word -- so verification said publishable and the app published without its icon.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: 'missing/../icon.png'})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'a declaration the server drops passed verification'
    assert check.note == (
        f'{key} "missing/../icon.png" has a ".." segment, which the server refuses, so the asset would be dropped'
    )


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_absolute_asset_path_inside_the_app_folder_is_refused(key, tmp_path):
    """An absolute path that really does point at the app's own file.

    The absolute case that was already refused pointed OUTSIDE, where resolution left the folder.
    This one resolves to itself, so it passed every test that came after resolution -- and the
    server refuses an absolute declaration whatever it points at.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    asset = os.path.join(folder, 'icon.png')
    with open(asset, 'w', encoding='utf-8') as f:
        f.write('x')

    # The manifest is rewritten in place, because the declaration has to BE that real file's
    # absolute path and the folder must exist before there is a path to declare
    with open(os.path.join(folder, 'package.json'), 'w', encoding='utf-8') as f:
        json.dump({'name': 'clock', 'appManifest': {'id': 'clock', 'name': 'Clock', key: asset}}, f)

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'an absolute declaration pointing inside the app folder passed'
    assert 'is an absolute path' in check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_path_the_server_cannot_spell_is_refused(key, tmp_path):
    """A character outside the server's set, on a file that exists.

    The server's asset rule is a character set as well as a shape, so a name it cannot spell is
    skipped there exactly as a traversal is. Refusing it here is the same rule in the same place.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: 'icon#1.png'})
    with open(os.path.join(folder, 'icon#1.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'a name the server refuses passed verification'
    assert 'uses a character the server refuses' in check.note


@pytest.mark.parametrize('declared', ['icon.png', './icon.png', 'assets/icon.png'])
def test_an_ordinary_asset_path_still_passes(declared, tmp_path):
    """The control: the shapes a manifest legitimately uses are untouched by the rules above."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', 'icon': declared})
    target = os.path.join(folder, *declared.removeprefix('./').split('/'))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == 'icon')

    assert check.ok is True, check.note


# ---------------------------------------------------------------------------
# Verify tests the name the SERVER will look for
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_declared_with_surrounding_spaces_is_judged_as_the_server_reads_it(key, tmp_path):
    """`` icon.png`` with a file of exactly that name: it exists here and is dropped there.

    The server strips the declaration before it looks anything up (``_safe_asset_rel``), so the file
    it reads is ``icon.png``. Verify resolved the manifest's own text, found the oddly named file and
    said the app was publishable; the asset was then skipped at publish without a word.

    A LEADING space, deliberately: Windows drops a TRAILING one when the file is created, so
    ``icon.png `` becomes ``icon.png`` on disk and ``isfile`` then answers True for both spellings --
    the scenario cannot be built that way, and a case written on it fails for the filesystem rather
    than for the behaviour. A leading space survives as a distinct name.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: ' icon.png'})
    # The file the manifest literally names, and NOT the one the server will read
    with open(os.path.join(folder, ' icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'a declaration the server reads differently passed verification'
    assert 'the server reads the path as "icon.png"' in check.note, check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_declared_with_spaces_passes_when_the_stripped_name_is_the_file(key, tmp_path):
    """And the other way round: the spaces are the typo, the file is the real one.

    The server reads ``icon.png`` and finds it, so verify must agree rather than refuse on the
    manifest's whitespace. This is the case that makes the change a correction and not just a
    stricter rule.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: ' icon.png '})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is True, check.note


@pytest.mark.parametrize('declared', ['./icon.png', 'assets/./icon.png'])
def test_the_segments_the_server_drops_are_dropped_here_too(declared, tmp_path):
    """A ``.`` segment carries nothing, and the server joins only the segments that do."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', 'icon': declared})
    target = os.path.join(folder, *[p for p in declared.split('/') if p not in ('', '.')])
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == 'icon')

    assert check.ok is True, check.note


# ---------------------------------------------------------------------------
# A declared asset is one of the files the pack will carry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_an_ignore_rule_excludes_from_the_pack_is_refused(key, tmp_path):
    """The icon exists, is inside the folder, is spelled as the server reads it -- and is not packed.

    Existence inside the app folder is not the same question as "the pack selects it". The pack
    applies the baseline excludes and the workspace's .gitignore files, so a declared asset can pass
    every rule the asset check knows and still never reach the zip. Verify said the app was ready
    and the asset was dropped at publish without a word, which is the failure these checks exist to
    prevent.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: 'icon.png'})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')
    with open(os.path.join(folder, '.gitignore'), 'w', encoding='utf-8') as f:
        f.write('icon.png\n')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'an asset the pack leaves out passed verification'
    assert 'exists but the pack leaves it out' in check.note, check.note
    assert 'apps/clock/icon.png' in check.note, check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_under_a_baseline_exclude_is_refused(key, tmp_path):
    """``dist/`` is a hard floor in the packer, so this asset is unpackable by the pack's own rules.

    No ``!`` line can re-include it, which makes this the case a developer cannot talk their way out
    of -- and the one most worth naming before the deploy rather than after.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: 'dist/icon.png'})
    os.makedirs(os.path.join(folder, 'dist'), exist_ok=True)
    with open(os.path.join(folder, 'dist', 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'an asset under a baseline exclude passed verification'
    assert 'exists but the pack leaves it out' in check.note, check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_include_entry_with_a_doubled_slash_names_the_clean_path(key, tmp_path):
    """``apps//clock/dist/icon.png`` names the same file as ``apps/clock/dist/icon.png``.

    The validator accepted the doubled slash, and the explicit-file branch of the selection used the
    entry's own TEXT as the zip name -- so the zip carried ``apps//clock/dist/icon.png`` while the
    asset check compared the clean path and reported the icon missing from an app that deploys
    correctly (the deploy extracts the entry to the canonical path). Read as the clean path, both
    halves agree: the zip name is canonical and the comparison matches.
    """
    folder = _write_app(
        str(tmp_path),
        {
            'id': 'clock',
            'name': 'Clock',
            key: 'dist/icon.png',
            'include': ['apps//clock/dist/icon.png'],
        },
    )
    os.makedirs(os.path.join(folder, 'dist'), exist_ok=True)
    with open(os.path.join(folder, 'dist', 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    packed = _app_pack.pack_app_source(str(tmp_path), 'apps/clock')
    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        names = archive.namelist()
    assert 'apps/clock/dist/icon.png' in names, names
    assert not any('//' in name for name in names), names

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)
    assert check.ok is True, check.note


def test_an_include_entry_that_is_only_slashes_or_absolute_is_still_refused(tmp_path):
    """Dropping the empty segments must not turn an unusable entry into a usable one.

    ``//`` holds no segment at all and ``/apps/clock`` is an absolute path: the first is refused as
    empty, the second as absolute, which is why the segments are dropped AFTER those two checks and
    not before them.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', 'include': ['//']})
    with pytest.raises(ValueError, match='empty entry'):
        _app_pack.read_include_entries(folder, str(tmp_path))

    other = tmp_path / 'other'
    other.mkdir()
    folder = _write_app(str(other), {'id': 'clock', 'name': 'Clock', 'include': ['/apps/clock']})
    with pytest.raises(ValueError, match='plain workspace-relative path'):
        _app_pack.read_include_entries(folder, str(other))


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_an_include_entry_brings_into_the_pack_passes(key, tmp_path):
    """An ignored folder that an include entry NAMES is packed, so an asset inside it is not left out.

    A named pack root wins over a rule that would exclude it, so the pack carries
    ``apps/clock/assets/icon.png`` even though the app folder's own walk drops it. Asking the app
    folder's root alone called such an asset omitted and failed a verify that should pass -- the
    selection the asset is judged against has to be the one the pack will really make.
    """
    folder = _write_app(
        str(tmp_path),
        {'id': 'clock', 'name': 'Clock', key: 'assets/icon.png', 'include': ['apps/clock/assets']},
    )
    os.makedirs(os.path.join(folder, 'assets'), exist_ok=True)
    with open(os.path.join(folder, 'assets', 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')
    with open(os.path.join(folder, '.gitignore'), 'w', encoding='utf-8') as f:
        f.write('assets/\n')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is True, check.note
    assert check.note == f'{key} "assets/icon.png" exists', check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_a_broken_include_entry_leaves_the_asset_check_silent_about_selection(key, tmp_path):
    """A selection that cannot run says NOTHING about the asset, and the include check carries the failure.

    The guard on the line above: reading the include entries can throw (a typo, an entry outside the
    workspace), and the asset check must not turn that into "the pack leaves your icon out", which
    names the wrong file and the wrong problem.
    """
    folder = _write_app(
        str(tmp_path),
        {'id': 'clock', 'name': 'Clock', key: 'icon.png', 'include': ['apps/clock/nope']},
    )
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    asset = next(c for c in report.checks if c.id == key)
    include = next(c for c in report.checks if c.id == 'include')

    assert asset.ok is True, asset.note
    assert 'leaves it out' not in asset.note, asset.note
    assert include.ok is False, include.note
    assert 'does not exist in the workspace' in include.note, include.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_the_pack_carries_still_passes(key, tmp_path):
    """The control: the same app and declaration with no ignore rule, and the note is unchanged.

    Without it a selection test can pass by refusing everything.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: 'icon.png'})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is True, check.note
    assert check.note == f'{key} "icon.png" exists'


# ---------------------------------------------------------------------------
# A declared asset is stripped the way the server strips it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_carrying_a_byte_order_mark_is_refused(key, tmp_path):
    """U+FEFF is NOT whitespace to python, so the server keeps it and its character rule refuses it.

    This client agrees with the server already, by using ``str.strip()`` as ``_safe_asset_rel``
    does; the case is here as the pin for the pair, because the TypeScript client's ``trim()``
    removes the BOM and so used to verify ``icon.png`` and pass an asset the server skips. Both
    cases in this pair are green here before and after that fix -- the divergence is that SDK's.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: '\ufefficon.png'})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is False, 'a byte-order mark the server refuses passed verification'
    assert 'uses a character the server refuses' in check.note, check.note


@pytest.mark.parametrize('key', ['icon', 'readme'])
def test_an_asset_carrying_a_file_separator_is_accepted(key, tmp_path):
    r"""And the other way: U+001C IS whitespace to python, so the server strips it and reads the file.

    JavaScript's ``\s`` does not carry U+001C, so the TypeScript client used to refuse a
    declaration the server carries without complaint. Refusing what the server accepts is the same
    class of defect as accepting what it refuses, so the pair is pinned in both directions.
    """
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock', key: '\x1cicon.png'})
    with open(os.path.join(folder, 'icon.png'), 'w', encoding='utf-8') as f:
        f.write('x')

    report = _app_pack.verify_app_source(str(tmp_path), 'apps/clock')
    check = next(c for c in report.checks if c.id == key)

    assert check.ok is True, check.note
    assert check.note == f'{key} "\x1cicon.png" exists'
