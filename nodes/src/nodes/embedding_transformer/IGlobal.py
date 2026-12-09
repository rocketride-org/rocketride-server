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

from typing import Any, Optional
from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    embedding: Optional[Any] = None

    def beginGlobal(self):
        """Load the sentence-transformers model named by the resolved config.

        The selected profile pins the model (the custom profile names it); the
        custom profile's truncation and prefix knobs are each call's settings.
        """
        # Imported here: the module installs and loads sentence-transformers
        # (torch) as a side effect of being imported.
        from .sentenceTransformer import Embedding

        bag = self.IEndpoint.endpoint.bag
        self.embedding = Embedding(self.config.node.provider, self.config, bag)

    def endGlobal(self):
        """Close the embedding module and drop it.

        Closing releases its use of the shared local weights, or closes its
        model-server connection, which dropping the module alone leaves open.
        """
        embedding, self.embedding = self.embedding, None
        if embedding is not None:
            embedding.close()
