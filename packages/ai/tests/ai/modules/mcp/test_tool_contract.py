# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool contract hosts rely on: annotations, upfront loading, instructions.

Every tool in ``register_all`` must declare all three annotation booleans. A new
registration fails ``test_hints_match_the_pinned_table`` until it passes
``hints=`` and adds a row to ``EXPECTED_HINTS``.
"""

import pytest

from ai.modules.mcp import handlers
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import register_all

# (readOnlyHint, destructiveHint, openWorldHint), same table as docs/public/mcp/http/tools.md.
EXPECTED_HINTS = {
    'list_components': (True, False, False),
    'describe_component': (True, False, False),
    'resolve_config': (True, False, False),
    'validate_pipeline': (False, True, True),
    'describe_pipeline': (True, False, False),
    'run_pipeline': (False, True, True),
    'run_dropper_pipe': (False, True, True),
    'send_data': (False, True, True),
    'terminate': (False, True, False),
    'send_files': (False, True, True),
    'store_read': (True, False, False),
    'store_list': (True, False, False),
    'store_stat': (True, False, False),
    'store_get_url': (True, False, False),
    'save_template': (False, True, False),
    'load_template': (True, False, False),
    'deploy_add': (False, True, False),
    'deploy_list': (True, False, False),
    'deploy_status': (True, False, False),
    'deploy_versions': (True, False, False),
    'deploy_to_team': (False, True, False),
    'deploy_set_schedule': (False, True, False),
    'deploy_enable': (False, True, False),
    'deploy_disable': (False, True, False),
    'deploy_remove': (False, True, False),
    'monitor': (True, False, False),
    'list_running_pipelines': (True, False, False),
    'log_chapters': (True, False, False),
    'log_read': (True, False, False),
    'log_traces': (True, False, False),
    'log_trace': (True, False, False),
    'scaffold_node': (True, False, False),
    'list_integrations': (True, False, False),
}

CORE_WORKFLOW_TOOLS = {'list_components', 'describe_component', 'validate_pipeline', 'run_pipeline'}

# Claude Code's limit on what it reads upfront for one description or instructions text.
_UPFRONT_LIMIT_CHARS = 4096


@pytest.fixture
def registry():
    registry = ToolRegistry(local_engine=True)
    register_all(registry)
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
    assert _annotation_triples(registry) == EXPECTED_HINTS


def test_always_load_is_exactly_the_core_workflow_tools(registry):
    tools = registry.tools()

    assert {tool.name for tool in tools if (tool.meta or {}).get('anthropic/alwaysLoad') is True} == CORE_WORKFLOW_TOOLS
    assert not [tool.name for tool in tools if 'anthropic/maxResultSizeChars' in (tool.meta or {})]


def test_descriptions_and_instructions_fit_claude_code_upfront_limit(registry):
    for tool in registry.tools():
        assert len(tool.description) < _UPFRONT_LIMIT_CHARS, tool.name
    assert len(handlers.SERVER_INSTRUCTIONS) < _UPFRONT_LIMIT_CHARS
    assert handlers.SERVER_INSTRUCTIONS.startswith('RocketRide')
