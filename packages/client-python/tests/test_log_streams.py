"""
client.log.streams() against a live server.

A dev run and a team deploy run of the same source log into two different
places; one streams() call must name both, and chapters() alone must not.
Needs a running server (ROCKETRIDE_URI, default 127.0.0.1:5565) like test_deploy.
"""

import asyncio
import re

import pytest

from rocketride import RocketRideClient
from test_deploy import SCAN_SOURCE, SERVER_URI, TEAM, fresh_project, make_scan_pipeline, with_readme

# The team TEAM publishes to: a log stream reports the raw team id, not the target
TEAM_ID = 'local'

# The team run is a run-now, which a request source refuses: the source is a scan
SOURCE = SCAN_SOURCE


async def _streams_of(client, project, *, want):
    """Poll until exactly ``want`` streams are listed and all are complete; fail if that never happens.

    A terminated run closes its chapter asynchronously. Until its log writer is deregistered, the
    writer is also visible to the own-deploy reader (user id and team id are both ``local`` in the
    OSS build), so a transient extra stream can be listed; it disappears once the writer closes.
    """
    streams = []
    for _ in range(50):
        streams = (await client.log.streams(project, SOURCE))['streams']
        if len(streams) == want and all(s['completed'] for s in streams):
            return streams
        await asyncio.sleep(0.2)
    raise AssertionError(f'expected {want} completed streams for {project}/{SOURCE}, last listing: {streams}')


class TestLogStreams:
    @pytest.fixture(autouse=True)
    async def setup(self):
        self.client = RocketRideClient(SERVER_URI, 'MYAPIKEY')
        await self.client.connect()
        yield
        await self.client.disconnect()

    @pytest.mark.asyncio
    async def test_a_dev_run_and_a_team_run_are_listed_by_one_call(self):
        project = fresh_project()
        pipeline = make_scan_pipeline(project)
        try:
            # Both doors return the control id (=control/<32 hex>) in the token slot;
            # terminate takes that id, never an address.
            dev = await self.client.use(pipeline=pipeline)
            assert re.fullmatch(r'=control/[0-9a-f]{32}', dev['token'])
            await self.client.terminate(dev['token'])
            await self.client.deploy.add(**with_readme(pipeline), deploy_to=TEAM)
            team = await self.client.deploy.run(project, SOURCE, TEAM)
            assert re.fullmatch(r'=control/[0-9a-f]{32}', team['token'])
            await self.client.terminate(team['token'])

            streams = await _streams_of(self.client, project, want=2)

            assert [(s['teamId'], s['runKind'], s['ownerKind']) for s in streams] == [
                ('', 'dev', 'user'),
                (TEAM_ID, 'deploy', 'team'),
            ]
            assert all(len(s['chapters']) == 1 for s in streams)
            # The single-stream read sees only its own continuum: that is the gap streams() closes.
            assert len((await self.client.log.chapters(project, SOURCE))['chapters']) == 1
        finally:
            try:
                await self.client.deploy.remove(project, TEAM)
            except RuntimeError:
                pass
