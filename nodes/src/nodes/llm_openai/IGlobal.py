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


class IGlobal(IGlobalBase):
    """The OpenAI chat of one caller, built from the key of the node's ``openai`` connection."""

    def beginGlobal(self):
        """Fetch the node's OpenAI connection and build the chat from its key."""
        # The node's packages, before the module that imports them: nothing else installs this file
        import os

        from depends import depends

        depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

        from .openai_client import Chat

        creds = self.server.credentials('openai')
        self._chat = Chat(self.config.node.provider, self.config, self.IEndpoint.endpoint.bag, creds.fields['apikey'])
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's clients."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
