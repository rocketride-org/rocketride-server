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
Elasticsearch / OpenSearch save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no server: the index or
collection name. An Elasticsearch cluster's URL and key are its Elasticsearch
connection's, and an OpenSearch server's URL and login are its OpenSearch
connection's, which no save reads. A save runs on the server's event
loop, so nothing here calls the server: a wrong key or password, or an
unreachable host, is reported when the node starts (``IGlobal.beginGlobal``).
"""

import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

from .backend import resolve_backend
from .constants import BACKEND_OPENSEARCH

# Index/collection name: 1-255 chars, lowercase letters, digits, . _ - ; no /
INDEX_NAME_RE = re.compile(r'^[a-z0-9._-]{1,255}$')


def check_elasticsearch(config: Mapping) -> None:
    """
    Check the Elasticsearch config's index name.

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node. An index name that is not text is reported as such.
    The node holds no host or port: its cluster's URL is the connection's.

    The index name should also start with a letter or a digit, and the warning
    gives the reason for each prefix it can be: Elasticsearch refuses a name
    starting with ``_`` or ``-`` outright, refuses the two dot-only names ``.``
    and ``..`` outright too (they are called invalid), and deprecates a name starting with
    ``.`` (except for hidden indices and internal indices managed by plugins,
    in its own index-name rules), so a dotted name is discouraged, not refused:
    the warning says only that, and makes no claim about what such an index
    is. This warning is where that is said: the node sends to the index its
    config names, and nothing between it and the cluster filters one.

    Args:
        config: The resolved node config (index).
    """
    index = config['index'] or ''
    if not isinstance(index, str):
        warning('Index name must be text')
    elif not INDEX_NAME_RE.fullmatch(index.strip()):
        warning("Index name is invalid. Use 1-255 lowercase chars: letters, digits, '_', '-', '.'; no '/' or spaces")
    elif index.strip() in ('.', '..'):
        warning("Index name is invalid: Elasticsearch refuses the names '.' and '..'")
    elif index.strip()[0] in '_-':
        warning(
            "Index name must start with a lowercase letter or a digit: Elasticsearch refuses a name starting with '_' "
            "or '-'"
        )
    elif index.strip()[0] == '.':
        warning(
            "Index name should not start with '.': Elasticsearch deprecates names starting with '.', except for "
            'hidden indices and internal indices managed by plugins; start it with a lowercase letter or a digit'
        )


def check_opensearch(config: Mapping) -> None:
    """
    Check the OpenSearch config's collection name.

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node. A collection name that is not text is a problem too.
    The node holds no host: its server's URL is the connection's.

    Args:
        config: The resolved node config (collection).
    """
    if not isinstance(config['collection'] or '', str):
        warning('Collection name must be text')
        return
    collection = (config['collection'] or '').strip()

    if collection and not INDEX_NAME_RE.fullmatch(collection):
        warning("Collection name is invalid. Use 1-255 chars: letters, digits, '_', '-', '.'; no '/' or spaces")


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the backend's checks that need no server."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: its shape, then, unless ``syntaxOnly``, the local checks.

        Nothing here leaves the process (R418): a save runs on the server's
        event loop. The server and the credential are checked when the node
        starts. A stored value of the wrong type is a warning, never an
        exception.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        config = self.config
        if syntaxOnly:
            return
        logical_type = self.config.node.provider
        if resolve_backend(logical_type) == BACKEND_OPENSEARCH:
            check_opensearch(config)
            return
        # The cluster's URL and key are the connection's, chosen per level, not saved here
        check_elasticsearch(config)
