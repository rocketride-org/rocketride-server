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
"""
MongoDB Atlas - global (shared) state.

The node signs in with its own connection string, or, with none of its own,
with the one its MongoDB Atlas connection holds, fetched when the control
starts. Either string takes the same sign-in checks before pymongo reads it
(``IValidator.auth_refusal``), and the one client built on it is held on the
instance until ``endGlobal`` closes it.
"""

import os
import re
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import unquote_plus

from ai.common.store import StoreGlobalBase

from .IValidator import _uri_options, auth_refusal

#: The credential type a node with no connection string of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'atlas'

# A mongodb:// string (not mongodb+srv://, which has TLS on unless told otherwise) leaves TLS off unless an option
# turns it on, so its password would cross the network unencrypted to any server that is not this machine
CONNECTION_IN_CLEAR_REFUSED = (
    "MongoDB Atlas: the MongoDB Atlas connection's connection string is mongodb:// with TLS off, to a server that "
    'is not this machine, so its password would cross the network unencrypted: use the mongodb+srv:// string Atlas '
    'gives, or add tls=true'
)

# Appended to a sign-in refusal of the connection's string, so the person knows where to change it
CONNECTION_STRING_NOTE = ". The string is the MongoDB Atlas connection's: change it under Settings > Agent Connections"


def _hosts(uri: str) -> List[str]:
    """
    The hosts a mongodb:// string names, as pymongo splits them: after the last ``@``, before the path, at commas.

    Each host is percent-decoded (a Unix socket path is written encoded) and loses its port; an IPv6 address loses
    its brackets.
    """
    _, _, scheme_free = uri.partition('://')
    host_part = scheme_free.partition('?')[0].partition('/')[0].rpartition('@')[2]
    hosts = []
    for entry in host_part.split(','):
        entry = unquote_plus(entry).strip()
        if entry.startswith('['):
            entry = entry[1:].partition(']')[0]
        elif not entry.endswith('.sock'):
            entry = re.sub(r':\d*$', '', entry)
        hosts.append(entry)
    return hosts


def _client(client_class: Any, uri: str, **options: Any) -> Any:
    """
    Build the MongoClient; a string pymongo cannot parse is refused in fixed words (:data:`URI_UNREADABLE`).

    pymongo parses the string as it builds the client and names what it could not read, which for a password
    holding an unescaped /, ? or # is part of that password; the server's mask covers whole values only.

    Args:
        client_class: pymongo's MongoClient (passed in: the node imports it on the engine path only).
        uri: The connection string.
        **options: The client's other options.

    Returns:
        The client.

    Raises:
        ValueError: :data:`URI_UNREADABLE`, when pymongo cannot parse the string.
    """
    from pymongo.errors import InvalidURI

    try:
        return client_class(uri, **options)
    except (ValueError, InvalidURI):
        raise ValueError(URI_UNREADABLE) from None


#: The options pymongo reads as turning TLS on when they hold any non-empty value (pymongo client_options,
#: ``_parse_ssl_options``: "Any non-null value of these options implies tls=True"); lower-cased
TLS_ON_WHEN_SET = ('tlscertificatekeyfile', 'tlscertificatekeyfilepassword', 'tlscafile', 'tlscrlfile')

#: The options pymongo reads as turning TLS on when they are false (the same function: "A value of False for these
#: options implies tls=True"; tlsInsecure sets the other three); lower-cased. A true value turns no TLS on here
TLS_ON_WHEN_FALSE = (
    'tlsinsecure',
    'tlsallowinvalidcertificates',
    'tlsallowinvalidhostnames',
    'tlsdisableocspendpointcheck',
)


def _tls_on(uri: str, ca_certificate: bool) -> bool:
    """
    Whether pymongo would connect with TLS on for a ``mongodb://`` string, read as pymongo reads its options.

    TLS is on when ``tls`` (or ``ssl``) is true, or, with neither set, when an option that implies it is given:
    one of :data:`TLS_ON_WHEN_SET` with a value, one of :data:`TLS_ON_WHEN_FALSE` set to false, or the node's CA
    certificate, which reaches pymongo as ``tlsCAFile``. A ``tls`` or ``ssl`` of false keeps it off whatever else
    is given (pymongo then refuses the string; ``auth_refusal`` refuses it first).

    Args:
        uri: The connection string.
        ca_certificate: True when the node's CA certificate setting names a CA, passed to pymongo as ``tlsCAFile``.

    Returns:
        True when the client would use TLS.
    """
    explicit = False
    implied = ca_certificate
    for name, value in _uri_options(uri):
        decoded = unquote_plus(value).strip()
        if name in ('tls', 'ssl'):
            if decoded.lower() == 'false':
                return False
            explicit = explicit or decoded.lower() == 'true'
        elif name in TLS_ON_WHEN_SET and decoded:
            implied = True
        elif name in TLS_ON_WHEN_FALSE and decoded.lower() == 'false':
            implied = True
    return explicit or implied


def cleartext_refusal(uri: str, ca_certificate: bool = False) -> Optional[str]:
    """
    The refusal for a connection's string whose password would cross a network unencrypted, or None.

    The MongoDB form of the rule every node keeps for http:// (``ai.common.utils.refuse_key_in_clear``, which judges
    http and ws addresses only): a ``mongodb+srv://`` string has TLS on, and ``tls=false`` is refused by
    ``auth_refusal``; a ``mongodb://`` string has it off unless ``tls`` or ``ssl`` is true or an option pymongo
    reads as implying it is given (:func:`_tls_on`, the node's CA certificate included), and is then allowed only
    to this machine (``localhost``, a loopback address, a Unix socket). Read from the text alone: nothing is looked
    up.

    Args:
        uri: The connection's connection string, stripped, already passed by ``auth_refusal``.
        ca_certificate: True when the node's CA certificate setting names a CA, which pymongo is given as
            ``tlsCAFile`` and which turns TLS on.

    Returns:
        A fixed sentence that names nothing of the string, or None when the string may be used.
    """
    # deferred: an engine-path import, as the other store nodes keep theirs
    from ai.common.utils import login_in_clear

    if not uri.lower().startswith('mongodb://'):
        return None
    tls = _tls_on(uri, ca_certificate)
    # The decision is the shared one every node's rule takes (which hosts may take a login in the clear)
    return CONNECTION_IN_CLEAR_REFUSED if login_in_clear(encrypted=tls, hosts=_hosts(uri)) else None


#: What a caller is told when pymongo, or the checks before it, cannot read the connection string: a parser's own
#: words could quote part of the password (one holding an unescaped /, ? or # ends the host inside it), and the
#: server masks only whole values
URI_UNREADABLE = (
    'MongoDB Atlas: the connection string could not be read; check that a password holding /, ?, #, @ or : is '
    'percent-encoded'
)


class IGlobal(StoreGlobalBase):
    """The MongoClient of one caller, built from the node's connection string or its MongoDB Atlas connection's."""

    serverName: str = 'atlas'
    # The connection string carries the user name and password.
    credential_fields = ('host',)

    def _build_client(self, creds: Any) -> Any:
        """
        Build the caller's one MongoClient from the node's connection string, or its connection's; the base closes it.

        The node's own string is used when it has one, exactly as before. With none (absent, empty or whitespace, as
        the services.json "when" reads it) the string is the MongoDB Atlas connection's, fetched here, in
        ``beginGlobal``; it reaches only the client, which the instance holds until ``endGlobal`` closes it.

        The server's outbound CA (``RR_OUTBOUND_CA_FILE``) and the node's CA certificate, when either is set, are
        trusted beside the machine's roots, never instead of them. The outbound CA alone never turns TLS on: a
        string that turns it off (``tls=false``) is connected as it says.

        Raises:
            ValueError: The string names a sign-in that would use the engine's own identity or files
                (``IValidator.auth_refusal``), or the CA certificate is over 64 KB; on a connection, no
                connection could be had, its string is empty, or its password would cross a network
                unencrypted (``cleartext_refusal``). No client is built, and no message quotes the string.
        """
        uri = (self.config['host'] or '').strip()
        on_connection = not uri
        if on_connection:
            uri = self._fetch_connection()
        # Read before the plain-text rule: the node's CA reaches pymongo as tlsCAFile, which turns TLS on
        ca = str(self.config.get('caCertificate') or '').strip()
        # Refused before pymongo reads the string: pymongo would fetch what the engine holds and send it to the
        # server the string names. The connection's string takes the same checks as the node's own. A string the
        # checks cannot parse is refused in fixed words, never the parser's (they could quote the password)
        try:
            refusal = auth_refusal(uri)
            if refusal and on_connection:
                refusal += CONNECTION_STRING_NOTE
            if not refusal and on_connection:
                # The plain-text rule, on the connection's string; a string of the node's own runs as it always did
                refusal = cleartext_refusal(uri, ca_certificate=bool(ca))
        except ValueError:
            raise ValueError(URI_UNREADABLE) from None
        if refusal:
            raise ValueError(refusal)

        from .atlas import MongoClient

        # deferred: engine-path imports
        from ai.common.database.tls import pem_file
        from ai.common.utils.outbound import connection_roots_pem, roots_pem

        # Neither the node's CA nor the server's outbound CA, or only the outbound CA on a string that turns TLS off
        # (pymongo refuses a tlsCAFile beside tls=false, and keeps the last of a repeated option): pymongo's own
        # roots stand
        tls = [unquote_plus(value).strip().lower() for name, value in _uri_options(uri) if name in ('tls', 'ssl')]
        if not ca and (tls[-1:] == ['false'] or not roots_pem(public=False).strip()):
            return _client(MongoClient, uri)

        # pymongo trusts what tlsCAFile holds INSTEAD of the machine's roots, which it verifies with otherwise: the
        # file holds those roots, the server's outbound CA and the node's CA, so each is trusted beside them.
        # endGlobal removes it
        self._ca_file = pem_file(connection_roots_pem(ca, base='system'), prefix='rr-atlas-ca-')
        try:
            return _client(MongoClient, uri, tlsCAFile=self._ca_file)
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

    def _fetch_connection(self) -> str:
        """
        The MongoDB Atlas connection's connection string, fetched from the server for this control.

        Returns:
            The string, stripped; it goes only to the cluster it names.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or its string is empty.
                Never quotes the string.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'store_atlas has no connection string of its own, and no MongoDB Atlas connection could be had '
                f'({e}); set its connection string, or choose a connection for this node in its settings, or add one '
                'under Settings > Agent Connections'
            ) from None
        uri = str(fields.get('host') or '').strip()
        if not uri:
            raise ValueError("store_atlas: the MongoDB Atlas connection's connection string is empty")
        return uri

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client, imported lazily so the validator path never loads the driver."""
        from .atlas import Store

        return Store(logical_type, config, bag, client)
