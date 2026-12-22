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
``client.deploy.uses``, the check before a publish, against a fake client: no server (the TS twin is
``deploy-uses.test.ts``).

A pipeline version and a pipeline body are asked on the generic rail door with the target as ``teamId``; an app
version on the app door with the target as ``target``. The answer comes back as the server gives it.
"""

from typing import Any, Dict, List

import pytest

from rocketride.deploy import DeployApi

#: What the server answers: what the version uses, and what the audience lacks with the reason.
_USE = {
    'node': 'llm_1',
    'title': 'Writer',
    'provider': 'rocketride.llm_anthropic',
    'type': 'anthropic',
    'label': 'Anthropic',
    'name': 'Claude',
    'settings': {},
    'platformNode': True,
}
ANSWER = {'uses': [_USE], 'unavailable': [{**_USE, 'reason': 'connection_disabled'}]}


class _CallRecorder:
    """A client whose ``call`` records its arguments and answers ANSWER."""

    def __init__(self):
        self.calls: List[Any] = []

    async def call(self, command: str, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append((command, kwargs))
        return ANSWER


async def _ask(target: str, **of: Any):
    """
    Ask the check through a fake client, the check looked up by name so the case runs whether or not it exists.

    Args:
        target: The audience the publish would go to.
        **of: The version or the pipeline asked about.

    Returns:
        What it answered (None when it was not asked) and the calls it made.
    """
    client = _CallRecorder()
    check = getattr(DeployApi(client), 'uses', None)
    answer = await check(target, **of) if check is not None else None
    return answer, client.calls


@pytest.mark.asyncio
async def test_a_pipeline_version_is_asked_on_the_generic_rail_door():
    answer, calls = await _ask('@Development', project_id='docBrain', version=3)

    assert calls == [
        ('rrext_deploy', {'subcommand': 'uses', 'teamId': '@Development', 'projectId': 'docBrain', 'version': 3})
    ]
    assert answer == ANSWER


@pytest.mark.asyncio
async def test_a_working_copy_is_asked_by_its_body():
    pipeline = {'project_id': 'docBrain', 'components': []}

    _answer, calls = await _ask('@me', pipeline=pipeline)

    assert calls == [('rrext_deploy', {'subcommand': 'uses', 'teamId': '@me', 'pipeline': pipeline})]


@pytest.mark.asyncio
async def test_an_app_version_is_asked_on_the_app_door():
    answer, calls = await _ask('@org', app_id='acme.reports', version=2)

    assert calls == [
        ('rrext_deploy_app', {'subcommand': 'uses', 'target': '@org', 'appId': 'acme.reports', 'version': 2})
    ]
    assert answer == ANSWER


@pytest.mark.asyncio
async def test_what_is_asked_about_is_one_thing():
    client = _CallRecorder()
    check = getattr(DeployApi(client), 'uses', None)

    refused = []
    for of in ({}, {'project_id': 'docBrain'}, {'pipeline': {}, 'project_id': 'docBrain', 'version': 3}):
        try:
            await check('@me', **of) if check is not None else None
        except ValueError as exc:
            refused.append(str(exc))

    assert len(refused) == 3 and client.calls == []
