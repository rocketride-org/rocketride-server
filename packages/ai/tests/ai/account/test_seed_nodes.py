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

"""End-to-end: the OSS boot seed of the seeded nodes over a REAL file store.

Each "boot" is a fresh Store singleton and a fresh Account. The seed tree
holds one folder with two definitions and one folder with one, as a build
writes them under ``seed/nodes`` with ``seed/nodes.json`` beside them.
"""

import asyncio
import contextlib
import glob
import io
import json
import os
import sys
import time
import types

import pytest

# ai.common first: importing it resolves the server's requirements (json5 among them), which node_deploy imports
from ai.common import node_packages
from ai.common.node_summary import declaration_of
from ai.account import node_deploy, seed_nodes
from ai.account.oss import Account
from ai.account.store import Store

MAIL = 'rocketride.tool_mail'
CAL = 'rocketride.tool_cal'
ECHO = 'rocketride.echo'

# The definitions the seed tree holds, as parsed
MAIL_DEFINITION = {
    'title': 'Mail',
    'protocol': 'tool_mail://',
    'icon': 'mail.svg',
    'classType': ['tool'],
    'lanes': {},
    'properties': [],
}
CAL_DEFINITION = {'title': 'Calendar', 'protocol': 'tool_cal://', 'icon': 'cal.svg', 'properties': []}
# Echo declares the form of a credential type of its own
ECHO_DEFINITION = {
    'title': 'Echo',
    'protocol': 'echo://',
    'properties': [],
    'propertyDefinitions': {'echo.apikey': {'type': 'string', 'title': 'Key', 'secret': True}},
    'credentials': {'type': 'seedecho', 'label': 'Echo key', 'properties': ['echo.apikey']},
}

# Who flips a binding in these tests
ADMIN = {'userId': 'u1', 'display': 'u1', 'email': ''}


def _entry(node_id, module, services, name, version='1.0.0', icon=''):
    return {
        'id': node_id,
        'moduleId': module,
        'services': services,
        'publisher': '',
        'name': name,
        'description': f'{name} node.',
        'version': version,
        'readme': f'/nodes/{node_id}/README.md',
        'icon': f'/nodes/{node_id}/{icon}' if icon else '',
        'categories': ['tool'],
        'mode': 'free',
    }


def _manifest():
    return [
        _entry(CAL, 'tool_suite', 'services.cal.json', 'Calendar', icon='cal.svg'),
        _entry(MAIL, 'tool_suite', 'services.mail.json', 'Mail', icon='mail.svg'),
        _entry(ECHO, 'echo', 'services.json', 'Echo'),
    ]


@pytest.fixture
def env(tmp_path, monkeypatch):
    store_dir = tmp_path / 'store'
    store_dir.mkdir()
    seed = tmp_path / 'seed'

    def write(rel, text):
        path = seed / 'nodes' / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    # A definition carries comments, as every services.json does
    write(
        'tool_suite/services.mail.json',
        '{\n\t// the mail tool\n\t"title": "Mail", "protocol": "tool_mail://", "icon": "mail.svg",\n'
        '\t"classType": ["tool"], "lanes": {}, "properties": []\n}',
    )
    write('tool_suite/services.cal.json', json.dumps(CAL_DEFINITION))
    write('tool_suite/mail.svg', '<svg id="mail"/>')
    write('tool_suite/cal.svg', '<svg id="cal"/>')
    write('tool_suite/README.md', '# Suite\n')
    write('tool_suite/IGlobal.py', 'class IGlobal: pass\n')
    write('tool_suite/mail/IInstance.py', 'class IInstance: pass\n')
    write('tool_suite/requirements.txt', 'requests\n')
    write('echo/services.json', json.dumps(ECHO_DEFINITION))
    write('echo/IGlobal.py', 'class IGlobal: pass\n')
    (seed / 'nodes.json').write_text(json.dumps({'nodes': _manifest()}))

    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{store_dir}')
    monkeypatch.setattr(seed_nodes, 'seed_root', lambda: str(seed))
    yield store_dir, seed
    Store.reset()


class _Tee(io.StringIO):
    """Keeps what is written to it and passes it on, so a test's own capsys still sees it."""

    def __init__(self, passthrough):
        super().__init__()
        self._passthrough = passthrough

    def write(self, text):
        self._passthrough.write(text)
        return super().write(text)


def _boot(*, may_fail=False):
    """
    One server start: new store singleton, new account, the real boot seed of the nodes.

    The boot seeds under real wall-clock leases: a runner stalled past the 60 s lease (CI once took ~100 s for
    one test) loses them all and every node fails its seed. No boot here is about leases, so each gets one no
    stall outlasts, and a boot that still failed a node says so here unless the test means it to (``may_fail``).
    """
    Store.reset()
    account = Account.__new__(Account)
    account._deployments_backend = None
    ttl = seed_nodes._SEED_LOCK_TTL
    seed_nodes._SEED_LOCK_TTL = 3600.0
    err = _Tee(sys.stderr)
    try:
        with contextlib.redirect_stderr(err):
            asyncio.run(account._seed_nodes())
    finally:
        seed_nodes._SEED_LOCK_TTL = ttl
    if not may_fail:
        assert 'seed FAILED' not in err.getvalue()
    return account


def _expire_seed_locks(store_dir):
    """Age out the seed locks a stopped start left behind, as a dead process's lease runs out, for the next start to reclaim."""
    for path in glob.glob(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments', '.seed-*.lock')):
        with open(path, encoding='utf-8') as handle:
            lock = json.load(handle)
        lock['expiresAt'] = 0
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(lock, handle)


def _project_dir(store_dir, node_id):
    return os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments', node_id)


def _meta(store_dir, node_id):
    with open(os.path.join(_project_dir(store_dir, node_id), 'meta.json'), 'rb') as handle:
        raw = handle.read()
    return raw, json.loads(raw)


def _content_dir(store_dir, node_id, version):
    """The folder a version's files are stored in: beside its registry JSON, without the extension."""
    found = glob.glob(os.path.join(_project_dir(store_dir, node_id), f'v{version:06d}-*.json'))
    assert len(found) == 1, found
    return found[0][: -len('.json')]


def _tree(root):
    return sorted(
        os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, '/')
        for dirpath, _dirs, names in os.walk(root)
        for name in names
    )


def test_a_first_start_seeds_every_entry_with_a_public_binding(env):
    store_dir, _seed = env

    _boot()

    for node_id in (MAIL, CAL, ECHO):
        _raw, meta = _meta(store_dir, node_id)
        assert [v['version'] for v in meta['versions']] == [1]
        assert meta['versions'][0]['kind'] == 'node'
        assert meta['versions'][0]['state'] == 'ready'
        assert meta['publishes']['@public']['version'] == 1


def test_a_version_stores_the_package_and_only_the_served_files(env):
    store_dir, _seed = env

    _boot()

    content = _content_dir(store_dir, MAIL, 1)
    # The definition the entry names, the readme, the icons and the requirement file; no code, and not the
    # other definition
    assert _tree(os.path.join(content, 'dist')) == [
        'README.md',
        'cal.svg',
        'mail.svg',
        'requirements.txt',
        'services.mail.json',
    ]
    assert os.path.isfile(os.path.join(content, node_deploy.PACKAGE_FILE))
    assert _tree(os.path.join(_content_dir(store_dir, ECHO, 1), 'dist')) == ['services.json']


def test_a_version_stores_its_requirement_and_override_files_apart_from_the_package_unchanged(env):
    """Every requirement*.txt and overrides.txt of the folder, at any depth, is in dist/ byte for byte."""
    store_dir, seed = env
    node = seed / 'nodes' / 'tool_suite'
    # Bytes a text read would change: CRLF line ends, a BOM, and a character outside ASCII
    files = {
        'requirements.txt': b'requests>=2\r\nhttpx  # caf\xc3\xa9\r\n',
        'overrides.txt': b'\xef\xbb\xbfnumpy<2\n',
        'mail/requirements-extra.txt': b'imapclient\n',
    }
    for rel, data in files.items():
        (node / rel).write_bytes(data)
    # Not requirement files, whatever they hold: a name that only looks like one
    (node / 'my-requirements.txt').write_bytes(b'not-a-requirement-file\n')
    (node / 'overrides.txt.bak').write_bytes(b'old\n')

    _boot()

    for node_id in (MAIL, CAL):
        dist = os.path.join(_content_dir(store_dir, node_id, 1), 'dist')
        for rel, data in files.items():
            with open(os.path.join(dist, rel), 'rb') as handle:
                assert handle.read() == data, (node_id, rel)
        assert not os.path.exists(os.path.join(dist, 'my-requirements.txt'))
        assert not os.path.exists(os.path.join(dist, 'overrides.txt.bak'))
    # A node with none stores none
    assert _tree(os.path.join(_content_dir(store_dir, ECHO, 1), 'dist')) == ['services.json']


def test_the_package_unpacks_into_a_nodes_folder_under_the_recorded_digest(env, tmp_path):
    store_dir, seed = env
    account = _boot()

    rows = asyncio.run(account.deployments_versions('local', MAIL))
    node = rows[0]['metadata']['node']
    assert node['nodeId'] == MAIL
    assert node['module'] == 'tool_suite'
    assert node['definition'] == 'services.mail.json'
    # The row holds the node's summary, as the engine expanded the definition (its comment gone), with its icon;
    # the definition itself stays in the version's dist/ files
    summary = node['summary']
    assert (summary['title'], summary['protocol'], summary['classType']) == ('Mail', 'tool_mail://', ['tool'])
    assert summary['iconSvg'] == '<svg id="mail"/>' and isinstance(summary['capabilities'], int)
    assert 'properties' not in summary and 'icon' not in summary
    assert 'services' not in node and 'icons' not in node
    # Mail declares no credential form
    assert 'declaration' not in node and 'credentials' not in summary

    # What a run is handed for the node: the stored package, read as the rail reads it
    resolved = {**node, 'orgId': 'local', 'artifactPath': rows[0]['artifactPath']}
    package = asyncio.run(node_deploy.read_package(resolved))
    nodes_dir = str(tmp_path / 'run' / 'nodes')
    folder = node_packages.unpack(node['module'], package, node['sha256'], nodes_dir)

    assert node_packages.digest_of(folder) == node['sha256']
    # The folder as the build seeded it, plus the package's marker and the digest the unpack records
    extras = (node_packages.DIGEST_FILE, seed_nodes.MARKER_FILE)
    assert [name for name in _tree(folder) if name not in extras] == _tree(str(seed / 'nodes' / 'tool_suite'))
    with open(os.path.join(folder, seed_nodes.MARKER_FILE), encoding='utf-8') as handle:
        assert handle.read() == '{"name":"tool_suite"}'


def test_two_definitions_of_one_folder_carry_the_same_package_digest(env):
    store_dir, _seed = env
    account = _boot()

    mail = asyncio.run(account.deployments_versions('local', MAIL))[0]['metadata']['node']
    cal = asyncio.run(account.deployments_versions('local', CAL))[0]['metadata']['node']

    assert mail['sha256'] == cal['sha256']
    assert mail['module'] == cal['module'] == 'tool_suite'


def test_unchanged_restarts_write_nothing_and_a_changed_folder_marches_only_its_own_entries(env):
    store_dir, seed = env

    _boot()
    before = {node_id: _meta(store_dir, node_id)[0] for node_id in (MAIL, CAL, ECHO)}

    # Two more unchanged starts: every registry file is byte-identical
    for _ in range(2):
        time.sleep(0.05)
        _boot()
        assert {node_id: _meta(store_dir, node_id)[0] for node_id in (MAIL, CAL, ECHO)} == before

    # One file of the shared folder changes: both of its entries gain a version, the other node does not
    (seed / 'nodes' / 'tool_suite' / 'IGlobal.py').write_text('class IGlobal:\n    changed = True\n')
    _boot()

    for node_id in (MAIL, CAL):
        _raw, meta = _meta(store_dir, node_id)
        assert [v['version'] for v in meta['versions']] == [1, 2]
        assert meta['publishes']['@public']['version'] == 2
    assert _meta(store_dir, ECHO)[0] == before[ECHO]

    # And a start after it is a no-op again
    after = {node_id: _meta(store_dir, node_id)[0] for node_id in (MAIL, CAL, ECHO)}
    _boot()
    assert {node_id: _meta(store_dir, node_id)[0] for node_id in (MAIL, CAL, ECHO)} == after


def test_a_changed_entry_marches_that_entry_alone(env):
    store_dir, seed = env
    _boot()

    entries = _manifest()
    entries[1]['version'] = '1.1.0'  # Mail
    (seed / 'nodes.json').write_text(json.dumps({'nodes': entries}))
    _boot()

    assert [v['version'] for v in _meta(store_dir, MAIL)[1]['versions']] == [1, 2]
    assert [v['version'] for v in _meta(store_dir, CAL)[1]['versions']] == [1]
    assert [v['version'] for v in _meta(store_dir, ECHO)[1]['versions']] == [1]


def test_a_missing_public_binding_is_restored_without_a_new_version(env):
    store_dir, _seed = env
    account = _boot()

    asyncio.run(
        account.publish_set_state(
            'local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE, 'removed', {'userId': 'u1', 'display': 'u1', 'email': ''}
        )
    )
    assert asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE)) is None

    account = _boot()

    assert [v['version'] for v in _meta(store_dir, ECHO)[1]['versions']] == [1]
    assert asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE))['version'] == 1


def test_a_binding_left_on_an_older_seed_version_is_moved_to_the_current_one_without_a_new_version(env, monkeypatch):
    store_dir, seed = env
    account = _boot()
    # An admin disabled the node; the state must survive the move
    asyncio.run(account.publish_set_state('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE, 'disabled', ADMIN))
    (seed / 'nodes' / 'echo' / 'IGlobal.py').write_text('class IGlobal:\n    changed = True\n')

    async def refused(self, *args, **kwargs):
        raise OSError('the binding write failed')

    # The start that mints v2 fails to move the binding: v2 is complete, v1 stays bound
    with monkeypatch.context() as patched:
        patched.setattr(Account, 'publish_set', refused)
        _boot(may_fail=True)
    _raw, meta = _meta(store_dir, ECHO)
    assert [v['version'] for v in meta['versions']] == [1, 2]
    assert meta['publishes']['@public']['version'] == 1

    account = _boot()

    assert [v['version'] for v in _meta(store_dir, ECHO)[1]['versions']] == [1, 2]
    bound = asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE))
    assert (bound['version'], bound['state']) == (2, 'disabled')


def test_a_binding_disabled_while_its_new_version_is_minted_stays_disabled(env, monkeypatch):
    store_dir, seed = env
    _boot()
    (seed / 'nodes' / 'echo' / 'IGlobal.py').write_text('class IGlobal:\n    changed = True\n')
    mint = seed_nodes.seed_node

    async def minted_while_an_admin_disables(account, org_id, entry, *args):
        registered = await mint(account, org_id, entry, *args)
        if entry['id'] == ECHO:
            await account.publish_set_state(org_id, 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE, 'disabled', ADMIN)
        return registered

    monkeypatch.setattr(seed_nodes, 'seed_node', minted_while_an_admin_disables)
    account = _boot()

    # The binding moves to the new version in the state it has when it is written, not the one read before the mint
    bound = asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE))
    assert (bound['version'], bound['state']) == (2, 'disabled')


def test_a_node_whose_svg_icon_is_not_utf8_text_is_seeded_without_an_icon(env):
    store_dir, seed = env
    (seed / 'nodes' / 'echo' / 'services.json').write_text(json.dumps({**ECHO_DEFINITION, 'icon': 'echo.svg'}))
    (seed / 'nodes' / 'echo' / 'echo.svg').write_bytes(b'<svg>\xff\xfe</svg>')

    account = _boot()

    # The node is on the rail, bound, and its summary carries no icon
    bound = asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE))
    assert bound is not None and bound['version'] == 1
    assert 'iconSvg' not in bound['node']['summary']


def test_a_start_stopped_before_a_versions_files_are_stored_never_binds_that_version(env, monkeypatch):
    store_dir, _seed = env

    class Stopped(BaseException):
        """The process ending: no handler of the seed runs."""

    async def stopped(*args, **kwargs):
        raise Stopped()

    # The first start registers the first entry's version and stops before its package is written
    with monkeypatch.context() as patched:
        patched.setattr(seed_nodes, '_write_version_files', stopped)
        with pytest.raises(Stopped):
            _boot()
    assert [v['version'] for v in _meta(store_dir, CAL)[1]['versions']] == [1]
    # The stop can leave a node's seed lock held; _boot()'s long lease would outlast the next start's wait
    _expire_seed_locks(store_dir)

    account = _boot()

    # The version the next start binds is one whose package a run can download
    bound = asyncio.run(account.publish_get('local', 'node', CAL, seed_nodes.PUBLIC_AUDIENCE))
    assert os.path.isfile(os.path.join(_content_dir(store_dir, CAL, bound['version']), node_deploy.PACKAGE_FILE))


def test_an_entry_whose_folder_is_missing_is_left_out_and_the_rest_are_seeded(env):
    store_dir, seed = env
    entries = _manifest() + [_entry('rocketride.ghost', 'ghost', 'services.json', 'Ghost')]
    (seed / 'nodes.json').write_text(json.dumps({'nodes': entries}))

    _boot()

    assert not os.path.exists(_project_dir(store_dir, 'rocketride.ghost'))
    assert [v['version'] for v in _meta(store_dir, ECHO)[1]['versions']] == [1]


def test_a_build_without_a_manifest_seeds_nothing(env, monkeypatch):
    store_dir, seed = env
    os.remove(seed / 'nodes.json')
    warnings = []
    monkeypatch.setattr(seed_nodes, 'warning', warnings.append)

    _boot()

    assert not os.path.exists(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments'))
    assert any('nodes.json' in msg and 'not found' in msg for msg in warnings)


@pytest.mark.parametrize(
    ('raw_text', 'expected_hint'),
    [
        ('{', 'Expecting'),
        ('[]', 'malformed'),
        ('{"nodes": {}}', 'malformed'),
    ],
)
def test_a_truncated_or_malformed_manifest_logs_warning_and_returns_error(env, monkeypatch, raw_text, expected_hint):
    """A truncated or malformed seed/nodes.json emits a warning visible at default log level."""
    from ai.account.seed_apps import SYSTEM_ACTOR

    store_dir, seed = env
    (seed / 'nodes.json').write_text(raw_text, encoding='utf-8')
    warnings = []
    monkeypatch.setattr(seed_nodes, 'warning', warnings.append)

    Store.reset()
    account = Account.__new__(Account)
    account._deployments_backend = None
    summary = asyncio.run(account.seed_nodes_from_manifest('local', SYSTEM_ACTOR))

    assert summary.get('error')
    assert summary['seeded'] == 0
    assert not os.path.exists(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments'))
    assert any('nodes.json' in msg and expected_hint in msg and summary['error'] in msg for msg in warnings), warnings


# =============================================================================
# THE ROW'S SUMMARY AND DECLARATION — what the list and the credential types read
# =============================================================================


def test_a_node_that_declares_a_credential_form_records_its_declaration_and_its_summary_names_the_type(env):
    account = _boot()

    node = asyncio.run(account.deployments_versions('local', ECHO))[0]['metadata']['node']

    assert node['declaration'] == declaration_of(ECHO_DEFINITION)
    assert node['summary']['credentials'] == {'type': 'seedecho', 'label': 'Echo key'}
    # A node whose key is its connection lists no secret setting of its own
    assert 'secrets' not in node['summary'] and 'iconSvg' not in node['summary']


def test_a_summary_is_carried_with_its_svg_icon():
    entry = {'moduleId': 'echo', 'services': 'services.json'}
    files = {
        'services.json': b'{\n  // the echo node\n  "protocol": "echo://", "icon": "echo.svg", "properties": []\n}',
        # An icon file may start with a byte-order mark; the text carried has none
        'echo.svg': '﻿<svg id="e"/>'.encode('utf-8'),
        'IGlobal.py': b'class IGlobal: pass\n',
    }

    record = seed_nodes.node_summary_of(entry, files)

    assert record['summary']['protocol'] == 'echo://' and record['summary']['iconSvg'] == '<svg id="e"/>'
    assert 'declaration' not in record


@pytest.mark.parametrize('icon', [None, 'echo.png', 'missing.svg'], ids=['none', 'not-svg', 'not-in-folder'])
def test_a_summary_whose_icon_is_no_svg_of_the_folder_is_carried_without_one(icon):
    definition = {'protocol': 'echo://', 'properties': [], **({'icon': icon} if icon else {})}
    files = {'services.json': json.dumps(definition).encode('utf-8'), 'echo.png': b'\x89PNG'}

    record = seed_nodes.node_summary_of({'moduleId': 'echo', 'services': 'services.json'}, files)

    assert record['summary']['protocol'] == 'echo://' and 'iconSvg' not in record['summary']


@pytest.mark.parametrize(
    ('files', 'refusal'),
    [({'IGlobal.py': b''}, 'is not in the node folder'), ({'services.json': b'["echo"]'}, 'is not a JSON object')],
    ids=['missing', 'not-an-object'],
)
def test_a_definition_that_cannot_be_summarized_is_refused(files, refusal):
    with pytest.raises(ValueError, match=refusal):
        seed_nodes.node_summary_of({'moduleId': 'echo', 'services': 'services.json'}, files)


def test_a_definition_the_engine_refuses_fails_that_nodes_seed_and_the_rest_are_seeded(env):
    store_dir, seed = env
    # The old node format: no "properties"; the engine refuses it, naming why
    (seed / 'nodes' / 'echo' / 'services.json').write_text('{"title": "Echo", "protocol": "echo://", "shape": []}')

    _boot(may_fail=True)

    assert not os.path.exists(_project_dir(store_dir, ECHO))
    for node_id in (MAIL, CAL):
        assert [v['version'] for v in _meta(store_dir, node_id)[1]['versions']] == [1]


def _echo_with(block):
    """Echo with a root mode setting, its credentials block given the members of ``block``."""
    definition = json.loads(json.dumps(ECHO_DEFINITION))
    definition['propertyDefinitions']['echo.authMode'] = {
        'type': 'string',
        'title': 'Sign in with',
        'default': 'key',
        'enum': [['key', 'A key'], ['connection', 'A connection']],
    }
    definition['properties'] = ['echo.authMode']
    definition['credentials'].update(block)
    return json.dumps(definition)


#: Blocks the engine takes and every validation refuses (``task_credentials.credential_decl``), with what it says.
BAD_BLOCKS = [
    pytest.param({'when': {'noSuchSetting': ['connection']}}, 'no setting of the node', id='when_on_no_setting'),
    pytest.param({'when': {'authMode': ['bogusMode']}}, 'not one of its values', id='when_outside_the_enum'),
    pytest.param({'scopes': [{'field': 'noSuchField'}]}, 'which is no setting of the node', id='scope_on_no_setting'),
    pytest.param(
        {'scopes': [{'field': 'authMode', 'perCall': True}]}, 'has the unknown member "perCall"', id='scope_per_call'
    ),
    pytest.param(
        {'matches': {'apikey': 'authMode'}}, 'a secret field of the seedecho type', id='matches_a_secret_field'
    ),
]


@pytest.mark.parametrize('block, says', BAD_BLOCKS)
def test_a_block_that_breaks_a_server_rule_fails_that_nodes_seed_and_the_rest_are_seeded(env, capsys, block, says):
    store_dir, seed = env
    (seed / 'nodes' / 'echo' / 'services.json').write_text(_echo_with(block))

    _boot(may_fail=True)

    assert not os.path.exists(_project_dir(store_dir, ECHO))
    for node_id in (MAIL, CAL):
        assert [v['version'] for v in _meta(store_dir, node_id)[1]['versions']] == [1]
    # The start says which node and why, in the words a run would use
    failed = [line for line in capsys.readouterr().err.splitlines() if 'seed FAILED' in line and ECHO in line]
    assert len(failed) == 1 and 'declares its credential wrongly' in failed[0] and says in failed[0]


@pytest.mark.parametrize('block, says', BAD_BLOCKS)
def test_a_block_broken_after_a_good_seed_keeps_the_good_version_bound(env, block, says):
    store_dir, seed = env
    (seed / 'nodes' / 'echo' / 'services.json').write_text(_echo_with({'when': {'authMode': ['connection']}}))
    _boot()
    _raw, meta = _meta(store_dir, ECHO)
    assert [v['version'] for v in meta['versions']] == [1] and meta['publishes']['@public']['version'] == 1

    (seed / 'nodes' / 'echo' / 'services.json').write_text(_echo_with(block))
    _boot(may_fail=True)

    _raw, meta = _meta(store_dir, ECHO)
    assert [v['version'] for v in meta['versions']] == [1]
    assert meta['publishes']['@public']['version'] == 1


def test_a_node_this_engine_does_not_offer_is_left_out_and_is_no_failure_of_the_seed(env):
    from ai.account.seed_apps import SYSTEM_ACTOR

    store_dir, seed = env
    # A release engine leaves out a definition whose capabilities name `debug`: it lists no service for it
    (seed / 'nodes' / 'echo' / 'services.json').write_text(
        '{"title": "Echo", "protocol": "echo://", "properties": [], "capabilities": ["debug"]}'
    )

    account = _boot()

    assert not os.path.exists(_project_dir(store_dir, ECHO))
    # Left out, not failed: a second walk reports it among the nodes it did nothing for
    summary = asyncio.run(account.seed_nodes_from_manifest('local', SYSTEM_ACTOR))
    assert (summary['seeded'], summary['failed'], summary['skipped']) == (0, 0, summary['total'])


def test_a_node_rows_publish_row_carries_its_versions_node_record_and_a_pipe_row_none(env):
    account = _boot()
    public = [{'type': 'public', 'id': ''}]

    rows = {row['projectId']: row for row in asyncio.run(account.publish_list('local', 'node', public))}
    (version,) = asyncio.run(account.deployments_versions('local', MAIL))

    assert sorted(rows) == [ECHO, CAL, MAIL]
    assert rows[MAIL]['node'] == version['metadata']['node']
    bound = asyncio.run(account.publish_get('local', 'node', MAIL, seed_nodes.PUBLIC_AUDIENCE))
    assert bound['node'] == version['metadata']['node']
    assert asyncio.run(account.publish_of_app('local', 'node', MAIL))[0]['node'] == version['metadata']['node']
    # A pipe's row carries none: one is published, so the listing has a row to show it on
    webhook = {
        'id': 'webhook_1',
        'provider': 'rocketride.webhook',
        'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
    }
    pipe = {'schema': 2, 'project_id': 'flow', 'source': 'webhook_1', 'components': [webhook]}
    registered = asyncio.run(account.deployments_publish('local', 'rocketride.flow', pipe, ADMIN))
    asyncio.run(
        account.publish_set(
            'local', 'pipe', 'rocketride.flow', seed_nodes.PUBLIC_AUDIENCE, int(registered['version']), {}, ADMIN
        )
    )
    (pipe_row,) = asyncio.run(account.publish_list('local', 'pipe', public))
    assert pipe_row['projectId'] == 'rocketride.flow' and 'node' not in pipe_row


def test_a_row_seeded_in_an_older_shape_is_seeded_again(env):
    from ai.account.seed_apps import SEED_COMMENT, SYSTEM_ACTOR

    store_dir, _seed = env
    account = _boot()
    (row,) = asyncio.run(account.deployments_versions('local', ECHO))
    node = row['metadata']['node']
    entry = _manifest()[2]
    assert entry['id'] == ECHO
    # What an older seed wrote for the same entry and folder: the whole definition, and no summary
    older = {key: node[key] for key in ('nodeId', 'module', 'sha256', 'definition')}
    older.update({'services': {'services.json': ECHO_DEFINITION}, 'icons': {}})
    registered = asyncio.run(
        account.deployments_publish(
            'local',
            ECHO,
            seed_nodes.seed_artifact_of(entry, node['sha256']),
            SYSTEM_ACTOR,
            comment=SEED_COMMENT,
            metadata={'manifest': dict(entry), 'build': row['metadata']['build'], 'node': older},
            state='ready',
        )
    )
    asyncio.run(
        account.publish_set('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE, int(registered['version']), {}, ADMIN)
    )

    account = _boot()

    # The next start seeds it again, and the public binding moves to the new version, which holds a summary
    _raw, meta = _meta(store_dir, ECHO)
    assert [v['version'] for v in meta['versions']] == [1, 2, 3]
    assert meta['publishes']['@public']['version'] == 3
    newest = next(v for v in asyncio.run(account.deployments_versions('local', ECHO)) if v['version'] == 3)
    assert newest['metadata']['node']['summary']['protocol'] == 'echo://'
    assert 'services' not in newest['metadata']['node']


@pytest.mark.parametrize('damage', ['missing', 'corrupt', 'other-node'])
def test_a_seeded_node_whose_stored_package_is_missing_or_damaged_is_reseeded(env, tmp_path, damage):
    store_dir, _seed = env
    _boot()

    pkg_path = os.path.join(_content_dir(store_dir, ECHO, 1), node_deploy.PACKAGE_FILE)
    if damage == 'missing':
        os.remove(pkg_path)
    elif damage == 'corrupt':
        with open(pkg_path, 'wb') as handle:
            handle.write(b'not-a-zip-package')
    else:
        other_pkg = os.path.join(_content_dir(store_dir, MAIL, 1), node_deploy.PACKAGE_FILE)
        with open(other_pkg, 'rb') as src, open(pkg_path, 'wb') as dst:
            dst.write(src.read())

    account = _boot()

    _raw, meta = _meta(store_dir, ECHO)
    assert [v['version'] for v in meta['versions']] == [1, 2]
    assert meta['publishes']['@public']['version'] == 2
    assert [v['version'] for v in _meta(store_dir, MAIL)[1]['versions']] == [1]

    newest = next(v for v in asyncio.run(account.deployments_versions('local', ECHO)) if v['version'] == 2)
    node = newest['metadata']['node']
    package = asyncio.run(node_deploy.read_package({**node, 'orgId': 'local', 'artifactPath': newest['artifactPath']}))
    folder = node_packages.unpack(node['module'], package, node['sha256'], str(tmp_path / 'nodes'))
    assert node_packages.digest_of(folder) == node['sha256']

    # A subsequent unchanged start is a no-op again
    before = _meta(store_dir, ECHO)[0]
    _boot()
    assert _meta(store_dir, ECHO)[0] == before


def test_a_transient_store_error_checking_a_package_does_not_mint_a_duplicate(env, monkeypatch):
    from ai.account.seed_apps import SYSTEM_ACTOR
    from ai.account.store import StorageError

    store_dir, _seed = env
    account = _boot()

    async def outage(node):
        raise StorageError('temporary store outage')

    monkeypatch.setattr(node_deploy, 'read_package', outage)
    summary = asyncio.run(account.seed_nodes_from_manifest('local', SYSTEM_ACTOR))

    assert summary['failed'] == summary['total'] and summary['seeded'] == 0
    assert [v['version'] for v in _meta(store_dir, ECHO)[1]['versions']] == [1]


def test_package_matches_rejects_conflicting_directory_entry_and_keeps_valid_dirs():
    """A zip with a conflicting directory like echo/IGlobal.py/ is rejected, while valid ancestor dirs pass."""
    import io
    import zipfile

    files = {'IGlobal.py': b'class IGlobal: pass\n', 'sub/helper.py': b'x = 1\n'}

    good = io.BytesIO()
    with zipfile.ZipFile(good, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('echo/', b'')
        zf.writestr('echo/sub/', b'')
        for rel, body in files.items():
            zf.writestr(f'echo/{rel}', body)
    assert seed_nodes._package_matches(good.getvalue(), 'echo', files) is True

    bad = io.BytesIO()
    with zipfile.ZipFile(bad, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('echo/IGlobal.py/', b'')
        for rel, body in files.items():
            zf.writestr(f'echo/{rel}', body)
    assert seed_nodes._package_matches(bad.getvalue(), 'echo', files) is False


def test_damaged_package_repair_preserves_binding_disabled_between_read_and_write(env, monkeypatch):
    """If an admin disables the public binding after bind_seed_public reads it, repair still writes it disabled."""
    store_dir, _seed = env
    _boot()

    pkg_path = os.path.join(_content_dir(store_dir, ECHO, 1), node_deploy.PACKAGE_FILE)
    with open(pkg_path, 'wb') as handle:
        handle.write(b'corrupt-zip')

    real_publish_get = Account.publish_get
    raced = False

    async def disable_after_read(self, org_id, kind, app_id, audience):
        nonlocal raced
        row = await real_publish_get(self, org_id, kind, app_id, audience)
        if not raced and app_id == ECHO and row is not None and row.get('state') == 'enabled':
            raced = True
            await self.publish_set_state(org_id, kind, app_id, audience, 'disabled', ADMIN)
        return row

    monkeypatch.setattr(Account, 'publish_get', disable_after_read)
    account = _boot()

    assert raced is True
    bound = asyncio.run(account.publish_get('local', 'node', ECHO, seed_nodes.PUBLIC_AUDIENCE))
    assert (bound['version'], bound['state']) == (2, 'disabled')


def test_seed_nodes_from_manifest_checks_packages_concurrently_within_bound(env, monkeypatch):
    """Current-seed package verification runs concurrently under the semaphore bound."""
    from ai.account.seed_apps import SYSTEM_ACTOR

    _store_dir, _seed = env
    # _boot() seeds under a lease no stall outlasts and fails on a seed FAILED, so the walk below checks
    # every package instead of minting the ones a stalled boot lost
    account = _boot()

    real_read = node_deploy.read_package
    in_flight = 0
    max_in_flight = 0
    reads = 0
    two_in_flight = asyncio.Event()

    async def tracked_read(node):
        nonlocal in_flight, max_in_flight, reads
        reads += 1
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if in_flight >= 2:
            two_in_flight.set()
        try:
            # Each read holds its slot until a second one is in flight beside it: concurrent checks meet
            # here at once, however slow the runner; sequential ones never do, and run out this generous
            # wait to leave max_in_flight at 1
            try:
                await asyncio.wait_for(two_in_flight.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                pass
            return await real_read(node)
        finally:
            in_flight -= 1

    monkeypatch.setattr(node_deploy, 'read_package', tracked_read)
    monkeypatch.setattr(seed_nodes, '_SEED_CONCURRENCY', 2)
    summary = asyncio.run(account.seed_nodes_from_manifest('local', SYSTEM_ACTOR))

    assert (summary['seeded'], summary['failed'], summary['skipped']) == (0, 0, summary['total'])
    # Every package was checked, two at once and never more than the bound of 2
    assert reads == summary['total'] == 3
    assert max_in_flight == 2


def test_concurrent_seeds_mint_one_version_per_node_and_reclaim_expired_lock(env, monkeypatch):
    from ai.account.seed_apps import SYSTEM_ACTOR

    store_dir, _seed = env
    # Seed a stale lock on ECHO to prove expired leases from crashed processes are reclaimed via CAS.
    stale_lock = os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments', f'.seed-node-{ECHO}.lock')
    os.makedirs(os.path.dirname(stale_lock), exist_ok=True)
    with open(stale_lock, 'w') as handle:
        json.dump({'token': 'crashed', 'expiresAt': time.time() - 10}, handle)

    real_seed_node = seed_nodes.seed_node

    async def slow_seed_node(*args, **kwargs):
        await asyncio.sleep(0.05)
        return await real_seed_node(*args, **kwargs)

    monkeypatch.setattr(seed_nodes, 'seed_node', slow_seed_node)

    async def run_two():
        Store.reset()
        a1 = Account.__new__(Account)
        a2 = Account.__new__(Account)
        a1._deployments_backend = None
        a2._deployments_backend = None
        return await asyncio.gather(
            a1.seed_nodes_from_manifest('local', SYSTEM_ACTOR),
            a2.seed_nodes_from_manifest('local', SYSTEM_ACTOR),
        )

    s1, s2 = asyncio.run(run_two())
    assert s1['failed'] == 0 and s2['failed'] == 0
    assert s1['seeded'] + s2['seeded'] == 3
    for node_id in (MAIL, CAL, ECHO):
        _raw, meta = _meta(store_dir, node_id)
        assert [v['version'] for v in meta['versions']] == [1]
        assert meta['publishes']['@public']['version'] == 1
        assert not os.path.exists(
            os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments', f'.seed-node-{node_id}.lock')
        )


def test_seed_lock_bounds_long_node_id_and_releases_on_cancel(env, monkeypatch):
    store_dir, _seed = env
    Store.reset()
    long_id = 'rocketride.' + 'a' * 245

    async def run():
        async with seed_nodes.seed_lock('local', 'node', long_id):
            locks = [
                f
                for f in os.listdir(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments'))
                if f.endswith('.lock')
            ]
            assert len(locks) == 1 and len(locks[0].encode('utf-8')) <= 255

        raw = Store.instance().raw_store()
        real_write = raw.write_bytes_if_absent
        started = asyncio.Event()
        release_write = asyncio.Event()

        async def slow_write(path, data):
            started.set()
            await release_write.wait()
            return await real_write(path, data)

        monkeypatch.setattr(raw, 'write_bytes_if_absent', slow_write)

        async def holder():
            async with seed_nodes.seed_lock('local', 'node', 'rocketride.cancel_me'):
                pass

        task = asyncio.create_task(holder())
        await started.wait()
        task.cancel()
        release_write.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not [
            f
            for f in os.listdir(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments'))
            if f.endswith('.lock')
        ]

    asyncio.run(run())


def test_seed_lock_renews_while_held_and_fences_lost_lease(env, monkeypatch):
    """A held seed lease renews past its TTL; a reclaimed lease blocks both mint completion and @public binding."""
    store_dir, _seed = env
    Store.reset()
    # The TTL leaves the heartbeat (every TTL/3) room for a slow CI runner's event-loop stalls;
    # a tighter TTL let one stall expire the lease before its first renewal.
    monkeypatch.setattr(seed_nodes, '_SEED_LOCK_TTL', 0.6)
    monkeypatch.setattr(seed_nodes, '_SEED_LOCK_POLL', 0.02)

    async def run():
        raw = Store.instance().raw_store()
        lock_path = 'orgs/local/files/.deployments/.seed-node-rocketride.renew.lock'

        async with seed_nodes.seed_lock('local', 'node', 'rocketride.renew') as lease:
            first_raw = await raw.read_file(lock_path)
            first_exp = json.loads(first_raw)['expiresAt']
            # Sleep past the lease's original expiry; the background heartbeat keeps renewing it.
            await asyncio.sleep(max(0.0, first_exp - time.time()) + 0.1)
            second_raw = await raw.read_file(lock_path)
            second_exp = json.loads(second_raw)['expiresAt']
            assert second_exp > first_exp
            await lease.ensure_held()

        # Simulate Seeder A losing its lease to Seeder B mid-write.
        set_builds: list = []
        publish_sets: list = []

        class _FakeAccount:
            def __init__(self):
                self.public_version = None

            async def deployments_publish(self, org_id, name, artifact, actor, comment='', metadata=None, state=None):
                return {'version': 1, 'metadata': dict(metadata or {})}

            async def deployments_set_build(self, org_id, name, version, build):
                set_builds.append((version, build['status']))

            async def publish_get(self, org_id, kind, name, audience):
                if self.public_version is None:
                    return None
                return {'version': self.public_version, 'state': 'enabled'}

            async def publish_set(self, org_id, kind, name, audience, version, snapshot, actor, state='enabled'):
                self.public_version = version
                publish_sets.append(version)

        acct = _FakeAccount()

        async with seed_nodes.seed_lock('local', 'node', 'rocketride.fenced') as lease_a:

            async def _stalled_write_files(_registered):
                # Seeder B takes over the lock file while Seeder A is writing.
                await raw.write_file(
                    'orgs/local/files/.deployments/.seed-node-rocketride.fenced.lock',
                    json.dumps({'token': 'peer-b-token', 'expiresAt': time.time() + 60.0}),
                )
                acct.public_version = 2

            with pytest.raises(seed_nodes.SeedLeaseLostError):
                await seed_nodes.mint_seed_version(
                    acct,
                    'local',
                    'rocketride.fenced',
                    {'kind': 'node'},
                    {},
                    {'userId': 'system'},
                    'digest-1',
                    _stalled_write_files,
                    'node',
                    lease=lease_a,
                )
            assert set_builds == []

            with pytest.raises(seed_nodes.SeedLeaseLostError):
                await seed_nodes.bind_seed_public(
                    acct, 'local', 'node', 'rocketride.fenced', [], 1, {}, {'userId': 'system'}, lease=lease_a
                )
            assert publish_sets == []
            assert acct.public_version == 2

        # Monotonic guard: even without a lease argument, an older seed v1 never downgrades @public from v2.
        assert (
            await seed_nodes.bind_seed_public(
                acct, 'local', 'node', 'rocketride.fenced', [], 1, {}, {'userId': 'system'}
            )
            is False
        )
        assert acct.public_version == 2

    asyncio.run(run())


def test_a_seeder_paused_after_its_binding_read_leaves_a_newer_seeders_binding(env):
    """Seeder A reads @public unbound and pauses at its write; B binds v2; A resumes and leaves v2 bound.

    The check runs inside the registry's compare-and-swap write, so A's write
    retries on B's binding and finds it newer.
    """
    _boot()
    name = 'rocketride.echo'

    def server():
        account = Account.__new__(Account)
        account._deployments_backend = None
        return account

    async def run():
        seeder_a, seeder_b = server(), server()
        rows = await seeder_b.deployments_versions('local', name)
        v1 = max(int(r['version']) for r in rows)
        artifact = await seeder_b.deployments_artifact('local', name, v1)
        newer = await seeder_b.deployments_publish(
            'local', name, artifact, {'userId': 'system'}, comment=seed_nodes.SEED_COMMENT, state='ready'
        )
        v2 = int(newer['version'])
        # Unbind @public so both seeders find it to bind
        await seeder_b.publish_set_state('local', 'node', name, seed_nodes.PUBLIC_AUDIENCE, 'removed', {'userId': 'x'})
        assert await seeder_a.publish_get('local', 'node', name, seed_nodes.PUBLIC_AUDIENCE) is None

        store = Store.instance().raw_store()
        orig_write = store.write_file_atomic
        at_write = asyncio.Event()
        resume = asyncio.Event()
        paused = False
        a: asyncio.Task[bool] | None = None

        async def paused_write(path, content, *args, **kwargs):
            nonlocal paused
            if not paused and a is not None and asyncio.current_task() is a and path.endswith('/meta.json'):
                paused = True
                at_write.set()
                await resume.wait()
            return await orig_write(path, content, *args, **kwargs)

        store.write_file_atomic = paused_write
        try:
            rows = await seeder_a.deployments_versions('local', name)
            a = asyncio.create_task(
                seed_nodes.bind_seed_public(seeder_a, 'local', 'node', name, rows, v1, {}, {'userId': 'a'})
            )
            await asyncio.wait_for(at_write.wait(), 5)
            assert await seed_nodes.bind_seed_public(seeder_b, 'local', 'node', name, rows, v2, {}, {'userId': 'b'})
            resume.set()
            assert await asyncio.wait_for(a, 5) is False
            public = await seeder_b.publish_get('local', 'node', name, seed_nodes.PUBLIC_AUDIENCE)
            assert int(public['version']) == v2
        finally:
            store.write_file_atomic = orig_write

    asyncio.run(run())


def test_a_seeder_paused_inside_its_mint_never_marks_it_complete_after_a_newer_mint(env):
    """Seeder A pauses at its 'ok' write; B mints a newer seed; A's write retries, sees it, and is refused."""
    _boot()
    name = 'rocketride.echo'

    def server():
        account = Account.__new__(Account)
        account._deployments_backend = None
        return account

    async def run():
        seeder_a, seeder_b = server(), server()
        rows = await seeder_a.deployments_versions('local', name)
        artifact = await seeder_a.deployments_artifact('local', name, max(int(r['version']) for r in rows))
        at_ok = asyncio.Event()
        resume = asyncio.Event()

        class _PausedLease:
            """Seeder A's lease: held, but A stalls at its second fence, the one on 'ok', after the catalog read."""

            calls = 0

            async def ensure_held(self):
                type(self).calls += 1
                if type(self).calls == 2:
                    at_ok.set()
                    await resume.wait()

        async def no_files(_registered):
            return None

        actor = {'userId': 'system'}
        a = asyncio.create_task(
            seed_nodes.mint_seed_version(
                seeder_a, 'local', name, artifact, {}, actor, 'digest-a', no_files, 'node', lease=_PausedLease()
            )
        )
        await asyncio.wait_for(at_ok.wait(), 5)
        newer = await seed_nodes.mint_seed_version(
            seeder_b, 'local', name, artifact, {}, actor, 'digest-b', no_files, 'node'
        )
        resume.set()
        with pytest.raises(seed_nodes.SeedLeaseLostError):
            await asyncio.wait_for(a, 5)

        builds = {
            int(r['version']): r['metadata']['build']['status']
            for r in await seeder_b.deployments_versions('local', name)
        }
        assert builds[int(newer['version'])] == 'ok'
        stale = int(newer['version']) - 1
        assert builds[stale] == 'seeding', 'the paused seeder marked its older mint complete'

    asyncio.run(run())


def test_a_newer_seed_that_failed_does_not_block_an_older_mints_ok(env):
    """Seeder A pauses at its 'ok' write; B's newer seed fails its copy; A still marks its mint 'ok'."""
    _boot()
    name = 'rocketride.echo'

    def server():
        account = Account.__new__(Account)
        account._deployments_backend = None
        return account

    async def run():
        seeder_a, seeder_b = server(), server()
        rows = await seeder_a.deployments_versions('local', name)
        artifact = await seeder_a.deployments_artifact('local', name, max(int(r['version']) for r in rows))
        at_ok = asyncio.Event()
        resume = asyncio.Event()

        class _PausedLease:
            """Seeder A's lease: held, but A stalls at its second fence, the one on 'ok'."""

            calls = 0

            async def ensure_held(self):
                type(self).calls += 1
                if type(self).calls == 2:
                    at_ok.set()
                    await resume.wait()

        async def no_files(_registered):
            return None

        async def broken_files(_registered):
            raise RuntimeError('copy failed')

        actor = {'userId': 'system'}
        a = asyncio.create_task(
            seed_nodes.mint_seed_version(
                seeder_a, 'local', name, artifact, {}, actor, 'digest-a', no_files, 'node', lease=_PausedLease()
            )
        )
        await asyncio.wait_for(at_ok.wait(), 5)
        with pytest.raises(RuntimeError, match='copy failed'):
            await seed_nodes.mint_seed_version(
                seeder_b, 'local', name, artifact, {}, actor, 'digest-b', broken_files, 'node'
            )
        resume.set()
        mine = await asyncio.wait_for(a, 5)

        builds = {
            int(r['version']): r['metadata']['build']['status']
            for r in await seeder_b.deployments_versions('local', name)
        }
        assert builds[int(mine['version'])] == 'ok', 'a failed newer seed blocked the complete mint'
        assert builds[int(mine['version']) + 1] == 'failed'

    asyncio.run(run())


def test_seed_lease_serializes_concurrent_renewals_and_waits_before_release(env, monkeypatch):
    """Concurrent renew()/ensure_held() never spuriously lose the lease, and release waits for in-flight renewal."""
    Store.reset()
    # The short TTL brings the background renewal (every TTL/3, on the event loop's clock) round at once.
    # The lease's expiry clock stands still: this test is about the order of the renewals, and a runner that
    # spends the TTL between two of them (a slow store write on macOS) would lose the lease for real (#3531)
    monkeypatch.setattr(seed_nodes, '_SEED_LOCK_TTL', 0.3)
    frozen = time.time()
    monkeypatch.setattr(seed_nodes, 'time', types.SimpleNamespace(time=lambda: frozen, monotonic=time.monotonic))

    async def run():
        raw = Store.instance().raw_store()
        lock_path = 'orgs/local/files/.deployments/.seed-node-rocketride.serial.lock'
        orig_write_if = raw.write_object_if_version
        renew_started = asyncio.Event()
        allow_renew_finish = asyncio.Event()
        gate_next = False

        async def slow_write_if(path, data, expected_version):
            nonlocal gate_next
            if gate_next and path == lock_path:
                gate_next = False
                renew_started.set()
                await allow_renew_finish.wait()
            return await orig_write_if(path, data, expected_version)

        monkeypatch.setattr(raw, 'write_object_if_version', slow_write_if)

        # 1. Concurrent renew() and ensure_held() serialize via the lease lock instead of racing CAS.
        async with seed_nodes.seed_lock('local', 'node', 'rocketride.serial') as lease:
            results = await asyncio.gather(lease.renew(), lease.renew(), lease.ensure_held(), lease.renew())
            assert results == [True, True, None, True]
            assert lease._lost is False

            # 2. Exit while a background renewal is mid-CAS: release waits for renewal and removes the lock cleanly.
            gate_next = True
            await asyncio.wait_for(renew_started.wait(), timeout=10.0)

            async def _release_gate():
                await asyncio.sleep(0.02)
                allow_renew_finish.set()

            asyncio.create_task(_release_gate())

        from ai.account.store import StorageNotFoundError

        with pytest.raises(StorageNotFoundError):
            await raw.read_file(lock_path)

    asyncio.run(run())
