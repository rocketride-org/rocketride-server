# Copyright 2026 Aparavi Software AG. MIT License.
"""The five tools the MCP server lists: ``search``, the three execute tools and ``upload_file``."""

from typing import Dict

from ..functions import Function
from ..tooling import ToolRegistry
from . import execute, search, upload


def register_all(registry: ToolRegistry, table: Dict[str, Function], *, local_engine: bool) -> None:
    """Register the five tools over the function table ``table``.

    ``local_engine`` offers the self-hosted-only functions (``functions.LOCAL_ENGINE_ONLY``, none
    today) when the engine is bound to loopback, so its host is the caller's own machine, and lets
    ``upload_file`` download from any address there.
    """
    search.register(registry, table, local_engine=local_engine)
    execute.register(registry, table, local_engine=local_engine)
    upload.register(registry, local_engine=local_engine)
