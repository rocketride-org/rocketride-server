# =============================================================================
# RocketRide Engine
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
Firestore node - global (shared) state.

The node holds no key. It reaches Firestore through a Firestore connection
(the ``firestore`` type): a Google Cloud service account's key, kept in the
keyring. The egress proxy's gRPC listener trades the key for a short-lived
token (the Datastore scope) and writes it into each call's ``authorization``
metadata; neither the key nor the token reaches the engine.

The client is google-cloud-firestore, as before, with every call it made:
the start's collection listing (``ListCollectionIds``), a document written
or added (``Commit``) and a document read (``BatchGetDocuments``). It is built
anonymous, on the node's own project and database, and its API runs on a
channel to the proxy's gRPC listener (:func:`ai.egress.grpc_sdk.grpc_channel`,
which adds the connection's label and the engine's token to every call and
never follows the environment's proxies). The SDK has no public way to take a
channel: given an endpoint it opens a TLS channel of its own, which the
listener (cleartext HTTP/2 on loopback) cannot answer, so the node hands the
client its API built on that channel, as the SDK itself does for its emulator
(google/cloud/firestore_v1/base_client.py:169-194 in 2.34.1, the pinned
version).

``FIRESTORE_EMULATOR_HOST`` no longer reroutes the node: the SDK reads it as
the client is built, and the node takes the client off it, says so at start,
and sends every call to the proxy.

The project is the node's ``projectId``: the node no longer holds the key file
it was once read from when the field was blank.
"""

from __future__ import annotations

import os
from typing import Any, Optional, Tuple

from rocketlib import IGlobalBase, debug, warning

from ai.common.egress_chat import sanitize_provider_message

from nodes.core.google_errors import classify, sentence

from depends import depends

# google.cloud.firestore is imported at module scope, so the requirements are
# installed before that happens. This module is only imported on the run path
# (config mode imports the validator alone), so the install never runs while a
# user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

try:
    from google.cloud import firestore
except ImportError:
    firestore = None


#: The node's title, which starts every sentence the person is shown.
TITLE = 'Firestore'

#: What a NotFound from Firestore means: the documents tools never raise it for a missing document.
NOT_FOUND = "the database does not exist: check the node's Database ID and Project ID"

#: A key Google refused (at the proxy's token trade, or a token on a call): the connection's to fix.
KEY_REFUSED = (
    f'{TITLE}: Google refused the service account key: check the connection chosen for this node in Agent Connections'
)

#: Google's invalid_grant at the proxy's token trade: a bad key, or an assertion dated wrong by the server's clock.
SIGN_IN_REFUSED = (
    f"{TITLE}: Google refused the service account's sign-in (invalid_grant): check the key of the connection "
    "chosen for this node in Agent Connections, and that the RocketRide server's clock is right"
)

#: The start's refusal when the node names no project: the key it could once be read from is the connection's now.
NO_PROJECT = f"{TITLE}: no Google Cloud project: set the node's Project ID"

#: The variable the SDK reroutes itself by (google/cloud/firestore_v1/base_client.py:79).
EMULATOR_VARIABLE = 'FIRESTORE_EMULATOR_HOST'

#: The start's warning when it is set: named, its address not printed.
EMULATOR_IGNORED = (
    f"{EMULATOR_VARIABLE} is set in this engine's environment: it no longer reroutes {TITLE}, "
    'which reaches Firestore only through the connection chosen for it (Settings > Agent Connections)'
)

#: The SDK's own channel options (base_client.py:80-87): keepalive, and no cap on a message's size.
CHANNEL_OPTIONS = (
    ('grpc.keepalive_time_ms', 30000),
    ('grpc.max_send_message_length', -1),
    ('grpc.max_receive_message_length', -1),
)

#: A failure of the start's collection listing that no narrower IAM role explains: the node cannot work.
_FATAL_AT_START = ('key refused', 'sign-in refused', 'no credentials', 'not found')


def say(error: BaseException) -> str:
    """
    The one sentence a person is shown for a failed Firestore call.

    A refused key or sign-in is the connection's: the node holds no key.
    Every other cause keeps the shared sentence (see ``google_errors``):
    could not reach Google, permission denied (with Google's or the proxy's
    words), a database that does not exist, a rate limit, Google's 4xx
    message.

    Args:
        error: What the SDK raised.

    Returns:
        The sentence; never a host, key or value, nor the SDK's text but a 4xx's sanitized message.
    """
    kind = classify(error)
    # invalid_grant names the server's clock as well as the key: the proxy signs the assertion with it
    if kind == 'sign-in refused':
        return SIGN_IN_REFUSED
    # 'no credentials' cannot come from an anonymous client; were it ever raised, it is the connection's too
    if kind in ('key refused', 'no credentials'):
        return KEY_REFUSED
    return sentence(TITLE, error, NOT_FOUND)


def logged(error: BaseException) -> str:
    """
    A failed Firestore call as the debug log holds it: the error's type and its text made safe.

    The SDK's text can carry a URL, a host or a key (a token in an
    ``authorization`` echo, a key file's body in a parse error), so the log
    holds it as the egress sanitizer leaves it
    (``ai.common.egress_chat.sanitize_provider_message``), never raw.

    Args:
        error: What the SDK raised.

    Returns:
        ``<type>: <sanitized text>``.
    """
    return f'{type(error).__name__}: {sanitize_provider_message(str(error))}'


def project_of(config: Any) -> Optional[str]:
    """
    The project the client is built on: the node's ``projectId``, or None.

    Args:
        config: The node's config.

    Returns:
        The trimmed project id, or None when none is set.
    """
    value = config.get('projectId') if hasattr(config, 'get') else None
    text = str(value or '').strip()
    return text or None


def proxied_client(credential: Any, project: str, database: str) -> Tuple[Any, Any]:
    """
    A Firestore client on one project and database whose every call goes to the egress proxy's gRPC listener.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).
        project: The project id.
        database: The database id.

    Returns:
        ``(client, channel)``: the channel is the node's to close (the client's
        own ``close`` leaves a gRPC channel open).

    Raises:
        EgressConfigError: The credential names no gRPC listener.
    """
    # deferred: engine-path imports
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.firestore_v1.services.firestore import FirestoreClient
    from google.cloud.firestore_v1.services.firestore.transports.grpc import FirestoreGrpcTransport

    from ai.egress.grpc_sdk import grpc_address, grpc_channel

    # Step 1: a channel to the listener that carries the label and the engine's token on every call
    channel = grpc_channel(credential, options=CHANNEL_OPTIONS)
    try:
        # Step 2: the client, anonymous: no key and no token of its own, and
        # with a project given it looks nothing up (no default credentials, no
        # project from the environment)
        client = firestore.Client(project=project, credentials=AnonymousCredentials(), database=database)

        # Step 3: off the emulator, which the SDK read from the environment as it
        # was built: its channel and its "Bearer owner" metadata are never used
        if client._emulator_host is not None:
            warning(EMULATOR_IGNORED)
            client._emulator_host = None

        # Step 4: its API on the channel, as the SDK builds it for its emulator: a
        # transport given a channel ignores credentials and builds no channel
        transport = FirestoreGrpcTransport(host=grpc_address(credential), channel=channel)
        client._transport = transport
        client._firestore_api_internal = FirestoreClient(transport=transport)
    except BaseException:
        channel.close()
        raise
    return client, channel


class IGlobal(IGlobalBase):
    """Global state for Firestore node."""

    client: firestore.Client | None = None
    channel: Any = None
    database: str = '(default)'

    def beginGlobal(self) -> None:
        """
        Open the Firestore client on the node's connection at the egress proxy.

        The resolver applied the database default. The collection is a
        per-call parameter: the tools read it from the instance's settings
        when the caller names none.

        Saving the node never contacts Google (R418), so this is where a key
        or sign-in Google refuses or a database that does not exist is named,
        in one sentence (see :func:`say`); the SDK's text goes to the debug log
        sanitized (see :func:`logged`) and stays on the raised error's cause.

        Raises:
            ImportError: google-cloud-firestore is not installed.
            GatewayError: This engine has no egress proxy, or the node has no connection.
            RuntimeError: The node names no project, the client could not be
                opened, or the collection listing found a refused key or
                sign-in or no such database (the client and its channel are
                closed first).
        """
        if firestore is None:
            raise ImportError('google-cloud-firestore is not installed.')

        cfg = self.config
        self.database = cfg.database.strip()

        # Step 1: the project, before any client: the SDK would look one up in the environment
        project = project_of(cfg)
        if project is None:
            raise RuntimeError(NO_PROJECT)

        # Step 2: the connection at the proxy, and the client on it
        credential = self.server.credential()
        try:
            self.client, self.channel = proxied_client(credential, project, self.database)
        except Exception as e:
            debug(f'db_firestore: client failed: {logged(e)}')
            raise RuntimeError(say(e)) from e

        # Step 3: an optional connectivity probe. Listing collections needs
        # broader IAM than document get/set, so a refusal of access only warns
        # and narrowly scoped service accounts can still start; a refused key
        # or sign-in or a missing database cannot work at all and fail here
        try:
            next(self.client.collections(), None)
            debug(f'db_firestore: connected to project {self.client.project}, database={self.database}')
        except Exception as e:
            debug(f'db_firestore: collection listing failed: {logged(e)}')
            if classify(e) in _FATAL_AT_START:
                # The engine calls no endGlobal for a start that fails, so the client and its channel to the
                # proxy are closed here; a failed close only logs, so the person still sees why the start failed
                try:
                    self.endGlobal()
                except Exception as close_error:
                    debug(f'db_firestore: closing the client failed: {type(close_error).__name__}')
                raise RuntimeError(say(e)) from e
            warning(
                f'Firestore: listing collections at start failed ({classify(e) or type(e).__name__}); '
                'continuing, the document tools may still work'
            )

    def endGlobal(self) -> None:
        """Close the Firestore client and its channel to the proxy, each let go first: a failed close leaves none."""
        client, self.client = self.client, None
        channel, self.channel = self.channel, None
        try:
            if client is not None:
                client.close()
        finally:
            if channel is not None:
                channel.close()
