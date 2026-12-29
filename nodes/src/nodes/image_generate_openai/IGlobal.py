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
Global handler for the OpenAI Images node.

The control keeps the node's ``openai`` connection, the same connection type the
OpenAI LLM and Vision nodes take, so one OpenAI connection serves every OpenAI
node. The model is a per-call parameter, checked against the connection by each
call; each call gets a client of its own, so a cancel closes that call's client alone.
"""

import os
from typing import Any

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """The control's state: the node's OpenAI connection, fetched when the pipeline starts."""

    #: The node's connection, which every call's model is checked against; None before beginGlobal and after endGlobal.
    connection: Any = None

    def beginGlobal(self):
        """Install the node's packages and fetch its OpenAI connection."""
        # The node's packages, before the module that imports them: nothing else installs this file
        from depends import depends

        depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

        self.connection = self.server.credentials('openai')

    def open_client(self) -> Any:
        """
        A client of the OpenAI API for one call, on the connection's key.

        Returns:
            An ``openai.OpenAI`` client of its own; the caller closes it.
        """
        from .openai_images import build_client

        return build_client(self.connection.fields['apikey'])

    def endGlobal(self):
        """Let the connection go; each call closed its own client."""
        self.connection = None
