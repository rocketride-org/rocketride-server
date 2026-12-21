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

"""What a start refuses in a pipeline's components, refused alike at validate and at publish (component_checks)."""

"""A pipeline may name a node only if it can run in a pipeline (R09-C02-06-b1).

The engine's zip target and word indexer are internal and serve no pipeline: they take and produce no lanes and
cannot be invoked, so every start of them fails in the engine ("The url protocol was not found", "No output specified
in index config"). Validate and publish name that in plain words. Every other internal node (``response``, ``null``,
the test doors, the object stores) runs in a pipeline and is left as it was.
"""

import pytest

pytest.importorskip('engLib')

from rocketlib import IJson, getServiceDefinitions  # noqa: E402

from ai.modules.task import component_checks  # noqa: E402
from ai.modules.task.component_checks import component_problems, publish_problem  # noqa: E402


def _message(provider):
    return (
        f'Component x_1 names provider {provider}, which cannot run in a pipeline: it takes and produces no lanes and '
        'cannot be invoked by another node'
    )


def _pipe(provider):
    """The report's pipe: a webhook, the node under test, a response."""
    return {
        'schema': 2,
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {'id': 'x_1', 'provider': provider, 'config': {}, 'input': [{'lane': 'text', 'from': 'webhook_1'}]},
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
        ],
    }


@pytest.mark.parametrize('provider', ['rocketride.zip', 'rocketride.indexer'])
@pytest.mark.parametrize('structural', [True, False], ids=['publish', 'validate'])
def test_a_node_that_cannot_run_in_a_pipeline_is_refused_at_validate_and_publish(provider, structural):
    component = {'id': 'x_1', 'provider': provider, 'config': {}}
    assert component_problems([component], structural=structural) == [{'id': 'x_1', 'message': _message(provider)}]


@pytest.mark.parametrize('provider', ['rocketride.zip', 'rocketride.indexer'])
def test_publish_refuses_the_reports_pipe(provider):
    assert publish_problem(_pipe(provider)) == _message(provider)


@pytest.mark.parametrize(
    'provider',
    [
        'rocketride.null',
        'rocketride.response',
        'rocketride.test_doors',
        'rocketride.test_crash',
        'rocketride.aws',
        'rocketride.azure',
        'rocketride.objstore',
        'rocketride.ms_sharepointcpp',
        'rocketride.tool_github',
        'rocketride.memory_internal',
    ],
)
def test_an_internal_node_or_a_tool_that_runs_is_left_as_it_was(provider):
    assert component_checks._definition_of(provider) is not None, provider
    assert component_checks._runs_in_a_pipeline(provider)


def test_publish_still_takes_a_pipe_of_the_null_node():
    """The null node runs (a call by name answers), so its pipe publishes as before; its lanes are validate's to name."""
    assert publish_problem(_pipe('rocketride.null')) is None


def test_of_every_node_the_engine_serves_only_zip_and_indexer_cannot_run():
    """The decision table: every definition the engine has, internal ones included, through the one rule."""
    services = IJson.toDict(getServiceDefinitions([], True))['services']
    assert len(services) > 100
    refused = sorted(
        name
        for name in services
        if not component_checks._runs_in_a_pipeline(name if '.' in name else f'rocketride.{name}')
    )
    assert refused == ['indexer', 'zip'] or refused == ['rocketride.indexer', 'rocketride.zip'], refused


@pytest.mark.parametrize(
    ('definition', 'runs'),
    [
        ({'lanes': {'text': ['text']}, 'capabilities': []}, True),
        ({'lanes': {}, 'capabilities': ['invoke']}, True),
        ({'lanes': {}, 'capabilities': ['internal', 'invoke']}, True),  # internal is not the test: it runs
        ({'capabilities': 'invoke'}, True),
        ({'capabilities': ['Invoke']}, True),  # the engine reads capabilities case-blind
        ({'lanes': {}, 'capabilities': ['INVOKE']}, True),
        ({'capabilities': 'iNvOkE'}, True),
        ({'capabilities': ['invoke ']}, False),  # the engine refuses this cap: no trimming
        ({'capabilities': ['\u0130nvoke']}, False),  # only A to Z fold, as in the engine
        ({'capabilities': ['invo\u212ae']}, False),  # the Kelvin sign is not k to the engine
        ({'capabilities': [None, 7, ['invoke']]}, False),
        ({'lanes': {'_source': ['tags']}, 'capabilities': ['internal']}, True),
        ({'lanes': {}, 'capabilities': ['internal']}, False),
        ({'capabilities': ['internal']}, False),
        ({'lanes': None, 'capabilities': None}, False),
        ({}, False),
        (None, True),  # no such node: the structural check names it
    ],
)
def test_the_rule_reads_lanes_and_the_invoke_capability(monkeypatch, definition, runs):
    monkeypatch.setattr(component_checks, '_definition_of', lambda provider: definition)
    assert component_checks._runs_in_a_pipeline('acme.node') is runs
