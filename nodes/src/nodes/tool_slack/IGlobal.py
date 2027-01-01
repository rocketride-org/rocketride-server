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
Slack tool node - global (shared) state.

The node always runs on its Slack connection, fetched when the pipeline
starts. The connection's credential mode (``credentialMode``) chooses the
mode and builds the shared SlackClient in it:

* ``bot`` (its bot token): the client calls Slack's Web API on an httpx client
  that carries the token.
* ``webhook`` (its incoming-webhook URL): the client posts through the
  webhook, on an httpx client of the node's own built as bot mode's is (no
  proxy or certificate setting from the environment, no cookies).

A connection that states neither mode, or whose mode's field is blank, is
refused in words.
"""

from __future__ import annotations

import os
from typing import Optional, Tuple

import httpx

from rocketlib import IGlobalBase

#: Slack's Web API
SLACK_API_BASE = 'https://slack.com/api'

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'slack'

#: The connection's credential mode that runs as a bot on its bot token
MODE_BOT = 'bot'

#: The connection's credential mode that posts only, through its incoming-webhook URL
MODE_WEBHOOK = 'webhook'


class IGlobal(IGlobalBase):
    """Global state for tool_slack."""

    _slack = None
    _web: Optional[httpx.Client] = None
    _hook: Optional[httpx.Client] = None

    def _ensure_dependencies(self) -> None:
        """Declare the packages this node's requirements name (the node reads no environment variable)."""
        from depends import depends

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

    def beginGlobal(self) -> None:
        """
        Build the shared SlackClient on the node's Slack connection: as a bot on its token, or on its webhook URL.

        Raises:
            CredentialRefused: The server refused the connection; its code and words pass on as they are.
            ValueError: The connection states neither mode, its mode's token or webhook URL is blank, or its
                webhook URL is not valid.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        self._ensure_dependencies()
        from .slack_client import SlackClient

        token, webhook_url = self._fetch_connection()
        web = None
        hook = None
        if webhook_url:
            # The webhook URL is the secret (its path is the token): it is posted through the node's own
            # client, which reads no proxy or certificate setting from the environment and keeps no cookie
            hook = httpx.Client(**httpx_kwargs(), cookies=no_cookies())
        else:
            web = httpx.Client(
                **httpx_kwargs(),
                cookies=no_cookies(),
                base_url=SLACK_API_BASE,
                headers={'Authorization': f'Bearer {token}'},
            )
        try:
            self._slack = SlackClient(
                self.config.node.provider,
                {'webhookUrl': webhook_url},
                self.IEndpoint.endpoint.bag,
                web=web,
                hook=hook,
            )
        except ValueError as e:
            for client in (web, hook):
                if client is not None:
                    client.close()
            raise ValueError(f'tool_slack: {e}') from e
        self._web = web
        self._hook = hook

    def _fetch_connection(self) -> Tuple[str, str]:
        """
        The node's Slack connection, fetched from the server for this control: its mode's bot token or webhook URL.

        The connection's ``credentialMode`` says which it holds: ``bot`` hands the node its ``token``, ``webhook``
        its ``webhookUrl``. Only the mode's own field is read.

        Returns:
            ``(token, webhook_url)``, stripped; exactly one of them is set, the one the mode holds.

        Raises:
            CredentialRefused: The server refused the connection (passed on as it is, its code included).
            ValueError: The connection states neither mode, or its mode's field is blank. Never quotes either.
        """
        fields = self.server.credentials(CONNECTION_TYPE).fields
        mode = fields.get('credentialMode')
        if mode == MODE_BOT:
            token = str(fields.get('token') or '').strip()
            if not token:
                raise ValueError(
                    "tool_slack: the Slack connection's bot token is empty; write it in the connection "
                    '(Settings > Agent Connections)'
                )
            return token, ''
        if mode == MODE_WEBHOOK:
            webhook_url = str(fields.get('webhookUrl') or '').strip()
            if not webhook_url:
                raise ValueError(
                    "tool_slack: the Slack connection's incoming-webhook URL is empty; write it in the connection "
                    '(Settings > Agent Connections)'
                )
            return '', webhook_url
        raise ValueError(
            f'tool_slack: the Slack connection states neither of its modes ({MODE_BOT} or {MODE_WEBHOOK}); choose one '
            'in the connection (Settings > Agent Connections): a bot token to run as a bot, or an incoming-webhook '
            'URL to post only'
        )

    def endGlobal(self) -> None:
        """Let the client go, and close the mode's HTTP client (the bot token's, or the webhook's)."""
        web, self._web = self._web, None
        hook, self._hook = self._hook, None
        self._slack = None
        for client in (web, hook):
            if client is not None:
                client.close()
