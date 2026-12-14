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

"""Looking a run up raises when it is not there, and does not answer with nothing.

Both methods promised ``None`` for a task that is not found, and neither could
deliver it: ``call()`` raises on a failed response, and the server raises for a
missing run and for a refused one through the same path. So the contract was
corrected to say what happens -- and these cases are what keep it true.

There was a second implementation of ``get_task_token`` in the execution mixin
that DID swallow the failure (``except RuntimeError: return None``), shadowed by
the live one and so never reached. It is deleted. A future attempt to make the
docs true by catching the error instead would turn "refused" into "not found" and
hide a permission problem as an absence, so the swallow is pinned shut here.
"""

from typing import Any, Dict

import pytest

from rocketride import RocketRideClient


@pytest.fixture
def refusing(monkeypatch):
    """A client whose every command fails the way the server fails a missing run."""

    def failing(message: str) -> RocketRideClient:
        async def call(self, command: str, **kwargs: Any) -> Dict[str, Any]:
            raise RuntimeError(message)

        monkeypatch.setattr(RocketRideClient, 'call', call)
        return RocketRideClient(uri='http://127.0.0.1:9', auth='', persist=False)

    return failing


@pytest.mark.asyncio
async def test_a_run_that_is_not_there_raises_rather_than_returning_none(refusing):
    """The documented ``None`` was unreachable, so the contract says it raises."""
    client = refusing('task not found')

    with pytest.raises(RuntimeError, match='task not found'):
        await client.get_task_token('proj-123', 'webhook_1')


@pytest.mark.asyncio
async def test_a_run_the_caller_may_not_see_raises_too_and_is_not_an_absence(refusing):
    """This is why the failure is not swallowed.

    The server resolves the run and checks ``task.monitor`` through one path, so a refusal arrives
    the same way a missing run does. Answering ``None`` to both would tell a caller "there is no
    such run" when the truth is "you may not see this one".
    """
    client = refusing('permission_denied: task.monitor')

    with pytest.raises(RuntimeError, match='permission_denied'):
        await client.get_task_token('proj-123', 'webhook_1')


@pytest.mark.asyncio
async def test_the_pipeline_lookup_raises_as_well(refusing):
    """Its ``None`` means a control with no pipeline, not a lookup that failed."""
    client = refusing('task not found')

    with pytest.raises(RuntimeError, match='task not found'):
        await client.get_task_pipeline('=control/0123456789abcdef')


@pytest.mark.asyncio
async def test_a_control_with_no_pipeline_is_the_none_the_type_keeps(monkeypatch):
    """The case the optional type exists for.

    A control's ``pipeline`` is optional (``TaskControl.pipeline: Optional[...] = None``) and the
    server's handler passes it through, so a successful answer can carry null. That is a control's
    state, and it is the only thing ``None`` means here.
    """

    async def call(self, command: str, **kwargs: Any) -> Dict[str, Any]:
        return {'pipeline': None}

    monkeypatch.setattr(RocketRideClient, 'call', call)
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='', persist=False)

    assert await client.get_task_pipeline('=control/0123456789abcdef') is None


@pytest.mark.asyncio
async def test_a_successful_lookup_gives_the_control_id(monkeypatch):
    """The control: a successful answer always carries it, which is why the optional is gone."""

    async def call(self, command: str, **kwargs: Any) -> Dict[str, Any]:
        return {'token': '=control/0123456789abcdef', 'address': 'dev.proj.webhook_1'}

    monkeypatch.setattr(RocketRideClient, 'call', call)
    client = RocketRideClient(uri='http://127.0.0.1:9', auth='', persist=False)

    assert await client.get_task_token('proj-123', 'webhook_1') == '=control/0123456789abcdef'
