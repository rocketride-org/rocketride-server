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
resolver (``self.config``), then the checks that need no server: the
OpenSearch password is not an unfilled ${...}, the index or collection name,
the port, the host and the basic-auth user name. An Elastic Cloud
deployment's URL and key are its Elasticsearch connection's, which no save
reads. A save runs on the server's event
loop, so nothing here calls the server: a wrong key or password, or an
unreachable host, is reported when the node starts (``IGlobal.beginGlobal``).
"""

import math
import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

from ai.common.config import warn_if_credential_unresolved

from .backend import resolve_backend
from .constants import BACKEND_OPENSEARCH, CONNECTION_PROFILES, OPENSEARCH_CONNECTION_AUTH

# Index/collection name: 1-255 chars, lowercase letters, digits, . _ - ; no /
INDEX_NAME_RE = re.compile(r'^[a-z0-9._-]{1,255}$')


def port_number(port: object) -> int | None:
    """
    Read a stored port as a whole number, or None when it is not one.

    An int is taken as it is, and so is a float with no fraction (9200.0),
    which ``int()`` took before the save stopped probing. A string is
    stripped and read by ``int()`` ("9200", " 9200 "), as the probe's
    ``int(config['port'])`` read it. Anything else is not a port: a bool, a
    float with a fraction, NaN or Infinity (``int()`` of either raises), a
    blank string or a ${...} no variable filled (the schema passes both as
    text), or any other type.

    Args:
        port: The stored value.

    Returns:
        The port, or None.
    """
    if isinstance(port, bool):
        return None
    if isinstance(port, int):
        return port
    if isinstance(port, float):
        return int(port) if math.isfinite(port) and port.is_integer() else None
    if isinstance(port, str):
        try:
            return int(port.strip())
        except ValueError:
            return None
    return None


def check_elasticsearch(config: Mapping, on_connection: bool = False) -> None:
    """
    Check the Elasticsearch config's index name and port.

    Reports each problem with ``warning()`` and never raises: the user is
    still editing the node. Each check runs whatever the other found, so a
    bad index name and a bad port are both reported. A port that is not a
    whole number (``port_number``) is reported as such, and so is an index
    name that is not text: the resolver skips the type check for a value
    holding a ${...}, a list or dict holding one included.

    An Elastic Cloud deployment type (``on_connection``) holds no port: its
    cluster's URL is the connection's. Its index name must also start with a
    letter or a digit: the ``elasticsearch`` connection lets through no call
    to a hidden or system index (a name starting with ``.``), and
    Elasticsearch refuses a name starting with ``_`` or ``-`` in any case.

    Args:
        config: The resolved node config (index; port on the self-managed branch).
        on_connection: The deployment type reaches its cluster on the node's connection.
    """
    index = config['index'] or ''
    if not isinstance(index, str):
        warning('Index name must be text')
    elif not INDEX_NAME_RE.fullmatch(index.strip()):
        warning("Index name is invalid. Use 1-255 lowercase chars: letters, digits, '_', '-', '.'; no '/' or spaces")
    elif on_connection and not index.strip()[0].isalnum():
        warning(
            'Index name must start with a lowercase letter or a digit on Elastic Cloud: '
            'the Elasticsearch connection reaches no hidden or system index'
        )
    if on_connection:
        return
    port = port_number(config['port'])
    if port is None:
        warning('Port must be a whole number')
    elif port == 0:
        warning('Port cannot be 0')


def check_opensearch(config: Mapping) -> None:
    """
    Check the OpenSearch config's host, collection name and basic-auth user name.

    Reports the first problem with ``warning()`` and never raises: the user
    is still editing the node. A host, collection or user name that is not
    text is a problem too: the resolver skips the type check for a value
    holding a ${...}, a list or dict holding one included.

    The OpenSearch connection (``OPENSEARCH_CONNECTION_AUTH``) reads no
    Host: its cluster's URL is the connection's, so an empty Host is no
    problem there. Its collection must also start with a letter or a digit:
    the ``opensearch`` connection lets through no call to a hidden or system
    index (a name starting with ``.``), and OpenSearch refuses a name
    starting with ``_`` or ``-`` in any case. Basic and no authentication
    are checked as before.

    Args:
        config: The resolved node config (host, collection, auth; username on the basic branch).
    """
    use_auth = config['auth'] == 'basic'
    on_connection = config['auth'] in OPENSEARCH_CONNECTION_AUTH
    fields = [('Host', config['host']), ('Collection name', config['collection'])]
    if use_auth:
        fields.append(('Username', config['username']))
    for label, value in fields:
        if not isinstance(value or '', str):
            warning(f'{label} must be text')
            return
    host = (config['host'] or '').strip()
    collection = (config['collection'] or '').strip()
    username = (config['username'] or '').strip() if use_auth else None

    if not host and not on_connection:
        warning('Host is required for OpenSearch')
        return
    if collection and not INDEX_NAME_RE.fullmatch(collection):
        warning("Collection name is invalid. Use 1-255 chars: letters, digits, '_', '-', '.'; no '/' or spaces")
        return
    if use_auth and not username:
        warning('Username is required when basic auth is enabled')
    if on_connection and collection and not collection[0].isalnum():
        warning(
            'Collection name must start with a lowercase letter or a digit on an OpenSearch connection: '
            'the connection reaches no hidden or system index'
        )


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
            # An unfilled password is reported as such, naming the missing variable
            if config['auth'] == 'basic':
                warn_if_credential_unresolved(logical_type, 'password', config['password'])
            check_opensearch(config)
            return
        # An Elastic Cloud deployment's URL and key are its connection's, chosen per level, not saved here
        check_elasticsearch(config, on_connection=config['profile'] in CONNECTION_PROFILES)
