# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Nodes on the deploy rail: ``rrext_deploy add`` with ``kind: 'node'``.

The account's real deployments backend and file store run over a temporary
folder; only the connection is a stand-in (the shape test_cmd_deploy builds).
"""

import io
import json
import stat
import zipfile
from collections import OrderedDict
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.account import account
from ai.account import node_deploy
from ai.account.models import resolve_team_permissions
from ai.account.store import Store
from ai.constants import CONST_NODES_CONTRACT
from ai.modules.task.commands.cmd_deploy import DeployCommands

# HTML parsing turns the instruction into a comment and lets the img out of the svg
PI_BREAKOUT = '<svg xmlns="http://www.w3.org/2000/svg"><?x ><img/src/onerror=alert(document.domain)>?></svg>'


def _conn(teams=None, developer_id='acme'):
    """A DeployCommands connection with an account: org org-1, user u1, team t1 with node.publish."""
    conn = DeployCommands.__new__(DeployCommands)
    DeployCommands.__init__(conn, 1, MagicMock(), MagicMock())
    conn._account_info = SimpleNamespace(
        userId='u1',
        displayName='u1',
        email='u1@example.com',
        devTeam='t1',
        organization={
            'id': 'org-1',
            'developerId': developer_id,
            'permissions': [],
            'teams': teams
            if teams is not None
            else [{'id': 't1', 'name': 'research', 'permissions': ['node.publish']}],
        },
        sysPermissions=[],
    )
    conn.build_response = lambda request, body=None: {'success': True, 'body': body or {}}
    conn.debug_message = MagicMock()

    # Real team-permission semantics, as test_cmd_deploy's harness (TaskConn.verify_team_permission)
    def verify_team_permission(self, team_id, perm):
        if perm not in resolve_team_permissions(self._account_info, team_id):
            raise PermissionError(f"Permission '{perm}' denied")

    conn.verify_team_permission = MethodType(verify_team_permission, conn)
    server = MagicMock()
    server.broadcast_server_event = AsyncMock()
    conn._server = server
    return conn


def _package(module='acme__echo', services=None, files=None, marker=None, symlink=None):
    """A .rrnode: one folder named after the module, with its marker and a services.json."""
    node_id = module.replace('__', '.', 1)
    definition = {
        'protocol': f'{node_id}://',
        'node': 'python',
        'path': f'nodes.{module}',
        'icon': 'echo.svg',
        'properties': [],
    }
    contents = {
        '.rrnode': json.dumps(marker if marker is not None else {'name': module, 'contract': CONST_NODES_CONTRACT}),
        'services.json': json.dumps({**definition, **(services or {})}),
        'echo.svg': '<svg/>',
        'IGlobal.py': '',
        # The engine imports nodes.<module>.IInstance for every instance of the node
        'IInstance.py': 'class IInstance:\n    pass\n',
        **(files or {}),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, text in contents.items():
            if text is not None:
                archive.writestr(name if name.startswith('../') or '/' in name else f'{module}/{name}', text)
        if symlink:
            link = zipfile.ZipInfo(f'{module}/{symlink}')
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, '/etc/passwd')
    return buffer.getvalue()


@pytest.fixture
def rail(monkeypatch, tmp_path):
    """The account's real deployments backend and file store over a temp folder."""
    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{tmp_path}')
    Store.reset()
    monkeypatch.setattr(account, '_deployments_backend', None)
    monkeypatch.setattr(account, 'review_ladder', True)
    yield
    Store.reset()


async def _add(conn, data, **arguments):
    return await conn._deploy_add({}, {'kind': 'node', 'data': data, **arguments})


async def _versions():
    return await account.deployments_versions('org-1', 'acme.echo')


# =============================================================================
# UPLOAD
# =============================================================================


@pytest.mark.asyncio
async def test_a_package_is_added_as_a_private_node_version_with_its_bytes_stored(rail):
    data = _package()

    reply = await _add(_conn(), data)

    (entry,) = await _versions()
    assert reply['body']['artifact']['version'] == entry['version'] == 1
    assert (entry['kind'], entry['state']) == ('node', 'private')
    assert entry['metadata']['node']['module'] == 'acme__echo'
    assert entry['metadata']['node']['uploaded'] is True
    assert entry['metadata']['node']['definition'] == 'services.json'
    assert 'services' not in entry['metadata']['node']
    assert 'icons' not in entry['metadata']['node']
    assert entry['metadata']['node']['summary']['iconSvg'] == '<svg/>'
    assert node_deploy.is_uploaded(entry['metadata']['node']) is True
    path = node_deploy.package_path('org-1', entry)
    assert '/store/' not in path
    assert await Store.file_store(_internal(), client_id='u1').read(path) == data


@pytest.mark.asyncio
async def test_without_a_review_ladder_the_stored_version_is_ready(rail, monkeypatch):
    monkeypatch.setattr(account, 'review_ladder', False)

    await _add(_conn(), _package())

    (entry,) = await _versions()
    assert entry['state'] == 'ready'


@pytest.mark.asyncio
async def test_a_package_that_cannot_be_stored_leaves_a_failed_version(rail, monkeypatch):
    async def broken(*args):
        raise OSError('disk full')

    monkeypatch.setattr(node_deploy, 'write_package', broken)

    with pytest.raises(ValueError, match='disk full'):
        await _add(_conn(), _package())

    (entry,) = await _versions()
    assert entry['state'] == 'failed'


@pytest.mark.asyncio
async def test_deploy_to_points_the_rung_at_the_new_node_version(rail):
    reply = await _add(_conn(), _package(), deployTo='@me')

    assert reply['body']['deployment']['version'] == 1
    (row,) = await account.publish_of_app('org-1', 'node', 'acme.echo')
    assert (row['kind'], row['version']) == ('node', 1)


@pytest.mark.asyncio
async def test_a_session_replaced_while_the_package_is_stored_is_refused_the_deploy_and_the_reply(rail, monkeypatch):
    """R314 on the node door: the package is stored for the deploying session; no one-step deploy and no reply."""
    from ai.modules.task.types import SessionChanged

    conn = _conn()
    conn._session_epoch = 0
    conn.build_response = MagicMock()
    writers = []
    write_package = node_deploy.write_package

    async def written_then_replaced(org_id, user_id, entry, data):
        writers.append((org_id, user_id))
        await write_package(org_id, user_id, entry, data)
        # What TaskConn._end_session and on_auth do to the connection
        conn._session_epoch += 1
        conn._account_info = SimpleNamespace(**{**vars(conn._account_info), 'userId': 'u2'})

    monkeypatch.setattr(node_deploy, 'write_package', written_then_replaced)

    with pytest.raises(SessionChanged, match='so it was not deployed'):
        await _add(conn, _package(), deployTo='@me')

    assert writers == [('org-1', 'u1')]
    (entry,) = await _versions()
    assert entry['state'] == 'private'
    assert not await account.publish_of_app('org-1', 'node', 'acme.echo')
    conn.build_response.assert_not_called()


def _caller(user_id, teams):
    """Another member of org-1, as the rung resolver reads them."""
    return SimpleNamespace(
        userId=user_id,
        organization={'id': 'org-1', 'developerId': 'acme', 'permissions': [], 'teams': teams},
        endpoints=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'target, reached, not_reached',
    [
        ('@me', ('u1', []), ('u2', [{'id': 't1', 'name': 'research', 'permissions': []}])),
        ('=team/t1', ('u2', [{'id': 't1', 'name': 'research', 'permissions': []}]), ('u3', [])),
    ],
    ids=['me', 'team'],
)
async def test_a_published_node_resolves_on_its_rung_and_for_nobody_else(rail, target, reached, not_reached):
    from ai.account.pipe_deploy import resolve_pins

    await _add(_conn(), _package(), deployTo=target)

    pin = (await resolve_pins('node', _caller(*reached), 'acme.echo')).first
    assert (pin.deployment.project_id, pin.version) == ('acme.echo', 1)
    assert (await resolve_pins('node', _caller(*not_reached), 'acme.echo')).first is None
    # A node's row is never read as a pipe's
    assert (await resolve_pins('pipe', _caller(*reached), 'acme.echo')).first is None


@pytest.mark.asyncio
async def test_resolving_a_node_reads_its_rows_once_and_a_request_reads_them_once_however_often_it_asks(
    rail, monkeypatch
):
    await _add(_conn(), _package(), deployTo='@me')
    caller = _caller('u1', [])

    reads = []
    real_rows, real_versions, real_get = account.publish_of_app, account.deployments_versions, account.publish_get

    async def rows(org_id, kind, node_id):
        reads.append(('rows', node_id))
        return await real_rows(org_id, kind, node_id)

    async def versions(org_id, node_id):
        reads.append(('versions', node_id))
        return await real_versions(org_id, node_id)

    async def binding(*args):
        reads.append(('binding', args[2]))
        return await real_get(*args)

    monkeypatch.setattr(account, 'publish_of_app', rows)
    monkeypatch.setattr(account, 'deployments_versions', versions)
    monkeypatch.setattr(account, 'publish_get', binding)

    # One resolve: the node's rows, once; the version and its record are on the row
    node = (await node_deploy.resolve_nodes(caller, ['acme.echo']))['acme.echo']
    assert (node['version'], node['module'], node['orgId']) == (1, 'acme__echo', 'org-1')
    assert node['artifactPath'] and node['sha256']
    assert reads == [('rows', 'acme.echo')]

    # Outside a request each resolve asks the rail again
    await node_deploy.resolve_nodes(caller, ['acme.echo'])
    assert reads == [('rows', 'acme.echo')] * 2

    # Inside one request the first answer stands, for that caller alone
    reads.clear()
    token = node_deploy.begin_rail_reads()
    try:
        for _ in range(3):
            assert (await node_deploy.resolve_nodes(caller, ['acme.echo']))['acme.echo']['version'] == 1
        assert reads == [('rows', 'acme.echo')]
        with pytest.raises(PermissionError, match='not published to you'):
            await node_deploy.resolve_nodes(_caller('u2', []), ['acme.echo'])
        assert reads == [('rows', 'acme.echo')] * 2
    finally:
        node_deploy.end_rail_reads(token)

    # And the next request reads the rail anew
    await node_deploy.resolve_nodes(caller, ['acme.echo'])
    assert reads == [('rows', 'acme.echo')] * 3


@pytest.mark.asyncio
async def test_requests_that_resolve_one_node_at_the_same_moment_share_one_read_of_its_rows(rail, monkeypatch):
    import asyncio

    await _add(_conn(), _package(), deployTo='@me')
    reads = []
    real = account.publish_of_app

    async def rows(org_id, kind, node_id):
        reads.append(node_id)
        # Every request is asking before the first read answers
        await asyncio.sleep(0.05)
        return await real(org_id, kind, node_id)

    monkeypatch.setattr(account, 'publish_of_app', rows)

    # Sixteen runs started together, each its own request: one read, and each caller its own answer
    owner, other = _caller('u1', []), _caller('u2', [])
    answers = await asyncio.gather(
        *(node_deploy.resolve_nodes(owner, ['acme.echo']) for _ in range(15)),
        node_deploy.resolve_nodes(other, ['acme.echo']),
        return_exceptions=True,
    )

    assert reads == ['acme.echo']
    assert [answer['acme.echo']['version'] for answer in answers[:15]] == [1] * 15
    assert isinstance(answers[15], PermissionError)
    assert node_deploy._row_reads == {}

    # Nothing is kept once the read has answered: the next request reads the rail anew
    await node_deploy.resolve_nodes(owner, ['acme.echo'])
    assert reads == ['acme.echo'] * 2


@pytest.mark.asyncio
async def test_a_draft_node_is_not_published_to_the_store(rail):
    with pytest.raises(ValueError, match='not approved for the store'):
        await _add(_conn(), _package(), deployTo='@public')

    assert await account.publish_of_app('org-1', 'node', 'acme.echo') == []


@pytest.mark.asyncio
async def test_an_upload_may_not_take_the_name_of_a_node_the_platform_seeds(rail):
    """A seeded node keeps its name: an upload under it is refused, and no version is added beside the seed's."""
    from ai.account.seed_apps import SEED_COMMENT, SYSTEM_ACTOR

    seed = {'kind': 'node', 'nodeId': 'acme.echo', 'module': 'acme__echo', 'sha256': '0' * 64}
    await account.deployments_publish('org-1', 'acme.echo', seed, SYSTEM_ACTOR, comment=SEED_COMMENT, state='ready')

    with pytest.raises(ValueError, match='acme.echo is a node the platform provides'):
        await _add(_conn(), _package())

    assert [entry['version'] for entry in await _versions()] == [1]


@pytest.mark.asyncio
async def test_an_upload_may_not_take_a_manifest_seeded_node_name_even_without_rows(rail, monkeypatch):
    """A node listed in seed/nodes.json keeps its name even when no seeded version row exists in the rail."""
    monkeypatch.setattr('ai.account.seed_nodes.seeded_node_ids', lambda: frozenset({'acme.echo'}))

    with pytest.raises(ValueError, match='acme.echo is a node the platform provides'):
        await _add(_conn(), _package())

    assert not await _versions()


@pytest.mark.asyncio
async def test_an_upload_may_not_carry_the_comment_the_platform_marks_its_seeds_with(rail):
    """The seed mark is the platform's: an upload that carried it would close its own name to every later upload."""
    from ai.account.seed_apps import SEED_COMMENT

    with pytest.raises(ValueError, match='comment may not be'):
        await _add(_conn(), _package(), comment=SEED_COMMENT)

    assert not await _versions()

    # Any other comment is the caller's own, and is stored
    await _add(_conn(), _package(), comment='first cut')
    (entry,) = await _versions()
    assert entry['comment'] == 'first cut'


def _replace_with_a_member_who_may_not_publish(conn):
    """A second `auth` on the connection: another member of the same org, on the same team, without node.publish."""
    conn._account_info = SimpleNamespace(
        userId='u2',
        displayName='u2',
        email='u2@example.com',
        devTeam='t1',
        organization={
            'id': 'org-1',
            'developerId': 'acme',
            'permissions': [],
            'teams': [{'id': 't1', 'name': 'research', 'permissions': []}],
        },
        sysPermissions=[],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('read', ['summary_record', 'deployments_versions'])
async def test_an_upload_is_refused_when_the_session_changes_while_the_node_is_checked(rail, monkeypatch, read):
    """The permission is checked on one session: a session that replaces it during a read stores nothing under its name."""
    from ai.modules.task.types import SessionChanged

    conn = _conn()
    if read == 'summary_record':
        real_summary = node_deploy.summary_record

        def replaced_summary(node):
            _replace_with_a_member_who_may_not_publish(conn)
            return real_summary(node)

        monkeypatch.setattr(node_deploy, 'summary_record', replaced_summary)
    else:
        real_versions = account.deployments_versions

        async def replaced_versions(*args, **kwargs):
            rows = await real_versions(*args, **kwargs)
            _replace_with_a_member_who_may_not_publish(conn)
            return rows

        monkeypatch.setattr(account, 'deployments_versions', replaced_versions)

    with pytest.raises(SessionChanged, match='nothing was added'):
        await _add(conn, _package())

    assert not await _versions()


@pytest.mark.asyncio
@pytest.mark.parametrize('held', [['task.monitor'], ['task.control'], ['pipeline.publish', 'app.publish']])
async def test_a_caller_without_node_publish_cannot_upload(rail, held):
    """Uploading a node needs node.publish on a team: running tasks, or publishing another kind, is not enough."""
    conn = _conn(teams=[{'id': 't1', 'name': 'research', 'permissions': held}])

    with pytest.raises(PermissionError, match="Permission 'node.publish' denied"):
        await _add(conn, _package())

    assert await _versions() == []


@pytest.mark.asyncio
@pytest.mark.parametrize('data', [None, b'', 'text'])
async def test_an_upload_without_a_binary_package_is_refused(rail, data):
    with pytest.raises(ValueError, match='binary frame'):
        await _add(_conn(), data)


@pytest.mark.asyncio
async def test_an_org_without_a_developer_id_cannot_upload(rail):
    with pytest.raises(node_deploy.NodePackageInvalid, match='registered developer id'):
        await _add(_conn(developer_id=None), _package())


@pytest.mark.asyncio
async def test_a_package_over_the_size_limit_is_refused(rail, monkeypatch):
    monkeypatch.setattr(node_deploy, '_ZIP_MAX_ZIPPED', 10)

    with pytest.raises(node_deploy.NodePackageInvalid, match='over the'):
        await _add(_conn(), _package())


@pytest.mark.asyncio
async def test_a_package_for_another_node_contract_is_refused(rail):
    other = CONST_NODES_CONTRACT + 1
    with pytest.raises(node_deploy.NodePackageInvalid, match=f'node contract {other}'):
        await _add(_conn(), _package(marker={'name': 'acme__echo', 'contract': other}))


@pytest.mark.parametrize(
    'package, refusal',
    [
        (lambda: b'not a zip', 'not a zip'),
        (lambda: _package(services={'node': 'cpp'}), r'a C\+\+ node cannot be uploaded'),
        (lambda: _package(services={'protocol': 'acme.other://'}), 'protocol must be acme.echo://'),
        (lambda: _package(services={'path': 'nodes.elsewhere'}), 'path must be nodes.acme__echo'),
        (lambda: _package(module='other__echo'), 'must be acme.<name>'),
        (lambda: _package(module='webhook'), 'must be acme.<name>'),
        (lambda: _package(files={'../escape.py': ''}), 'unsafe path'),
        (lambda: _package(files={'other/stray.py': ''}), 'one folder, the node'),
        (lambda: _package(symlink='link'), 'symlink'),
        (lambda: _package(marker={}, files={'.rrnode': None}), 'no .rrnode marker'),
        (lambda: _package(files={'services.json': None}), 'no services.json'),
        (lambda: _package(services={'icon': '../../icon.svg'}), 'must be a file inside the node'),
        (lambda: _package(services={'icon': 'missing.svg'}), 'is not in the package'),
        (lambda: _package(files={'echo.svg': '<svg><script>alert(1)</script></svg>'}), 'holds <script>'),
        (lambda: _package(files={'echo.svg': '<svg><image href="#x" onerror="alert(1)"/></svg>'}), 'sets onerror'),
        (
            lambda: _package(files={'echo.svg': '<svg><foreignObject><div/></foreignObject></svg>'}),
            'holds <foreignobject>',
        ),
        (lambda: _package(files={'echo.svg': '<svg><use href="javascript:alert(1)"/></svg>'}), 'sets href'),
        (lambda: _package(files={'echo.svg': PI_BREAKOUT}), 'other than SVG elements'),
        (lambda: _package(files={'echo.svg': '<svg><style>body{display:none}</style></svg>'}), 'holds <style>'),
        (lambda: _package(files={'echo.svg': '<svg><rect fill="url(https://evil.example/x)"/></svg>'}), 'sets fill'),
        (lambda: _package(files={'echo.svg': '<!DOCTYPE svg [<!ENTITY a "a">]><svg/>'}), 'other than SVG elements'),
        (
            lambda: _package(
                files={'echo.svg': '<svg xmlns="http://www.w3.org/2000/svg"><!--><b>x</b>--><path d="M0 0"/></svg>'}
            ),
            'other than SVG elements',
        ),
        (lambda: _package(files={'echo.svg': '<svg><image href="https://evil.example/x.png"/></svg>'}), 'sets href'),
        (lambda: _package(files={'echo.svg': 'not svg'}), 'is not SVG'),
        (
            lambda: _package(files={'requirements.txt': '-i https://evil.example/simple\nrequests'}),
            'not a package name',
        ),
        (lambda: _package(files={'requirements.txt': 'pkg @ https://evil.example/pkg.whl'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': './vendor/pkg'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'pkg @ file:/tmp/pkg'}), 'not a package name'),
        (lambda: _package(files={'REQUIREMENTS.TXT': '--index-url https://evil.example/simple'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'C:\\wheels\\pkg.whl'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'vendor/pkg.whl'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'demo @ /tmp/demo.whl'}), 'not a package name'),
        # uv reads a # with no space before it as part of a path, never as a comment
        (lambda: _package(files={'requirements.txt': 'demo#/../../../tmp/demo'}), 'not a package name'),
        # uv expands ${NAME} at install time, wherever it stands in the line
        (lambda: _package(files={'requirements.txt': '${HOME}'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'requests\n  demo${X}'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'demo==${X}'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'demo[${X}]>=1'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'demo ; python_version > "${X}"'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': 'demo#${X}'}), 'not a package name'),
        (lambda: _package(files={'requirements-gpu.txt': '${X}'}), 'not a package name'),
        (lambda: _package(files={'overrides.txt': '${X}'}), 'not a package name'),
        (
            lambda: _package(files={'acme__echo/helper/requirements.txt': 'requests'}),
            'requirements go at the top of the node',
        ),
        (
            lambda: _package(files={'acme__echo/helper/overrides.txt': 'requests'}),
            'requirements go at the top of the node',
        ),
        (lambda: _package(files={'overrides.txt': '-r /etc/shared/pins.in'}), 'not a package name'),
        (lambda: _package(files={'overrides.txt': 'pkg @ https://evil.example/pkg.whl'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': '\ufeff-r evil.txt\n'}), 'not a package name'),
        (lambda: _package(files={'overrides.txt': '\ufeff--no-index\n'}), 'not a package name'),
        (lambda: _package(files={'requirements.txt': '# ok\n\ufeff-r evil.txt\n'}), 'not a package name'),
        (lambda: _package(files={'acme__echo/services.json.': '{"node": "cpp"}'}), r'ends in "\." or a space'),
        (lambda: _package(files={'echo.svg ': '<svg/>'}), r'ends in "\." or a space'),
        (
            lambda: _package(files={'acme__echo/services.x.json/services.json': '{"node": "cpp"}'}),
            'folder named services',
        ),
        (lambda: _package(files={'services.json': '{"protocol": '}), 'is not valid JSON'),
        (lambda: _package(marker=['not', 'an', 'object']), 'is not a JSON object'),
        (
            lambda: _package(files={'echo.svg': None, 'C:evil.svg': '<svg/>'}, services={'icon': 'C:evil.svg'}),
            "may not contain ':'",
        ),
        (lambda: _package(module='acme__Echo'), 'in lowercase'),
        (lambda: _package(files={'acme__echo/./services.json': '{"node": "cpp"}'}), r'empty, "\." or "\.\." segment'),
        (lambda: _package(files={'acme__echo//IGlobal.py': ''}), r'empty, "\." or "\.\." segment'),
        (lambda: _package(files={'ECHO.SVG': '<svg/>'}), 'two entries with the same path'),
        (
            lambda: _package(
                files={'\u017fervices.json': '{"protocol": "webhook://", "node": "python", "path": "nodes.webhook"}'}
            ),
            'two entries with the same path',
        ),
        (lambda: _package(files={'caf\u00e9.txt': 'a', 'cafe\u0301.txt': 'b'}), 'two entries with the same path'),
        (
            lambda: _package(
                files={
                    'services.json': None,
                    '\u017fervices.json': '{"protocol": "webhook://", "node": "python", "path": "nodes.webhook"}',
                }
            ),
            'protocol must be acme.echo://',
        ),
        (
            lambda: _package(
                files={
                    '\u017fervices.extra.json': '{"protocol": "webhook://", "node": "python", "path": "nodes.webhook"}'
                }
            ),
            'one services file',
        ),
        (
            lambda: _package(files={'acme__echo/\u017fervices.x.json/services.json': '{"node": "cpp"}'}),
            'folder named services',
        ),
        (
            lambda: _package(files={'echo.svg': '<svg><rect style="position:fixed;inset:0;z-index:9"/></svg>'}),
            'sets style',
        ),
        (lambda: _package(files={'echo.svg': '<svg><rect class="fixed inset-0"/></svg>'}), 'sets class'),
        (lambda: _package(files={'echo.svg': '<svg><rect fill="URL(https://evil.example/x)"/></svg>'}), 'sets fill'),
        (
            lambda: _package(files={'echo.svg': '<svg><rect style="fill:u\\72l(https://evil.example/x)"/></svg>'}),
            'sets style',
        ),
        (
            lambda: _package(
                files={'echo.svg': '<svg viewBox="0 0 24 24" overflow="visible"><rect width="200" height="200"/></svg>'}
            ),
            'sets overflow',
        ),
        (
            lambda: _package(files={'echo.svg': '<svg viewBox="0 0 24 24"><svg overflow="visible"/></svg>'}),
            'sets overflow',
        ),
        (
            lambda: _package(
                files={
                    'echo.svg': '<svg viewBox="0 0 24 24" transform="scale(1000)"><rect width="24" height="24"/></svg>'
                }
            ),
            'sets transform',
        ),
        (
            lambda: _package(files={'echo.svg': '<svg viewBox="0 0 24 24" pointer-events="all"/>'}),
            'sets pointer-events',
        ),
        (lambda: _package(files={'echo.svg': '<svg viewBox="0 0 24 24" cursor="pointer"/>'}), 'sets cursor'),
        (lambda: _package(files={'echo.svg': '<svg viewBox="0 0 24 24" display="none"/>'}), 'sets display'),
        (lambda: _package(files={'acme__echo/_depends_hooks.py': ''}), 'holds a _depends_hooks.py'),
        (lambda: _package(files={'acme__echo/sub/_DEPENDS_HOOKS.PY': ''}), 'holds a _depends_hooks.py'),
        (lambda: _package(files={'acme__echo/_depend\u017f_hook\u017f.py': ''}), 'holds a _depends_hooks.py'),
        (lambda: _package(files={'acme__echo/sub/_depends_hoo\u212as.py': ''}), 'holds a _depends_hooks.py'),
        (lambda: _package(files={'echo_.svg': '<svg/>', 'echo?.svg': '<svg/>'}), 'path with one of'),
        (lambda: _package(files={'IGlobal*.py': ''}), 'path with one of'),
        (lambda: _package(files={'a"b|c<d>.txt': ''}), 'path with one of'),
        (lambda: _package(files={'IInstance.py': None}), 'has no IInstance.py'),
        (lambda: _package(files={'IInstance.py': None, 'acme__echo/impl/IInstance.py': ''}), 'has no IInstance.py'),
        (lambda: _package(files={'IGlobal.py': 'def beginGlobal(self:\n    pass\n'}), 'IGlobal.py does not compile'),
        (
            lambda: _package(files={'IInstance.py': None, 'acme__echo/IInstance/__init__.py': 'x = = 1\n'}),
            r'IInstance/__init__\.py does not compile',
        ),
        # The engine imports each by its dotted name, which a package folder answers as a module file does.
        # Failing first: only the IInstance package was compiled, so these three passed the upload
        (
            lambda: _package(files={'IGlobal.py': None, 'acme__echo/IGlobal/__init__.py': 'x = = 1\n'}),
            r'IGlobal/__init__\.py does not compile',
        ),
        (
            lambda: _package(files={'acme__echo/IValidator/__init__.py': 'x = = 1\n'}),
            r'IValidator/__init__\.py does not compile',
        ),
        (
            lambda: _package(files={'acme__echo/IEndpoint/__init__.py': 'x = = 1\n'}),
            r'IEndpoint/__init__\.py does not compile',
        ),
        (
            lambda: _package(
                files={
                    'services.extra.json': json.dumps(
                        {'protocol': 'acme.echo://', 'node': 'python', 'path': 'nodes.acme__echo', 'properties': []}
                    )
                }
            ),
            'one services file',
        ),
        (
            lambda: _package(
                files={
                    'services.json': '\ufeff'
                    + json.dumps(
                        {'protocol': 'acme.echo://', 'node': 'python', 'path': 'nodes.acme__echo', 'properties': []}
                    )
                }
            ),
            'UTF-8 BOM',
        ),
        (
            lambda: _package(files={'__MACOSX/._services.json': '\x00\x05\x16\x07'}),
            '__MACOSX/',
        ),
    ],
    ids=[
        'not-a-zip',
        'cpp',
        'protocol',
        'path',
        'outside-namespace',
        'bare-built-in',
        'traversal',
        'two-folders',
        'symlink',
        'no-marker',
        'no-services',
        'icon-dotdot',
        'icon-missing',
        'icon-script',
        'icon-handler',
        'icon-foreign-object',
        'icon-javascript-url',
        'icon-processing-instruction',
        'icon-style',
        'icon-outside-url',
        'icon-doctype',
        'icon-comment',
        'icon-outside-image',
        'icon-not-xml',
        'requirement-index',
        'requirement-url',
        'requirement-local-path',
        'requirement-file',
        'requirement-uppercase-file',
        'requirement-windows-path',
        'requirement-bare-relative-path',
        'requirement-direct-reference-to-a-path',
        'requirement-hash-path',
        'requirement-variable',
        'requirement-variable-joined',
        'requirement-variable-version',
        'requirement-variable-extra',
        'requirement-variable-marker',
        'requirement-variable-hash',
        'requirement-variable-other-file',
        'overrides-variable',
        'requirements-below-the-top',
        'overrides-below-the-top',
        'overrides-include',
        'overrides-url',
        'requirement-bom-include',
        'overrides-bom-flag',
        'requirement-line2-bom-include',
        'trailing-dot-definition',
        'trailing-space-icon',
        'definitions-folder',
        'services-not-json',
        'marker-not-object',
        'windows-drive-entry',
        'uppercase-module',
        'dot-segment',
        'empty-segment',
        'same-path-other-case',
        'same-path-long-s-services',
        'same-path-nfc-nfd',
        'long-s-services-alone-checked',
        'long-s-services-extra',
        'long-s-definitions-folder',
        'icon-fixed-style',
        'icon-class',
        'icon-uppercase-url',
        'icon-css-escape',
        'icon-overflow-attr',
        'icon-overflow-nested-svg',
        'icon-root-transform',
        'icon-pointer-events',
        'icon-cursor',
        'icon-display',
        'depends-hook',
        'depends-hook-nested-uppercase',
        'depends-hook-long-s',
        'depends-hook-kelvin-k',
        'windows-question-mark',
        'windows-asterisk',
        'windows-reserved',
        'no-instance',
        'instance-below-the-top',
        'syntax-error',
        'syntax-error-in-the-instance-package',
        'syntax-error-in-the-global-package',
        'syntax-error-in-the-validator-package',
        'syntax-error-in-the-endpoint-package',
        'two-definitions-of-one-type',
        'services-utf8-bom',
        'macos-finder-metadata',
    ],
)
@pytest.mark.asyncio
async def test_a_hostile_or_malformed_package_is_refused_and_adds_no_version(rail, package, refusal):
    with pytest.raises(node_deploy.NodePackageInvalid, match=refusal):
        await _add(_conn(), package())

    assert await _versions() == []


def test_a_python_source_over_the_size_limit_is_refused_before_it_is_compiled(monkeypatch):
    """A large source would build a huge syntax tree on the server: refused by size, never handed to compile()."""
    compiled = []
    real_compile = compile
    monkeypatch.setattr('builtins.compile', lambda *a, **k: compiled.append(a[1]) or real_compile(*a, **k))
    source = 'a = 1\n' * (1024 * 1024 // 6 + 1)  # just over 1 MiB of trivially valid lines

    with pytest.raises(node_deploy.NodePackageInvalid, match=r'IEndpoint\.py is over the 1 MiB limit'):
        node_deploy.inspect_package(_package(files={'IEndpoint.py': source}), 'acme')
    assert 'IEndpoint.py' not in compiled


def test_a_python_source_at_the_size_limit_is_still_compiled():
    """The limit refuses only what is over it: a source of exactly 1 MiB is checked as any other."""
    source = ('a = 1\n' * (1024 * 1024 // 6)).ljust(1024 * 1024, '#')

    node = node_deploy.inspect_package(_package(files={'IEndpoint.py': source}), 'acme')

    assert node['nodeId'] == 'acme.echo'


def test_an_instance_package_is_accepted_and_its_init_compiled():
    """The engine imports nodes.<module>.IInstance: a package of that name serves as well as a module."""
    compiled_ok = _package(
        files={'IInstance.py': None, 'acme__echo/IInstance/__init__.py': 'class IInstance:\n    pass\n'}
    )

    node = node_deploy.inspect_package(compiled_ok, 'acme')

    assert node['nodeId'] == 'acme.echo'


@pytest.mark.parametrize(
    'name',
    [
        'acme__echo/impl/util.py',
        'acme__echo/tests/fixture_broken.py',
        'acme__echo/IInstance/helpers.py',
        'acme__echo/templates/snippet.py',
    ],
)
def test_a_module_the_engine_does_not_import_by_name_is_neither_compiled_nor_size_limited(monkeypatch, name):
    """A fixture, a template or a helper may hold any text: only the modules the engine imports are checked."""
    compiled = []
    real_compile = compile
    monkeypatch.setattr('builtins.compile', lambda *a, **k: compiled.append(a[1]) or real_compile(*a, **k))
    package = _package(files={name: 'x = = 1\n' + '#' * (1024 * 1024)})

    node = node_deploy.inspect_package(package, 'acme')

    assert node['nodeId'] == 'acme.echo'
    assert name.split('/', 1)[1] not in compiled


@pytest.mark.parametrize(
    'source',
    [
        'x=' + '-' * 200000 + '1',  # the parser's stack runs out: MemoryError
        'x=' + '+'.join(['1'] * 200000),  # the compiler's recursion limit: RecursionError
        'x = 1\0\n',  # a null byte: refused by the compiler
    ],
    ids=['parser-stack', 'compiler-recursion', 'null-byte'],
)
def test_a_python_source_the_compiler_cannot_take_is_refused_as_an_invalid_package(source):
    """Whatever the compiler raises for a source it cannot take, the upload is refused naming the file."""
    with pytest.raises(Exception) as raised:
        node_deploy.inspect_package(_package(files={'IValidator.py': source}), 'acme')

    assert isinstance(raised.value, node_deploy.NodePackageInvalid), repr(raised.value)
    assert 'IValidator.py' in str(raised.value)


@pytest.mark.asyncio
async def test_the_package_is_inspected_off_the_event_loop(rail, monkeypatch):
    """Inspecting a package compiles its sources: done on a worker thread, so no other connection waits on it."""
    import threading

    seen = []

    def _inspect(data, developer_id):
        # Record the thread the inspection ran on, then refuse so nothing else runs
        seen.append(threading.get_ident())
        raise node_deploy.NodePackageInvalid('inspected')

    monkeypatch.setattr(node_deploy, 'inspect_package', _inspect)

    with pytest.raises(node_deploy.NodePackageInvalid, match='inspected'):
        await _add(_conn(), _package())

    assert seen and seen[0] != threading.get_ident()


def test_an_icon_that_is_only_a_drawing_is_kept():
    svg = (
        '<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
        '<defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs>'
        '<rect fill="url(#g)" style="opacity:.5; fill:#123; stroke-width:2"/><use xlink:href="#g"/>'
        '<rect fill=\'url("#g")\'/><rect stroke="url( #g)"/>'
        '<g transform="translate(1 2) scale(0.5)"><path d="M0 0h10v10z"/></g>'
        '<image href="data:image/png;base64,iVBORw0KGgo="/></svg>'
    )

    node = node_deploy.inspect_package(_package(files={'echo.svg': svg}), 'acme')

    assert node['icons'] == {'echo.svg': svg}


def test_a_requirement_that_names_a_package_is_kept():
    node = node_deploy.inspect_package(
        _package(
            files={
                'requirements.txt': '# pinned by the server\nrequests  # see https://pypi.org\n'
                'numpy[extra]; python_version>"3"'
            }
        ),
        'acme',
    )

    assert node['nodeId'] == 'acme.echo'


def _internal():
    from ai.account.models import RequestContext

    return RequestContext.internal('test')


# =============================================================================
# RESOLVE AND RUN
# =============================================================================


PIPELINE = {
    'schema': 2,
    'components': [{'id': 'w', 'provider': 'rocketride.webhook'}, {'id': 'e', 'provider': 'acme.echo'}],
}


@pytest.fixture
def engine(rail, monkeypatch):
    """What the engine answers for one published node's definition, over a node store that kept no expansion."""
    from ai.modules.task import node_store

    def entry(definition):
        return {'title': 'Echo', 'protocol': definition['protocol'], 'properties': {'p': 1}}

    monkeypatch.setattr(node_store, 'engine_entry', entry)
    monkeypatch.setattr(node_store, '_expanded', OrderedDict())
    return node_store


@pytest.mark.asyncio
async def test_a_run_resolves_the_version_its_callers_rung_serves(engine):
    await _add(_conn(), _package(), deployTo='@me')

    nodes = await engine.resolve(_caller('u1', []), PIPELINE)

    assert list(nodes) == ['acme.echo']
    assert (nodes['acme.echo']['version'], nodes['acme.echo']['module']) == (1, 'acme__echo')
    assert nodes['acme.echo']['schema'] == {'properties': {'p': 1}}


@pytest.mark.asyncio
async def test_a_run_naming_a_node_not_published_to_its_caller_is_refused(engine):
    await _add(_conn(), _package(), deployTo='@me')

    with pytest.raises(PermissionError, match='acme.echo is not published to you'):
        await engine.resolve(_caller('u2', []), PIPELINE)


@pytest.mark.asyncio
async def test_a_key_scoped_to_its_pipelines_still_resolves_their_nodes(engine):
    from ai.account.models import AccountInfo

    await _add(_conn(), _package(), deployTo='@me')
    caller = AccountInfo(
        userId='u1',
        organization={'id': 'org-1', 'name': 'Acme', 'developerId': 'acme', 'permissions': [], 'teams': []},
        endpoints=['acme.pipe.*'],
    )

    assert list(await engine.resolve(caller, PIPELINE)) == ['acme.echo']


@pytest.mark.asyncio
async def test_a_resolved_node_serves_the_lookups_of_its_request_alone(engine):
    import contextvars

    await _add(_conn(), _package(), deployTo='@me')
    nodes = await engine.resolve(_caller('u1', []), PIPELINE)

    def elsewhere():
        return engine.served('acme.echo'), engine.schema('acme.echo'), engine.custom()

    engine.use(nodes)

    assert engine.served('ACME.Echo')['path'] == 'nodes.acme__echo'
    assert engine.schema('acme.echo') == {'properties': {'p': 1}}
    assert [d['protocol'] for d in engine.custom()] == ['acme.echo://']
    # Another request (a fresh context) sees none of it
    assert contextvars.Context().run(elsewhere) == (None, None, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'target, reached, not_reached',
    [
        ('@me', ('u1', []), ('u2', [{'id': 't1', 'name': 'research', 'permissions': []}])),
        ('=team/t1', ('u2', [{'id': 't1', 'name': 'research', 'permissions': []}]), ('u3', [])),
    ],
    ids=['me', 'team'],
)
async def test_the_list_holds_every_node_published_to_the_caller_from_its_row(rail, target, reached, not_reached):
    await _add(_conn(), _package(), deployTo=target)

    nodes = await node_deploy.list_nodes(_caller(*reached))

    assert list(nodes) == ['acme.echo']
    listed = nodes['acme.echo']
    assert (listed['version'], listed['orgId'], listed['module']) == (1, 'org-1', 'acme__echo')
    assert listed['rung'] == ('me' if target == '@me' else 'team')
    # The summary the upload recorded, as the engine expanded the node's definition
    assert listed['summary']['protocol'] == 'acme.echo://' and listed['summary']['iconSvg'] == '<svg/>'
    assert listed['declaration'] is None and 'definition' in listed
    assert await node_deploy.list_nodes(_caller(*not_reached)) == {}


# ==== The list: every node the rail serves a caller, from the rows alone =================

ADMIN = {'userId': 'admin', 'display': 'admin', 'email': ''}


async def _version(org_id, node_id, *, state='ready', node=True):
    """A node version on the rail, its state set, with a node record (a summary of its own) unless ``node`` is False."""
    namespace, _, name = node_id.partition('.')
    artifact = {'kind': 'node', 'nodeId': node_id, 'module': f'{namespace}__{name}', 'sha256': f'sha-{node_id}'}
    record = {
        'nodeId': node_id,
        'module': artifact['module'],
        'sha256': artifact['sha256'],
        'summary': {'title': node_id, 'protocol': f'{node_id}://'},
    }
    metadata = {'node': record} if node else {}
    entry = await account.deployments_publish(org_id, node_id, artifact, ADMIN, metadata=metadata)
    version = int(entry['version'])
    if state != 'private':
        await account.set_artifact_state(org_id, node_id, version, state, ADMIN)
    return version


async def _bind(org_id, node_id, slot, version, state='enabled'):
    """Point ``slot`` (an audience string) of ``node_id`` at ``version``, its binding in ``state``."""
    from ai.account.audience import audience_fields

    await account.publish_set(org_id, 'node', node_id, audience_fields(slot), version, {}, ADMIN)
    if state != 'enabled':
        await account.publish_set_state(org_id, 'node', node_id, audience_fields(slot), state, ADMIN)


def _member(teams=('t1', 't2')):
    """u1 of org-1 (developer id acme), a member of ``teams`` in that order."""
    return _caller('u1', [{'id': team, 'name': team, 'permissions': []} for team in teams])


@pytest.mark.asyncio
async def test_the_list_takes_a_node_at_its_first_rung_me_then_the_first_team_then_org_then_public(rail):
    versions = [await _version('org-1', 'acme.echo') for _ in range(5)]
    await _bind('org-1', 'acme.echo', '@public', versions[0])
    await _bind('org-1', 'acme.echo', '=org/org-1', versions[1])
    await _bind('org-1', 'acme.echo', '=team/t2', versions[2])
    await _bind('org-1', 'acme.echo', '=team/t1', versions[3])
    await _bind('org-1', 'acme.echo', '=user/u1', versions[4])

    async def answer():
        listed = (await node_deploy.list_nodes(_member()))['acme.echo']
        return listed['rung'], listed['version']

    assert await answer() == ('me', versions[4])
    await _bind('org-1', 'acme.echo', '=user/u1', versions[4], state='removed')
    assert await answer() == ('team', versions[3])
    # The first team in the caller's order that serves the node answers
    await _bind('org-1', 'acme.echo', '=team/t1', versions[3], state='removed')
    assert await answer() == ('team', versions[2])
    await _bind('org-1', 'acme.echo', '=team/t2', versions[2], state='removed')
    assert await answer() == ('org', versions[1])
    await _bind('org-1', 'acme.echo', '=org/org-1', versions[1], state='removed')
    assert await answer() == ('public', versions[0])


@pytest.mark.asyncio
async def test_a_team_the_caller_is_no_member_of_serves_nothing(rail):
    version = await _version('org-1', 'acme.echo')
    await _bind('org-1', 'acme.echo', '=team/t9', version)

    assert await node_deploy.list_nodes(_member()) == {}


@pytest.mark.asyncio
async def test_the_callers_own_rungs_list_only_ids_of_the_callers_own_namespace(rail):
    version = await _version('org-1', 'zeta.thing')
    await _bind('org-1', 'zeta.thing', '=user/u1', version)

    assert await node_deploy.list_nodes(_member()) == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'state, review',
    [('disabled', 'ready'), ('enabled', 'failed')],
    ids=['disabled-binding', 'failed-version'],
)
async def test_a_binding_that_does_not_serve_is_left_out(rail, state, review):
    version = await _version('org-1', 'acme.echo', state=review)
    await _bind('org-1', 'acme.echo', '=user/u1', version, state=state)

    assert await node_deploy.list_nodes(_member()) == {}


@pytest.mark.asyncio
async def test_a_public_version_not_approved_is_left_out_and_an_internal_rung_serves_it(rail):
    version = await _version('org-1', 'acme.echo', state='private')
    await _bind('org-1', 'acme.echo', '@public', version)

    assert await node_deploy.list_nodes(_member()) == {}

    await _bind('org-1', 'acme.echo', '=org/org-1', version)
    assert (await node_deploy.list_nodes(_member()))['acme.echo']['rung'] == 'org'


async def _seeded_version(org_id, node_id, build):
    """A seeded node version: born 'ready', its build recording whether its files were all stored."""
    namespace, _, name = node_id.partition('.')
    module = f'{namespace}__{name}'
    artifact = {'kind': 'node', 'nodeId': node_id, 'module': module, 'sha256': f'sha-{node_id}-{build}'}
    record = {'nodeId': node_id, 'module': module, 'sha256': artifact['sha256'], 'summary': {'title': node_id}}
    metadata = {'node': record, 'build': {'status': build}}
    entry = await account.deployments_publish(org_id, node_id, artifact, ADMIN, metadata=metadata)
    version = int(entry['version'])
    await account.set_artifact_state(org_id, node_id, version, 'ready', ADMIN)
    return version


@pytest.mark.asyncio
@pytest.mark.parametrize('build', ['seeding', 'failed'])
@pytest.mark.parametrize('slot', ['=user/u1', '=team/t1', '=org/org-1'])
async def test_an_internal_rung_on_an_incomplete_seed_gives_way_to_the_next_rung(rail, slot, build):
    good = await _seeded_version('org-1', 'acme.echo', 'ok')
    bad = await _seeded_version('org-1', 'acme.echo', build)
    await _bind('org-1', 'acme.echo', '@public', good)
    await _bind('org-1', 'acme.echo', slot, bad)

    listed = (await node_deploy.list_nodes(_member()))['acme.echo']
    assert (listed['rung'], listed['version']) == ('public', good)
    served = await node_deploy._read_served_row(_member(), 'acme.echo')
    assert served['version'] == good


@pytest.mark.asyncio
@pytest.mark.parametrize('build', ['seeding', 'failed'])
async def test_an_incomplete_seed_alone_serves_nothing(rail, build):
    bad = await _seeded_version('org-1', 'acme.echo', build)
    await _bind('org-1', 'acme.echo', '=org/org-1', bad)

    assert await node_deploy.list_nodes(_member()) == {}
    assert await node_deploy._read_served_row(_member(), 'acme.echo') is None


@pytest.mark.asyncio
async def test_a_complete_seed_on_an_internal_rung_serves_before_public(rail):
    public = await _seeded_version('org-1', 'acme.echo', 'ok')
    own = await _seeded_version('org-1', 'acme.echo', 'ok')
    await _bind('org-1', 'acme.echo', '@public', public)
    await _bind('org-1', 'acme.echo', '=org/org-1', own)

    assert (await node_deploy.list_nodes(_member()))['acme.echo']['version'] == own
    assert (await node_deploy._read_served_row(_member(), 'acme.echo'))['version'] == own


@pytest.mark.asyncio
async def test_a_row_whose_version_records_no_node_is_left_out(rail):
    version = await _version('org-1', 'acme.echo', node=False)
    await _bind('org-1', 'acme.echo', '=user/u1', version)

    assert await node_deploy.list_nodes(_member()) == {}


def _saas_store(monkeypatch):
    """A SaaS store: the public rung of every org listed under '' (here org-1's and local's rows)."""
    listed = account.publish_list

    async def publish_list(org_id, kind, audiences):
        if org_id:
            return await listed(org_id, kind, audiences)
        return [*await listed('org-1', kind, audiences), *await listed('local', kind, audiences)]

    monkeypatch.setattr(account, 'publish_list', publish_list)
    monkeypatch.setattr(account, 'capabilities', ('saas',), raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize('owner, listed', [('org-1', ['acme.echo']), ('org-9', [])], ids=['owner', 'not-owner'])
async def test_a_public_row_counts_only_from_the_org_that_owns_its_namespace(rail, monkeypatch, owner, listed):
    version = await _version('org-1', 'acme.echo')
    await _bind('org-1', 'acme.echo', '@public', version)
    _saas_store(monkeypatch)
    owners = AsyncMock(return_value=owner)
    monkeypatch.setattr(account, 'get_org_of_developer_id', owners)
    stranger = SimpleNamespace(userId='x1', organization={'id': 'org-2', 'developerId': 'zeta', 'teams': []})

    assert sorted(await node_deploy.list_nodes(stranger)) == listed
    owners.assert_awaited_once_with('acme')


@pytest.mark.asyncio
async def test_with_no_caller_the_list_is_the_platform_orgs_public_nodes_alone(rail, monkeypatch):
    platform = await _version('local', 'rocketride.echo')
    await _bind('local', 'rocketride.echo', '@public', platform)
    other = await _version('org-1', 'acme.echo')
    await _bind('org-1', 'acme.echo', '@public', other)
    _saas_store(monkeypatch)

    nodes = await node_deploy.list_nodes(None)

    # The platform's node is listed by the name a pipeline uses for it
    assert sorted(nodes) == ['rocketride.echo'] and nodes['rocketride.echo']['nodeId'] == 'rocketride.echo'


@pytest.mark.asyncio
async def test_an_uploaded_row_with_no_summary_is_summarized_once_by_its_digest(rail, monkeypatch):
    # A version uploaded before rows held a summary: its definitions and icons only
    data = _package()
    node = node_deploy.inspect_package(data, 'acme')
    artifact = {'kind': 'node', 'nodeId': 'acme.echo', 'module': 'acme__echo', 'sha256': node['sha256']}
    entry = await account.deployments_publish('org-1', 'acme.echo', artifact, ADMIN, metadata={'node': node})
    await _bind('org-1', 'acme.echo', '=user/u1', int(entry['version']))
    monkeypatch.setattr(node_deploy, '_summaries', OrderedDict())
    calls = []
    real = node_deploy.summary_record
    monkeypatch.setattr(node_deploy, 'summary_record', lambda row: calls.append(row['sha256']) or real(row))

    first = await node_deploy.list_nodes(_member())
    second = await node_deploy.list_nodes(_member())

    assert first['acme.echo']['summary']['protocol'] == 'acme.echo://'
    assert second['acme.echo']['summary'] == first['acme.echo']['summary']
    assert calls == [node['sha256']]


def _misc(caller):
    """A MiscCommands connection of ``caller`` (test_cmd_misc's shape)."""
    from ai.modules.task.commands.cmd_misc import MiscCommands

    conn = MiscCommands.__new__(MiscCommands)
    conn._account_info = caller
    conn.build_response = lambda request, body=None: {'body': body}
    conn.debug_message = MagicMock()
    return conn


@pytest.mark.asyncio
async def test_the_catalogue_lists_a_node_to_its_callers_from_its_row_and_serves_it_alone_to_them(engine, monkeypatch):
    from ai.modules.task import services_catalog
    from ai.modules.task.commands.cmd_misc import MiscCommands
    from ai.modules.task.types import TaskError

    # The engine's own nodes: none here
    monkeypatch.setattr(services_catalog, '_engine_listing', ({}, {}, 7))
    await _add(_conn(), _package(), deployTo='@me')
    owner, other = _misc(_caller('u1', [])), _misc(_caller('u2', []))
    # The list is built from the rows: no definition is read, so no node is expanded
    expanded = []
    real = engine.expanded

    async def counted(node):
        expanded.append(node['nodeId'])
        return await real(node)

    monkeypatch.setattr(engine, 'expanded', counted)

    summary = (await MiscCommands.on_rrext_services(owner, {}))['body']

    assert expanded == []
    assert summary['version'] == 7
    listed = summary['services']['acme.echo']
    assert listed['protocol'] == 'acme.echo://' and listed['icon'] == '0' and 'iconSvg' not in listed
    assert summary['icons'] == {'0': '<svg/>'}
    assert (await MiscCommands.on_rrext_services(other, {}))['body']['services'] == {}

    # One node, for its caller: its full entry, as the engine expanded its definition, with no icon
    one = (await MiscCommands.on_rrext_services(owner, {'arguments': {'service': 'acme.echo'}}))['body']
    # With the digest of the version answered beside it: the row's, the one the list gave
    digest = listed.get('sha256')
    assert len(digest or '') == 64 and one.get('sha256') == digest
    assert {key: value for key, value in one.items() if key != 'sha256'} == {
        'title': 'Echo',
        'protocol': 'acme.echo://',
        'properties': {'p': 1},
    }
    assert expanded == ['acme.echo']
    with pytest.raises(ValueError, match="Service 'acme.echo' not found"):
        await MiscCommands.on_rrext_services(other, {'arguments': {'service': 'acme.echo'}})

    # Every node's full entry at once is no form a client can ask for
    with pytest.raises(TaskError, match='definitions is removed'):
        await MiscCommands.on_rrext_services(owner, {'arguments': {'definitions': True}})


@pytest.mark.asyncio
async def test_validate_sees_the_node_published_to_its_caller(engine, monkeypatch):
    from ai.modules.task.commands import cmd_misc
    from ai.modules.task.commands.cmd_misc import MiscCommands

    await _add(_conn(), _package(), deployTo='@me')
    seen = []
    monkeypatch.setattr(cmd_misc, 'validatePipeline', lambda payload, custom: seen.append(custom) or {})
    pipeline = {'schema': 2, 'components': [{'id': 'e', 'provider': 'acme.echo'}], 'source': 'e'}

    await MiscCommands.on_rrext_validate(_misc(_caller('u1', [])), {'arguments': {'pipeline': pipeline}})
    # The node config panel's form: one component
    component = {'version': 1, 'component': {'id': 'e', 'provider': 'acme.echo'}}
    await MiscCommands.on_rrext_validate(_misc(_caller('u1', [])), {'arguments': {'pipeline': component}})

    assert [[d['protocol'] for d in custom] for custom in seen] == [['acme.echo://'], ['acme.echo://']]
    with pytest.raises(PermissionError, match='acme.echo is not published to you'):
        await MiscCommands.on_rrext_validate(_misc(_caller('u2', [])), {'arguments': {'pipeline': pipeline}})


@pytest.mark.asyncio
async def test_the_config_panel_resolves_the_node_published_to_its_caller(engine, monkeypatch):
    from ai.modules.task.commands import cmd_misc
    from ai.modules.task.commands.cmd_misc import MiscCommands

    await _add(_conn(), _package(), deployTo='@me')

    class View(dict):
        params, param_keys, env_keys = {}, (), ()

        def to_dict(self):
            return dict(self)

        def path_of(self, key):
            return key

    def resolve_node_config(provider, config):
        # What the real resolver reads first: the node's schema, as this request serves it
        schema = engine.schema(provider)
        if schema is None:
            raise LookupError(f'unknown service {provider}')
        return View(schema)

    monkeypatch.setattr(cmd_misc, 'resolve_node_config', resolve_node_config)
    request = {'arguments': {'provider': 'acme.echo', 'config': {}}}

    with pytest.raises(PermissionError, match='acme.echo is not published to you'):
        await MiscCommands.on_rrext_resolve_config(_misc(_caller('u2', [])), request)
    view = await MiscCommands.on_rrext_resolve_config(_misc(_caller('u1', [])), request)
    assert view['body']['resolved'] == {'properties': {'p': 1}}


@pytest.mark.asyncio
async def test_an_uploaded_versions_requirement_files_are_stored_apart_from_its_package_unchanged(engine, monkeypatch):
    """They are in the version's dist/ folder byte for byte, and a run's are read from there, not the package."""
    from ai.account.deployment_backend import artifact_content_dir

    # Line ends a text read would change; a file that is no requirement file
    files = {'requirements.txt': 'requests>=2\r\nhttpx\r\n', 'overrides.txt': 'numpy<2\n', 'notes.txt': 'requests\n'}
    await _add(_conn(), _package(files=files), deployTo='@me')

    (entry,) = await _versions()
    dist = f'{artifact_content_dir(entry["artifactPath"])}/dist/'
    raw = Store.instance()._store
    assert await raw.list_files(dist) == [f'{dist}overrides.txt', f'{dist}requirements.txt', f'{dist}services.json']
    assert await raw.read_bytes(f'{dist}requirements.txt') == b'requests>=2\r\nhttpx\r\n'
    assert await raw.read_bytes(f'{dist}overrides.txt') == b'numpy<2\n'

    # The version a run resolves is read from those files
    monkeypatch.setattr(engine, '_requirements', OrderedDict())
    monkeypatch.setattr(node_deploy, 'read_package', AsyncMock(side_effect=AssertionError('the package was read')))
    nodes = await engine.resolve(_caller('u1', []), PIPELINE)
    assert await engine.requirement_files(nodes['acme.echo']) == {
        'overrides.txt': 'numpy<2\n',
        'requirements.txt': 'requests>=2\r\nhttpx\r\n',
    }


@pytest.mark.asyncio
async def test_a_version_stored_before_its_requirement_files_were_kept_apart_is_read_from_its_package(
    engine, monkeypatch
):
    from ai.account.deployment_backend import artifact_content_dir

    await _add(_conn(), _package(files={'requirements.txt': 'requests>=2\r\n'}), deployTo='@me')
    (entry,) = await _versions()
    # As an upload stored it before: the package alone
    raw = Store.instance()._store
    dist = f'{artifact_content_dir(entry["artifactPath"])}/dist/'
    await raw.delete_file(f'{dist}requirements.txt')
    assert await raw.list_files(dist) == [f'{dist}services.json']

    monkeypatch.setattr(engine, '_requirements', OrderedDict())
    nodes = await engine.resolve(_caller('u1', []), PIPELINE)
    assert await engine.requirement_files(nodes['acme.echo']) == {'requirements.txt': 'requests>=2\r\n'}


@pytest.mark.asyncio
async def test_a_version_uploaded_with_no_requirement_file_stores_none_and_has_none(engine, monkeypatch):
    from ai.account.deployment_backend import artifact_content_dir

    await _add(_conn(), _package(), deployTo='@me')

    (entry,) = await _versions()
    assert await Store.instance()._store.list_files(f'{artifact_content_dir(entry["artifactPath"])}/dist/') == [
        f'{artifact_content_dir(entry["artifactPath"])}/dist/services.json'
    ]
    monkeypatch.setattr(engine, '_requirements', OrderedDict())
    nodes = await engine.resolve(_caller('u1', []), PIPELINE)
    assert await engine.requirement_files(nodes['acme.echo']) == {}


@pytest.mark.asyncio
async def test_a_node_no_rung_serves_the_caller_is_refused_to_a_run_and_left_out_of_a_description(engine):
    await _add(_conn(), _package(), deployTo='@me')
    ghost = {'schema': 2, 'components': [{'id': 'e', 'provider': 'acme.echo'}, {'id': 'g', 'provider': 'acme.ghost'}]}

    with pytest.raises(PermissionError, match='acme.ghost is not published to you'):
        await engine.resolve(_caller('u1', []), ghost)
    assert list(await engine.resolve(_caller('u1', []), ghost, strict=False)) == ['acme.echo']


@pytest.mark.asyncio
async def test_a_node_the_engine_refuses_refuses_a_run_and_is_left_out_named_of_a_description(engine, monkeypatch):
    await _add(_conn(), _package(), deployTo='@me')
    await _add(_conn(), _package('acme__bad'), deployTo='@me')
    stand_in = engine.engine_entry

    def refusing(definition):
        if definition.get('protocol') == 'acme.bad://':
            raise ValueError('acme.bad: invalid definition')
        return stand_in(definition)

    monkeypatch.setattr(engine, 'engine_entry', refusing)
    warned = []
    monkeypatch.setattr(engine, 'warning', warned.append)
    both = {'schema': 2, 'components': [{'id': 'e', 'provider': 'acme.echo'}, {'id': 'b', 'provider': 'acme.bad'}]}

    # A run that names it is refused
    with pytest.raises(ValueError, match='invalid definition'):
        await engine.resolve(_caller('u1', []), both)
    # A description leaves it out, named
    assert list(await engine.resolve(_caller('u1', []), both, strict=False)) == ['acme.echo']
    assert warned == ['NODE_REFUSED: acme.bad v1 is not served: acme.bad: invalid definition']


@pytest.mark.asyncio
async def test_an_approved_node_on_the_store_serves_callers_of_every_org(engine, monkeypatch):
    from ai.account.app_deploy import handle_deploy_app
    from ai.modules.task.commands.cmd_pipe import DeployPipeCommands

    conn = _conn()
    conn.build_error = lambda request, message: {'success': False, 'message': message}
    await _add(conn, _package())
    pointer = DeployPipeCommands.__new__(DeployPipeCommands)
    pointer.__dict__.update(conn.__dict__)
    store = {'projectId': 'acme.echo', 'version': 1, 'teamId': '@public'}

    # The developer submits it for review; a version in review never goes public
    reply = await handle_deploy_app(conn, {'arguments': {'subcommand': 'submit', 'appId': 'acme.echo', 'version': 1}})
    assert reply.get('success', True), reply
    with pytest.raises(ValueError, match="state 'submit'"):
        await pointer._deploy_deploy({}, store)

    # The reviewer approves it, and the store serves it
    await account.set_artifact_state('org-1', 'acme.echo', 1, 'ready', {'userId': 'admin'})
    await pointer._deploy_deploy({}, store)
    member = _caller('u3', [])
    assert (await node_deploy.list_nodes(member))['acme.echo']['rung'] == 'public'
    monkeypatch.setattr(account, 'get_org_of_developer_id', AsyncMock(return_value='org-1'))
    stranger = SimpleNamespace(
        userId='x1', organization={'id': 'org-2', 'developerId': 'zeta', 'teams': []}, endpoints=None
    )
    nodes = await engine.resolve(stranger, PIPELINE)
    assert (nodes['acme.echo']['version'], nodes['acme.echo']['orgId']) == (1, 'org-1')

    # The list holds it too: a SaaS store lists the public rung of every org under ''
    _saas_store(monkeypatch)
    assert list(await node_deploy.list_nodes(stranger)) == ['acme.echo']


def test_a_requirement_comment_may_say_anything():
    """A real comment, at the line's start or after a space, is not read as a requirement."""
    text = '# see https://example.com/${X}\nrequests>=2  # not ./vendor, and ${HOME} is only words\n'
    assert node_deploy.inspect_package(_package(files={'requirements.txt': text}), 'acme')['nodeId'] == 'acme.echo'


@pytest.mark.asyncio
async def test_deploy_upload_concurrency_is_bounded_and_oversized_rejected_without_slot(rail, monkeypatch):
    """R09-C07-05-b2: concurrent uploads are bounded by deploy_upload_semaphore and oversized payloads reject immediately."""
    import asyncio
    import threading
    from ai.account import app_deploy
    from ai.account.pipe_bundle import read_pipe_bundle

    # Use a 2-slot upload semaphore on this loop
    sem = asyncio.Semaphore(2)
    monkeypatch.setattr(app_deploy, 'deploy_upload_semaphore', lambda: sem)

    # Part 1: 6 parallel valid node uploads (via memoryview) never exceed 2 concurrent inspect_package calls
    in_flight = 0
    peak = 0
    lock = threading.Lock()
    orig_inspect = node_deploy.inspect_package

    def tracked_inspect(data, dev_id):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        try:
            import time as _t

            _t.sleep(0.03)
            return orig_inspect(data, dev_id)
        finally:
            with lock:
                in_flight -= 1

    monkeypatch.setattr(node_deploy, 'inspect_package', tracked_inspect)
    pkg = _package()
    results = await asyncio.wait_for(
        asyncio.gather(*(_add(_conn(), memoryview(pkg)) for _ in range(6))),
        5,
    )
    assert len(results) == 6
    assert peak <= 2, f'Expected <= 2 concurrent uploads, saw {peak}'
    assert sem._value == 2

    # Part 2: Exhaust all upload slots; oversized memoryview frames still reject immediately without waiting
    await sem.acquire()
    await sem.acquire()
    try:
        monkeypatch.setattr(node_deploy, '_ZIP_MAX_ZIPPED', 16)
        monkeypatch.setattr(app_deploy, '_ZIP_MAX_ZIPPED', 16)
        oversized = memoryview(b'X' * 32)

        with pytest.raises(node_deploy.NodePackageInvalid, match='over the'):
            await asyncio.wait_for(_add(_conn(), oversized), 1)

        conn_app = _conn()
        conn_app.build_error = lambda request, message: {'success': False, 'message': message}
        res_app = await asyncio.wait_for(app_deploy.handle_app_add(conn_app, {'arguments': {'data': oversized}}), 1)
        assert res_app['success'] is False and 'upload cap' in res_app['message']

        with pytest.raises(ValueError, match='over the'):
            read_pipe_bundle(oversized)

        conn_pipe = _conn(teams=[{'id': 't1', 'name': 'research', 'permissions': ['task.control']}])
        with pytest.raises(ValueError, match='over the'):
            await asyncio.wait_for(
                conn_pipe._deploy_add_pipe({'arguments': {'data': oversized}}, {'data': oversized}),
                1,
            )

        # Oversized memoryview on on_rrext_submit also rejects immediately without copying
        from ai.modules.task.commands.cmd_submit import SubmitCommands
        from ai.modules.task.types import TaskError

        sub_conn = SubmitCommands.__new__(SubmitCommands)
        sub_conn._account_info = _caller('u1', ['task.data'])
        sub_conn._session_epoch = 1
        big_submit = memoryview(b'S' * 64)
        monkeypatch.setattr('ai.modules.task.commands.cmd_submit.CONST_SUBMIT_INLINE_MAX', 16)
        with pytest.raises(TaskError) as exc_info:
            await sub_conn.on_rrext_submit({'seq': 1, 'arguments': {'name': 'acme.p', 'data': big_submit}})
        assert exc_info.value.code == TaskError.PAYLOAD_TOO_LARGE
    finally:
        sem.release()
        sem.release()


@pytest.mark.asyncio
async def test_session_changed_while_waiting_on_upload_semaphore_refuses_app_node_and_pipe(rail, monkeypatch):
    """R09-C07-05-b2 (R314): a session swap while waiting for an upload slot raises SessionChanged before any write."""
    import asyncio
    from ai.account import app_deploy
    from ai.modules.task.types import SessionChanged

    sem = asyncio.Semaphore(1)
    monkeypatch.setattr(app_deploy, 'deploy_upload_semaphore', lambda: sem)
    await sem.acquire()  # block all upload waiters

    # 1. App door
    conn_app = _conn()
    conn_app._session_epoch = 1
    conn_app.build_error = lambda req, msg: {'success': False, 'message': msg}
    app_task = asyncio.create_task(
        app_deploy.handle_app_add(conn_app, {'arguments': {'data': memoryview(b'PK\x05\x06' + b'\x00' * 18)}})
    )
    # 2. Node door
    conn_node = _conn()
    conn_node._session_epoch = 1
    node_task = asyncio.create_task(_add(conn_node, memoryview(_package())))
    # 3. Pipe door
    conn_pipe = _conn(teams=[{'id': 't1', 'name': 'research', 'permissions': ['task.control']}])
    conn_pipe._session_epoch = 1
    pipe_task = asyncio.create_task(
        conn_pipe._deploy_add_pipe(
            {'arguments': {'data': memoryview(b'PK\x05\x06' + b'\x00' * 18)}},
            {'data': memoryview(b'PK\x05\x06' + b'\x00' * 18)},
        )
    )

    for _ in range(5):
        await asyncio.sleep(0)
    assert not app_task.done() and not node_task.done() and not pipe_task.done()

    # Replace sessions on all three connections before releasing the upload slot
    for c in (conn_app, conn_node, conn_pipe):
        c._account_info = _caller('other-user', [])
        c._session_epoch = 2
    sem.release()

    for t in (app_task, node_task, pipe_task):
        with pytest.raises(SessionChanged):
            await asyncio.wait_for(t, 2)
    assert sem._value == 1


@pytest.mark.asyncio
async def test_streamed_zip_digest_matches_content_digest_and_requirement_extract_skips_other_files(rail, monkeypatch):
    """R09-C07-05-b2: streamed _zip_digest matches content_digest(node_files), and write_requirement_files reads only reqs."""
    import io
    import zipfile
    from ai.common.node_packages import _zip_digest, content_digest, node_files

    pkg = _package(files={'big_asset.bin': 'Z' * 10000, 'requirements.txt': 'requests\n'})
    with zipfile.ZipFile(io.BytesIO(pkg)) as zf:
        assert _zip_digest(zf, 'acme__echo') == content_digest(node_files(zf, 'acme__echo'))

    # Verify write_requirement_files never calls archive.read() on non-requirement files
    read_names = []
    orig_read = zipfile.ZipFile.read

    def spy_read(self, name, *args, **kwargs):
        read_names.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return orig_read(self, name, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, 'read', spy_read)
    entry = {'artifactPath': 'orgs/org-1/files/.deployments/acme.echo/v1-abc/artifact.json'}
    await node_deploy.write_requirement_files(entry, 'acme__echo', memoryview(pkg))
    assert read_names == ['acme__echo/requirements.txt']


@pytest.mark.asyncio
async def test_oss_list_nodes_scans_once_and_coalesces_concurrent_callers(rail, monkeypatch):
    """R09-C07-02-b1: OSS list_nodes combines own + @public into 1 publish_list scan and single-flights concurrent callers."""
    import asyncio

    v1 = await _version('org-1', 'acme.echo')
    await _bind('org-1', 'acme.echo', '@public', v1)
    v2 = await _version('org-1', 'acme.echo')
    await _bind('org-1', 'acme.echo', '=user/u1', v2)

    orig_list = account.publish_list
    calls = 0
    gate = asyncio.Event()

    async def slow_list(org_id, kind, audiences):
        nonlocal calls
        calls += 1
        await gate.wait()
        return await orig_list(org_id, kind, audiences)

    monkeypatch.setattr(account, 'publish_list', slow_list)
    monkeypatch.setattr(account, 'capabilities', ('oss',), raising=False)

    tasks = [asyncio.create_task(node_deploy.list_nodes(_member())) for _ in range(10)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*tasks)

    assert calls == 1
    assert all(r['acme.echo']['version'] == v2 and r['acme.echo']['rung'] == 'me' for r in results)
    assert results[0] is not results[1]
    # Nothing cached past completion: next call reads fresh
    await node_deploy.list_nodes(_member())
    assert calls == 2


@pytest.mark.asyncio
async def test_uploaded_node_stores_definition_under_dist_not_inline_and_keeps_legacy_compat(engine):
    """R09-C07-02-b2: uploaded nodes keep meta.json lean (no inline services/icons) and read dist/services.json on demand."""
    from ai.account.deployment_backend import artifact_content_dir

    await _add(_conn(), _package(), deployTo='@me')
    (entry,) = await _versions()
    meta_node = entry['metadata']['node']
    assert 'services' not in meta_node
    assert 'icons' not in meta_node
    assert meta_node['definition'] == 'services.json'
    assert meta_node['uploaded'] is True
    assert meta_node['summary']['iconSvg'] == '<svg/>'
    assert node_deploy.is_uploaded(meta_node) is True

    # Definition lives under dist/services.json and resolves cleanly via cold definition_of + resolve_kinds
    dist_def = f'{artifact_content_dir(entry["artifactPath"])}/dist/services.json'
    raw_bytes = await Store.instance()._store.read_bytes(dist_def)
    assert b'acme.echo://' in raw_bytes

    raw_row = {**meta_node, 'artifactPath': entry['artifactPath']}
    authored = await engine.definition_of(raw_row)
    assert authored['protocol'] == 'acme.echo://'
    published, seeded = await engine.resolve_kinds(_caller('u1', []), PIPELINE)
    assert 'acme.echo' in published and not seeded
    exp = await engine.expanded(raw_row)
    assert exp['definition']['icon'].startswith('data:image/svg+xml;base64,')

    # Legacy inline row (pre-fix meta.json without definition/uploaded) still resolves
    legacy_row = {
        'nodeId': 'acme.echo',
        'module': 'acme__echo',
        'sha256': 'legacy',
        'services': {'services.json': {'protocol': 'acme.echo://', 'icon': 'echo.svg'}},
        'icons': {'echo.svg': '<svg/>'},
    }
    assert node_deploy.is_uploaded(legacy_row) is True
    assert (await engine.definition_of(legacy_row))['protocol'] == 'acme.echo://'
    assert engine._icon_of(legacy_row, {'icon': 'echo.svg'}) == '<svg/>'


@pytest.mark.asyncio
async def test_summary_cache_resists_scan_thrashing_and_coalesces_concurrent_misses(monkeypatch):
    """R09-C07-02-b3: SUMMARY_CACHE_SIZE matches 2048, avoids 0% scan thrashing, and coalesces concurrent misses."""
    import asyncio
    import threading

    assert node_deploy.SUMMARY_CACHE_SIZE == 2048

    monkeypatch.setattr(node_deploy, 'SUMMARY_CACHE_SIZE', 50)
    monkeypatch.setattr(node_deploy, '_summaries', OrderedDict())
    calls = 0

    def fake_summary(node):
        nonlocal calls
        calls += 1
        return {'summary': {'protocol': f'{node["nodeId"]}://'}}

    monkeypatch.setattr(node_deploy, 'summary_record', fake_summary)
    rows = [{'nodeId': f'acme.n{i}', 'sha256': f's{i}', 'services': {'services.json': {}}} for i in range(55)]
    for row in rows:
        assert await node_deploy._summary_of_row(row) == {'protocol': f'{row["nodeId"]}://'}
    calls = 0
    for _ in range(3):
        for row in rows:
            await node_deploy._summary_of_row(row)
    # Pure LRU has 0% hit rate on +10% overflow; scan-resistant index keeps >=70% hits
    assert 1.0 - (calls / (3 * len(rows))) >= 0.70

    # Concurrent misses for the same digest share one summary_record call
    monkeypatch.setattr(node_deploy, '_summaries', OrderedDict())
    started = threading.Event()
    release = threading.Event()
    concurrent_calls = 0

    def slow_summary(node):
        nonlocal concurrent_calls
        concurrent_calls += 1
        started.set()
        release.wait(timeout=5.0)
        return {'summary': {'protocol': 'acme.race://'}}

    monkeypatch.setattr(node_deploy, 'summary_record', slow_summary)
    race_row = {'nodeId': 'acme.race', 'sha256': 'race-sha', 'services': {'services.json': {}}}
    tasks = [asyncio.create_task(node_deploy._summary_of_row(race_row)) for _ in range(5)]
    await asyncio.to_thread(started.wait, 5.0)
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(*tasks)
    assert concurrent_calls == 1
    assert all(r == {'protocol': 'acme.race://'} for r in results)
    assert node_deploy._summarizing == {}

    # Waiter cancellation does not cancel shared computation for peer waiters; failures are not cached
    started.clear()
    release.clear()
    concurrent_calls = 0
    cancel_row = {'nodeId': 'acme.cancel', 'sha256': 'cancel-sha', 'services': {'services.json': {}}}
    t1 = asyncio.create_task(node_deploy._summary_of_row(cancel_row))
    t2 = asyncio.create_task(node_deploy._summary_of_row(cancel_row))
    await asyncio.to_thread(started.wait, 5.0)
    await asyncio.sleep(0)
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    release.set()
    assert await t2 == {'protocol': 'acme.race://'}
    assert concurrent_calls == 1 and node_deploy._summarizing == {}

    fail_calls = 0

    def failing_summary(node):
        nonlocal fail_calls
        fail_calls += 1
        raise RuntimeError('boom')

    monkeypatch.setattr(node_deploy, 'summary_record', failing_summary)
    fail_row = {'nodeId': 'acme.fail', 'sha256': 'fail-sha', 'services': {'services.json': {}}}
    assert await node_deploy._summary_of_row(fail_row) is None
    assert await node_deploy._summary_of_row(fail_row) is None
    assert fail_calls == 2 and 'fail-sha' not in node_deploy._summaries and node_deploy._summarizing == {}
