# =============================================================================
# RocketRide Engine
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
Bright Data tool node - global (shared) state.

Reads the Bright Data API key, the two zone names and the guardrail settings
from the node config. Tool logic lives on IInstance via @tool_function.
"""

from __future__ import annotations

import os
from typing import Any

from ai.common.config import Config
from rocketlib import IGlobalBase, OPEN_MODE, error, warning

# Pipeline env vars must be ROCKETRIDE_-prefixed (only those are substituted,
# and the node-test framework maps ROCKETRIDE_<PROVIDER>_<ATTR> -> config).
BRIGHTDATA_API_KEY_ENV = 'ROCKETRIDE_BRIGHTDATA_API_KEY'

DEFAULT_MAX_RESULTS = 10
DEFAULT_MAX_CONTENT_BYTES = 200000


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    """Clamp ``value`` to [low, high], falling back to ``default`` when it is not a number."""
    if isinstance(value, bool):
        return default
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any) -> bool:
    """Read a config flag that may arrive as a bool or as the string 'true'/'false'."""
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


class IGlobal(IGlobalBase):
    """Global state for tool_brightdata."""

    apikey: str = ''
    unlocker_zone: str = ''
    serp_zone: str = ''
    default_country: str = ''
    max_results: int = DEFAULT_MAX_RESULTS
    max_content_bytes: int = DEFAULT_MAX_CONTENT_BYTES
    allowed_domains: str = ''
    allow_render: bool = False

    def beginGlobal(self) -> None:
        if self.IEndpoint.endpoint.openMode == OPEN_MODE.CONFIG:
            return

        cfg = Config.getNodeConfig(self.glb.logicalType, self.glb.connConfig)

        apikey = str(cfg.get('apikey') or '').strip() or os.environ.get(BRIGHTDATA_API_KEY_ENV, '').strip()
        if not apikey:
            error(
                f'tool_brightdata: apikey is required — set it in node config or the {BRIGHTDATA_API_KEY_ENV} env var'
            )
            raise ValueError('tool_brightdata: apikey is required')

        self.apikey = apikey
        self.unlocker_zone = str(cfg.get('unlockerZone') or '').strip()
        self.serp_zone = str(cfg.get('serpZone') or '').strip()
        self.default_country = str(cfg.get('defaultCountry') or '').strip().lower()
        self.max_results = _as_int(cfg.get('maxResults'), DEFAULT_MAX_RESULTS, 1, 20)
        self.max_content_bytes = _as_int(cfg.get('maxContentBytes'), DEFAULT_MAX_CONTENT_BYTES, 1, 50_000_000)
        self.allowed_domains = str(cfg.get('allowedDomains') or '').strip()
        self.allow_render = _as_bool(cfg.get('allowRender'))

    def validateConfig(self) -> None:
        try:
            cfg = Config.getNodeConfig(self.glb.logicalType, self.glb.connConfig)
            apikey = str(cfg.get('apikey') or '').strip() or os.environ.get(BRIGHTDATA_API_KEY_ENV, '').strip()
            if not apikey:
                warning('apikey is required')
            if not str(cfg.get('unlockerZone') or '').strip() and not str(cfg.get('serpZone') or '').strip():
                warning('set unlockerZone, serpZone or both: each tool needs its own zone')
        except Exception as e:
            warning(str(e))

    def endGlobal(self) -> None:
        self.apikey = ''
