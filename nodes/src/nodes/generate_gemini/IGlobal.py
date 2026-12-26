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
The control of a Gemini media node: its kind, its Gemini client and its connection.

The package serves three services (``image_generate_gemini``, ``audio_generate_gemini``,
``video_generate_gemini``); a control's kind is the media class its own service declares.
"""

import os
from typing import Any, Callable, Iterator

from rocketlib import IGlobalBase, IJson, getServiceDefinition


class IGlobal(IGlobalBase):
    """One Gemini client per control, built from the Gemini API key of the node's ``google`` connection (API key mode)."""

    #: ``'image'``, ``'audio'`` or ``'video'``: the class of this control's service.
    kind: str = ''

    #: The google-genai client (``gemini_generate.connect``); None before beginGlobal and after endGlobal.
    client: Any = None

    #: The node's connection, which every call's model is checked against.
    connection: Any = None

    #: The kind's generator (``gemini_generate.GENERATORS``), set by beginGlobal.
    generator: Callable[..., Iterator[Any]]

    def beginGlobal(self):
        """Learn the control's kind, fetch the node's Google connection (API key mode) and build the client from its key."""
        from depends import depends

        depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

        from ai.common.media import MEDIA_KINDS

        from .gemini_generate import GENERATORS, connect

        provider = self.config.node.provider
        definition = IJson.toDict(getServiceDefinition(provider) or {})
        kinds = [kind for kind in definition.get('classType') or [] if kind in MEDIA_KINDS]
        if len(kinds) != 1:
            raise ValueError(f'{provider}: its service declares no single media class ({", ".join(MEDIA_KINDS)})')
        self.kind = kinds[0]
        self.generator = GENERATORS[self.kind]

        # The node's Google connection, in API key mode (the server refuses
        # another mode): the Gemini API key comes from its fields
        self.connection = self.server.credentials('google')
        self.client = connect(self.connection.fields['apikey'])

    def endGlobal(self):
        """Close the client and let the connection go."""
        self.connection = None
        client, self.client = self.client, None
        if client is not None:
            from .gemini_generate import close

            close(client)
