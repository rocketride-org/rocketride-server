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

"""wait_for_app_build polls the version rail until the server build finishes (TS waitForAppBuild twin)."""

import asyncio

import pytest

from rocketride.mixins import apps
from rocketride.mixins.apps import AppsMixin


class _FakeRail:
    """Just the list_deployments the waiter polls, replaying canned rails."""

    def __init__(self, *rails):
        self._rails = list(rails)

    async def list_deployments(self, app_id):
        return self._rails.pop(0) if len(self._rails) > 1 else self._rails[0]


@pytest.fixture
def read_once(monkeypatch):
    """The waiter's pause before a second read of the rail fails the test at once: no real time passes."""

    class _Asyncio:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay):
            raise AssertionError(f'the waiter would read the rail again in {delay} s: it should have answered')

    monkeypatch.setattr(apps, 'asyncio', _Asyncio())


def _rail(build_status, state='private'):
    return [{'registryVersion': 2, 'buildStatus': build_status, 'state': state}]


async def test_returns_once_built_reporting_each_status_once():
    fake = _FakeRail(_rail('queued'), _rail('building'), _rail('building'), _rail('ok'))
    statuses = []

    row = await AppsMixin.wait_for_app_build(fake, 'acme.clock', 2, interval=0, on_status=statuses.append)

    assert row['buildStatus'] == 'ok'
    assert statuses == ['queued', 'building', 'ok']


async def test_failed_build_raises_naming_build_log():
    with pytest.raises(RuntimeError, match='failed its server build.*build_log'):
        await AppsMixin.wait_for_app_build(_FakeRail(_rail('failed')), 'acme.clock', 2, interval=0)


@pytest.mark.parametrize('state', ['private', 'submit', 'ready', 'rejected'])
async def test_a_version_with_no_build_has_nothing_to_wait_for(state, read_once):
    """R01-C08-03-b1: a pipeline is never built. Before: ten minutes, then a timeout."""
    row = await AppsMixin.wait_for_app_build(_FakeRail(_rail('', state)), 'acme.docBrain', 2)
    assert row['state'] == state


@pytest.mark.parametrize('build', ['', 'queued'])
async def test_a_version_that_never_reached_a_build_says_to_deploy_again(build, read_once):
    """A pipeline that failed to deploy, or an app whose files were not stored: there is no build log to read."""
    with pytest.raises(RuntimeError, match='failed to deploy — deploy it again') as failed:
        await AppsMixin.wait_for_app_build(_FakeRail(_rail(build, 'failed')), 'acme.docBrain', 2)
    assert 'build_log' not in str(failed.value)


async def test_every_other_build_word_is_waited_for():
    """Any build that is named and not finished, one this client does not know included."""
    fake = _FakeRail(_rail('queued'), _rail('seeding'), _rail('building'), _rail('ok'))
    assert (await AppsMixin.wait_for_app_build(fake, 'acme.clock', 2, interval=0))['buildStatus'] == 'ok'


async def test_unknown_version_and_timeout_raise():
    with pytest.raises(RuntimeError, match='not found'):
        await AppsMixin.wait_for_app_build(_FakeRail(_rail('building')), 'acme.clock', 9, interval=0)
    with pytest.raises(RuntimeError, match='Timed out'):
        await AppsMixin.wait_for_app_build(_FakeRail(_rail('building')), 'acme.clock', 2, interval=0, timeout=0)
