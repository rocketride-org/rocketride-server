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
Vertex AI Vector Search tool node - global (shared) state.

The node reaches Vertex AI with a Google connection (the ``google`` type) in
its service account mode, the one mode the node takes: the service account's
key, which it signs in with, and the project that holds the index: the
connection's Project ID when it names one (a key made in one project whose
account holds its roles in another), else the one the key names (its
``project_id``); see ``nodes.core.gcp_auth.connection_project``. The project is
the connection's, never a node setting; a connection that names none either
way fails the start (:data:`NO_PROJECT`).

The region and the two index ids are settings the connection scopes: each is
the node's when it names one, else the one value the connection allows, and
the connection must allow the value used (:meth:`IGlobal.require_allowed`).
The IGlobal holds the index endpoint handle every instance call goes through.
"""

from __future__ import annotations

import os
from typing import Any

from rocketlib import IGlobalBase, debug

from depends import depends

from nodes.core.google_errors import credentials_sentence, sentence

# google.cloud.aiplatform is imported at module scope, so the requirements are
# installed before that happens. This module is only imported on the run path
# (config mode imports the validator alone), so the install never runs while a
# user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

try:
    from google.cloud import aiplatform
except ImportError:
    aiplatform = None

_VERTEX_SCOPES = ['https://www.googleapis.com/auth/cloud-platform']


#: The node's title, which starts every sentence the person is shown.
TITLE = 'Vertex AI Vector Search'

#: What a NotFound from Vertex means: the endpoint the node names is not there (the old save-time probe said so).
NOT_FOUND = (
    "the index endpoint does not exist: check the node's Index Endpoint ID and Location, and the connection's "
    'project (its Project ID, else the one its service account key names)'
)

#: The start's refusal when the connection names no project: neither a Project ID nor one in its key.
NO_PROJECT = (
    f'{TITLE}: the Google connection names no Google Cloud project: set its Project ID, or use the key file Google '
    'Cloud gave for the service account, which names its project (project_id)'
)

#: The start's refusal of an index endpoint given as a full resource name: its ID alone is taken, so the project
#: is always the connection's.
ENDPOINT_ID_ONLY = (
    f'{TITLE}: give the Index Endpoint ID alone (the number), not its full resource name: the endpoint is opened '
    "in the connection's project (its Project ID, else the one its service account key names)"
)

#: The settings the connection scopes, in the order the start settles them: each the node's, else the connection's.
SCOPED = ('location', 'indexEndpointId', 'deployedIndexId')


class IGlobal(IGlobalBase):
    """Global state for Vertex AI Vector Search node."""

    index_endpoint = None
    deployed_index_id: str = ''
    location: str = ''
    project_id: str = ''

    #: The node's connection, which says which location, index endpoint and deployed index it may use
    connection: Any = None

    def require_allowed(self, setting: str, value: Any) -> None:
        """
        Refuse a value of a scoped setting the control's connection does not allow.

        Args:
            setting: The scoped setting (``location``, ``indexEndpointId`` or ``deployedIndexId``).
            value: The value the node would use.

        Raises:
            rocketlib.CredentialRefused: ``not_allowed``, in the server's words naming the connection and the value.
        """
        self.connection.require(setting, value)

    def beginGlobal(self) -> None:
        """Connect to the Vertex Matching Engine index endpoint the node and its connection name.

        The connection is fetched first and kept (``self.connection``). Each
        scoped setting is the node's when it names one, else the one value
        the connection allows, and the connection must allow it: a node that
        names none on a connection allowing several, or none, or a value the
        connection does not allow, is refused (``not_allowed``).

        Saving the node no longer contacts Google, so this is where a
        key Google refuses, a connection that names no project, an index endpoint
        that does not exist or a deployed index that is not on it is named,
        in one sentence (see ``google_errors``); the SDK's text goes to the
        debug log and stays on the raised error's cause.

        Raises:
            ImportError: google-cloud-aiplatform is not installed.
            CredentialRefused: The server refused the node's connection, or the
                connection does not allow a value the node would use.
            ValueError: The connection's Project ID is not a Google Cloud project ID.
            RuntimeError: The index endpoint is given as a resource name, not
                its ID; the credentials could not be built, the connection
                names no project, the endpoint could not be opened, or the
                deployed index is not on it.
        """
        if aiplatform is None:
            raise ImportError('google-cloud-aiplatform is not installed.')

        # deferred: engine-path import
        from nodes.core.gcp_auth import connection_project, get_gcp_credentials

        # Step 1: the connection, kept before anything that can fail, so each later use is checked against it
        creds = self.server.credentials('google')
        self.connection = creds

        # Step 2: the index settings, each the node's, else the one the connection allows; the connection must
        # allow the value used
        cfg = self.config
        settled = {}
        for name in SCOPED:
            value = str(cfg[name] or '').strip() or creds.only(name)
            self.require_allowed(name, value)
            settled[name] = str(value)
        self.location = settled['location']
        index_endpoint_id = settled['indexEndpointId']
        # The endpoint is named by its ID alone: a full resource name (projects/<p>/locations/<l>/indexEndpoints/<id>)
        # carries a project of its own, which the SDK would open in place of the connection's
        if '/' in index_endpoint_id:
            raise RuntimeError(ENDPOINT_ID_ONLY)
        self.deployed_index_id = settled['deployedIndexId']

        # Step 3: the credentials, and the project: the connection's Project ID, else the one the key names
        try:
            credentials, key_project = get_gcp_credentials(creds.fields['serviceAccountKey'], scopes=_VERTEX_SCOPES)
        except Exception as e:
            debug(f'tool_vertex_search: credentials failed: {type(e).__name__}: {e}')
            raise RuntimeError(credentials_sentence(TITLE, e, NOT_FOUND)) from e
        self.project_id = connection_project(creds.fields, key_project, TITLE) or ''
        if not self.project_id:
            raise RuntimeError(NO_PROJECT)

        # Pass project/location/credentials to the endpoint constructor - do not
        # call aiplatform.init(), which mutates process-global SDK state. The
        # constructor reads the endpoint from Google, so a refused key or a
        # missing endpoint shows here.
        try:
            self.index_endpoint = aiplatform.MatchingEngineIndexEndpoint(
                index_endpoint_name=index_endpoint_id,
                project=self.project_id,
                location=self.location,
                credentials=credentials,
            )
            deployed = list(getattr(self.index_endpoint, 'deployed_indexes', None) or [])
        except Exception as e:
            debug(f'tool_vertex_search: index endpoint failed: {type(e).__name__}: {e}')
            raise RuntimeError(sentence(TITLE, e, NOT_FOUND)) from e

        deployed_ids = {str(getattr(idx, 'id', '') or '') for idx in deployed}
        if self.deployed_index_id not in deployed_ids:
            raise RuntimeError(
                f'{TITLE}: the deployed index is not on the index endpoint: '
                "check the node's Deployed Index ID and Index Endpoint ID"
            )
        debug(f'tool_vertex_search: connected to index endpoint {index_endpoint_id}')

    def endGlobal(self) -> None:
        """Drop the index endpoint handle and the connection."""
        self.index_endpoint = None
        self.connection = None
