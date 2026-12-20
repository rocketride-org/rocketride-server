# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool contract hosts rely on: annotations, reasons, upfront loading, instructions.

Every tool in ``register_all`` must declare all three annotation booleans with a
reason. A new registration fails ``test_every_tool_sets_all_three_hints_explicitly``
until it passes ``hints=`` and adds a row to ``EXPECTED_HINTS``.
"""

import re
from pathlib import Path

import pytest
from mcp.client import Client

from ai.modules.mcp import apps
from ai.modules.mcp import handlers
from ai.modules.mcp.handlers import build_mcp_server
from ai.modules.mcp.tooling import ToolRegistry
from ai.modules.mcp.tools import capability, register_all

from .conftest import EXPECTED_TOOL_NAMES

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


def test_every_tool_sets_all_three_hints_explicitly(registry):
    tools = registry.tools()

    assert {tool.name for tool in tools} == set(EXPECTED_TOOL_NAMES)
    for tool in tools:
        assert tool.annotations is not None, f'{tool.name} has no annotations'
        assert isinstance(tool.annotations.read_only_hint, bool), tool.name
        assert isinstance(tool.annotations.destructive_hint, bool), tool.name
        assert isinstance(tool.annotations.open_world_hint, bool), tool.name


def test_hints_match_the_pinned_table(registry):
    assert _annotation_triples(registry) == EXPECTED_HINTS


def test_every_tool_has_a_reason(registry):
    for name in registry.names():
        assert registry.hints(name).reason.strip(), name


def test_read_only_tools_are_never_destructive(registry):
    for name, (read_only, destructive, _open_world) in _annotation_triples(registry).items():
        assert not (read_only and destructive), name


def test_open_world_tools_are_exactly_the_execution_tools_and_validate_pipeline(registry):
    open_world = {name for name, triple in _annotation_triples(registry).items() if triple[2]}

    assert open_world == {'run_pipeline', 'run_dropper_pipe', 'send_data', 'send_files', 'validate_pipeline'}


def test_always_load_is_exactly_the_core_workflow_tools(registry):
    tools = registry.tools()

    assert {tool.name for tool in tools if (tool.meta or {}).get('anthropic/alwaysLoad') is True} == CORE_WORKFLOW_TOOLS
    assert not [tool.name for tool in tools if 'anthropic/maxResultSizeChars' in (tool.meta or {})]


def test_widget_meta_is_preserved_next_to_other_meta(registry):
    log_traces = next(tool for tool in registry.tools() if tool.name == 'log_traces')

    assert log_traces.meta['ui']['resourceUri'] == apps.TRACE_VIEWER_URI


def test_descriptions_and_instructions_fit_claude_code_upfront_limit(registry):
    for tool in registry.tools():
        assert len(tool.description) < _UPFRONT_LIMIT_CHARS, tool.name
    assert len(handlers.SERVER_INSTRUCTIONS) < _UPFRONT_LIMIT_CHARS
    assert handlers.SERVER_INSTRUCTIONS.startswith('RocketRide')


def test_server_instructions_name_every_offered_tool():
    missing = [name for name in EXPECTED_TOOL_NAMES if name not in handlers.SERVER_INSTRUCTIONS]

    assert missing == []


@pytest.mark.asyncio
@pytest.mark.parametrize(('mode', 'protocol_version'), [('auto', '2026-07-28'), ('legacy', '2025-11-25')])
async def test_server_advertises_instructions(fake_engine, mode, protocol_version):
    async with Client(build_mcp_server(lambda: fake_engine), mode=mode) as client:
        assert client.instructions == handlers.SERVER_INSTRUCTIONS
        assert client.protocol_version == protocol_version


def test_three_corrected_descriptions(registry):
    descriptions = {tool.name: tool.description for tool in registry.tools()}

    assert 'zero client-side' not in descriptions['validate_pipeline']
    assert 'single-component form' in descriptions['validate_pipeline']
    assert 'status' in descriptions['list_running_pipelines']
    assert 'not terminated' in descriptions['deploy_remove']


# A word that narrows or refuses: a clause about clearing that holds one does not let clearing reach any component
_NARROWS = re.compile(r'\b(not|no|never|none|only|must|cannot|denied|sources?|reject\w*|refus\w*)\b', re.IGNORECASE)


def _clearing_reaches_any_component(text: str, component: str = 'any component') -> bool:
    """
    Whether ``text`` says clearing reaches every component, and nothing in that clause narrows it.

    Clauses end at a full stop, a semicolon or an opening parenthesis. The
    clauses that name clearing (``clear``, ``manual``) and ``component`` must
    exist, and none may refuse or narrow: "to clear, any component that is not
    a source is rejected" is the opposite of what the server does.
    """
    clauses = [c for c in re.split(r'[.;(]', text) if re.search(r'clear|manual', c, re.IGNORECASE) and component in c]
    return bool(clauses) and not any(_NARROWS.search(c) for c in clauses)


def test_what_takes_a_schedule_is_said_where_a_host_and_a_person_read_it(registry):
    """The server refuses a request source, a listener without a window and a node that is no source."""
    tool = next(t for t in registry.tools() if t.name == 'deploy_set_schedule')
    root = Path(__file__).resolve().parents[6]
    page = (root / 'docs' / 'public' / 'mcp' / 'http' / 'tools.md').read_text(encoding='utf-8')
    contract = (root / 'docs' / 'agents' / 'skills' / 'MCP_TOOL_CONTRACT.md').read_text(encoding='utf-8')
    texts = {
        'the tool': tool.description,
        'its source_id field': tool.input_schema['properties']['source_id']['description'],
        'its public page': page.split('### deploy_set_schedule')[1].split('\n### ')[0],
        'the tool contract': next(line for line in contract.splitlines() if line.startswith('| `deploy_set_schedule`')),
    }
    for where, text in texts.items():
        text = ' '.join(text.split())
        assert 'runs by itself' in text and 'request source' in text, where
        # Each says it of the request source itself: "takes any schedule" must not pass
        assert 'never a request source' in text or re.search(r'request source[^.]*takes no schedule', text), where
        assert 'listener' in text and 'only with' in text.split('listener')[1] and 'ttl' in text, where
        # Clearing asks none of it, and each says so: read alone, the rule would keep a stored schedule that no longer fits
        assert _clearing_reaches_any_component(text), where
    ttl = tool.input_schema['properties']['ttl']['description']
    assert re.search(r'not needed to clear', ttl) and 'required to clear' not in ttl.lower()
    assert _clearing_reaches_any_component(capability._MISSING_HINTS['source_id'], 'the component whose schedule goes')


def test_a_text_that_refuses_clearing_is_not_read_as_allowing_it():
    """The check itself: each way of narrowing clearing fails it, the server's words pass."""
    assert _clearing_reaches_any_component("To clear ('manual'), any component of that version")
    assert not _clearing_reaches_any_component("To clear ('manual'), any component that is not a source is rejected")
    assert not _clearing_reaches_any_component("Clearing ('manual') works on any component that is a source")
    assert not _clearing_reaches_any_component("To clear ('manual'), any component but a request source is refused")
    assert not _clearing_reaches_any_component('Clearing works only on a source, never on any component')
    assert not _clearing_reaches_any_component("A request source takes no schedule. 'manual' clears it")
    hint = "pass a source (to clear with 'manual', only of a source; the component whose schedule goes)"
    assert not _clearing_reaches_any_component(hint, 'the component whose schedule goes')
