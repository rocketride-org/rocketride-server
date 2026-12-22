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

Reads the region and index ids from the resolved node config, authenticates
as gcp.authType says (the service account key its Google Cloud
connection holds, or the host's Application Default Credentials) and holds the
index endpoint handle every instance call goes through.
"""

from __future__ import annotations

import os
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
NOT_FOUND = "the index endpoint does not exist: check the node's Index Endpoint ID, Location and Project ID"


class IGlobal(IGlobalBase):
    """Global state for Vertex AI Vector Search node."""

    index_endpoint = None
    deployed_index_id: str = ''
    location: str = 'us-central1'
    project_id: str = ''
    auth_type: str = 'adc'

    def beginGlobal(self) -> None:
        """Connect to the configured Vertex Matching Engine index endpoint.

        Saving the node no longer contacts Google, so this is where a
        key Google refuses, missing credentials, an index endpoint that does
        not exist or a deployed index that is not on it is named, in one
        sentence (see ``google_errors``); the SDK's text goes to the debug log
        and stays on the raised error's cause.

        Raises:
            ImportError: google-cloud-aiplatform is not installed.
            ValueError: An index id is blank.
            CredentialRefused: The server refused the node's connection.
            RuntimeError: The credentials could not be built, the endpoint
                could not be opened, or the deployed index is not on it.
        """
        if aiplatform is None:
            raise ImportError('google-cloud-aiplatform is not installed.')

        # deferred: engine-path import
        from nodes.core.gcp_auth import get_gcp_credentials

        # The resolved config: the index settings, both ids required by the schema
        cfg = self.config
        self.location = cfg.location.strip()
        index_endpoint_id = cfg.indexEndpointId.strip()
        self.deployed_index_id = cfg.deployedIndexId.strip()
        self.auth_type = cfg.authType
        if not index_endpoint_id or not self.deployed_index_id:
            raise ValueError(f"{TITLE}: no index to search: set the node's Index Endpoint ID and Deployed Index ID")

        # Step 1: a service account's key is its connection's; Application Default Credentials need none
        key = None
        if self.auth_type == 'service_account':
            key = self.server.credentials('google_cloud').fields['serviceAccountKey']

        # Step 2: the credentials, and the project (the node's, else the key's or ADC's)
        try:
            creds, self.project_id = get_gcp_credentials(
                str(cfg.get('projectId') or '').strip(),
                key,
                scopes=_VERTEX_SCOPES,
            )
        except Exception as e:
            debug(f'tool_vertex_search: credentials failed: {type(e).__name__}: {e}')
            raise RuntimeError(credentials_sentence(TITLE, self.auth_type, e, NOT_FOUND)) from e

        # Pass project/location/credentials to the endpoint constructor - do not
        # call aiplatform.init(), which mutates process-global SDK state. The
        # constructor reads the endpoint from Google, so a refused key or a
        # missing endpoint shows here.
        try:
            self.index_endpoint = aiplatform.MatchingEngineIndexEndpoint(
                index_endpoint_name=index_endpoint_id,
                project=self.project_id,
                location=self.location,
                credentials=creds,
            )
            deployed = list(getattr(self.index_endpoint, 'deployed_indexes', None) or [])
        except Exception as e:
            debug(f'tool_vertex_search: index endpoint failed: {type(e).__name__}: {e}')
            raise RuntimeError(sentence(TITLE, e, NOT_FOUND, self.auth_type)) from e

        deployed_ids = {str(getattr(idx, 'id', '') or '') for idx in deployed}
        if self.deployed_index_id not in deployed_ids:
            raise RuntimeError(
                f'{TITLE}: the deployed index is not on the index endpoint: '
                "check the node's Deployed Index ID and Index Endpoint ID"
            )
        debug(f'tool_vertex_search: connected to index endpoint {index_endpoint_id}')

    def endGlobal(self) -> None:
        """Drop the index endpoint handle."""
        self.index_endpoint = None
