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
Weaviate save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no server: the
collection name follows Weaviate's rule. Nothing is probed: where the server
is, its gRPC port and its key belong to the node's connection in the
keyring, which a save does not open. A wrong key, an unreachable server or a
closed gRPC port is reported when the IGlobal opens the caller's client
(``weaviate.open_client``).
"""

import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

# Official Weaviate collection name rule
WEAVIATE_COLLECTION_RE = re.compile(r'^[A-Z][_0-9A-Za-z]*$')


def check_collection(config: Mapping) -> None:
    """
    Check the collection name against Weaviate's rule (no existence check).

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node. A name that is not text is a problem too.

    Args:
        config: The resolved node config (``collection``).
    """
    collection = config['collection'] or ''
    if not isinstance(collection, str):
        warning('Collection name must be text')
        return
    if not WEAVIATE_COLLECTION_RE.fullmatch(collection.strip()):
        warning(
            'Start with uppercase; only letters/numbers/underscore; no spaces or special characters '
            '(/ , . : ; \' " { } ( ) % ^ & $ # @ - ! ? * + = [ ] | \\ ~ < >).'
        )


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no server."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: its shape, then, unless ``syntaxOnly``, the local checks.

        Nothing here leaves the process (R418): a save runs on the server's
        event loop. The server, its gRPC port and its key are the
        connection's, checked when the IGlobal opens the caller's client.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The stored values, parameters included: a save-time check reads what
        # the form holds (the collection a call may override is one of them)
        config = self._resolved()
        if syntaxOnly:
            return
        check_collection(config)
