# =============================================================================
# MIT License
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

"""RocketRide SQL global state: the node's settings, and nothing else.

The node reaches its database through the database door (``self.database`` on its instance), which the server
serves: the gateway holds the connection, the credential and the reflected schema. Every caller whose resolved
configuration is the same shares this IGlobal, and @me or @team reaches a different database for each caller, so nothing
here may belong to a database: no engine, no DSN, no schema. It holds only what the configuration determines.
"""

from typing import Any, Mapping

from rocketlib import IGlobalBase

from ai.common.database.db_global_base import DEFAULT_MAX_EXECUTE_ROWS, execute_settings


class IGlobal(IGlobalBase):
    """RocketRide SQL settings: the raw-SQL gate, its row cap, the retry count, the description and the table."""

    # The settings DatabaseInstanceBase reads off its IGlobal, read from the configuration in beginGlobal
    allow_execute: bool = False
    max_execute_rows: int = DEFAULT_MAX_EXECUTE_ROWS
    max_validation_attempts: int = 5
    db_description: str = ''
    table: str = ''
    # The node writes through its door and takes no connection, so the write check of DatabaseInstanceBase passes
    may_write: bool = True

    def beginGlobal(self) -> None:
        """Read the node's settings from its configuration; nothing is connected or reflected."""
        self.read_settings(self.config)

    def read_settings(self, config: Mapping[str, Any]) -> None:
        """Read the node's settings from a resolved configuration.

        Args:
            config: The node's configuration (the resolver's view: defaults applied, ``max_attempts`` bounded to
                [1, 20] by the schema).
        """
        self.allow_execute, self.max_execute_rows = execute_settings(config)
        self.max_validation_attempts = max(1, int(config['max_attempts']))
        self.db_description = (config['db_description'] or '').strip()
        self.table = (config['table'] or '').strip()
