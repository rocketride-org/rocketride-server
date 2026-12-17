# =============================================================================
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

"""
The Agent source as a LIVE SERVER loads it: the one place the engine's own service loader speaks.

Every other test of this service reads the JSON file or a fixture. None of
them proves the engine ACCEPTS the declaration: ``sourceKind: "dispatched"``
is a word the C++ service loader validates against a fixed set
(``engLib/store/services/services.cpp``), and a value it refuses is a load
error, so a declaration this repo's own schema no longer accepts would pass
every offline test and fail at start.

A bare engine interpreter is no use for it either: it carries the core
services alone (three of them), not the Python node services, so
``getServiceDefinition('webhook')`` answers nothing there. The server's
catalog is the instrument.

Skips unless the ``nodes:test`` bracket is up (it sets ``ROCKETRIDE_URI``
and ``RR_TEST_LIVE_SERVER=1``).
"""

from __future__ import annotations

import os

import pytest
import pytest_asyncio

# ==== Constants ==================================================================

#: The Agent source's logical type, from its protocol ``agent_source://``.
AGENT = 'agent_source'

#: The declared kind the whole feature rests on: the start carries the work.
DISPATCHED = 'dispatched'

#: The delivery slots the service declares, each taking at most one node.
SLOTS = ('onComplete', 'onError')


# ==== Fixtures ===================================================================


@pytest_asyncio.fixture(loop_scope='function')
async def client():
    """
    A connected client against the bracket's local server, or a skip.

    Yields:
        The connected RocketRideClient.
    """
    from rocketride import RocketRideClient

    uri = os.getenv('ROCKETRIDE_URI', '')
    if not uri or os.getenv('RR_TEST_LIVE_SERVER') != '1':
        pytest.skip(
            'set ROCKETRIDE_URI to a test server and RR_TEST_LIVE_SERVER=1 to run (the nodes:test bracket sets both)'
        )
    connected = RocketRideClient(uri=uri, auth=os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'))
    try:
        await connected.connect()
    except Exception as e:  # noqa: BLE001 - no server is a skip, not a failure
        pytest.skip(f'no server at {uri}: {e}')
    try:
        yield connected
    finally:
        try:
            await connected.close()
        except Exception:  # noqa: BLE001 - closing a closed client is not a failure
            pass


# ==== Tests ======================================================================


@pytest.mark.asyncio
async def test_the_engine_loads_the_agent_source_and_serves_its_declared_kind(client):
    """The catalog the server built is the engine's own reading of the file: the fourth kind was accepted."""
    answer = await client.get_services()
    services = (answer or {}).get('services') or {}

    # Guard against a vacuous pass: a catalog that served nothing would
    # satisfy every assertion below by absence
    assert services.get('webhook'), 'the catalog served no webhook: this is not a loaded node catalog'

    agent = services.get(AGENT)
    assert agent, f'the engine did not load {AGENT}: its service file was refused or never packaged'

    # What the source catalog shows, and the one declaration the schedule
    # rule and the engine key read
    assert agent.get('title') == 'Agent'
    assert agent.get('sourceKind') == DISPATCHED
    # "source" alone: it belongs in the source catalog, not beside the agent filters
    assert agent.get('classType') == ['source']


@pytest.mark.asyncio
async def test_the_agent_sources_delivery_slots_ride_the_catalog(client):
    """The canvas offers a connection per slot from the summary, so both must reach a client."""
    answer = await client.get_services()
    agent = ((answer or {}).get('services') or {}).get(AGENT) or {}
    slots = agent.get('invoke') or {}

    assert sorted(slots) == sorted(SLOTS), f'the delivery slots did not reach the catalog: {sorted(slots)}'
    for slot in SLOTS:
        # At most one node per slot: a delivery has one destination
        assert slots[slot].get('max') == 1, slot
        assert slots[slot].get('min') == 0, slot
        assert slots[slot].get('description'), f'{slot} must say what it is for'

    # NOT a tool channel: the slot's call is invoked by this source
    # alone, never offered to the agent, and the Playground enters it by data
    assert 'tool' not in slots


@pytest.mark.asyncio
async def test_the_agent_source_emits_the_prompt_on_a_lane_an_agent_reads(client):
    """The dispatch's prompt has to reach a downstream node, or the pipeline answers nothing."""
    answer = await client.get_services()
    agent = ((answer or {}).get('services') or {}).get(AGENT) or {}

    lanes = (agent.get('lanes') or {}).get('_source')
    assert lanes == ['questions', 'text'], lanes


@pytest.mark.asyncio
async def test_the_agent_source_declares_no_configuration_of_its_own(client):
    """A prompt in the node's CONFIG does not promote sharing, and a field nothing reads is a defect.

    The prompt rides the START: a caller's payload, or the one its schedule
    stores (package 2). That is the proven path - a source's written object
    flows down its lanes, as the webhook's does - so the node needs no field
    for it, and the delivery contract is the call named after each slot on
    the node wired to it, so it needs no field for that either.

    A ``param``-flagged leaf on a SOURCE is what this test pins shut: no
    other source service in the tree declares one, the source's instance is
    running before any caller opens a pipe, and a parameter that silently
    fails to reach it would make the schedule screen offer a field that
    changes nothing.
    """
    definition = await client.get_service(AGENT)

    # The engine lists every per-call parameter of a service here, with its
    # schema path: an empty list is the whole claim
    params = definition.get('params') or []
    fields = {str(one.get('field')) for one in params if isinstance(one, dict)}
    assert fields == set(), f'the Agent source declares a per-call parameter: {sorted(fields)}'

    # And no leaf of its own schema is one: the full definition lists every
    # leaf with its dotted path, so the prompt and the delivery fields would
    # show up here even unflagged
    leaves = {
        str(one.get('path') or one.get('name')) for one in definition.get('properties') or [] if isinstance(one, dict)
    }
    named = {
        leaf for leaf in leaves if 'prompt' in leaf.lower() or 'oncomplete' in leaf.lower() or 'onerror' in leaf.lower()
    }
    assert named == set(), (
        f'the Agent source carries configuration the dispatch and the slot contract replace: {sorted(named)}'
    )
