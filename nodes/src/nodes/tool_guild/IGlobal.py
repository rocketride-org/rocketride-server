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

Reads the Guild API endpoint, trigger API key, workspace coordinates, and run
options from the resolved node config; with neither key half set, the key,
endpoint and CA come from the node's Guild connection, held on the instance. Tool logic lives on IInstance via
@tool_function; the pipeline lane handlers live there too (dual node).
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from ai.common.utils.outbound import MAX_CONNECTION_CA, ca_problem
from rocketlib import IGlobalBase

from . import guild_client

DEFAULT_BASE_URL = 'https://app.guild.ai'

#: The credential type a node with neither key half asks the server for (services.json "credentials")
CONNECTION_TYPE = 'guild'


def _endpoint_of(base_url: str) -> tuple:
    """
    The endpoint a base URL names, for comparing two spellings: scheme and host in any case, the default port as
    none, the path without its trailing slash; empty is Guild Cloud.
    """
    url = (base_url or '').strip() or DEFAULT_BASE_URL
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return (url,)
    scheme = parts.scheme.lower()
    if port == {'https': 443, 'http': 80}.get(scheme):
        port = None
    return (scheme, (parts.hostname or '').lower(), port, parts.path.rstrip('/'))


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
    owner: str = ''
    workspace: str = ''
    #: Whether every request verifies the server's TLS certificate (the node's setting)
    verify_tls: bool = True
    #: How many Guild sessions one request may start (the node's setting); a call cannot raise it
    max_sessions: int = DEFAULT_MAX_SESSIONS
    #: The caller's one ``requests.Session``, carrying the trigger key as Basic auth
    http: Any = None

    def beginGlobal(self) -> None:
        # The resolved config: the key halves, owner and workspace required by the
        # schema, the TLS switch and the session cap (agent, resultMode and timeout are
        # per call), no process-env fallback (the key halves are written in the
        # node's settings or come from its Guild connection)
        cfg = self.config

        # NOTE: deliberately NOT validated via validate_public_url - Guild offers
        # enterprise / self-hosted deployments which may sit on a private host,
        # which that SSRF guard rejects. The host only ever comes from config;
        # agent-supplied values are confined to path segments by
        # guild_client.safe_segment.
        self.base_url = cfg.baseUrl.strip().rstrip('/')

        # Decided on the values as stored, so every stored configuration starts as it did: both halves absent or
        # empty is the connection mode; one absent or empty half was the schema's refusal before the connection
        # existed, and still fails the start; a whitespace-only half passed the schema, so it still starts, and
        # each call fails by name (guild_client.call), as it always did
        raw_id, raw_secret = str(cfg.apiKeyId or ''), str(cfg.apiKeySecret or '')
        key_id, key_secret = raw_id.strip(), raw_secret.strip()
        ca_pem = ''
        on_connection = not raw_id and not raw_secret
        if on_connection:
            # Neither key half in the node: the key, endpoint and CA of its Guild connection, held on this instance
            key_id, key_secret, self.base_url, ca_pem = self._fetch_connection(self.base_url)
        elif not raw_id or not raw_secret:
            raise ValueError(
                'tool_guild: set both the API Key ID and the API Key Secret, or leave both empty to use a Guild '
                'connection'
            )
        # Required by the schema, but a whitespace-only value passes `required` and would
        # build /api/workspaces//...: refuse it here, naming the field.
        self.owner = cfg.owner.strip()
        if not self.owner:
            raise ValueError('tool_guild: owner must not be blank')
        self.workspace = cfg.workspace.strip()
        if not self.workspace:
            raise ValueError('tool_guild: workspace must not be blank')

        # TLS verification is the node's setting, not a param: a call cannot turn it off. Fail safe:
        # only an explicit false turns it off; an absent or None value (a config the schema's default
        # did not fill) verifies
        self.verify_tls = cfg.verifyTls is not False

        # Guild bills per automation (100/month on the free tier), so the node
        # caps how many sessions one request may start. The cap is the node's
        # setting, not a param: a call cannot raise it and spend more of the
        # key's automations. The count is the instance's, so one caller's
        # requests never exhaust another's. An absent or None cap is the
        # schema's default; anything else outside 1..MAX_SESSIONS fails the start
        self.max_sessions = read_max_sessions(cfg.get('maxSessions'))

        # Every call carries the key as HTTP Basic auth, readable in transit on plain http://; refused before the
        # session holding it is built, a Guild server on this machine excepted. A whitespace-only half sends nothing
        # (each call fails by name), so it has nothing to refuse
        if key_id and key_secret:
            # deferred: a cross-node lane test imports this module against an ai.common.utils stand-in without it
            from ai.common.utils import refuse_key_in_clear

            refuse_key_in_clear(
                self.base_url,
                sender='This Guild connection' if on_connection else 'The Guild node',
                secret='its API key',
                field='custom endpoint' if on_connection else 'Guild base URL',
            )

        # One HTTP session for every call this caller makes, with the key as Basic
        # auth, trusting a connection's own CA beside the usual roots
        self.http = guild_client.open_http_session(key_id, key_secret, ca_pem)

    def _fetch_connection(self, node_base_url: str) -> tuple:
        """
        The Guild connection's key, endpoint and CA, fetched from the server for this control.

        The key goes only to the connection's endpoint (Guild Cloud when it names none). A base URL set on the node
        beside a connection is refused rather than either one silently deciding where the key goes; the node's
        default (Guild Cloud) is no setting of its own. The two are compared as the endpoint each names.

        Args:
            node_base_url: The node's base URL as resolved, stripped (its default when unset).

        Returns:
            ``(key_id, key_secret, base_url, ca_pem)``.

        Raises:
            ValueError: A node base URL beside the connection, no connection to be had (the server's words, and what
                to do), a connection whose key is incomplete, or one whose CA is over the connection-CA limit. Never
                quotes the key or the CA.
        """
        if _endpoint_of(node_base_url) != _endpoint_of(DEFAULT_BASE_URL):
            raise ValueError(
                "tool_guild runs on a Guild connection, so its endpoint is the connection's; clear the node's Guild "
                'Base URL (or set it back to https://app.guild.ai), and set a custom endpoint on the connection'
            )
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_guild has no API key of its own, and no Guild connection could be had ({e}); set its API key, '
                'or choose a connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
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
        return key_id, key_secret, base_url, ca_pem

    def endGlobal(self) -> None:
        """Close the caller's HTTP session."""
        http, self.http = self.http, None
        if http is not None:
            http.close()
