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
Guild.ai tool node - global (shared) state.

Reads the run options from the resolved node config; the workspace (its owner
and name), the trigger API key, the endpoint, the CA and TLS verification come
from the node's Guild connection, held on the instance. Tool logic lives on IInstance via
@tool_function; the pipeline lane handlers live there too (dual node).
"""

from __future__ import annotations

from typing import Any

from ai.common.utils import parse_bool
from ai.common.utils.outbound import MAX_CONNECTION_CA, ca_problem
from rocketlib import IGlobalBase

from . import guild_client

DEFAULT_BASE_URL = 'https://app.guild.ai'

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'guild'


#: The session cap when the configuration gives none (the schema's default).
DEFAULT_MAX_SESSIONS = 10

#: The highest session cap the node accepts (the schema's maximum).
MAX_SESSIONS = 1000


def read_max_sessions(value: Any) -> int:
    """
    The per-request session cap from the node's ``maxSessions`` setting.

    Args:
        value: The configured value; absent or None is the schema's default.

    Returns:
        The cap, from 1 to ``MAX_SESSIONS``.

    Raises:
        ValueError: The value is not a whole number in that range; the message names the setting, not the value.
    """
    if value is None:
        return DEFAULT_MAX_SESSIONS
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_SESSIONS:
        raise ValueError(f'tool_guild: maxSessions must be a whole number from 1 to {MAX_SESSIONS}')
    return value


class IGlobal(IGlobalBase):
    """Global state for tool_guild: one caller's HTTP session to Guild, built once and closed in endGlobal."""

    base_url: str = DEFAULT_BASE_URL
    #: The workspace's owner, the first path segment of the Guild app URL (the connection's field)
    owner: str = ''
    #: The workspace the agents run in, the second path segment (the connection's field)
    workspace: str = ''
    #: Whether every request verifies the server's TLS certificate (the connection's field)
    verify_tls: bool = True
    #: How many Guild sessions one request may start (the node's setting); a call cannot raise it
    max_sessions: int = DEFAULT_MAX_SESSIONS
    #: The caller's one ``requests.Session``, carrying the trigger key as Basic auth
    http: Any = None

    def beginGlobal(self) -> None:
        """
        Fetch the Guild connection, read the resolved config and open the caller's HTTP session.

        Raises:
            ValueError: No Guild connection could be had (the server's words), its workspace owner or workspace is
                blank, its key is incomplete or its CA is too large; or a session cap outside 1..MAX_SESSIONS.
        """
        # The resolved config: the session cap (agent, resultMode and timeout are per call), no process-env fallback
        cfg = self.config

        # The workspace, key, endpoint, CA and TLS verification of the node's Guild connection, held on this instance.
        # NOTE: the endpoint is deliberately NOT validated via validate_public_url - Guild
        # offers enterprise / self-hosted deployments which may sit on a private host,
        # which that SSRF guard rejects. The host only ever comes from the connection;
        # agent-supplied values are confined to path segments by
        # guild_client.safe_segment.
        self.owner, self.workspace, key_id, key_secret, self.base_url, ca_pem, self.verify_tls = (
            self._fetch_connection()
        )

        # Guild bills per automation (100/month on the free tier), so the node
        # caps how many sessions one request may start. The cap is the node's
        # setting, not a param: a call cannot raise it and spend more of the
        # key's automations. The count is the instance's, so one caller's
        # requests never exhaust another's. An absent or None cap is the
        # schema's default; anything else outside 1..MAX_SESSIONS fails the start
        self.max_sessions = read_max_sessions(cfg.get('maxSessions'))

        # One HTTP session for every call this caller makes, with the key as Basic
        # auth, trusting a connection's own CA beside the usual roots
        self.http = guild_client.open_http_session(key_id, key_secret, ca_pem)

    def _fetch_connection(self) -> tuple:
        """
        The Guild connection's workspace, key, endpoint, CA and TLS verification, fetched from the server for this control.

        The workspace (its owner and name) is the connection's, so one published pipeline runs each caller's agents
        in that caller's own workspace. The key goes only to the connection's endpoint (Guild Cloud when it names
        none). TLS verification is the connection's, so neither the pipeline nor a call can turn it off for the key;
        only a false value turns it off, and an absent, None or unreadable one verifies.

        Returns:
            ``(owner, workspace, key_id, key_secret, base_url, ca_pem, verify_tls)``.

        Raises:
            ValueError: No connection to be had (the server's words, and what to do), a connection whose workspace
                owner or workspace is blank, one whose key is incomplete, or one whose CA is over the connection-CA
                limit. Never quotes the key or the CA.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_guild runs on a Guild connection, but none could be had ({e}); choose a connection for this '
                'node in its settings, or add one under Settings > Agent Connections'
            ) from None
        # A blank owner or workspace would build /api/workspaces//...: refuse it here, naming the field
        owner = str(fields.get('owner') or '').strip()
        if not owner:
            raise ValueError("tool_guild: the Guild connection's workspace owner is empty")
        workspace = str(fields.get('workspace') or '').strip()
        if not workspace:
            raise ValueError("tool_guild: the Guild connection's workspace is empty")
        key_id = str(fields.get('keyId') or '').strip()
        key_secret = str(fields.get('keySecret') or '').strip()
        if not key_id or not key_secret:
            raise ValueError("tool_guild: the Guild connection's API key is incomplete (its id or its secret is empty)")
        base_url = (str(fields.get('endpoint') or '').strip() or DEFAULT_BASE_URL).rstrip('/')
        ca_pem = str(fields.get('caCertificate') or '')
        # The session's trust bundle (guild_client.SystemTrustAdapter) loads the CA without the bound every other
        # connection client applies, and a connection saved before the save-time check can hold a larger one: refuse
        # it here, in the same words, before any trust is built from it
        if len(ca_pem) > MAX_CONNECTION_CA:
            raise ValueError(ca_problem(ca_pem, 'caCertificate'))
        return owner, workspace, key_id, key_secret, base_url, ca_pem, parse_bool(fields.get('verifyTls'), default=True)

    def endGlobal(self) -> None:
        """Close the caller's HTTP session."""
        http, self.http = self.http, None
        if http is not None:
            http.close()
