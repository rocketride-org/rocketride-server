from rocketlib import IGlobalBase
from ai.common.chat import ChatBase


class IGlobal(IGlobalBase):
    """
    The control's OpenAI-compatible chat.

    The node holds no key: its service declares a credential
    (``openai_compatible`` for llm_openai_api, whose connection names the
    server's URL; ``nebius`` for the llm_nebius preset), so the server resolves
    the connection its caller's levels chose, and the chat reaches the server
    through the egress proxy, which writes the connection's key into each
    request.
    """

    chat: ChatBase | None = None

    def beginGlobal(self):
        """
        Build the control's chat on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        from .openai_client import Chat

        bag = self.IEndpoint.endpoint.bag

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        self._chat = Chat(self.config.node.provider, self.config, bag, credential)

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
