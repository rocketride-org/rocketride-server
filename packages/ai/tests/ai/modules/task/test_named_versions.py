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

"""A call that names a version (``:N``) runs that version, on a control of its own.

- ``:N`` is always answered by a control of version N (the pinned key ``...:N``), the rung's published version
  included: never by the caller's sent run, never by their isolated run, never by their run of the published
  version. Those are left exactly as they are and keep answering every call that names no version.
- One caller may run several versions of one pipe at once, each on its own control; two versions of other shapes
  run on two engines (the engine key is the shape and the node versions, never the version number).
- A promotion never moves a control a ``:N`` call started; a call that names no version gets the new version.
- Each version's control counts toward the org's concurrency limit.
"""

from __future__ import annotations

import pytest

from ai.modules.task.types import TaskError

from . import test_request_rules as rules
from .test_request_rules import BRIEF, _send
from .test_task_engine_sharing import ADDRESS, _pipeline, _server

catalog = rules.catalog
engines = rules.engines
deployments = rules.deployments
serving = rules.serving


def _publish(deployments, version, pipeline=None):
    """Team-2 publishes ``version`` of the test pipe (another shape when ``pipeline`` says so)."""
    deployments.deploy('=team/team-2', version=version, pipeline=pipeline or _pipeline())


def _named(version: int) -> str:
    """The test pipe's address naming ``version``."""
    return f'{ADDRESS}:{version}'


# =============================================================================
# A NAMED VERSION IS NEVER ANSWERED BY A RUN OF MINE THAT NAMES NONE
# =============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('isolated', [False, True], ids=['sent', 'isolated'])
async def test_a_named_published_version_starts_its_own_control_beside_my_sent_run(
    catalog, engines, deployments, isolated
):
    """``:1`` at the published version: a control of version 1 answers, and my sent (or Play) run is untouched."""
    ts = _server()
    _publish(deployments, 1)
    arguments = {'args': ['--isolated']} if isolated else {}
    sent = rules._of(ts, await _send(ts, _pipeline(instructions=BRIEF), **arguments))
    before = (sent.control_id, sent.index_key, sent.pipeline, sent.deployment, sent.version, sent.spec_engine_key)

    body = await rules._call(ts, _named(1))

    assert body['token'] != sent.control_id and body.get('version') == 1 and body['converged'] == 'started'
    version = rules._of(ts, body)
    assert (version.version, version.pinned, version.deployment) == (1, True, rules.DEPLOYMENT)
    after = (sent.control_id, sent.index_key, sent.pipeline, sent.deployment, sent.version, sent.spec_engine_key)
    assert after == before and sent.isolated is isolated


@pytest.mark.asyncio
async def test_a_call_that_names_no_version_still_gets_my_sent_run(catalog, engines, deployments):
    """The bare name is answered by my sent run, as before, while a version's control of mine runs beside it."""
    ts = _server()
    _publish(deployments, 1)
    sent = rules._of(ts, await _send(ts, _pipeline(instructions=BRIEF)))
    await rules._call(ts, _named(1))

    body = await rules._call(ts)

    assert body['token'] == sent.control_id and 'version' not in body


@pytest.mark.asyncio
async def test_a_second_call_naming_the_version_reuses_its_control(catalog, engines, deployments):
    """The version's own control answers the next call naming it."""
    ts = _server()
    _publish(deployments, 1)
    first = await rules._call(ts, _named(1))
    again = await rules._call(ts, _named(1))
    assert again['token'] == first['token'] and again['converged'] == 'none' and again['version'] == 1


@pytest.mark.asyncio
async def test_a_named_older_version_runs_pinned_as_before(catalog, engines, deployments):
    """``:1`` after a promotion to 2: version 1 on a control of its own, version 2 for the bare name."""
    ts = _server()
    _publish(deployments, 1)
    _publish(deployments, 2, rules._rewired())

    old = await rules._call(ts, _named(1))
    current = await rules._call(ts)

    assert (old['version'], current['version']) == (1, 2) and old['token'] != current['token']
    assert rules._of(ts, old).pinned and not rules._of(ts, current).pinned


# =============================================================================
# SEVERAL VERSIONS AT ONCE
# =============================================================================


@pytest.mark.asyncio
async def test_two_named_versions_run_together_on_two_controls_and_two_engines(catalog, engines, deployments):
    """``:1`` and ``:2`` of other shapes: two controls, two engines; a third ``:1`` reuses the first."""
    ts = _server()
    _publish(deployments, 1)
    _publish(deployments, 2, rules._rewired())

    one = await rules._call(ts, _named(1))
    two = await rules._call(ts, _named(2))
    again = await rules._call(ts, _named(1))

    first, second = rules._of(ts, one), rules._of(ts, two)
    assert first is not second and (first.version, second.version) == (1, 2)
    assert first.task is not second.task and first.task.engine_key != second.task.engine_key
    assert again['token'] == one['token']


@pytest.mark.asyncio
async def test_two_named_versions_of_one_shape_share_one_engine(catalog, engines, deployments):
    """The engine key is the shape and the node versions: two versions alike in both share one engine, two controls."""
    ts = _server()
    _publish(deployments, 1)
    _publish(deployments, 2, _pipeline(instructions=BRIEF))

    first = rules._of(ts, await rules._call(ts, _named(1)))
    second = rules._of(ts, await rules._call(ts, _named(2)))

    assert first is not second and first.task is second.task


@pytest.mark.asyncio
async def test_a_promotion_leaves_the_named_versions_on_theirs_and_the_bare_name_gets_the_new_one(
    catalog, engines, deployments
):
    """Version 3 published: the controls ``:1`` and ``:2`` started stay on 1 and 2; the bare name starts 3."""
    ts = _server()
    _publish(deployments, 1)
    _publish(deployments, 2, rules._rewired())
    one = rules._of(ts, await rules._call(ts, _named(1)))
    two = rules._of(ts, await rules._call(ts, _named(2)))

    _publish(deployments, 3, _pipeline(instructions=BRIEF))
    bare = await rules._call(ts)

    assert bare['version'] == 3 and bare['token'] not in (one.control_id, two.control_id)
    assert (one.version, two.version) == (1, 2) and one.deployment and two.deployment
    assert (await rules._call(ts, _named(1)))['token'] == one.control_id
    assert (await rules._call(ts, _named(2)))['token'] == two.control_id


@pytest.mark.asyncio
async def test_each_named_versions_control_counts_toward_the_concurrency_limit(
    catalog, engines, deployments, monkeypatch
):
    """Two named versions fill a limit of two: the bare name's new control is refused."""
    ts = _server()
    _publish(deployments, 1)
    _publish(deployments, 2, rules._rewired())

    async def two(org_id):
        return 2

    monkeypatch.setattr(deployments, 'concurrency_limit', two)
    await rules._call(ts, _named(1))
    await rules._call(ts, _named(2))
    refused = await rules._attempt(rules._call(ts))

    assert isinstance(refused, TaskError) and refused.reason == 'concurrency_limit'
