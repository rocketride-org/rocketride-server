# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool contract hosts rely on: annotations, reasons, upfront loading, instructions.

Every tool in ``register_all`` must declare all three annotation booleans with a reason. A new
registration fails ``test_hints_match_the_pinned_table`` until it adds a row to
``EXPECTED_HINTS``.
"""

import re
from pathlib import Path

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
    'upload_file': (False, True, True),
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


def test_what_takes_a_schedule_is_said_where_a_host_and_a_person_read_it():
    """The server refuses a request source, a listener without a window and a node that is no source."""
    args = load_functions()['deploy.set_schedule'].schema['properties']
    root = Path(__file__).resolve().parents[6]
    page = (root / 'docs' / 'public' / 'mcp' / 'http' / 'tools.md').read_text(encoding='utf-8')
    contract = (root / 'docs' / 'agents' / 'skills' / 'MCP_TOOL_CONTRACT.md').read_text(encoding='utf-8')
    texts = {
        'its source_id argument': args['source_id']['description'],
        'the public page': page.split('- `deploy.set_schedule` sets')[1].split('\n\n')[0],
        'the tool contract': next(
            line for line in contract.splitlines() if line.startswith('| `deploy.set_schedule` |')
        ),
    }
    for where, text in texts.items():
        text = ' '.join(text.split())
        assert 'runs by itself' in text and 'request source' in text, where
        # Each says it of the request source itself: "takes any schedule" must not pass
        assert 'never a request source' in text or re.search(r'request source[^.]*takes no schedule', text), where
        assert 'listener' in text and 'only with' in text.split('listener')[1] and 'ttl' in text, where
        # Clearing asks none of it, and each says so: read alone, the rule would keep a stored schedule that no longer fits
        assert _clearing_reaches_any_component(text), where
    ttl = args['ttl']['description']
    assert re.search(r'not needed to clear', ttl) and 'required to clear' not in ttl.lower()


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
