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
from urllib.parse import unquote_plus

from ai.common.store import StoreGlobalBase

from .IValidator import _uri_options, auth_refusal


class IGlobal(StoreGlobalBase):
    serverName: str = 'atlas'
    # The connection string carries the user name and password.
    credential_fields = ('host',)

    def _build_client(self, creds: Any) -> Any:
        """
        Build the caller's one MongoClient from the node's connection string; the base closes it at the end.

        The server's outbound CA (``RR_OUTBOUND_CA_FILE``) and the node's CA certificate, when either is set, are
        trusted beside the machine's roots, never instead of them. The outbound CA alone never turns TLS on: a
        string that turns it off (``tls=false``) is connected as it says.

        Raises:
            ValueError: The string names a sign-in that would use the engine's own identity or files
                (``IValidator.auth_refusal``), or the CA certificate is over 64 KB; no client is built.
        """
        uri = (self.config['host'] or '').strip()
        # Refused before pymongo reads the string: pymongo would fetch what the engine holds and send it to the
        # server the string names
        refusal = auth_refusal(uri)
        if refusal:
            raise ValueError(refusal)

        from .atlas import MongoClient

        # deferred: engine-path imports
        from ai.common.database.tls import pem_file
        from ai.common.utils.outbound import connection_roots_pem, roots_pem

        # Neither the node's CA nor the server's outbound CA, or only the outbound CA on a string that turns TLS off
        # (pymongo refuses a tlsCAFile beside tls=false, and keeps the last of a repeated option): pymongo's own
        # roots stand
        ca = str(self.config.get('caCertificate') or '').strip()
        tls = [unquote_plus(value).strip().lower() for name, value in _uri_options(uri) if name in ('tls', 'ssl')]
        if not ca and (tls[-1:] == ['false'] or not roots_pem(public=False).strip()):
            return MongoClient(uri)

        # pymongo trusts what tlsCAFile holds INSTEAD of the machine's roots, which it verifies with otherwise: the
        # file holds those roots, the server's outbound CA and the node's CA, so each is trusted beside them.
        # endGlobal removes it
        self._ca_file = pem_file(connection_roots_pem(ca, base='system'), prefix='rr-atlas-ca-')
        try:
            return MongoClient(uri, tlsCAFile=self._ca_file)
        except BaseException:
            # A start that fails here never reaches endGlobal: the file goes now
            self._remove_ca_file()
            raise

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
        try:
            super().endGlobal()
        finally:
            self._remove_ca_file()

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client, imported lazily so the validator path never loads the driver."""
        from .atlas import Store

        return Store(logical_type, config, bag, client)
