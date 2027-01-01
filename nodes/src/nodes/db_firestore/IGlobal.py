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

The node holds no key of its own. It reaches Firestore with a Google
connection (the ``google`` type) in its service account mode, the one mode
the node takes: a Google Cloud service account's key, kept in the keyring,
which the node fetches when the pipeline starts and signs in with (the
Datastore scope).

``FIRESTORE_EMULATOR_HOST`` does not reroute the node: the SDK reads it as
the client is built, and the node takes the client off it and says so at start.

The key signs its own tokens (:func:`keyed_client`), so no token is fetched
over HTTP, where the SDK's refresh session would take a proxy, a certificate
bundle or a ``.netrc`` login from the engine's environment.

The project is the connection's, never a node setting, so one pipeline serves
every caller in the project of the caller's own connection: its Project ID when
it names one (a service account made in one project often holds its roles in
another), else the one its key names (its ``project_id``); see
``nodes.core.gcp_auth.connection_project``. A Project ID that is not a Google
Cloud project ID fails the start, and so does a connection that names no
project either way (:data:`NO_PROJECT`).
"""

from __future__ import annotations

import json
import os
from typing import Any, Mapping, Optional

from rocketlib import IGlobalBase, debug, warning

from ai.common.egress_chat import sanitize_provider_message

from nodes.core.gcp_auth import connection_project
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
NOT_FOUND = (
    "the database does not exist: check the node's Database ID and the connection's project (its Project ID, else "
    'the one its service account key names)'
)

#: A key Google refused: the connection's to fix.
KEY_REFUSED = (
    f'{TITLE}: Google refused the service account key: check the connection chosen for this node in Agent Connections'
)

#: Google's invalid_grant: a bad key, or an assertion dated wrong by the server's clock.
SIGN_IN_REFUSED = (
    f"{TITLE}: Google refused the service account's sign-in (invalid_grant): check the key of the connection "
    "chosen for this node in Agent Connections, and that the RocketRide server's clock is right"
)

#: The start's refusal when the connection names no project: neither a Project ID nor one in its key.
NO_PROJECT = (
    f'{TITLE}: the Google connection names no Google Cloud project: set its Project ID, or use the key file Google '
    'Cloud gave for the service account, which names its project (project_id)'
)

#: The variable the SDK reroutes itself by (google/cloud/firestore_v1/base_client.py:79).
EMULATOR_VARIABLE = 'FIRESTORE_EMULATOR_HOST'

#: The start's warning when it is set: named, its address not printed.
EMULATOR_IGNORED = (
    f"{EMULATOR_VARIABLE} is set in this engine's environment: it does not reroute {TITLE}, "
    'which reaches Firestore with the connection chosen for it (Settings > Agent Connections)'
)

#: The scope the service account signs in with.
_FIRESTORE_SCOPES = ['https://www.googleapis.com/auth/datastore']

#: A failure of the start's collection listing that no narrower IAM role explains: the node cannot work.
_FATAL_AT_START = ('key refused', 'sign-in refused', 'no credentials', 'not found')


def say(error: BaseException) -> str:
    """
    The one sentence a person is shown for a failed Firestore call.

    A refused key or sign-in is the connection's: the node holds no key.
    Every other cause keeps the shared sentence (see ``google_errors``):
    could not reach Google, permission denied (with Google's
    words), a database that does not exist, a rate limit, Google's 4xx
    message.

    Args:
        error: What the SDK raised.

    Returns:
        The sentence; never a host, key or value, nor the SDK's text but a 4xx's sanitized message.
    """
    kind = classify(error)
    # invalid_grant names the server's clock as well as the key: the engine signs the assertion with it
    if kind == 'sign-in refused':
        return SIGN_IN_REFUSED
    # 'no credentials' is the connection's too
    if kind in ('key refused', 'no credentials'):
        return KEY_REFUSED
    return sentence(TITLE, error, NOT_FOUND)


def logged(error: BaseException) -> str:
    """
    A failed Firestore call as the debug log holds it: the error's type and its text made safe.

    The SDK's text can carry a URL, a host or a key (a token in an
    ``authorization`` echo, a key file's body in a parse error), so the log
    holds it as the provider-message sanitizer leaves it
    (``ai.common.egress_chat.sanitize_provider_message``), never raw.

    Args:
        error: What the SDK raised.

    Returns:
        ``<type>: <sanitized text>``.
    """
    return f'{type(error).__name__}: {sanitize_provider_message(str(error))}'


def key_project(fields: Mapping[str, Any]) -> Optional[str]:
    """
    The project the connection's service account key names (its ``project_id``), or None.

    The project the node reads and writes when the connection names no Project ID
    (``connection_project``): the node names none of its own. A key that is not
    JSON names no project here.

    Args:
        fields: The connection's fields (``serviceAccountKey``: the key file's JSON).

    Returns:
        The trimmed project id, or None when the key names none.
    """
    try:
        info = json.loads(fields.get('serviceAccountKey') or '')
    except (TypeError, ValueError):
        return None
    text = str(info.get('project_id') or '').strip() if isinstance(info, dict) else ''
    return text or None


def keyed_client(fields: Mapping[str, Any], project: str, database: str) -> Any:
    """
    A Firestore client on one project and database, signed in with the connection's service account key.

    Args:
        fields: The connection's fields (``serviceAccountKey``: the key file's JSON).
        project: The project id.
        database: The database id.

    Returns:
        The client.
    """
    # deferred: engine-path import
    from google.oauth2 import service_account

    info = json.loads(fields['serviceAccountKey'])
    # Signed by the key itself, so no token is ever fetched. The SDK's gRPC channel would refresh one through a
    # google-auth Request it builds on a plain requests session (google/api_core/grpc_helpers.py:308), which takes a
    # proxy, a certificate bundle and a .netrc login from the engine's environment, and the channel takes no Request
    # from its caller. A self-signed token is minted locally on every refresh and that Request is never sent on
    # (google/oauth2/service_account.py:439-473), as Google's own Firestore client builds its credentials
    # (google/cloud/firestore_v1/services/firestore/transports/base.py:127-131)
    keyed = service_account.Credentials.from_service_account_info(info, scopes=_FIRESTORE_SCOPES)
    credentials = keyed.with_always_use_jwt_access(True)
    client = firestore.Client(project=project, credentials=credentials, database=database)

    # Off the emulator, which the SDK read from the environment as it was built
    if client._emulator_host is not None:
        warning(EMULATOR_IGNORED)
        client._emulator_host = None
    return client


def close_transport(client: Any) -> None:
    """
    Close the gRPC transport the SDK built for a client, when it built one.

    The SDK builds its API and the transport under it on the first call
    (``_firestore_api_internal``, None until then), and the client's own
    ``close`` closes only its HTTP session. A client that made no call has
    no transport, and none is built here just to close it. An SDK version
    that keeps the API elsewhere is skipped.

    Args:
        client: The Firestore client.
    """
    api = getattr(client, '_firestore_api_internal', None)
    transport = getattr(api, '_transport', None) if api is not None else None
    close = getattr(transport, 'close', None)
    if callable(close):
        close()


class IGlobal(IGlobalBase):
    """Global state for Firestore node."""

    client: firestore.Client | None = None
    database: str = '(default)'

    def beginGlobal(self) -> None:
        """
        Fetch the node's Google connection and open the client with its key, in the connection's project.

        The resolver applied the database default. The collection is a
        per-call parameter: the tools read it from the instance's settings
        when the caller names none.

        Saving the node never contacts Google, so this is where a key
        or sign-in Google refuses or a database that does not exist is named,
        in one sentence (see :func:`say`); the SDK's text goes to the debug log
        sanitized (see :func:`logged`) and stays on the raised error's cause.

        Raises:
            ImportError: google-cloud-firestore is not installed.
            ValueError: The connection's Project ID is not a Google Cloud project ID.
            RuntimeError: The connection names no project, the client could not be
                opened, or the collection listing found a refused key or
                sign-in or no such database (the client is closed first).
        """
        if firestore is None:
            raise ImportError('google-cloud-firestore is not installed.')

        cfg = self.config
        self.database = cfg.database.strip()

        # Step 1: the connection's key
        fields = self.server.credentials('google').fields

        # Step 2: the project, before any client (the SDK would look one up in the environment): the connection's
        # Project ID, else the one its service account key names
        project = connection_project(fields, key_project(fields), TITLE)
        if project is None:
            raise RuntimeError(NO_PROJECT)

        # Step 3: the client on the key
        try:
            self.client = keyed_client(fields, project, self.database)
        except Exception as e:
            debug(f'db_firestore: client failed: {logged(e)}')
            raise RuntimeError(say(e)) from e

        # Step 4: an optional connectivity probe. Listing collections needs
        # broader IAM than document get/set, so a refusal of access only warns
        # and narrowly scoped service accounts can still start; a refused key
        # or sign-in or a missing database cannot work at all and fail here
        try:
            next(self.client.collections(), None)
            debug(f'db_firestore: connected to project {self.client.project}, database={self.database}')
        except Exception as e:
            debug(f'db_firestore: collection listing failed: {logged(e)}')
            if classify(e) in _FATAL_AT_START:
                # The engine calls no endGlobal for a start that fails, so the client is closed here; a failed
                # close only logs, so the person still sees why the start failed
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
        """
        Close the Firestore client and the gRPC transport the SDK built for it.

        The client is let go first, so a close that raises leaves none behind;
        the transport is closed even when the client's own close raises.
        """
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            finally:
                close_transport(client)
