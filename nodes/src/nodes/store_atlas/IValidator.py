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
MongoDB Atlas save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), and the semantic check is a format check of the
connection string and the database and collection names. No network call is
made, so this module stays import-light.

The sign-in check (``auth_refusal``) lives here too, so the save and the start
(``IGlobal._build_client``, before pymongo reads the string) refuse the same
strings: a connection string whose ``authMechanism`` or
``authMechanismProperties`` would have pymongo sign in with what the engine
holds (its cloud identity, its AWS role, its Kerberos tickets, its client
certificate, a token file on its disk) and send that to the server the string
names. pymongo's own ``parse_uri`` resolves the SRV and TXT records of a
``mongodb+srv://`` string and has no setting to skip that, so the options are
read here as pymongo's parser splits them, without it and without DNS.
"""

import re
from typing import Iterator, Mapping, Optional, Tuple
from urllib.parse import unquote_plus

from rocketlib import IValidatorBase, warning

# The path and the query after the cluster host are optional in an SRV URI
MONGODB_SRV_RE = re.compile(r'^mongodb\+srv://[^:]+:[^@]+@[a-zA-Z0-9\-]+\.[a-zA-Z0-9]+\.mongodb\.net(?:/.*)?$')
INVALID_DATABASE_CHARS = ('/', '\\', ' ', '"', '$', '*', '<', '>', ':', '|', '?')

# The authentication mechanisms a connection string may name. Each signs in with what the string itself
# holds: a user name and password (SCRAM, which DEFAULT negotiates, and PLAIN), or an AWS key and secret as
# the user name and password (MONGODB-AWS, admitted only with both, below). Every other mechanism signs in
# with what the engine holds: MONGODB-OIDC fetches the engine's cloud identity (ENVIRONMENT azure, gcp or
# k8s) or reads a token file on its disk (ENVIRONMENT test), GSSAPI uses the engine's Kerberos tickets and
# MONGODB-X509 its client certificate. A name pymongo does not know is refused with them.
SIGN_IN_MECHANISMS = frozenset({'DEFAULT', 'SCRAM-SHA-1', 'SCRAM-SHA-256', 'PLAIN', 'MONGODB-AWS'})

# The refusals. Each names the option and never the string or any value in it: the string carries the
# password, and a value is the person's text.
MECHANISM_REFUSED = (
    "MongoDB Atlas: the connection string's authMechanism signs in with the engine's own identity or files, "
    'which a node may not use: remove authMechanism and sign in with the user name and password in the string'
)
AWS_WITHOUT_KEY_REFUSED = (
    "MongoDB Atlas: the connection string's authMechanism signs in to AWS without a key and secret in the "
    "string, which would use the engine's own AWS identity: put the key and secret in the string as its user "
    'name and password'
)
ENVIRONMENT_REFUSED = (
    "MongoDB Atlas: the connection string's authMechanismProperties names ENVIRONMENT, which signs in with "
    "the engine's own cloud identity: remove it"
)
TOKEN_FILE_REFUSED = (
    "MongoDB Atlas: the connection string's authMechanismProperties names a token file, which is read from "
    "the engine's disk: remove it"
)
# The TLS options pymongo reads as a path on the engine's disk (pymongo/common.py, validate_readable). A client
# certificate presented from the engine's disk is the refused X509 sign-in by another name, and a node takes
# no revocation list of its own; a CA is the node's CA certificate setting, its PEM text, not a file. Keyed by
# the lower-cased name; each refusal names the option as written in pymongo's documentation, never the value.
TLS_FILE_REFUSED = {
    name.lower(): (
        f"MongoDB Atlas: the connection string's {name} reads a file on the engine's disk, which a node may not "
        'use: remove it'
    )
    for name in ('tlsCertificateKeyFile', 'tlsCAFile', 'tlsCRLFile')
}
TLS_FILE_REFUSED['tlscafile'] += ", and give the CA's PEM certificate in the node's CA certificate setting instead"
# The TLS options that turn the check of the server's certificate, or of its name, off (pymongo/common.py:
# tlsInsecure implies the other two). With either check off, anyone on the path may pose as the cluster and take the
# password the string signs in with, so each is refused, as the options that read the engine's disk are. A value of
# false keeps the check and passes; any other value, pymongo's spellings of true included, is refused.
TLS_CHECK_OFF_REFUSED = {
    name.lower(): (
        f"MongoDB Atlas: the connection string's {name} turns off the check of the cluster's certificate, so anyone "
        'on the path could pose as the cluster and take its password: remove it'
    )
    for name in ('tlsInsecure', 'tlsAllowInvalidCertificates', 'tlsAllowInvalidHostnames')
}
# tls=false (or its older name ssl=false) turns TLS off whole: the password would cross the network unencrypted
TLS_OFF_REFUSED = (
    "MongoDB Atlas: the connection string's tls option is false, so its password would cross the network "
    'unencrypted: remove it'
)
SECOND_QUESTION_MARK_REFUSED = (
    "MongoDB Atlas: the connection string's options hold a second '?', which pymongo's parsers have not all "
    'read the same way: write it as %3F'
)


def _uri_options(uri: str) -> Iterator[Tuple[str, str]]:
    """
    Yield every option of a connection string as ``(lower-cased name, raw value)``, repeats included.

    The split is pymongo's (``uri_parser_shared._validate_uri`` and
    ``_parse_options``): the options are everything after the first ``?``,
    separated by ``&`` or ``;``, and a name is matched whatever its case. It is
    stricter where the two could differ: a name is also percent-decoded and
    stripped, and every repeat of an option is yielded, where pymongo keeps
    the last.
    """
    _, _, query = uri.partition('?')
    for item in re.split('[&;]', query):
        if item:
            name, _, value = item.partition('=')
            yield unquote_plus(name).strip().lower(), value


def _has_key_and_secret(uri: str) -> bool:
    """
    Whether a connection string carries both a user name and a password, read as pymongo reads them.

    pymongo takes the part before the first ``?``, then before the first
    ``/`` after the scheme, and the user information before its last ``@``,
    split at the first ``:``.
    """
    _, _, scheme_free = uri.partition('://')
    host_part = scheme_free.partition('?')[0].partition('/')[0]
    if '@' not in host_part:
        return False
    user, _, password = host_part.rpartition('@')[0].partition(':')
    return bool(unquote_plus(user)) and bool(unquote_plus(password))


def auth_refusal(uri: str) -> Optional[str]:
    """
    The refusal for a connection string that would sign in with the engine's identity or files, or None.

    Reads the string alone: no DNS lookup and no import of pymongo, so the
    save can run it. Refused: an ``authMechanism`` outside
    ``SIGN_IN_MECHANISMS``; MONGODB-AWS without both a user name and a
    password in the string (pymongo would fetch the engine's AWS
    credentials); and an ``authMechanismProperties`` naming ENVIRONMENT or a
    token file; a TLS option pymongo reads from the engine's disk
    (``tlsCertificateKeyFile``, ``tlsCAFile``, ``tlsCRLFile``); a TLS option
    that turns the check of the cluster's certificate or name off
    (``tlsInsecure``, ``tlsAllowInvalidCertificates``,
    ``tlsAllowInvalidHostnames``, any value but false); ``tls`` (or ``ssl``)
    set to false; and an option part holding a second ``?``, which a parser
    that splits elsewhere could read as hiding an option from this check.
    SCRAM and no authentication pass.

    Args:
        uri: The node's connection string, stripped.

    Returns:
        A fixed sentence naming the option, or None when the string may be used.
    """
    if '?' in uri.partition('?')[2]:
        return SECOND_QUESTION_MARK_REFUSED
    for name, value in _uri_options(uri):
        if name in TLS_FILE_REFUSED:
            return TLS_FILE_REFUSED[name]
        if name in TLS_CHECK_OFF_REFUSED and unquote_plus(value).strip().lower() != 'false':
            return TLS_CHECK_OFF_REFUSED[name]
        if name in ('tls', 'ssl') and unquote_plus(value).strip().lower() == 'false':
            return TLS_OFF_REFUSED
        if name == 'authmechanism':
            mechanism = unquote_plus(value).strip().upper()
            if mechanism not in SIGN_IN_MECHANISMS:
                return MECHANISM_REFUSED
            if mechanism == 'MONGODB-AWS' and not _has_key_and_secret(uri):
                return AWS_WITHOUT_KEY_REFUSED
        elif name == 'authmechanismproperties':
            # pymongo decodes the whole value, then splits it into KEY:value pairs at the commas
            for prop in unquote_plus(value).split(','):
                key = prop.partition(':')[0].strip().upper()
                if key == 'ENVIRONMENT':
                    return ENVIRONMENT_REFUSED
                if 'FILE' in key:
                    return TOKEN_FILE_REFUSED
    return None


def probe_connection(config: Mapping) -> None:
    """
    Validate MongoDB config at save-time with lightweight format checks.

    Checks first that the connection string signs in with nothing of the
    engine's (``auth_refusal``), then that the host matches the Atlas
    ``mongodb+srv`` URI shape and that the database and collection names
    respect MongoDB naming restrictions. Reports problems with ``warning()``
    and never raises: the user is still editing the node. The start refuses
    the same strings (``IGlobal._build_client``). An empty connection string
    is the connection mode: its string is the connection's, checked at the
    start, so only the names are checked here.

    Args:
        config: The resolved node config (host, database, collection).
    """
    host = (config['host'] or '').strip()
    database = (config['database'] or '').strip()
    collection = (config['collection'] or '').strip()

    # No string of the node's own is the connection mode (services.json "when"): the string is the MongoDB Atlas
    # connection's, which only a start fetches, and the start checks it. The names below are still the node's
    if host:
        # Before the shape: a string that would sign in as the engine is named for that, whatever its shape
        refusal = auth_refusal(host)
        if refusal:
            warning(refusal)
            return

        if not MONGODB_SRV_RE.match(host):
            warning(
                'Host must be a valid MongoDB SRV URI '
                "(e.g., 'mongodb+srv://user:pass@cluster.abc12.mongodb.net/?retryWrites=true')"
            )
            return

    if not database:
        warning('Database name is required and cannot be empty')
        return
    if any(char in database for char in INVALID_DATABASE_CHARS):
        warning(f'Database name contains invalid characters. Avoid: {", ".join(INVALID_DATABASE_CHARS)}')
        return
    if len(database) > 64:
        warning('Database name must be 64 characters or less')
        return

    if not collection:
        warning('Collection name is required and cannot be empty')
        return
    if collection.startswith('system.'):
        warning("Collection name cannot start with 'system.' (reserved prefix)")
        return
    if '$' in collection:
        warning("Collection name cannot contain '$' character")
        return
    if len(collection) > 120:
        warning('Collection name must be 120 characters or less')
        return


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the format checks."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, check the connection string format.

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
        probe_connection(config)
