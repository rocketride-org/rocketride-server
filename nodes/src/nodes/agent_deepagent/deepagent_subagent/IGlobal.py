# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
DeepAgent Subagent — global state for the managed sub-agent node.

Installs the shared dependencies (from the parent agent_deepagent/
requirements.txt) and instantiates the ``DeepAgentSubagentDriver`` held on
``self.agent``. All user-configured fields (``description``, ``system_prompt``,
``instructions``) are per-call parameters the driver reads from the described
instance's settings, so no configuration is kept here.
"""

from __future__ import annotations

import os
from typing import Any

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    agent: Any = None

    def beginGlobal(self) -> None:
        from depends import depends

        # Shared requirements.txt at the parent agent_deepagent/ level.
        requirements = os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            '..',
            'requirements.txt',
        )
        depends(requirements)

        from .subagent import DeepAgentSubagentDriver

        # The driver runs each delegated call's event loop on the node's process API, as the agent's driver does
        self.agent = DeepAgentSubagentDriver(self, process=self.process)

    def endGlobal(self) -> None:
        self.agent = None
