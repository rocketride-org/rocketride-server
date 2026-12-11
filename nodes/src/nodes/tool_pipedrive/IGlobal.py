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
Pipedrive tool node - global (shared) state.

Reads the API token and the company domain from the resolved node config (or,
with no token of the node's own, from its Pipedrive connection, held on the
instance) and opens the HTTP session every request goes through. The read-only gate, the
published tool groups and the raw-request switch are the node's configuration
too, read here once, so a call cannot widen what the token may do.
"""

from __future__ import annotations

import requests
from rocketlib import IGlobalBase, warning

from ai.common.utils import no_cookie_session

from .pipedrive_client import BASE_URL, BASE_URL_V2, _company_host, base_url_for, base_url_v2_for
from .tool_groups import ALL_GROUPS, normalize_groups, oversized_warning

#: The one sentence a ``toolGroups`` value the node refuses fails the start with: it names the setting, never its value.
TOOL_GROUPS_REFUSED = 'tool_pipedrive: toolGroups must list tool groups this node implements, or "all"'

#: The credential type a node with no token of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'pipedrive'


class IGlobal(IGlobalBase):
    """Global state for tool_pipedrive: the account token, its API bases, the HTTP session and the tool surface."""

    token: str = ''
    company_domain: str = ''
    base_url: str = BASE_URL
    #: Search tools only - Pipedrive retired the v1 search routes.
    base_url_v2: str = BASE_URL_V2
    session: requests.Session | None = None
    #: Whether every call is refused writes (the node's setting)
    read_only: bool = True
    #: The tool groups every call publishes (the node's setting)
    tool_groups: frozenset = frozenset()
    #: Whether every call publishes the raw ``request`` tool (the node's setting)
    allow_raw_request: bool = False

    def beginGlobal(self) -> None:
        """Read the token, the domain and the tool surface, then open the control's HTTP session.

        The write gate, the tool groups and the raw-request switch are the node's settings,
        not a call's, so no call can widen them.

        Raises:
            Exception: If the token is blank, or the tool groups are not a list of groups this node implements.
        """
        # The resolved config: the token a secret written in the node's API Token setting
        # or, left empty, its Pipedrive connection's
        cfg = self.config

        # The write gate, the tool groups and the raw-request switch are the node's settings: a call
        # cannot widen them (_call_switches says what an absent value reads as)
        self.read_only, self.allow_raw_request = self._call_switches(cfg)
        raw_groups = cfg.get('toolGroups')
        self.tool_groups = self._tool_groups(raw_groups)
        # Advisory only, once at start: a selection that publishes more tools than an LLM handles well
        oversized = oversized_warning(raw_groups, self.tool_groups)
        if oversized:
            warning(oversized)

        token = str(cfg.apiToken or '').strip()
        domain = str(cfg.companyDomain or '').strip()
        if not token:
            # No token of the node's own: it runs on its Pipedrive connection, held on this instance
            token, domain = self._fetch_connection(domain)
        self.token = token
        self.company_domain = domain
        self.base_url = base_url_for(self.company_domain)
        self.base_url_v2 = base_url_v2_for(self.company_domain)

        if not self.token:
            raise Exception('tool_pipedrive: apiToken is required')

        # The one HTTP session every request of this configuration goes through;
        # the engine's environment never decides where the token is sent
        # The session may serve several callers: it keeps no cookie, so nothing of one call reaches
        # the next, and nothing a redirect sets reaches the host it redirects to
        self.session = no_cookie_session()

    def _fetch_connection(self, node_domain: str) -> tuple:
        """
        The Pipedrive connection's token and company domain, fetched from the server for this control.

        The token goes only where the connection's company domain says (``base_url_for``). A company domain set on
        the node beside a connection must be the connection's: a different one is refused rather than either one
        silently deciding where the token goes.

        Args:
            node_domain: The node's own company domain, stripped (may be empty).

        Returns:
            ``(token, company_domain)``.

        Raises:
            Exception: No connection could be had (the server's words, and what to do), its token is empty, or the
                node names another company. Never quotes the token.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise Exception(
                f'tool_pipedrive has no API token of its own, and no Pipedrive connection could be had ({e}); set '
                'its API token, or choose a connection for this node in its settings, or add one under Settings > '
                'Agent Connections'
            ) from None
        token = str(fields.get('apiToken') or '').strip()
        domain = str(fields.get('companyDomain') or '').strip()
        if not token:
            raise Exception("tool_pipedrive: the Pipedrive connection's API token is empty")
        # Compared as the company each one names (acme, acme.pipedrive.com and https://acme.pipedrive.com/ are one)
        if node_domain and _company_host(node_domain) != _company_host(domain):
            raise Exception(
                'tool_pipedrive runs on a Pipedrive connection, so its company comes from the connection; clear the '
                "node's Company Domain, or set it to the connection's"
            )
        return token, domain

    @staticmethod
    def _call_switches(config) -> tuple:
        """The write gate and the raw-request switch, from the control's configuration.

        At start the configuration is the resolved view, which gives a switch the stored config
        leaves absent or None the schema's default: ``readOnly`` false (writes on) and
        ``allowRawRequest`` true (the raw tool published). Writes are off for anything but
        exactly false, and the raw tool is on only for exactly true, so a non-boolean value
        keeps each closed, as does an absent or None one for a direct caller that passes a
        plain mapping.

        Args:
            config: The control's configuration (the resolved view at start).

        Returns:
            ``(read_only, allow_raw_request)``.
        """
        return config.get('readOnly') is not False, config.get('allowRawRequest') is True

    @staticmethod
    def _tool_groups(raw) -> frozenset:
        """The tool groups the node publishes, from its ``toolGroups`` setting.

        At start an absent or None setting reads as the schema's default, all eight groups. An
        empty value is the default set (``normalize_groups``). Anything else must be a list
        of groups this node implements (or ``all``): ``normalize_groups`` drops an unknown
        name, and falls back to the defaults when every name is unknown, which could
        publish more than the setting asked for, so such a value fails the start instead.

        Args:
            raw: The configured ``toolGroups`` value.

        Returns:
            The set of group names every call publishes.
        Raises:
            Exception: If the value is not a list of names this node implements.
        """
        if raw is None:
            return normalize_groups(None)
        known = ALL_GROUPS | {'all', '*'}
        if not isinstance(raw, (list, tuple)) or not all(
            isinstance(name, str) and name.strip().lower() in known for name in raw
        ):
            raise Exception(TOOL_GROUPS_REFUSED)
        return normalize_groups(raw)

    def endGlobal(self) -> None:
        """Close the control's session and let it go."""
        if self.session is not None:
            self.session.close()
        self.session = None
        self.token = ''
        self.company_domain = ''
        self.base_url = BASE_URL
        self.base_url_v2 = BASE_URL_V2
        self.read_only = True
        self.tool_groups = frozenset()
        self.allow_raw_request = False
