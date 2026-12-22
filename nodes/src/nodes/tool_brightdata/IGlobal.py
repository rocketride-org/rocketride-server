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

Holds the control's HTTP session and the key of the node's Bright Data
connection, with the zone names and guardrail settings from the node config.
Tool logic lives on IInstance via @tool_function.
"""

from __future__ import annotations

from typing import Any

from rocketlib import IGlobalBase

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
    """Global state for tool_brightdata: the zones, the guardrails and the client on the connection's key."""

    apikey: str = ''
    session: Any = None
    unlocker_zone: str = ''
    serp_zone: str = ''
    default_country: str = ''
    max_results: int = DEFAULT_MAX_RESULTS
    max_content_bytes: int = DEFAULT_MAX_CONTENT_BYTES
    allowed_domains: str = ''
    allow_render: bool = False

    def beginGlobal(self) -> None:
        """Fetch the node's Bright Data connection, open the control's HTTP session and read the settings."""
        # deferred: an engine-path import; the session keeps no cookies and reads nothing from the environment
        from ai.common.utils import no_cookie_session

        cfg = self.config
        creds = self.server.credentials('brightdata')

        self.unlocker_zone = str(cfg.get('unlockerZone') or '').strip()
        self.serp_zone = str(cfg.get('serpZone') or '').strip()
        self.default_country = str(cfg.get('defaultCountry') or '').strip().lower()
        self.max_results = _as_int(cfg.get('maxResults'), DEFAULT_MAX_RESULTS, 1, 20)
        self.max_content_bytes = _as_int(cfg.get('maxContentBytes'), DEFAULT_MAX_CONTENT_BYTES, 1, 50_000_000)
        self.allowed_domains = str(cfg.get('allowedDomains') or '').strip()
        self.allow_render = _as_bool(cfg.get('allowRender'))

        self.apikey = str(creds.fields['apikey']).strip()
        self.session = no_cookie_session()

    def endGlobal(self) -> None:
        """Close the control's HTTP session and forget the key."""
        session, self.session = self.session, None
        self.apikey = ''
        if session is not None:
            session.close()
