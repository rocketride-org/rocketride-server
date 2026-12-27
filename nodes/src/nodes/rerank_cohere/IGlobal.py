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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
import os

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """
    The control's Cohere rerank client.

    The node fetches its key when the pipeline starts.
    """

    _reranker = None

    def _ensure_dependencies(self):
        """Install the SDK this node's requirements name (the node reads no environment variable)."""
        from depends import depends

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

    def beginGlobal(self):
        """
        Fetch the node's Cohere connection and build the rerank client from its key.

        The model (pinned by a named entry, or the custom one's name), the
        result count and the score threshold are each call's settings.
        """
        self._ensure_dependencies()

        # Import the rerank client
        from .rerank_client import RerankClient

        bag = self.IEndpoint.endpoint.bag
        creds = self.server.credentials('cohere')
        # The client keeps the connection: every call's model is checked against what it allows
        self._reranker = RerankClient(self.config.node.provider, bag, creds)

    def endGlobal(self):
        """Close the rerank client's HTTP client and let it go."""
        reranker, self._reranker = self._reranker, None
        if reranker is not None:
            reranker.close()
