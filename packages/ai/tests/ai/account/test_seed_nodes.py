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
import glob
import json
import os
import time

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


def _boot():
    """One server start: new store singleton, new account, the real boot seed of the nodes."""
    Store.reset()
    account = Account.__new__(Account)
    account._deployments_backend = None
    asyncio.run(account._seed_nodes())
    return account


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
        _boot()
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


def test_a_build_without_a_manifest_seeds_nothing(env):
    store_dir, seed = env
    os.remove(seed / 'nodes.json')

    _boot()

    assert not os.path.exists(os.path.join(store_dir, 'orgs', 'local', 'files', '.deployments'))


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

    _boot()

    assert not os.path.exists(_project_dir(store_dir, ECHO))
    for node_id in (MAIL, CAL):
        assert [v['version'] for v in _meta(store_dir, node_id)[1]['versions']] == [1]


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
    account = _boot()

    real_read = node_deploy.read_package
    in_flight = 0
    max_in_flight = 0
    started = asyncio.Event()

    async def tracked_read(node):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if max_in_flight >= 2:
            started.set()
        try:
            try:
                await asyncio.wait_for(started.wait(), timeout=0.2)
            except asyncio.TimeoutError:
                pass
            return await real_read(node)
        finally:
            in_flight -= 1

    monkeypatch.setattr(node_deploy, 'read_package', tracked_read)
    monkeypatch.setattr(seed_nodes, '_SEED_CONCURRENCY', 2)
    summary = asyncio.run(account.seed_nodes_from_manifest('local', SYSTEM_ACTOR))

    assert (summary['seeded'], summary['failed'], summary['skipped']) == (0, 0, summary['total'])
    assert max_in_flight == 2
