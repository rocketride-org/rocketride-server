from rocketlib import IGlobalBase
from ai.common.chat import ChatBase


class IGlobal(IGlobalBase):
    """
    The control's OpenAI-compatible chat.

    The node fetches its connection when the pipeline starts and builds the
    chat from it: ``openai_compatible`` for llm_openai_api (the server's URL,
    its key and the CA it may name), ``nebius`` for the llm_nebius preset (its key).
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

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
