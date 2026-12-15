# Copyright 2026 Aparavi Software AG. MIT License.
"""The five tools the MCP server lists: ``search``, the three execute tools and ``upload_file``."""

from typing import Dict

from ..functions import Function
from ..tooling import ToolRegistry
from . import execute, search, upload

# The title hosts show in place of a tool's name, including in the prompt that asks the user to
# allow a call (Claude's directory requires one on every tool). Sentence case, starts with a verb,
# no final period, and never makes a tool that changes something sound like one that only reads.
TOOL_TITLES: Dict[str, str] = {
    'search': 'Find a function or published pipe',
    'execute_read': 'Run a function or pipe that only reads',
    'execute_write': 'Run a function or pipe that makes changes',
    'execute_destructive': "Run a function or pipe that deletes or can't be undone",
    'upload_file': 'Upload a file to your store',
}


def register_all(registry: ToolRegistry, table: Dict[str, Function], *, local_engine: bool) -> None:
    """Register the five tools over the function table ``table``.

    ``local_engine`` offers the self-hosted-only functions (``functions.LOCAL_ENGINE_ONLY``, none
    today) when the engine is bound to loopback, so its host is the caller's own machine, and lets
    ``upload_file`` download from any address there.
    """
    search.register(registry, table, local_engine=local_engine)
    execute.register(registry, table, local_engine=local_engine)
    upload.register(registry, local_engine=local_engine)
    registry.set_titles(TOOL_TITLES)
