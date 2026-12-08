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
import zipfile
from pathlib import Path

import pytest

from rocketride import _app_pack, _app_scaffold
from rocketride.deploy import DeployApi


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


# The .npmrc content check (R469): the server's deploy door and the TS packer are tested on the same contents

_NPMRC_WITH_TOKEN = (
    '//registry.npmjs.org/:_authToken=npm_secret\n',
    '@acme:registry=https://npm.acme.dev/\n//npm.acme.dev/:_authToken=npm_secret\n',
    '_auth = dXNlcjpwYXNz\n',
    'registry=https://r.example/\n//r.example/:username=dev\n//r.example/:_password=c2VjcmV0\n',
    '; an old token, commented out\n; //registry.npmjs.org/:_authToken=npm_old\n',
    'registry=https://r.example/\r\n//r.example/:_AUTHTOKEN=npm_secret\r\n',
)

_NPMRC_WITHOUT_TOKEN = (
    'registry=https://registry.npmjs.org/\n',
    '@acme:registry=https://npm.acme.dev/\nalways-auth=true\nsave-exact=true\n',
    'strict-ssl=false\nemail=dev@acme.dev\n',
    '',
)


def _npmrc_refusal(path):
    """The refusal the packer and the server's deploy door both word for a token-bearing .npmrc (R469)."""
    return (
        f'{path} holds a registry credential (_authToken, _auth or _password): uploads never include one. '
        'Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.'
    )


def _write_npmrc(folder, content):
    """Write an .npmrc into the app folder, byte for byte (no newline translation)."""
    with open(os.path.join(folder, '.npmrc'), 'wb') as f:
        f.write(content.encode('utf-8'))


@pytest.mark.parametrize('content', _NPMRC_WITH_TOKEN)
def test_npmrc_holds_token_finds_a_credential_on_any_line(content):
    """``_authToken``, ``_auth`` or ``_password``, bare or registry-scoped, any case, commented or not."""
    assert _app_pack.npmrc_holds_token(content.encode('utf-8')) is True


@pytest.mark.parametrize('content', _NPMRC_WITHOUT_TOKEN)
def test_npmrc_holds_token_passes_plain_registry_config(content):
    """An .npmrc with registry settings and no credential key is legitimate config."""
    assert _app_pack.npmrc_holds_token(content.encode('utf-8')) is False


@pytest.mark.parametrize(
    ('content', 'expected'),
    [
        ('//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n', False),
        ('_authToken = \t${NPM_TOKEN} \r\n', False),
        ('//registry.npmjs.org/:_authToken=${NPM_TOKEN}x\n', True),
        ('_authToken=$NPM_TOKEN\n', True),
    ],
)
def test_npmrc_holds_token_passes_a_value_that_is_only_an_environment_reference(content, expected):
    """``${NPM_TOKEN}`` alone, scoped or bare, holds no secret; anything more or other is a credential."""
    assert _app_pack.npmrc_holds_token(content.encode('utf-8')) is expected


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


@pytest.mark.parametrize('content', _NPMRC_WITH_TOKEN)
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


@pytest.mark.parametrize('content', _NPMRC_WITHOUT_TOKEN)
def test_pack_carries_an_npmrc_without_a_credential(tmp_path, content):
    """A token-free .npmrc packs like any source file, and verify raises no env-files check."""
    folder = _write_app(str(tmp_path), {'id': 'clock', 'name': 'Clock'})
    _write_npmrc(folder, content)

    packed = _app_pack.pack_app_source(str(tmp_path), 'apps/clock')

    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        assert 'apps/clock/.npmrc' in archive.namelist()
    assert not any(c.id == 'env-files' for c in _app_pack.verify_app_source(str(tmp_path), 'apps/clock').checks)
