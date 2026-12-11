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

from typing import Any, Dict, Mapping
from urllib.parse import urlsplit

from ai.common.store import StoreGlobalBase

#: The channel option that keeps the node's requests off a proxy the engine's environment names:
#: gRPC reads ``grpc_proxy``, ``https_proxy`` and ``http_proxy`` unless a channel turns that off, and
#: pymilvus merges what the node gives it into the options of every channel it builds.
NO_ENVIRONMENT_PROXY = {'grpc.enable_http_proxy': 0}

#: The refusal of a token bound for a URL with neither https:// nor http://: pymilvus reaches such an address
#: (tcp://, grpc://, ...) over plain gRPC, and the clear-text rule judges only http:// and ws://
NO_HTTP_SCHEME = (
    'This Milvus connection would send its API key or token in clear text: its URL does not start with https:// '
    'or http://, and Milvus is reached over plain gRPC at such a URL. Start the URL with https://, or with http:// '
    'for a server on this machine (localhost, 127.0.0.1 or ::1).'
)


def is_local_milvus(url: str) -> bool:
    """
    Whether a connection's URL names a Milvus that no network carries the token to.

    Args:
        url: The connection's URL, as pymilvus is handed it.

    Returns:
        True for a Milvus Lite database file (a path ending in ``.db``, no ``://``), which pymilvus opens on this
        machine, and for a ``unix:`` socket; False for every network address.
    """
    text = str(url or '').strip()
    return ('://' not in text and text.lower().endswith('.db')) or text.lower().startswith('unix:')


class IGlobal(StoreGlobalBase):
    """The Milvus client of one caller, built from the node's ``milvus`` connection, and the stores on it."""

    serverName: str = 'milvus'

    CREDENTIAL_TYPE = 'milvus'

    def _build_client(self, creds: Any) -> Any:
        """Build the Milvus client from the connection's URL, its token if it has one, and its CA if it names one."""
        from .milvus import DEFAULT_TIMEOUT, MilvusClient, connect_failure

        # deferred: engine-path imports
        from ai.common.utils import CleartextCredentialError, refuse_key_in_clear
        from ai.common.utils.outbound import connection_roots_pem, current

        url = creds.fields['url']
        token = str(creds.fields.get('apikey') or '')
        if token.strip() and not is_local_milvus(url):
            # pymilvus sends the token with every call: over plain http:// it is readable in transit, so only a
            # Milvus on this machine (how the node is run in development) may take it unencrypted. Checked before
            # the CA file is written, so a refusal leaves nothing to remove. pymilvus secures only https://, and
            # reaches tcp:// or grpc:// over plain gRPC, which the rule cannot judge: such a URL is refused first.
            # A Milvus Lite file or a unix socket is this machine's, and no network carries the token
            try:
                scheme = urlsplit(str(url or '').strip()).scheme.lower()
            except ValueError:
                # Not a URL pymilvus could reach either: its own error refuses it, as before
                scheme = 'http'
            if scheme not in ('http', 'https'):
                raise CleartextCredentialError(NO_HTTP_SCHEME)
            refuse_key_in_clear(url, sender='This Milvus connection', secret='its API key or token')
        tls: Dict[str, Any] = {}

        ca = str(creds.fields.get('caCertificate') or '').strip()
        operator = current()
        if ca or (operator is not None and operator.ca_pem):
            from ai.common.database.tls import pem_file

            # gRPC reads its roots from this file INSTEAD of its own. A connection that names a CA stays pinned to
            # it, with the server's outbound CA beside it and no public root; one that names none gets the usual
            # roots (certifi's) and the server's CA. pymilvus reads the file again each time it rebuilds its
            # channel (and only over TLS): endGlobal removes it
            self._ca_file = pem_file(connection_roots_pem(ca, base='certifi', pinned=True), prefix='rr-milvus-ca-')
            tls['server_pem_path'] = self._ca_file
        try:
            return MilvusClient(
                uri=url,
                token=token,
                timeout=DEFAULT_TIMEOUT,
                grpc_options=dict(NO_ENVIRONMENT_PROXY),
                **tls,
            )
        except Exception as e:
            # A start that fails here never reaches endGlobal: the CA file goes now
            self._remove_ca_file()
            # Not chained: pymilvus's own error can quote the connection settings, its token among them
            raise Exception(connect_failure(e, token)) from None

    def _remove_ca_file(self) -> None:
        """Remove the CA file written for the client, if one was."""
        path = self.__dict__.pop('_ca_file', None)
        if path:
            try:
                os.remove(path)
            except OSError:
                # A file already gone is gone; nothing else can be done with it
                pass

    def endGlobal(self) -> None:
        """Close the stores and the client (the base does), then remove the CA file written for it."""
        super().endGlobal()
        self._remove_ca_file()

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client."""
        from .milvus import Store

        return Store(logical_type, config, bag, client)
