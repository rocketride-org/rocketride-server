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

The resolved node config's incoming-webhook URL chooses the auth mode and
builds the shared SlackClient in it:

* webhook mode (a webhook URL is set): the client posts through the webhook,
  on an httpx client of the node's own built as bot mode's is (no proxy or
  certificate setting from the environment, no cookies); the node uses no
  connection.
* bot mode (no webhook URL): the node holds no token. Its service declares a
  ``slack`` credential that applies only when no webhook URL is set
  (``"when": {"webhookUrl": [null]}``), and the node fetches its bot token
  when the pipeline starts.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Optional

import httpx

from rocketlib import IGlobalBase, NoConnectionError

#: Slack's Web API
SLACK_API_BASE = 'https://slack.com/api'


#: What a bot-mode node with no connection says. The server chose its connection from the stored
#: config, where the webhook URL read as set, so it gave none; the node reads it empty. Two causes
#: read that way, and the node sees only the value, not which: a ``${...}`` reference whose variable
#: is empty (the server counts the reference as set, so clearing it or filling the variable is the
#: fix), and a value an older engine saved EMPTY and encrypted (the server never decrypts; saving
#: the pipe again leaves an empty value unencrypted). Choosing a connection fixes neither, so the
#: sentence names both remedies.
_SAVED_EMPTY = (
    'tool_slack: webhookUrl is saved empty (or its variable is empty), so this pipe was given no connection: '
    'clear the variable reference to use a Slack connection (bot mode) or give the variable a webhook URL; '
    'a webhookUrl saved empty is fixed by saving the pipe again'
)

#: The code of the server's refusal of a credential the node's stored config does not declare
_NOT_DECLARED = 'not_declared'


def _resolve_webhook_url(cfg: Mapping) -> str:
    """Return the webhook URL from the resolved config, or ``''`` for bot mode.

    The URL reaches the node through its config (a ``${ROCKETRIDE_SLACK_WEBHOOK_URL}``
    reference resolved per call); there is no process-env fallback.
    """
    return str(cfg.get('webhookUrl') or '').strip()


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
        Build the shared SlackClient: on the webhook URL, else on the bot token of the node's connection.

        Raises:
            ValueError: The webhook URL is not valid.
            NoConnectionError: Bot mode, and the node has no connection: its webhook URL read as set
                where the connection was decided, so the server refused the fetch as not declared
                (:data:`_SAVED_EMPTY` says what to do).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        self._ensure_dependencies()
        from .slack_client import SlackClient

        webhook_url = _resolve_webhook_url(self.config)
        web = None
        hook = None
        if webhook_url:
            # The webhook URL is the secret (its path is the token): it is posted through the node's own
            # client, which reads no proxy or certificate setting from the environment and keeps no cookie
            hook = httpx.Client(**httpx_kwargs(), cookies=no_cookies())
        else:
            try:
                creds = self.server.credentials('slack')
            except Exception as e:
                # The server refuses a fetch its stored config does not declare with the code not_declared:
                # the webhook URL read as set there. Any other refusal is the connection's own and passes as is
                if isinstance(e, NoConnectionError) or getattr(e, 'code', '') == _NOT_DECLARED:
                    raise NoConnectionError(_SAVED_EMPTY) from e
                raise
            web = httpx.Client(
                **httpx_kwargs(),
                cookies=no_cookies(),
                base_url=SLACK_API_BASE,
                headers={'Authorization': f'Bearer {creds.fields["token"]}'},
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

    def endGlobal(self) -> None:
        """Let the client go, and close the mode's HTTP client (the connection's, or the webhook's)."""
        web, self._web = self._web, None
        hook, self._hook = self._hook, None
        self._slack = None
        for client in (web, hook):
            if client is not None:
                client.close()
