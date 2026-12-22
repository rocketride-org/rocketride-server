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

from rocketlib import IGlobalBase
from ai.common.chat import ChatBase


class IGlobal(IGlobalBase):
    """
    The control's OpenAI-compatible chat.

    The node fetches its connection when the pipeline starts and builds the
    chat from it: ``openai_compatible`` for llm_openai_api (the server's URL,
    its key and the CA it may name), ``nebius`` for the llm_nebius preset (its key).
    The connection is the control's caller's (the server resolves it by their
    own choice, then their home team's, then their org's), so on a pipeline
    many people call, each caller's control reaches the server their own
    connection names. No model is needed to start: each call binds its own
    (``Chat.resolve_call``).
    """

    chat: ChatBase | None = None

    def beginGlobal(self):
        """Fetch the node's connection and build the chat from its key and server URL."""
        # The node's packages, before the module that imports them: nothing else installs this file
        import os

        from depends import depends

        depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

        from .openai_client import NEBIUS_URL, Chat

        bag = self.IEndpoint.endpoint.bag
        provider = self.config.node.provider

        # The node's connection: the Nebius preset's reaches the Nebius API, any other names its server
        if provider == 'rocketride.llm_nebius':
            creds = self.server.credentials('nebius')
            base_url, ca = NEBIUS_URL, ''
        else:
            creds = self.server.credentials('openai_compatible')
            base_url = creds.fields['url']
            # A server behind a private CA, or with a self-signed certificate, names its CA on the connection
            ca = str(creds.fields.get('caCertificate') or '').strip()

        self._chat = Chat(provider, self.config, bag, creds.fields.get('apikey'), base_url, ca)
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
