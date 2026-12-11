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
``client.deploy.failures`` against a fake client — no server (the TS twin is
``deploy-failures.test.ts``).

The SDK verb is one DAP call on the generic rail door: subcommand
``failures``, the project, the version only when given, and the standard
list arguments; the server's list envelope comes back as given.
"""

from typing import Any, Dict, List

import pytest

from rocketride.deploy import DeployApi

FAILURES = {
    'rows': [
        {
            'seq': 12,
            'at': 1765000000.0,
            'action': 'engine_failed',
            'teamId': '',
            'version': 3,
            'actor': {'userId': None, 'display': 'RocketRide engine', 'email': ''},
            'data': {
                'kind': 'failed_to_start',
                'sentence': 'The pipeline failed to start',
                'text': 'connection refused',
                'repeated': 2,
            },
        }
    ],
    'total': 1,
    'page': 1,
    'pageSize': 50,
}


class _CallRecorder:
    """A client whose ``call`` records its arguments and answers FAILURES."""

    def __init__(self):
        self.calls: List[Any] = []

    async def call(self, command: str, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append((command, kwargs))
        return FAILURES


@pytest.mark.asyncio
async def test_sdk_failures_is_one_call_on_the_generic_rail_door_with_the_version():
    client = _CallRecorder()
    assert await DeployApi(client).failures('docBrain', 3) == FAILURES
    assert client.calls == [('rrext_deploy', {'subcommand': 'failures', 'projectId': 'docBrain', 'version': 3})]


@pytest.mark.asyncio
async def test_sdk_failures_sends_the_version_and_list_arguments_only_when_given():
    client = _CallRecorder()
    api = DeployApi(client)
    assert await api.failures('docBrain') == FAILURES
    await api.failures('docBrain', page=2, page_size=25)
    assert client.calls == [
        ('rrext_deploy', {'subcommand': 'failures', 'projectId': 'docBrain'}),
        ('rrext_deploy', {'subcommand': 'failures', 'projectId': 'docBrain', 'page': 2, 'page_size': 25}),
    ]
