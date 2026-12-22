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


"""
``rocketride deploy add --deploy-to`` and ``deploy versions`` say what the server answered (the TS twin is
``cli-deploy-add-versions.test.ts``).
"""

import importlib
import json

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')

ARTIFACT = {'projectId': 'acme.docBrain', 'version': 3, 'kind': 'pipe', 'state': 'ready'}
NOTHING = 'Deploying activates nothing - publish a rung to serve it.'


def _row(state='enabled'):
    """The deployment the server answers a one-step deploy with."""
    return {'teamId': '=team/team-1', 'handle': '@QA', 'projectId': 'acme.docBrain', 'version': 3, 'state': state}


class _Client:
    """A connected client whose ``deploy`` namespace answers from fixed replies."""

    def __init__(self, reply=None, versions=()):
        self.reply, self.rows = reply, list(versions)
        self.deploy = self

    def is_connected(self):
        return True

    async def disconnect(self):
        pass

    async def add_pipe(self, path, comment=None, deploy_to=None):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    async def add(self, pipeline, kind=None, data=None, comment=None, deploy_to=None):
        return self.reply

    async def versions(self, project_id, page=1, page_size=50):
        return {'rows': self.rows, 'total': len(self.rows), 'page': page, 'pageSize': page_size}


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    """Run ``rocketride deploy <argv>`` against a client; (exit code, what it printed)."""
    path = tmp_path / 'doc.pipe'
    path.write_text('{}')

    async def run_cli(client, *argv):
        async def connect(uri, apikey='', on_event=None):
            cli_common._active_clients.append(client)
            return client

        monkeypatch.setattr(cli_deploy, 'connect_client', connect)
        argv = [str(path) if word == 'FILE' else word for word in argv]
        parser = cli_main.setup_parser()
        args = parser.parse_args(['deploy', *argv, '--uri', 'https://deploy.test', '--apikey', 'k'])
        code = await cli_main._dispatch(args)
        return code, capsys.readouterr().out

    return run_cli


@pytest.mark.parametrize('kind', ['pipe', 'node'])
async def test_add_says_where_the_version_is_live(run, kind):
    """R01-C01-04-b3. Before: "Deploying activates nothing", right after it was published."""
    client = _Client({'artifact': ARTIFACT, 'deployment': _row()})
    code, out = await run(client, 'add', 'FILE', '--kind', kind, '--deploy-to', '@QA')
    assert code == 0
    assert 'Published to @QA: v3 is live there.' in out
    assert NOTHING not in out


@pytest.mark.parametrize('state', ['disabled', 'errored'])
async def test_add_to_a_publication_switched_off_does_not_say_live(run, state):
    """The server keeps a switched-off publication off when it is pointed at a new version."""
    code, out = await run(
        _Client({'artifact': ARTIFACT, 'deployment': _row(state)}), 'add', 'FILE', '--deploy-to', '@QA'
    )
    assert code == 0
    assert f'@QA now points to v3, but it is {state}, so nothing serves it.' in out
    assert 'live' not in out and NOTHING not in out


async def test_add_claims_nothing_about_a_publication_with_no_state(run):
    """A reply that does not say whether the publication is on."""
    _, out = await run(_Client({'artifact': ARTIFACT, 'deployment': _row(None)}), 'add', 'FILE', '--deploy-to', '@QA')
    assert '@QA now points to v3.' in out.splitlines()
    assert 'live' not in out and NOTHING not in out


async def test_add_json_carries_the_deployment(run):
    """A script reads the audience to pass back, as from the SDKs and MCP."""
    _, out = await run(
        _Client({'artifact': ARTIFACT, 'deployment': _row()}), 'add', 'FILE', '--deploy-to', '@QA', '--json'
    )
    assert json.loads(out) == {'projectId': 'acme.docBrain', 'version': 3, 'deployment': _row()}


async def test_add_alone_is_as_it_was(run):
    """Without --deploy-to nothing is served, and the line and the JSON say so as before."""
    client = _Client({'artifact': ARTIFACT, 'orgId': 'org-1'})
    _, out = await run(client, 'add', 'FILE')
    assert NOTHING in out
    _, out = await run(client, 'add', 'FILE', '--json')
    assert json.loads(out) == {'projectId': 'acme.docBrain', 'version': 3}


async def test_an_add_the_server_refused_to_deploy_prints_no_success(run):
    """The version may exist, but its deploy was refused: the refusal is all that is said."""
    code, out = await run(_Client(RuntimeError('version 3 is not approved')), 'add', 'FILE', '--deploy-to', '@public')
    assert code == 1
    assert 'live' not in out and 'Deployed' not in out


async def test_versions_shows_every_state(run):
    """R01-C11-02-b1. Before: a version that failed to deploy printed like a ready one."""
    states = ['failed', 'ready', 'private', 'submit', 'rejected']
    rows = [
        {'version': 5 - i, 'publishedAt': 1700000000, 'state': state, 'comment': 'v2 parse'}
        for i, state in enumerate(states)
    ]
    client = _Client(versions=rows)
    _, out = await run(client, 'versions', 'acme.docBrain')
    lines = [line for line in out.splitlines() if line.startswith('v')]
    assert [line.split('  ')[2] for line in lines] == states
    assert all(line.endswith('  v2 parse') for line in lines)
    _, out = await run(client, 'versions', 'acme.docBrain', '--json')
    assert json.loads(out) == {'versions': rows, 'total': 5}


async def test_a_version_with_no_state_prints_no_placeholder(run):
    """A server of before the state answers none."""
    _, out = await run(_Client(versions=[{'version': 1, 'publishedAt': 1700000000}]), 'versions', 'acme.docBrain')
    assert 'v1  2023-11-14T22:13:20Z' in out.splitlines()
    # Nor anywhere else in what it prints
    assert 'None' not in out
