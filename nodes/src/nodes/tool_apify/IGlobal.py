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

"""
Apify tool node - global (shared) state.

Creates the control's ApifyClient from the token of the node's Apify
connection, and reads the run bounds (max items, run timeout, max cost) from
the node's configuration once. The bounds cap what a run may spend on the
builder's Apify account, so they are the node's settings, never a call's: no
call can raise them. Tool logic lives on IInstance via @tool_function.
"""

from __future__ import annotations

import math
import os
from decimal import Decimal
from typing import Any, Mapping, Union

from rocketlib import IGlobalBase

from depends import depends

# apify_client is imported at module scope, so the requirements are installed
# before that happens. This module is only imported on the run path (config mode
# imports the validator alone), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from apify_client import ApifyClient

#: The schema's defaults for the run bounds, used when the configuration gives no value
DEFAULT_MAX_ITEMS = 100
DEFAULT_RUN_TIMEOUT_SECS = 120
DEFAULT_MAX_COST_USD = Decimal('1')


def _bound(
    config: Mapping[str, Any], key: str, title: str, default: Union[int, Decimal], minimum: int, integer: bool
) -> Union[int, Decimal]:
    """
    Read one run bound from the node's configuration.

    Args:
        config: The control's resolved configuration (``self.config``).
        key: The setting's short name.
        title: The setting's title, as the error names it.
        default: The value when the configuration gives none (absent or None).
        minimum: The smallest value the setting admits.
        integer: True for a whole-number setting, False for a decimal one.

    Returns:
        The bound: an ``int`` for a whole-number setting, a ``Decimal`` otherwise.

    Raises:
        ValueError: The value is not a finite number of the setting's kind at or
            above its minimum. The message names the setting, never the value.
    """
    value = config.get(key)
    if value is None:
        return default
    kind = 'a whole number' if integer else 'a number'
    problem = ValueError(f'tool_apify: the {title} setting must be {kind} of at least {minimum}')
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        raise problem
    if not math.isfinite(value) or value < minimum:
        raise problem
    return value if integer else Decimal(str(value))


class IGlobal(IGlobalBase):
    """Global state for tool_apify: the control's ApifyClient and the run bounds of its configuration."""

    client: ApifyClient | None = None
    #: Upper cap on the items one call returns; an agent's own limit can only lower it (the node's setting)
    max_items: int = DEFAULT_MAX_ITEMS
    #: Seconds an Actor run may take, and how long a call waits for it (the node's setting)
    run_timeout_secs: int = DEFAULT_RUN_TIMEOUT_SECS
    #: The spend limit of one run of a pay-per-event Actor, in USD (the node's setting)
    max_cost_usd: Decimal = DEFAULT_MAX_COST_USD

    def beginGlobal(self) -> None:
        """
        Read the run bounds, fetch the node's Apify connection and build the control's ApifyClient from its token.

        Raises:
            ValueError: A run bound is not a number the node admits; the start fails before any client is built.
        """
        config = self.config

        # The run bounds are the node's settings, not params: a call cannot raise what a run may
        # take or spend on the builder's account. An absent or None value is the schema's default
        self.max_items = _bound(config, 'max_items', 'Max Items', DEFAULT_MAX_ITEMS, 1, integer=True)
        self.run_timeout_secs = _bound(
            config, 'run_timeout_secs', 'Run Timeout (seconds)', DEFAULT_RUN_TIMEOUT_SECS, 1, integer=True
        )
        self.max_cost_usd = _bound(config, 'max_cost_usd', 'Max Cost (USD)', DEFAULT_MAX_COST_USD, 0, integer=False)

        creds = self.server.credentials('apify')
        self.client = ApifyClient(token=creds.fields['apikey'])

    def endGlobal(self) -> None:
        """Close the client's transport and let the client go."""
        client, self.client = self.client, None
        if client is not None:
            client.http_client.close()
