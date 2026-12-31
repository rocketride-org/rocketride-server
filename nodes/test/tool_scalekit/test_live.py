# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Opt-in staging smoke test. Never print account details or tool output."""

import os

import httpx
import pytest

from nodes.tool_scalekit.scalekit_client import AgentKit


@pytest.mark.skipif(
    os.getenv('ROCKETRIDE_SCALEKIT_LIVE') != '1', reason='Requires an explicitly enabled Scalekit staging account'
)
def test_connected_read():
    """Discover a connected account and run an operator-approved parameterless read."""
    name = os.environ['ROCKETRIDE_SCALEKIT_CONNECTION']
    tool = os.environ['ROCKETRIDE_SCALEKIT_READ_TOOL']
    cfg = {'identifier': os.environ['ROCKETRIDE_SCALEKIT_IDENTIFIER'], 'connections': name, 'toolAllow': tool}
    fields = {
        'clientId': os.environ['ROCKETRIDE_SCALEKIT_CLIENT_ID'],
        'clientSecret': os.environ['ROCKETRIDE_SCALEKIT_CLIENT_SECRET'],
    }
    with httpx.Client(base_url=os.environ['ROCKETRIDE_SCALEKIT_ENVIRONMENT_URL']) as http:
        client = AgentKit(cfg, fields, http)
        accounts = client.run('connections_list', {})
        assert any(row['connection_name'] == name and row['status'] == 'ACTIVE' for row in accounts['accounts'])
        tools = client.run('tools_list', {'connection_name': name})
        assert tool in [entry['name'] for entry in tools['tools']]
        result = client.run('execute', {'connection_name': name, 'tool_name': tool, 'tool_input': {}})
        assert result['success'] and result['execution_id']
