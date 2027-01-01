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
GoHighLevel tool node - global (shared) state.

Holds the control's session on the node's GoHighLevel connection and the location id
the connection's token is scoped to (a field of the connection's). The read-only flag, the
published tool groups (message sending among them) and the raw-request switch are the
node's configuration too, read here once, so a call cannot widen what the token may do.
"""

from __future__ import annotations

from typing import Any

from rocketlib import IGlobalBase

from .tool_groups import normalize_groups, unknown_groups

#: GoHighLevel's v2 API
GOHIGHLEVEL_API = 'https://services.leadconnectorhq.com'


class IGlobal(IGlobalBase):
    """Global state for tool_gohighlevel: the session on the token of the node's ``gohighlevel`` connection."""

    #: The control's ``requests`` session, carrying the connection's Private Integration Token.
    session: Any = None

    #: GoHighLevel's API, under which every path is addressed.
    base_url: str = ''

    #: The sub-account every tool addresses: the location id of the node's connection.
    location_id: str = ''

    #: Whether every call is refused writes and sees no write tool (the node's setting)
    read_only: bool = True

    #: The tool groups every call publishes, message_sending among them (the node's setting)
    tool_groups: frozenset = frozenset()

    #: Whether every call publishes the raw ``request`` tool (the node's setting)
    allow_raw_request: bool = False

    def beginGlobal(self) -> None:
        """Read the tool surface, then the location id and token of the node's connection, and build the control's session.

        The location id is the connection's, as its token is (the token is opaque, so the
        location cannot be derived from it, and without a location id GoHighLevel answers
        403 with a message that blames the token). The write gate, the tool groups and the
        raw-request switch are the node's settings, not a call's, so no call can widen them.

        Raises:
            Exception: If the connection's location id is blank after stripping, or the tool
                groups are not a list of groups this node implements.
        """
        from depends import load_depends

        load_depends(__file__)

        config = self.config

        # The write gate, the tool groups and the raw-request switch are the node's settings: a call
        # cannot widen them (_call_switches says what an absent value reads as)
        self.read_only, self.allow_raw_request = self._call_switches(config)
        self.tool_groups = self._tool_groups(config.get('toolGroups'))

        creds = self.server.credentials('gohighlevel')
        location_id = str(creds.fields.get('locationId') or '').strip()
        if not location_id:
            raise Exception(
                "tool_gohighlevel: the connection has no location id (the sub-account the connection's token is scoped to)"
            )
        self.location_id = location_id
        self.base_url = GOHIGHLEVEL_API
        # deferred: an engine-path import; the session this caller shares keeps no cookies, inside
        # a redirect chain as well as across its calls
        from ai.common.utils import no_cookie_session

        # The session reads nothing from the environment (no_cookie_session): a .netrc entry would replace the
        # connection's token, and the address the key goes to and the roots it trusts are the node's, its
        # connection's and the operator's outbound setting alone
        self.session = no_cookie_session()
        self.session.headers['Authorization'] = f'Bearer {creds.fields["apikey"]}'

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

        At start an absent or None setting reads as the schema's default, the empty list, which is the
        default set, as an empty one is. Anything else must be a list of groups this node implements
        (or ``all``); a value that is not fails the start with a sentence that names the setting,
        never its value.

        Args:
            raw: The configured ``toolGroups`` value.

        Returns:
            The set of group names every call publishes.
        Raises:
            Exception: If the value is not a list of names, or names a group this node does not implement.
        """
        refused = 'tool_gohighlevel: toolGroups must list tool groups this node implements, or "all"'
        if raw is None:
            return normalize_groups(None)
        # A blank entry is no group this node implements: refused, as Pipedrive refuses it, never read as absent
        if not isinstance(raw, (list, tuple)) or not all(isinstance(name, str) and name.strip() for name in raw):
            raise Exception(refused)
        if unknown_groups(raw):
            raise Exception(refused)
        return normalize_groups(raw)

    def endGlobal(self) -> None:
        """Close the control's session and let it go."""
        session, self.session = self.session, None
        self.base_url = ''
        self.location_id = ''
        self.read_only = True
        self.tool_groups = frozenset()
        self.allow_raw_request = False
        if session is not None:
            session.close()
