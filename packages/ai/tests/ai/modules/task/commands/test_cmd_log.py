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

"""cmd_log handler tests — the team-scope permission gate.

The reader itself is contract-tested in test_run_log_reader /
test_run_log_team; these tests pin what the COMMAND layer owns: THE SCOPE
IS THE KIND (teamId present = that team's deploy continuum, absent = the
caller's own dev stream; runKind is not a wire argument), per-subcommand permission
resolution against the ADDRESSED team ('task.monitor' reads,
'task.control' delete) with uniform denial for non-members, unscoped dev
requests keeping the original default-team check, and the derived scope
reaching the reader construction.
"""

import json
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.modules.task.commands.cmd_log as cmd_mod
import ai.modules.task.run_log as run_log
from ai.modules.task.commands.cmd_log import LogCommands
from ai.account.file_store import FileStore
from ai.account.models import resolve_team_permissions
from ai.account.store import Store, StorageError
from ai.account.store_providers.filesystem import FilesystemStore

from ..test_run_log import PROJECT, SOURCE, make_stamp, open_writer, output_event
from ..test_run_log_team import TEAM as TEAM_UUID
from ..test_run_log_team import open_deploy_writer


# ============================================================================
# Harness
# ============================================================================

TEAM = 'team-1'


def _account_info(*, teams=None, dev_team=TEAM, user_id='user-1'):
    """AccountInfo-shaped stub with an organization and teams."""
    return SimpleNamespace(
        userId=user_id,
        displayName='Rod C',
        email='rod@example.com',
        devTeam=dev_team,
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': teams
            if teams is not None
            else [{'id': TEAM, 'name': 'Production', 'permissions': ['task.control', 'task.monitor']}],
        },
        sysPermissions=[],
    )


def _make_conn(account_info):
    """A LogCommands instance with __init__ bypassed, real team-permission math."""
    conn = LogCommands.__new__(LogCommands)
    LogCommands.__init__(conn, 1, MagicMock(), MagicMock())
    conn._account_info = account_info
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()

    # Default-team check: recorded so tests can assert WHICH gate ran.
    conn.verify_permission = MagicMock()

    # Real team-permission semantics (mirrors TaskConn.verify_team_permission):
    # resolve against the ADDRESSED team, uniform denial.
    def verify_team_permission(self, team_id, perm):
        if perm not in resolve_team_permissions(self._account_info, team_id):
            raise PermissionError(f"Permission '{perm}' denied")

    conn.verify_team_permission = MethodType(verify_team_permission, conn)
    return conn


@pytest.fixture
def reader_stub(monkeypatch):
    """Replace RunLogReader in the module: capture construction, stub reads."""
    calls = {}

    class FakeReader:
        def __init__(self, store, owner, project_id, source, run_kind, *, version=None):
            calls['args'] = (owner, project_id, source)
            calls['run_kind'] = run_kind
            calls['owner'] = owner
            calls['version'] = version
            calls['reader'] = self
            self.chapters = AsyncMock(return_value={'chapters': [], 'completed': True})
            self.read = AsyncMock(return_value={'events': []})
            self.segment_raw = AsyncMock(return_value={'segment': 0, 'data': '', 'final': True})
            self.delete = AsyncMock(return_value={'deletedSegments': 1})

    monkeypatch.setattr(cmd_mod, 'RunLogReader', FakeReader)
    # The reader's store handle is irrelevant here — stub the singleton hop.
    monkeypatch.setattr(
        cmd_mod.Store, 'file_store', classmethod(lambda cls, ctx, client_id=None, root=None, declared=(): MagicMock())
    )
    return calls


def _args(**over):
    """Baseline team-scoped (deploy) read arguments; override per test."""
    base = {'projectId': 'proj-1', 'source': 'chat_1', 'teamId': TEAM}
    base.update(over)
    return base


# ============================================================================
# Scope inference
# ============================================================================


class TestScopeInference:
    @pytest.mark.asyncio
    async def test_team_scope_means_deploy(self, reader_stub):
        # The scope IS the kind: a teamId addresses the team's DEPLOY
        # continuum — no runKind on the wire.
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args())
        assert reader_stub['run_kind'] == 'deploy'

    @pytest.mark.asyncio
    async def test_no_team_means_own_dev_stream(self, reader_stub):
        # Unscoped = the caller's own dev stream, default-team permission
        # check, reader anchored at the caller with NO team scope.
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args(teamId=None))
        conn.verify_permission.assert_called_once_with('task.monitor')
        assert reader_stub['owner'] == '=user/user-1'
        assert reader_stub['run_kind'] == 'dev'

    @pytest.mark.asyncio
    async def test_a_team_audience_is_that_teams_deploy_stream(self, reader_stub):
        # A deployment row's teamId (its audience) passed back unchanged
        # addresses the team's deploy continuum, gated on that team
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args(teamId=f'=team/{TEAM}'))
        assert (reader_stub['owner'], reader_stub['run_kind']) == (f'=team/{TEAM}', 'deploy')

    @pytest.mark.asyncio
    async def test_the_callers_own_audience_is_their_personal_deploy_stream(self, reader_stub):
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args(teamId='=user/user-1'))
        conn.verify_permission.assert_called_once_with('task.monitor')
        assert (reader_stub['owner'], reader_stub['run_kind']) == ('=user/user-1', 'deploy')

    @pytest.mark.asyncio
    @pytest.mark.parametrize('audience', ['=user/other', '@public', '@me', '=team/t/x'])
    async def test_an_audience_this_reader_cannot_address_is_refused(self, reader_stub, audience):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError):
            await conn._log_chapters({}, _args(teamId=audience))
        assert 'run_kind' not in reader_stub

    @pytest.mark.asyncio
    async def test_the_orgs_run_logs_are_its_admins_and_each_members_own_lines(self, reader_stub):
        # An org-owned run (@org, an unattended @public) is read whole by the
        # org's admins; a member of the org reads only their own lines of it
        # (a stream with none of theirs reads as never logged); another org's
        # tree is refused like any permission miss
        body = (await _make_conn(_account_info())._log_chapters({}, _args(teamId='=org/org-1')))['body']
        assert (reader_stub['owner'], body['chapters']) == ('=org/org-1', [])
        reader_stub.clear()
        with pytest.raises(PermissionError):
            await _make_conn(_account_info())._log_chapters({}, _args(teamId='=org/org-2'))
        assert 'run_kind' not in reader_stub
        admin = _account_info()
        admin.organization['permissions'] = ['org.admin']
        await _make_conn(admin)._log_chapters({}, _args(teamId=None, owner='=org/org-1'))
        assert (reader_stub['owner'], reader_stub['run_kind']) == ('=org/org-1', 'deploy')
        with pytest.raises(PermissionError):
            await _make_conn(admin)._log_chapters({}, _args(teamId=None, owner='=org/another'))

    @pytest.mark.asyncio
    async def test_a_completed_me_run_replays_from_the_owner_its_row_carried(self, reader_stub):
        # The @me replay bug (plan 7.5): the task row of a personal deploy
        # names its BILLING team in teamId, its logs live in its owner's
        # tree. The reader takes the row's owner and reads the user's own
        # deploy continuum, whatever teamId says.
        conn = _make_conn(_account_info())
        await conn._log_read({}, _args(teamId=TEAM, owner='=user/user-1', runKind='deploy'))
        assert (reader_stub['owner'], reader_stub['run_kind']) == ('=user/user-1', 'deploy')
        conn.verify_permission.assert_called_once_with('task.monitor')

    @pytest.mark.asyncio
    async def test_another_users_owner_is_refused_and_a_team_owner_is_its_teams(self, reader_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(PermissionError):
            await conn._log_read({}, _args(teamId=None, owner='=user/user-2'))
        await conn._log_read({}, _args(teamId=None, owner=f'=team/{TEAM}', runKind='dev'))
        # A team owner is always the deploy continuum
        assert (reader_stub['owner'], reader_stub['run_kind']) == (f'=team/{TEAM}', 'deploy')
        with pytest.raises(ValueError):
            await conn._log_read({}, _args(teamId=None, owner='user-2'))

    @pytest.mark.asyncio
    async def test_a_pinned_versions_stream_is_its_own(self, reader_stub):
        # C.36: the version rides to the reader, which reads '...deploy.v000012'
        conn = _make_conn(_account_info())
        await conn._log_read({}, _args(version=12))
        assert (reader_stub['owner'], reader_stub['version']) == (f'=team/{TEAM}', 12)
        with pytest.raises(ValueError):
            await conn._log_read({}, _args(version='12'))

    @pytest.mark.asyncio
    async def test_run_kind_is_not_a_wire_argument(self, reader_stub):
        # runKind is ignored like any unknown argument: the scope alone
        # decides which continuum a request addresses.
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args(runKind='dev'))
        assert reader_stub['run_kind'] == 'deploy'


# ============================================================================
# Team permission resolution
# ============================================================================


class TestTeamGate:
    @pytest.mark.asyncio
    async def test_teammate_reads_the_deploy_stream(self, reader_stub):
        # task.monitor on the addressed team is the read right; the default-
        # team gate must NOT run (the TEAM is the scope, not the default).
        conn = _make_conn(_account_info())
        await conn._log_chapters({}, _args())
        conn.verify_permission.assert_not_called()
        assert reader_stub['owner'] == f'=team/{TEAM}'
        assert reader_stub['args'] == (f'=team/{TEAM}', 'proj-1', 'chat_1')
        assert reader_stub['run_kind'] == 'deploy'

    @pytest.mark.asyncio
    async def test_all_read_subcommands_take_the_team_scope(self, reader_stub):
        conn = _make_conn(_account_info())
        await conn._log_read({}, _args())
        assert reader_stub['owner'] == f'=team/{TEAM}'
        await conn._log_segment({}, _args(segment=0))
        assert reader_stub['owner'] == f'=team/{TEAM}'

    @pytest.mark.asyncio
    async def test_non_member_denied_uniformly(self, reader_stub):
        # A foreign/unknown team resolves to no permissions — the denial is
        # indistinguishable from a real team the caller cannot access.
        conn = _make_conn(_account_info())
        with pytest.raises(PermissionError):
            await conn._log_chapters({}, _args(teamId='team-elsewhere'))

    @pytest.mark.asyncio
    async def test_monitor_only_member_cannot_delete(self, reader_stub):
        # Delete is destructive: task.control on the team, not just monitor.
        info = _account_info(teams=[{'id': TEAM, 'name': 'Production', 'permissions': ['task.monitor']}])
        conn = _make_conn(info)
        await conn._log_chapters({}, _args())  # reads still fine
        with pytest.raises(PermissionError):
            await conn._log_delete({}, _args(all=True))

    @pytest.mark.asyncio
    async def test_controller_deletes_the_team_stream(self, reader_stub):
        conn = _make_conn(_account_info())
        result = await conn._log_delete({}, _args(all=True))
        assert result['body'] == {'deletedSegments': 1}
        assert reader_stub['owner'] == f'=team/{TEAM}'


# ============================================================================
# Delete all: the server's logSeq watermark for the stream
# ============================================================================


class TestDeleteAllWatermark:
    """``all: true`` drops the server's delivered-``logSeq`` watermark of the stream unless a writer is live on it."""

    SCOPE = 'team-x'
    STREAM = 'proj-1.chat_1.deploy'

    @pytest.fixture
    def conn(self, reader_stub, monkeypatch):
        """A controller's connection whose reader names one stream, with that stream's watermark seeded."""
        scope, stream = self.SCOPE, self.STREAM

        class ScopedReader:
            def __init__(self, *args, **kwargs):
                self._scope_id = scope
                self._stream = stream
                self.delete = AsyncMock(return_value={'deletedSegments': 3})

        monkeypatch.setattr(cmd_mod, 'RunLogReader', ScopedReader)
        monkeypatch.setattr(cmd_mod, 'WRITERS', {})
        conn = _make_conn(_account_info())
        self.key = cmd_mod.writer_key(scope, stream)
        conn._server = SimpleNamespace(_continuum_seq_watermarks={self.key: 42, 'team-x/other.stream.deploy': 7})
        return conn

    @pytest.mark.asyncio
    async def test_delete_all_with_no_writer_drops_the_streams_watermark(self, conn):
        """No writer: the stream's watermark is gone, another stream's is kept."""
        result = await conn._log_delete({}, _args(all=True))
        assert result['body'] == {'deletedSegments': 3}
        assert conn._server._continuum_seq_watermarks == {'team-x/other.stream.deploy': 7}

    @pytest.mark.asyncio
    async def test_delete_all_with_a_writer_that_is_no_longer_live_drops_the_watermark(self, conn, monkeypatch):
        """A registered writer that has ended does not hold the watermark."""
        monkeypatch.setattr(cmd_mod, 'WRITERS', {self.key: SimpleNamespace(is_live=False)})
        await conn._log_delete({}, _args(all=True))
        assert self.key not in conn._server._continuum_seq_watermarks

    @pytest.mark.asyncio
    async def test_delete_all_while_a_writer_is_live_keeps_the_watermark(self, conn, monkeypatch):
        """A live writer goes on above its sequence, so the watermark that guards it stays."""
        monkeypatch.setattr(cmd_mod, 'WRITERS', {self.key: SimpleNamespace(is_live=True)})
        await conn._log_delete({}, _args(all=True))
        assert conn._server._continuum_seq_watermarks[self.key] == 42

    @pytest.mark.asyncio
    async def test_delete_before_a_time_keeps_the_watermark(self, conn):
        """Only ``all: true`` drops the watermark; a cutoff delete leaves it."""
        await conn._log_delete({}, _args(beforeTime=100.0))
        assert conn._server._continuum_seq_watermarks[self.key] == 42


# ============================================================================
# Delete arguments
# ============================================================================


class TestDeleteArguments:
    """Delete takes its flags and its scope only as their real types: a value of another type never deletes."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize('flag', ['false', 'true', '', 0, 1, [], {'x': 1}])
    async def test_all_that_is_not_a_boolean_is_refused(self, reader_stub, flag):
        """An ``all`` that is not a real boolean is refused before any reader is built."""
        # A string 'false' is truthy: taken loosely it would wipe the stream and win over the cutoff
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='all must be a boolean'):
            await conn._log_delete({}, _args(beforeTime=100.0, all=flag))
        assert 'reader' not in reader_stub

    @pytest.mark.asyncio
    @pytest.mark.parametrize('cutoff', ['100', True, [100], float('nan'), float('inf')])
    async def test_a_cutoff_that_is_not_a_finite_number_is_refused(self, reader_stub, cutoff):
        """A ``beforeTime`` that is a string, a bool, a list or not finite is refused before any reader is built."""
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='beforeTime must be a finite number'):
            await conn._log_delete({}, _args(beforeTime=cutoff))
        assert 'reader' not in reader_stub

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('scope', 'message'),
        [
            ({'teamId': None, 'runKind': 'Deploy'}, "runKind must be 'dev' or 'deploy'"),
            ({'teamId': None, 'runKind': 'live'}, "runKind must be 'dev' or 'deploy'"),
            ({'teamId': None, 'runKind': 1}, "runKind must be 'dev' or 'deploy'"),
            ({'teamId': None, 'owner': 0}, 'owner must be a string'),
            ({'teamId': 0}, 'teamId must be a string'),
            ({'teamId': None, 'projectId': 7}, 'projectId must be a string'),
            ({'teamId': None, 'source': ['chat_1']}, 'source must be a string'),
        ],
    )
    async def test_a_scope_argument_of_the_wrong_kind_is_refused(self, reader_stub, scope, message):
        """Each scope argument of the wrong type or value is refused by its own message before any reader is built."""
        # Taken loosely each of these falls back to the caller's own dev stream and deletes it
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match=message):
            await conn._log_delete({}, _args(all=True, **scope))
        assert 'reader' not in reader_stub

    @pytest.mark.asyncio
    async def test_real_flags_reach_the_reader_unchanged(self, reader_stub):
        """A real cutoff and a real ``all`` reach the reader's delete exactly as given, with the scope they name."""
        conn = _make_conn(_account_info())
        await conn._log_delete({}, _args(beforeTime=100, all=False))
        reader_stub['reader'].delete.assert_awaited_once_with(before_time=100, delete_all=False)
        await conn._log_delete({}, _args(teamId=None, runKind='deploy', all=True, beforeTime=None))
        reader_stub['reader'].delete.assert_awaited_once_with(before_time=None, delete_all=True)
        assert (reader_stub['owner'], reader_stub['run_kind']) == ('=user/user-1', 'deploy')

    @pytest.mark.asyncio
    async def test_neither_a_cutoff_nor_all_is_refused(self, reader_stub):
        """A delete that names neither a cutoff nor ``all: true`` is refused before any reader is built."""
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='Either beforeTime or all is required'):
            await conn._log_delete({}, _args(all=False, beforeTime=None))
        assert 'reader' not in reader_stub


# ============================================================================
# API key endpoints scope
# ============================================================================


def _scoped_info(endpoints, developer_id='acme'):
    """A team member whose API key is scoped to ``endpoints``, in an org with ``developer_id``."""
    info = _account_info()
    info.organization['developerId'] = developer_id
    info.endpoints = endpoints
    return info


class TestEndpointScope:
    @pytest.mark.asyncio
    async def test_a_stream_inside_the_scope_is_readable(self, reader_stub):
        # The stream of acme.proj-1.chat_1 is exactly what the key names.
        conn = _make_conn(_scoped_info(['acme.proj-1.chat_1']))
        await conn._log_read({}, _args())
        assert reader_stub['args'] == (f'=team/{TEAM}', 'proj-1', 'chat_1')

    @pytest.mark.asyncio
    async def test_a_pipe_wildcard_admits_every_source(self, reader_stub):
        conn = _make_conn(_scoped_info(['acme.proj-1.*']))
        await conn._log_chapters({}, _args(source='webhook_1'))
        assert reader_stub['args'] == (f'=team/{TEAM}', 'proj-1', 'webhook_1')

    @pytest.mark.asyncio
    async def test_a_stream_outside_the_scope_is_denied_on_every_subcommand(self, reader_stub):
        # task.monitor/task.control on the team are held; the scope alone
        # refuses, and no reader is built for the foreign stream.
        conn = _make_conn(_scoped_info(['acme.proj-1.chat_1']))
        for handler, extra in (
            (conn._log_chapters, {}),
            (conn._log_read, {}),
            (conn._log_segment, {'segment': 0}),
            (conn._log_delete, {'all': True}),
        ):
            with pytest.raises(PermissionError):
                await handler({}, _args(projectId='proj-2', **extra))
        assert 'args' not in reader_stub

    @pytest.mark.asyncio
    async def test_the_own_dev_stream_is_scoped_too(self, reader_stub):
        conn = _make_conn(_scoped_info(['acme.proj-1.chat_1']))
        with pytest.raises(PermissionError):
            await conn._log_read({}, _args(teamId=None, source='other_1'))

    @pytest.mark.asyncio
    async def test_streams_outside_the_scope_are_denied(self, reader_stub):
        conn = _make_conn(_scoped_info(['acme.proj-1.chat_1']))
        with pytest.raises(PermissionError):
            await conn.on_rrext_log({'arguments': {'subcommand': 'streams', 'projectId': 'proj-2', 'source': 'chat_1'}})

    @pytest.mark.asyncio
    async def test_another_developer_namespace_is_outside_the_scope(self, reader_stub):
        # The stream's address is built under the caller's org developer id,
        # so a scope naming another namespace does not reach it.
        conn = _make_conn(_scoped_info(['other.proj-1.chat_1']))
        with pytest.raises(PermissionError):
            await conn._log_read({}, _args())

    @pytest.mark.asyncio
    async def test_an_org_without_a_developer_id_reaches_nothing_with_a_scoped_key(self, reader_stub):
        conn = _make_conn(_scoped_info(['acme.proj-1.chat_1'], developer_id=None))
        with pytest.raises(PermissionError):
            await conn._log_read({}, _args())

    @pytest.mark.asyncio
    async def test_an_empty_scope_allows_nothing(self, reader_stub):
        conn = _make_conn(_scoped_info([]))
        with pytest.raises(PermissionError):
            await conn._log_read({}, _args())


# streams: real writer, real store, real reader — no stubs


@pytest.fixture
def real_store(monkeypatch, tmp_path):
    """A filesystem store shared by the handler's readers and the test's writers."""
    istore = FilesystemStore(f'filesystem://{tmp_path}/store')

    def file_store(cls, ctx, client_id=None):
        return FileStore(Store(istore), client_id, ctx)

    monkeypatch.setattr(cmd_mod.Store, 'file_store', classmethod(file_store))
    return istore


# How each kind of run is opened: dev and @me in the caller's tree, team in the team's tree.
_OPEN = {
    'dev': open_writer,
    'me': lambda store, spool: open_writer(store, spool, kind='deploy'),
    'team': open_deploy_writer,
}


async def _write_run(kind, store, tmp_path):
    """One completed run of ``kind`` ('dev' | 'me' | 'team') with a single output event."""
    writer = await _OPEN[kind](store, str(tmp_path))
    stamp, _, _ = make_stamp(100)
    writer.append(stamp(output_event(f'{kind}-run')))
    await writer._drain_uploads()
    await writer.end_run('ok')


async def _write_pinned_team_run(version, store, tmp_path):
    """One completed run of the team's pinned ``version`` (C.36), with a single output event."""
    writer = await open_deploy_writer(store, str(tmp_path), version=version)
    stamp, _, _ = make_stamp(100)
    writer.append(stamp(output_event(f'v{version}-run')))
    await writer._drain_uploads()
    await writer.end_run('ok')


def _conn(*team_permissions):
    """A caller holding ``team_permissions`` on TEAM_UUID; none = no team membership."""
    teams = [{'id': TEAM_UUID, 'name': 'Production', 'permissions': list(team_permissions)}] if team_permissions else []
    return _make_conn(_account_info(teams=teams))


async def _streams(conn, **extra):
    args = {'subcommand': 'streams', 'projectId': PROJECT, 'source': SOURCE, **extra}
    return (await conn.on_rrext_log({'arguments': args}))['body']['streams']


class TestSegmentReadFailure:
    @pytest.mark.asyncio
    async def test_a_segment_the_store_fails_to_read_is_an_error_not_an_empty_chunk(
        self, real_store, tmp_path, monkeypatch
    ):
        """Only a missing segment is served as an empty final chunk; the client reads a failed one again later."""
        # Real writer, store and reader: the segment is stored and listed, and the reader's spool has no copy of it
        await _write_run('team', real_store, tmp_path)
        conn = _conn('task.monitor')
        conn.build_response = lambda request, body=None: body
        args = {'projectId': PROJECT, 'source': SOURCE, 'teamId': TEAM_UUID, 'segment': 0}
        assert 'team-run' in (await conn._log_segment({}, args))['data']
        path = conn._reader_for(args)._segment_path(0)
        real = FileStore.read

        async def read(self, name, *rest, **named):
            if name == path:
                raise StorageError('the read timed out')
            return await real(self, name, *rest, **named)

        monkeypatch.setattr(FileStore, 'read', read)
        with pytest.raises(StorageError, match='timed out'):
            await conn._log_segment({}, args)
        # A segment the store no longer has is missing: an empty final chunk
        monkeypatch.setattr(FileStore, 'read', real)
        await conn._reader_for(args)._store.delete(path)
        body = await conn._log_segment({}, args)
        assert (body['data'], body['final']) == ('', True)


class TestStreams:
    @pytest.mark.asyncio
    async def test_finds_the_dev_run_and_the_team_run_in_one_call(self, real_store, tmp_path):
        await _write_run('dev', real_store, tmp_path)
        await _write_run('team', real_store, tmp_path)
        conn = _conn('task.monitor')

        streams = await _streams(conn)

        assert [(s['teamId'], s['runKind'], s['ownerKind'], s['teamName']) for s in streams] == [
            ('', 'dev', 'user', ''),
            (TEAM_UUID, 'deploy', 'team', 'Production'),
        ]
        assert all(len(s['chapters']) == 1 and s['completed'] for s in streams)
        # The entry is enough to read that stream.
        page = await conn._reader_for({'projectId': PROJECT, 'source': SOURCE, 'teamId': TEAM_UUID}).read(from_seq=1)
        assert [e['body']['output'] for e in page['events'] if e.get('event') == 'output'] == ['team-run']

    @pytest.mark.asyncio
    async def test_a_personal_deploy_is_the_callers_own(self, real_store, tmp_path):
        await _write_run('me', real_store, tmp_path)
        assert [(s['teamId'], s['runKind'], s['ownerKind']) for s in await _streams(_conn())] == [
            ('', 'deploy', 'user')
        ]

    @pytest.mark.asyncio
    async def test_a_team_the_caller_cannot_monitor_is_absent(self, real_store, tmp_path):
        await _write_run('team', real_store, tmp_path)
        assert await _streams(_conn('task.control')) == []

    @pytest.mark.asyncio
    async def test_a_team_id_in_the_request_does_not_change_the_scopes(self, real_store, tmp_path):
        await _write_run('dev', real_store, tmp_path)
        assert [s['runKind'] for s in await _streams(_conn(), teamId=TEAM_UUID)] == ['dev']

    @pytest.mark.asyncio
    async def test_a_caller_without_monitor_rights_gets_no_streams(self, real_store, tmp_path):
        await _write_run('dev', real_store, tmp_path)
        conn = _conn('task.monitor')
        conn.verify_permission.side_effect = PermissionError("Permission 'task.monitor' denied")
        with pytest.raises(PermissionError):
            await _streams(conn)
        # Neither task.monitor nor task.data (a key's own lines need one of them)
        assert [call.args for call in conn.verify_permission.call_args_list] == [('task.monitor',), ('task.data',)]

    @pytest.mark.asyncio
    async def test_each_pinned_version_a_scope_logged_follows_its_published_stream(self, real_store, tmp_path):
        """R15: a pinned version's continuum (C.36) is listed with its ``version``, after the published one."""
        await _write_run('team', real_store, tmp_path)
        for version in (12, 3):
            await _write_pinned_team_run(version, real_store, tmp_path)
        conn = _conn('task.monitor')

        streams = await _streams(conn)

        assert [(s['teamId'], s.get('version')) for s in streams] == [
            (TEAM_UUID, None),
            (TEAM_UUID, 3),
            (TEAM_UUID, 12),
        ]
        assert all(len(s['chapters']) == 1 and s['completed'] for s in streams)
        # Each entry is enough to read its own stream
        page = await conn._reader_for(
            {'projectId': PROJECT, 'source': SOURCE, 'teamId': TEAM_UUID, 'version': 12}
        ).read(from_seq=1)
        assert [e['body']['output'] for e in page['events'] if e.get('event') == 'output'] == ['v12-run']

    @pytest.mark.asyncio
    async def test_a_pinned_version_is_listed_where_the_published_one_never_ran(self, real_store, tmp_path):
        await _write_pinned_team_run(7, real_store, tmp_path)
        assert [(s['teamId'], s.get('version')) for s in await _streams(_conn('task.monitor'))] == [(TEAM_UUID, 7)]

    @pytest.mark.asyncio
    async def test_a_failed_read_surfaces_instead_of_dropping_the_scope(self, real_store, tmp_path, monkeypatch):
        await _write_run('team', real_store, tmp_path)

        async def failing_read(self, path, max_size=0):
            raise StorageError('boom')

        monkeypatch.setattr(FileStore, 'read', failing_read)
        with pytest.raises(StorageError, match='boom'):
            await _streams(_conn('task.monitor'))


# ============================================================================
# What a served status record carries (F74)
# ============================================================================


def _status(user_id, **fields):
    """A stored status record of one control."""
    return {'event': 'apaevt_status_update', 'body': {'userId': user_id, **fields}}


class TestReaderView:
    """Both read paths serve a status record of another user without that user's figures; the reader is the authenticated user."""

    @pytest.fixture
    def stored(self, reader_stub, monkeypatch):
        """The reader the command builds (its reads stubbed), and the events its ``read`` returns."""
        seen = {'events': []}
        built = cmd_mod.RunLogReader

        class Recording(built):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.read = AsyncMock(return_value={'events': seen['events'], 'nextSeq': 5})
                seen['reader'] = self

        monkeypatch.setattr(cmd_mod, 'RunLogReader', Recording)
        return seen

    @pytest.mark.asyncio
    async def test_read_serves_another_users_record_without_its_figures(self, stored):
        conn = _make_conn(_account_info(user_id='user-1'))
        own = _status('user-1', shared=True, advisoryUsage={'m': 1}, tokens={'input': 2}, totalCount=3)
        other = _status('user-2', shared=True, advisoryUsage={'m': 4}, tokens={'input': 5}, totalCount=6, state=1)
        old = _status('user-2', advisoryUsage={'m': 7}, tokens={'input': 8}, totalCount=9)
        line = {'event': 'output', 'body': {'output': 'hi'}}
        stored['events'] = [own, other, old, line]

        body = (await conn._log_read({}, _args(fromSeq=1)))['body']

        assert body['nextSeq'] == 5
        assert body['events'][0] is own
        assert body['events'][1] == _status('user-2', shared=True, state=1)
        # Written before the stamp: only the measured usage goes
        assert body['events'][2] == _status('user-2', tokens={'input': 8}, totalCount=9)
        assert body['events'][3] is line

    @pytest.mark.asyncio
    async def test_segment_is_served_through_the_view_for_the_authenticated_user(self, stored):
        conn = _make_conn(_account_info(user_id='user-1'))
        await conn._log_segment({}, _args(segment=0, offset=10, maxBytes=99))
        call = stored['reader'].segment_raw.await_args
        assert call.args == (0,) and call.kwargs['offset'] == 10 and call.kwargs['max_bytes'] == 99
        view = call.kwargs['view']
        records = [
            {'type': 'keyframe', 'status': {}},
            _status('user-2', advisoryUsage={'m': 1}, state=1),
            _status('user-1', advisoryUsage={'m': 2}, state=2),
        ]
        raw = b''.join(json.dumps(record).encode('utf-8') + b'\n' for record in records)
        served = [json.loads(line) for line in view(raw, 0, len(raw)).splitlines()]
        assert served[1]['body'] == {'userId': 'user-2', 'state': 1}
        assert served[2]['body'] == {'userId': 'user-1', 'advisoryUsage': {'m': 2}, 'state': 2}

    @pytest.mark.asyncio
    async def test_segment_missing_mid_walk_raises_while_offset_zero_stays_empty_final(self, reader_stub, monkeypatch):
        """A segment deleted mid-walk (offset > 0) raises FileNotFoundError instead of faking completion."""
        built = cmd_mod.RunLogReader

        class MissingSegment(built):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.segment_raw = AsyncMock(side_effect=FileNotFoundError('segment 0 not found'))

        monkeypatch.setattr(cmd_mod, 'RunLogReader', MissingSegment)
        conn = _make_conn(_account_info(user_id='user-1'))

        with pytest.raises(FileNotFoundError, match='segment 0 not found'):
            await conn._log_segment({}, _args(segment=0, offset=183, maxBytes=262144))

        body = (await conn._log_segment({}, _args(segment=0, offset=0, maxBytes=262144)))['body']
        assert body == {'segment': 0, 'offset': 0, 'data': '', 'size': 0, 'nextOffset': None, 'final': True}


# ============================================================================
# Who reads a tree, and which lines: the one rule (run_view)
# ============================================================================


def _member(user_id='user-1', *, team_perms=('task.data',), org_admin=False, org='org-1'):
    """A person of ``org`` holding ``team_perms`` on TEAM (none: no membership of it)."""
    teams = [{'id': TEAM, 'name': 'Production', 'permissions': list(team_perms)}] if team_perms else []
    info = _account_info(teams=teams, user_id=user_id)
    info.organization['id'] = org
    info.organization['permissions'] = ['org.admin'] if org_admin else []
    return info


def _line(user_id, text):
    """A stored console line, stamped with ``user_id`` ('' for none: a line written before the stamp)."""
    body = {'output': text, 'logSeq': 1}
    if user_id:
        body['userId'] = user_id
    return {'event': 'output', 'body': body}


def _outputs(body):
    """The console texts of a read's events, in order."""
    return [event['body']['output'] for event in body['events']]


class TestReaderVisibility:
    """The reader's view is decided once per request and every line it is served passes it first."""

    @pytest.fixture
    def stored(self, reader_stub, monkeypatch):
        """The reader the command builds, its ``read`` serving the events the test sets."""
        seen = {'events': [], 'chapters': {'chapters': [], 'completed': True}}
        built = cmd_mod.RunLogReader

        class Recording(built):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.read = AsyncMock(side_effect=lambda **kw: {'events': list(seen['events'])})
                self.chapters = AsyncMock(side_effect=lambda: seen['chapters'])
                seen['reader'] = self

        monkeypatch.setattr(cmd_mod, 'RunLogReader', Recording)
        return seen

    @pytest.mark.asyncio
    async def test_a_member_without_the_team_view_reads_only_their_lines_of_a_team_stream(self, stored):
        stored['events'] = [_line('user-1', 'mine'), _line('user-2', 'theirs'), _line('', 'old')]

        member = _make_conn(_member(team_perms=('task.data',)))
        assert _outputs((await member._log_read({}, _args(fromSeq=1)))['body']) == ['mine']

        # The team view (task.monitor or team.admin) reads every line, an old one with no stamp included
        for perms in (('task.monitor',), ('team.admin',)):
            body = (await _make_conn(_member(team_perms=perms))._log_read({}, _args(fromSeq=1)))['body']
            assert _outputs(body) == ['mine', 'theirs', 'old']

    @pytest.mark.asyncio
    async def test_the_segment_path_is_served_in_the_readers_view(self, stored):
        member = _make_conn(_member(team_perms=('task.data',)))
        await member._log_segment({}, _args(segment=0))
        view = stored['reader'].segment_raw.await_args.kwargs['view']
        records = [
            {'type': 'keyframe', 'status': {}},
            _line('user-2', 'theirs'),
            _line('user-1', 'mine'),
            _line('', 'old'),
        ]
        raw = b''.join(json.dumps(record).encode('utf-8') + b'\n' for record in records)
        served = [json.loads(line) for line in view(raw, 0, len(raw)).splitlines()]
        assert [record['body']['output'] for record in served] == ['mine']

    @pytest.mark.asyncio
    async def test_an_org_member_reads_their_own_lines_of_the_org_tree_and_an_admin_every_line(self, stored):
        stored['events'] = [_line('user-1', 'mine'), _line('user-2', 'theirs'), _line('', 'unattended')]
        args = _args(teamId=None, owner='=org/org-1', fromSeq=1)

        assert _outputs((await _make_conn(_member(team_perms=()))._log_read({}, args))['body']) == ['mine']
        admin = _make_conn(_member(team_perms=(), org_admin=True))
        assert _outputs((await admin._log_read({}, args))['body']) == ['mine', 'theirs', 'unattended']
        # Another org's tree: nothing, its admin included
        for info in (_member(org='org-2'), _member(org='org-2', org_admin=True)):
            with pytest.raises(PermissionError):
                await _make_conn(info)._log_read({}, args)

    @pytest.mark.asyncio
    async def test_a_members_personal_tree_is_theirs_alone_an_org_admin_included(self, stored, monkeypatch):
        # Failing first: an org admin read a member's personal tree in full, though that tree holds the person's
        # runs from every org they ran in; a personal run log is its owner's. user-2 is a member of the admin's
        # org, so membership is not what refuses the read
        from ai.account import account

        async def person_teams(org_id, user_id):
            return [{'id': TEAM}] if (org_id, user_id) == ('org-1', 'user-2') else []

        monkeypatch.setattr(account, 'person_teams', person_teams)
        stored['events'] = [_line('user-2', 'personal')]
        args = _args(teamId=None, owner='=user/user-2', runKind='deploy', fromSeq=1)

        with pytest.raises(PermissionError):
            await _make_conn(_member(team_perms=('team.admin', 'task.monitor')))._log_read({}, args)
        with pytest.raises(PermissionError):
            await _make_conn(_member(team_perms=(), org_admin=True))._log_read({}, args)

    @pytest.mark.asyncio
    async def test_the_owner_reads_their_own_tree_and_a_member_without_a_view_nothing(self, stored):
        stored['events'] = [_line('user-1', 'mine')]
        own = _make_conn(_member())
        assert _outputs((await own._log_read({}, _args(teamId=None, fromSeq=1)))['body']) == ['mine']
        with pytest.raises(PermissionError):
            await _make_conn(_member('user-9'))._log_read({}, _args(teamId=None, owner='=user/user-1', fromSeq=1))

    @pytest.mark.asyncio
    async def test_an_own_lines_reader_sees_a_streams_chapters_only_when_it_holds_a_line_of_theirs(self, stored):
        member = _make_conn(_member(team_perms=('task.data',)))
        stored['chapters'] = {'chapters': [{'beginSeq': 1}], 'completed': True}

        stored['events'] = [_line('user-2', 'theirs')]
        assert (await member._log_chapters({}, _args()))['body']['chapters'] == []

        stored['events'] = [_line('user-2', 'theirs'), _line('user-1', 'mine')]
        assert (await member._log_chapters({}, _args()))['body'] == stored['chapters']


async def _write_team_run_of(user_id, store, tmp_path):
    """One completed team run whose console line is stamped with ``user_id`` ('' for none)."""
    writer = await open_deploy_writer(store, str(tmp_path))
    stamp, _, _ = make_stamp(100)
    event = output_event('team-run')
    if user_id:
        event['body']['userId'] = user_id
    writer.append(stamp(event))
    await writer._drain_uploads()
    await writer.end_run('ok')


def _data_key(perm):
    """Stand in for verify_permission on a key holding task.data and not task.monitor."""
    if perm == 'task.monitor':
        raise PermissionError(f'Permission {perm!r} denied')


class TestStreamsVisibility:
    @pytest.mark.asyncio
    async def test_an_own_lines_member_lists_a_team_stream_only_when_it_holds_their_line(self, real_store, tmp_path):
        await _write_team_run_of('user-2', real_store, tmp_path)
        assert await _streams(_conn('task.data')) == []
        # The team view lists it whatever it holds
        assert [s['teamId'] for s in await _streams(_conn('task.monitor'))] == [TEAM_UUID]
        assert [s['teamId'] for s in await _streams(_conn('team.admin'))] == [TEAM_UUID]

    @pytest.mark.asyncio
    async def test_a_stream_holding_the_members_line_is_listed(self, real_store, tmp_path):
        await _write_team_run_of('user-1', real_store, tmp_path)
        assert [s['teamId'] for s in await _streams(_conn('task.data'))] == [TEAM_UUID]

    @pytest.mark.asyncio
    async def test_a_data_key_lists_its_own_streams(self, real_store, tmp_path):
        await _write_run('dev', real_store, tmp_path)
        conn = _conn('task.data')
        conn.verify_permission.side_effect = _data_key
        assert [s['runKind'] for s in await _streams(conn)] == ['dev']

    @pytest.mark.asyncio
    async def test_corrupt_team_stream_is_withheld_without_suppressing_healthy_streams(
        self, real_store, tmp_path, monkeypatch
    ):
        """A corrupt line in one own-lines candidate stream must not wipe out healthy streams in discovery."""
        import rocketlib

        await _write_run('dev', real_store, tmp_path)
        await _write_team_run_of('user-2', real_store, tmp_path)

        # Corrupt the team stream's segment 0 so scanning it raises ValueError
        seg_files = [f for f in await real_store.list_files('') if TEAM_UUID in f and f.endswith('.jsonl')]
        assert seg_files
        await real_store.write_bytes(seg_files[0], b'{not valid json\n')

        warnings = []
        monkeypatch.setattr(rocketlib, 'warning', lambda msg: warnings.append(msg))
        # The reader logs its corrupt line with the warning run_log imports, discovery with rocketlib's
        monkeypatch.setattr(run_log, 'warning', lambda msg: warnings.append(msg))

        conn = _conn('task.data')
        conn.verify_permission.side_effect = _data_key
        streams = await _streams(conn)

        assert [s['runKind'] for s in streams] == ['dev']
        assert any('corrupt' in w.lower() or 'unreadable' in w.lower() for w in warnings)
