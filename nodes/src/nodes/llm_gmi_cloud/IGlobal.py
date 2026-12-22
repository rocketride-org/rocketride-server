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


import re
import os
from typing import Optional
from rocketlib import IGlobalBase
from ai.common.chat import ChatBase

#: The endpoint host a GMI Cloud connection may name: one to three DNS labels, before .gmi-serving.com
_DEPLOYMENT = re.compile(
    r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?){0,2}', re.IGNORECASE
)


class IGlobal(IGlobalBase):
    """
    The control's GMI Cloud chat.

    The node fetches its ``gmi`` connection (the key and the endpoint host
    under gmi-serving.com) when the pipeline starts and builds the chat from it.
    """

    _chat: Optional[ChatBase] = None

    def beginGlobal(self):
        """Fetch the node's GMI Cloud connection and build the chat from its key and endpoint host."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        from .gmi_cloud import Chat

        bag = self.IEndpoint.endpoint.bag

        # The node's GMI Cloud connection; an empty or blank endpoint host is the serverless API
        creds = self.server.credentials('gmi')
        deployment = (creds.fields.get('deployment') or '').strip() or 'api'
        # The key goes only to <deployment>.gmi-serving.com: one to three DNS labels, nothing that moves the host
        if not _DEPLOYMENT.fullmatch(deployment):
            raise ValueError(
                f"The GMI Cloud connection's endpoint host {deployment!r} is not one to three labels of a "
                '<host>.gmi-serving.com address; a URL of any other shape is refused'
            )

        self._chat = Chat(self.config.node.provider, self.config, bag, creds.fields['apikey'], deployment)
        # Every call's model is checked against the models the connection allows
        self._chat.connection = creds

    def endGlobal(self):
        """Close the chat's clients and let it go."""
        chat, self._chat = getattr(self, '_chat', None), None
        if chat is not None:
            chat.close()
