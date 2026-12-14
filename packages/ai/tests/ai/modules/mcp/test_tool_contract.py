# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool contract hosts rely on: annotations, reasons, upfront loading, instructions.

Every tool in ``register_all`` must declare all three annotation booleans with a reason. A new
registration fails ``test_hints_match_the_pinned_table`` until it adds a row to
``EXPECTED_HINTS``.
"""

import pytest
from mcp.client import Client

from ai.modules.mcp import apps
from ai.modules.mcp import handlers
from ai.modules.mcp.functions import GROUPS, load_functions
from ai.modules.mcp.handlers import build_mcp_server
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import register_all

from .conftest import EXPECTED_TOOL_NAMES

# (readOnlyHint, destructiveHint, openWorldHint).
EXPECTED_HINTS = {
    'search': (True, False, False),
    'execute_read': (True, False, True),
    'execute_write': (False, True, True),
    'execute_destructive': (False, True, True),
    'upload_file': (False, False, True),
}

# Claude Code's limit on what it reads upfront for one description or instructions text.
_UPFRONT_LIMIT_CHARS = 4096


@pytest.fixture(scope='module')
def registry():
    registry = ToolRegistry()
    register_all(registry, load_functions(), local_engine=True)
    return registry


def _annotation_triples(registry):
    return {
        tool.name: (
            tool.annotations.read_only_hint,
            tool.annotations.destructive_hint,
            tool.annotations.open_world_hint,
        )
        for tool in registry.tools()
    }


def test_hints_match_the_pinned_table(registry):
    assert tuple(registry.names()) == EXPECTED_TOOL_NAMES
    assert _annotation_triples(registry) == EXPECTED_HINTS


def test_every_tool_has_a_reason(registry):
    for name in registry.names():
        assert registry.get(name).hints.reason.strip(), name


def test_every_tool_loads_upfront_and_only_upload_file_carries_the_dropper(registry):
    tools = {tool.name: tool for tool in registry.tools()}

    assert all(tool.meta['anthropic/alwaysLoad'] is True for tool in tools.values())
    assert tools['upload_file'].meta['ui']['resourceUri'] == apps.DROPPER_URI
    assert [name for name, tool in tools.items() if 'ui' in tool.meta] == ['upload_file']


def test_descriptions_and_instructions_fit_claude_code_upfront_limit(registry):
    for tool in registry.tools():
        assert len(tool.description) < _UPFRONT_LIMIT_CHARS, tool.name
    assert len(handlers.SERVER_INSTRUCTIONS) < _UPFRONT_LIMIT_CHARS
    assert handlers.SERVER_INSTRUCTIONS.startswith('RocketRide')


def test_server_instructions_name_every_tool_and_every_group():
    missing = [name for name in (*EXPECTED_TOOL_NAMES, *GROUPS) if name not in handlers.SERVER_INSTRUCTIONS]

    assert missing == []


@pytest.mark.asyncio
@pytest.mark.parametrize(('mode', 'protocol_version'), [('auto', '2026-07-28'), ('legacy', '2025-11-25')])
async def test_server_advertises_instructions(fake_engine, mode, protocol_version):
    async with Client(build_mcp_server(lambda: fake_engine), mode=mode) as client:
        assert client.instructions == handlers.SERVER_INSTRUCTIONS
        assert client.protocol_version == protocol_version
