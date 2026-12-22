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

"""Pure deploy/publish helpers (TS deploy-helpers twin)."""

import asyncio
import json
import math
import sys
from types import SimpleNamespace
from unittest import mock

import pytest

from rocketride import (
    parse_registry_version,
    pick_publish_version,
    pipeline_name_from_path,
    resolve_deploy_teams,
    resolve_team_arg,
    team_name_of,
    wire_team_id_of,
)


class _Identity:
    def __init__(self, info):
        self._info = info

    def get_account_info(self):
        return self._info


ROSTER = _Identity(
    {
        'userId': 'u1',
        'organization': {
            'id': 'o',
            'name': 'Org',
            'permissions': [],
            'teams': [
                {'id': 't-qa', 'name': 'QA', 'permissions': ['task.control'], 'audience': '=team/t-qa'},
                {'id': 't-prod', 'name': 'Production', 'permissions': [], 'audience': '=team/t-prod'},
            ],
        },
    }
)


def test_parse_registry_version_accepts_ints_strings_and_v_prefix():
    assert parse_registry_version(3) == 3
    assert parse_registry_version(' 12 ') == 12
    assert parse_registry_version('v4') == 4


@pytest.mark.parametrize('value', [0, -1, 1.5, '', 'abc', None, math.nan, True])
def test_parse_registry_version_rejects(value):
    with pytest.raises(ValueError, match='Invalid registry version'):
        parse_registry_version(value)


def _row(version, state, build):
    return {'registryVersion': version, 'state': state, 'buildStatus': build}


def test_pick_publish_version_takes_the_newest_non_failed_even_while_building():
    rows = [_row(1, 'private', 'ok'), _row(3, 'private', 'building'), _row(2, 'private', 'ok')]
    assert pick_publish_version(rows)['registryVersion'] == 3


def test_pick_publish_version_skips_failed_builds_and_states():
    rows = [_row(1, 'ready', 'ok'), _row(2, 'private', 'failed'), _row(3, 'failed', 'ok')]
    assert pick_publish_version(rows)['registryVersion'] == 1


def test_pick_publish_version_is_none_when_nothing_qualifies():
    assert pick_publish_version([_row(1, 'private', 'failed')]) is None
    assert pick_publish_version([]) is None


def test_resolve_deploy_teams_lists_me_first_then_the_roster_by_audience():
    # Each team is addressed by the audience the server stamped on it
    assert resolve_deploy_teams(ROSTER, []) == [
        {'id': '@me', 'name': 'Me', 'canControl': True},
        {'id': '=team/t-qa', 'name': 'QA', 'canControl': True},
        {'id': '=team/t-prod', 'name': 'Production', 'canControl': False},
    ]


def test_resolve_deploy_teams_skips_a_team_with_no_audience():
    info = _Identity({'userId': 'u1', 'organization': {'teams': [{'id': 't', 'name': 'T', 'permissions': []}]}})
    assert [t['id'] for t in resolve_deploy_teams(info, [])] == ['@me']


def test_resolve_deploy_teams_rosterless_derives_from_the_team_rows_by_rung():
    # The server marks each row's rung; personal and store rows never become targets
    teams = resolve_deploy_teams(
        _Identity({'userId': 'u1', 'organization': None}),
        [
            {'teamId': '=team/local', 'rung': 'team', 'handle': '@Development'},
            {'teamId': '=user/u1', 'rung': 'me', 'handle': '@me'},
            {'teamId': '@public', 'rung': 'public', 'handle': '@public'},
            {'teamId': '=team/local', 'rung': 'team', 'handle': '@Development'},
        ],
    )
    assert teams == [
        {'id': '@me', 'name': 'Me', 'canControl': True},
        {'id': '=team/local', 'name': '@Development', 'canControl': True},
    ]


def test_resolve_deploy_teams_lists_the_org_rung_last_by_its_audience():
    # C.35: the organisation carries the org rung's audience; only an org admin controls it
    member = {'userId': 'u1', 'organization': {'audience': '=org/o', 'permissions': [], 'teams': []}}
    assert resolve_deploy_teams(_Identity(member), []) == [
        {'id': '@me', 'name': 'Me', 'canControl': True},
        {'id': '=org/o', 'name': 'Org', 'canControl': False},
    ]
    admin = {
        'userId': 'u1',
        'organization': {
            'audience': '=org/o',
            'permissions': ['org.admin'],
            'teams': [{'id': 't', 'name': 'T', 'audience': '=team/t'}],
        },
    }
    assert [(t['id'], t['canControl']) for t in resolve_deploy_teams(_Identity(admin), [])] == [
        ('@me', True),
        ('=team/t', True),
        ('=org/o', True),
    ]


def test_resolve_deploy_teams_admin_controls_every_team():
    admin = _Identity(
        {
            'userId': 'u1',
            'sysPermissions': ['sys.admin'],
            'organization': {'teams': [{'id': 't', 'name': 'T', 'audience': '=team/t'}]},
        }
    )
    assert resolve_deploy_teams(admin, [])[1]['canControl'] is True


def test_resolve_team_arg_passes_what_was_typed_through():
    # The server resolves every spelling, names ignoring case; the SDK matches nothing
    teams = resolve_deploy_teams(ROSTER, [])
    for typed in ('@me', '@public', '@Production', '@production', '=team/t-qa', 'Production', 't-other', ''):
        assert resolve_team_arg(typed, teams) == typed
    assert resolve_team_arg('  @QA ', teams) == '@QA'
    # Two names that differ only by case are the server's to refuse
    ambiguous = [{'id': 'a', 'name': 'Ops', 'canControl': True}, {'id': 'b', 'name': 'ops', 'canControl': True}]
    assert resolve_team_arg('@OPS', ambiguous) == '@OPS'


def test_team_name_of_is_a_roster_lookup_that_parses_nothing():
    teams = resolve_deploy_teams(ROSTER, [])
    assert team_name_of(teams, '=team/t-qa', 'u1') == 'QA'
    assert team_name_of(teams, '@me', 'u1') == 'Me'
    # Anything else comes back unchanged: rows carry their handle
    for value in ('=user/u1', '=user/u2', '@public', '=team/t-gone', 't-qa'):
        assert team_name_of(teams, value, 'u1') == value


def test_wire_team_id_of_passes_a_rows_audience_through():
    for value in ('=user/u1', '@public', '=team/t-qa', '@me'):
        assert wire_team_id_of(value, 'u1') == value


def test_pipeline_name_from_path_strips_the_pipe_extension():
    assert pipeline_name_from_path('pipelines/ingest.pipe') == 'ingest'
    assert pipeline_name_from_path('C:\\work\\chat.pipe') == 'chat'
    assert pipeline_name_from_path('plain.json') == 'plain.json'


class _FakeOut:
    def __init__(self):
        self.failures = []

    def fail(self, message, hint=''):
        self.failures.append(message)
        return 1


@pytest.mark.parametrize('apikey', ['', '   ', None])
def test_connect_deploy_stops_early_on_a_blank_key(apikey):
    from rocketride.cli.commands import deploy
    from rocketride.cli.utils.env import NO_DEPLOY_APIKEY_MESSAGE

    out = _FakeOut()
    args = SimpleNamespace(uri='https://deploy.test', apikey=apikey)
    with mock.patch.object(deploy, 'connect_client', new=mock.AsyncMock()) as connect:
        assert asyncio.run(deploy._connect_deploy(args, out)) is None
    connect.assert_not_called()
    assert out.failures == [NO_DEPLOY_APIKEY_MESSAGE]
    assert 'ROCKETRIDE_DEPLOY_APIKEY' in out.failures[0] and '--apikey' in out.failures[0]


def test_connect_deploy_passes_a_set_key_through():
    from rocketride.cli.commands import deploy

    out = _FakeOut()
    args = SimpleNamespace(uri='https://deploy.test', apikey='k')
    with mock.patch.object(deploy, 'connect_client', new=mock.AsyncMock(return_value='client')) as connect:
        assert asyncio.run(deploy._connect_deploy(args, out)) == 'client'
    connect.assert_awaited_once_with('https://deploy.test', 'k')
    assert out.failures == []


@pytest.mark.parametrize('apikey', ['', '  '])
def test_app_deploy_stops_early_on_a_blank_key(apikey, tmp_path, capsys):
    from rocketride.cli.commands import app
    from rocketride.cli.utils.env import NO_DEPLOY_APIKEY_MESSAGE

    app_dir = tmp_path / 'clock-ui'
    app_dir.mkdir()
    (app_dir / 'package.json').write_text(json.dumps({'appManifest': {'id': 'clock'}}))
    args = SimpleNamespace(
        app_subcommand='deploy',
        uri='https://deploy.test',
        apikey=apikey,
        folder='clock-ui',
        workspace=str(tmp_path),
        publish=None,
        json=None,
    )
    with mock.patch.object(app, 'connect_client', new=mock.AsyncMock()) as connect:
        assert asyncio.run(app.run_app(args)) == 1
    connect.assert_not_called()
    assert NO_DEPLOY_APIKEY_MESSAGE in capsys.readouterr().err


def test_app_deploy_checks_the_folder_before_the_deploy_target(tmp_path, capsys):
    # The TypeScript CLI's order: --publish target, folder, then URI + key
    from rocketride.cli.commands import app

    args = SimpleNamespace(
        app_subcommand='deploy', uri=None, apikey=None, folder='gone', workspace=str(tmp_path), publish=None, json=None
    )
    assert asyncio.run(app.run_app(args)) == 1
    assert 'gone has no working copy here to deploy' in capsys.readouterr().err


@pytest.mark.parametrize(
    ('uri', 'link'),
    [
        # the address the client connects with: no scheme, a password, padding
        (' ci:s3cret@deploy.test:8443 ', 'http://deploy.test:8443/'),
        # the default port added to a bare IPv6 host keeps its brackets; an @ past the authority names no host
        ('http://[::1]', 'http://[::1]:5565/'),
        ('http://deploy.test:8443/x@evil.example:443', 'http://deploy.test:8443/'),
    ],
)
def test_app_deploy_prints_its_link_after_publishing(uri, link, tmp_path, capsys):
    from rocketride.cli.commands import app

    app_dir = tmp_path / 'apps' / 'clock-ui'
    app_dir.mkdir(parents=True)
    (app_dir / 'package.json').write_text(json.dumps({'name': 'clock-ui', 'appManifest': {'id': 'clock'}}))
    client = SimpleNamespace(
        developer_status=mock.AsyncMock(return_value={'developerId': 'acme'}),
        deploy=SimpleNamespace(
            add_app=mock.AsyncMock(
                return_value={'artifact': {'registryVersion': 5, 'appVersion': '0.1.0', 'buildStatus': 'queued'}}
            )
        ),
        wait_for_app_build=mock.AsyncMock(return_value={'registryVersion': 5, 'buildStatus': 'ok'}),
        publish_app=mock.AsyncMock(return_value={'publish': {'audience': '@me', 'version': 5}}),
    )
    args = SimpleNamespace(
        app_subcommand='deploy',
        uri=uri,
        apikey='k',
        folder='apps/clock-ui',
        workspace=str(tmp_path),
        comment=None,
        verbose=False,
        publish='me',
        json=str(tmp_path / 'out.json'),
    )
    with mock.patch.object(app, 'connect_client', new=mock.AsyncMock(return_value=client)):
        assert asyncio.run(app.run_app(args)) == 0
    assert f'Open: {link}?appid=acme.clock' in capsys.readouterr().out
    result = json.loads((tmp_path / 'out.json').read_text())
    assert result['url'] == f'{link}?appid=acme.clock'
    assert result['registryVersion'] == 5


def test_app_deploy_names_why_a_package_json_cannot_be_read(tmp_path, capsys):
    from rocketride.cli.commands import app

    app_dir = tmp_path / 'clock-ui'
    app_dir.mkdir()
    (app_dir / 'package.json').write_text('\ufeff{"appManifest": {"id": "clock"}}', encoding='utf-8')
    args = SimpleNamespace(
        app_subcommand='deploy',
        uri='https://deploy.test',
        apikey='k',
        folder='clock-ui',
        workspace=str(tmp_path),
        comment=None,
        verbose=False,
        publish=None,
        json=None,
    )
    connect = mock.AsyncMock()
    with mock.patch.object(app, 'connect_client', new=connect):
        assert asyncio.run(app.run_app(args)) == 1
    assert "Could not read the app's package.json: Unexpected UTF-8 BOM" in capsys.readouterr().err
    connect.assert_not_called()


def test_app_deploy_interrupted_in_the_build_wait_says_the_version_is_not_published(tmp_path, capsys):
    from rocketride.cli.commands import app

    app_dir = tmp_path / 'clock-ui'
    app_dir.mkdir()
    (app_dir / 'package.json').write_text(json.dumps({'name': 'clock-ui', 'appManifest': {'id': 'clock'}}))
    client = SimpleNamespace(
        developer_status=mock.AsyncMock(return_value={'developerId': 'acme'}),
        deploy=SimpleNamespace(
            add_app=mock.AsyncMock(
                return_value={'artifact': {'registryVersion': 5, 'appVersion': '0.1.0', 'buildStatus': 'queued'}}
            )
        ),
        # Ctrl+C: asyncio.run cancels the command where it waits
        wait_for_app_build=mock.AsyncMock(side_effect=asyncio.CancelledError),
        publish_app=mock.AsyncMock(),
    )
    args = SimpleNamespace(
        app_subcommand='deploy',
        uri='https://deploy.test',
        apikey='k',
        folder='clock-ui',
        workspace=str(tmp_path),
        comment=None,
        verbose=False,
        publish='me',
        json='-',
    )
    with mock.patch.object(app, 'connect_client', new=mock.AsyncMock(return_value=client)):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(app.run_app(args))
    client.publish_app.assert_not_called()
    captured = capsys.readouterr()
    hint = 'acme.clock v5 is deployed but not published; run this deploy again with --publish @me'
    assert json.loads(captured.out)['error']['hint'] == hint
    assert f'Error: Interrupted while waiting for the server build — {hint}' in captured.err


def test_progress_lines_reach_a_pipe_as_they_are_printed(monkeypatch):
    # stdout on a pipe is block-buffered: a deploy's lines must not wait in it through the build wait
    import io

    from rocketride.cli.utils.output import Output

    pipe = io.BytesIO()
    monkeypatch.setattr('sys.stdout', io.TextIOWrapper(pipe, encoding='utf-8'))
    Output(None).line('Deployed clock v5 (app 0.1.0); server build queued.')
    assert pipe.getvalue() == b'Deployed clock v5 (app 0.1.0); server build queued.\n'


@pytest.mark.skipif(sys.platform == 'win32', reason='a closed pipe reads as EINVAL there')
def test_progress_lines_after_the_reader_left_go_nowhere(monkeypatch):
    # `app deploy --publish @me | head -1`: a line after the reader left must not end the deploy before it publishes
    import os
    import signal

    from rocketride.cli.utils.output import Output

    previous = signal.signal(signal.SIGPIPE, signal.SIG_IGN)  # as the CLI's interpreter has it
    try:
        read_end, write_end = os.pipe()
        os.close(read_end)
        stdout = os.fdopen(write_end, 'w', encoding='utf-8')
        monkeypatch.setattr('sys.stdout', stdout)
        out = Output(None)
        out.line('Deployed clock v5 (app 0.1.0); server build queued.')
        out.line('  build v5: building...')
        stdout.close()
    finally:
        signal.signal(signal.SIGPIPE, previous)
