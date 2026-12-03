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
Google Cloud Storage tool node - global (shared) state.

The node holds no key. It reads Cloud Storage through a Google Cloud
Storage connection (the ``google_storage`` type): a service account's key
and the buckets the connection may read, kept in the keyring. The egress
proxy trades the key for a short-lived read-only token on every request.
The storage client every instance call goes through is google-cloud-storage
on its JSON API, as before, aimed at the proxy (``credential().url``) on a
session that sends nowhere else (:func:`ai.egress.sdk.sdk_requests_session`).

The bucket is a per-call parameter, as before: the connection's whole
bucket list is granted (a per-call scope), and the proxy refuses a call
naming a bucket it does not list. The prefix and the download cap are
per-call parameters too. ``gcp.projectId`` is kept and passed to the client
as before; none of the calls the node makes sends it.

``STORAGE_EMULATOR_HOST`` and ``API_ENDPOINT_OVERRIDE`` no longer reroute the
node: the client is built with the connection's URL, which wins over both,
so nothing goes around the proxy. An emulator or a private endpoint is the
connection's Custom endpoint now (``credential.customEndpoint``, which may
carry a base path), and the node says so at start when either is set.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from rocketlib import IGlobalBase, debug, warning

from depends import depends

# google.cloud.storage is imported at module scope, so the requirements are
# installed before that happens. This module is only imported on the run path
# (config mode imports the validator alone), so the install never runs while a
# user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

try:
    from google.cloud import storage
except ImportError:
    storage = None

#: The environment variables that rerouted google-cloud-storage before the proxy.
EMULATOR_VARIABLES = ('STORAGE_EMULATOR_HOST', 'API_ENDPOINT_OVERRIDE')

#: The start's warning for one of them: named with its value, an address, never a secret.
EMULATOR_MOVED = (
    "{name} is set in this engine's environment ({value}): it no longer reroutes tool_gcs. "
    "Set that address as the Custom endpoint of the node's Google Cloud Storage connection (Settings > Agent Connections)"
)


def project_of(config: Any) -> Optional[str]:
    """
    The project the client is built with: the node's ``projectId``, or None.

    Args:
        config: The node's config.

    Returns:
        The trimmed project id, or None when none is set (the client then
        names no project, and none of the node's calls needs one).
    """
    value = config.get('projectId') if hasattr(config, 'get') else None
    text = str(value or '').strip()
    return text or None


class IGlobal(IGlobalBase):
    """Global state for Google Cloud Storage node."""

    client: storage.Client | None = None
    session: Any = None

    def beginGlobal(self) -> None:
        if storage is None:
            raise ImportError('google-cloud-storage is not installed.')

        # deferred: engine-path imports
        from google.api_core.client_options import ClientOptions
        from google.auth.credentials import AnonymousCredentials

        from ai.egress.sdk import sdk_requests_session

        # Step 1: a variable that rerouted the SDK before is not honoured: say where it pointed
        for name in EMULATOR_VARIABLES:
            value = os.environ.get(name)
            if value:
                warning(EMULATOR_MOVED.format(name=name, value=value))

        # Step 2: the connection at the proxy, and a session that sends only there
        credential = self.server.credential()
        self.session = sdk_requests_session(credential)

        # Step 3: the SDK on its JSON API, aimed at the proxy. The connection's URL
        # wins over both variables; no key and no token reach the node
        self.client = storage.Client(
            project=project_of(self.config),
            credentials=AnonymousCredentials(),
            client_options=ClientOptions(api_endpoint=credential.url),
            _http=self.session,
        )
        # The SDK fetches a bucket's own metadata in the background, only to label
        # its trace spans (GET /storage/v1/b/<bucket>): the connection allows a
        # bucket's objects only, and the node never needed it
        self.client._bucket_metadata_cache = None

        debug(f'tool_gcs: connected to project {self.client.project}')

    def gcs_client(self) -> Any:
        """The shared storage client (an accessor: instances read IGlobal through methods)."""
        return self.client

    def endGlobal(self) -> None:

        if self.client is not None:
            self.client.close()
            self.client = None
        if self.session is not None:
            self.session.close()
            self.session = None
