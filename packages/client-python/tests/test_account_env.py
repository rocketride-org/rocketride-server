# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Stored environment variables have been removed: account.get_env, set_env and
get_environment_keys raise CommandException with one sentence and send nothing.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from rocketride import CONST_ENV_MASK
from rocketride.account import STORED_ENV_REMOVED, AccountApi
from rocketride.core import CommandException

SENTENCE = (
    'Stored environment variables have been removed: nothing reads them. '
    'A node takes a secret from its connection (Settings > Agent Connections).'
)


def _api():
    client = AsyncMock()
    client.call = AsyncMock(return_value={})
    client.request = AsyncMock(return_value={})
    return AccountApi(client), client


def test_the_sentence_is_the_one_the_product_shows():
    assert STORED_ENV_REMOVED == SENTENCE


@pytest.mark.parametrize(
    'call',
    [
        lambda api: api.get_environment_keys(),
        lambda api: api.get_env('user'),
        lambda api: api.get_env('team', 'team-1'),
        lambda api: api.get_env('org', 'org-1'),
        lambda api: api.set_env('user', {'ROCKETRIDE_A': 'a', 'ROCKETRIDE_B': None, 'ROCKETRIDE_C': CONST_ENV_MASK}),
        lambda api: api.set_env('team', {'ROCKETRIDE_A': 'a'}, scope_id='team-1'),
        lambda api: api.set_env('org', {}, scope_id='org-1'),
    ],
    ids=[
        'get_environment_keys',
        'get_env_user',
        'get_env_team',
        'get_env_org',
        'set_env_user',
        'set_env_team',
        'set_env_org',
    ],
)
def test_every_stored_env_call_raises_and_sends_nothing(call):
    api, client = _api()

    with pytest.raises(CommandException) as raised:
        asyncio.run(call(api))

    assert str(raised.value) == SENTENCE
    assert isinstance(raised.value, RuntimeError)
    client.call.assert_not_awaited()
    client.request.assert_not_awaited()
