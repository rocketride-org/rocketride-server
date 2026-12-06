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

from __future__ import annotations

import os
from rocketlib import IGlobalBase, debug, warning

from nodes.core.gcp_auth import get_gcp_credentials

from nodes.core.google_errors import classify, credentials_sentence, sentence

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

_FIRESTORE_SCOPES = ['https://www.googleapis.com/auth/datastore']


#: The node's title, which starts every sentence the person is shown.
TITLE = 'Firestore'

#: What a NotFound from Firestore means: the documents tools never raise it for a missing document.
NOT_FOUND = "the database does not exist: check the node's Database ID and Project ID"

#: A failure of the start's collection listing that no narrower IAM role explains: the node cannot work.
_FATAL_AT_START = ('key refused', 'sign-in refused', 'no credentials', 'not found')


class IGlobal(IGlobalBase):
    """Global state for Firestore node."""

    client: firestore.Client | None = None
    database: str = '(default)'
    auth_type: str = 'adc'

    def beginGlobal(self) -> None:
        """Open the Firestore client from the resolved config.

        The resolver applied the database default and flattened the selected
        authentication branch, so ``cfg`` carries ``authType`` and, for a
        service account, ``serviceAccountKey``. The collection is a per-call
        parameter: the tools read it from the instance's settings when the
        caller names none.

        Saving the node no longer contacts Google (R418), so this is where a
        key Google refuses, missing credentials or a database that does not
        exist is named, in one sentence (see ``google_errors``); the SDK's text
        goes to the debug log and stays on the raised error's cause.

        Raises:
            ImportError: google-cloud-firestore is not installed.
            RuntimeError: The credentials could not be built, the client could
                not be opened, or the collection listing found a refused key,
                no credentials or no such database (the client is closed
                first).
        """
        if firestore is None:
            raise ImportError('google-cloud-firestore is not installed.')

        cfg = self.config

        self.database = cfg.database.strip()
        self.auth_type = cfg.get('authType', 'adc')

        # Auth
        try:
            creds, project_id = get_gcp_credentials(cfg, scopes=_FIRESTORE_SCOPES)
        except Exception as e:
            debug(f'db_firestore: credentials failed: {type(e).__name__}: {e}')
            raise RuntimeError(credentials_sentence(TITLE, cfg, e, NOT_FOUND)) from e

        try:
            self.client = firestore.Client(project=project_id, credentials=creds, database=self.database)
        except Exception as e:
            debug(f'db_firestore: client failed: {type(e).__name__}: {e}')
            if not project_id:
                # The client looks the project up itself when none is given, and found none
                raise RuntimeError(f"{TITLE}: no Google Cloud project: set the node's Project ID") from e
            raise RuntimeError(sentence(TITLE, e, NOT_FOUND, self.auth_type)) from e

        # Optional connectivity probe. Listing collections needs broader IAM
        # than document get/set, so a refusal of access only warns and narrowly
        # scoped service accounts can still start; a refused key or sign-in, no
        # credentials or a missing database cannot work at all and fail here.
        try:
            next(self.client.collections(), None)
            debug(f'db_firestore: connected to project {self.client.project}, database={self.database}')
        except Exception as e:
            debug(f'db_firestore: collection listing failed: {type(e).__name__}: {e}')
            if classify(e) in _FATAL_AT_START:
                # The engine calls no endGlobal for a start that fails, so the client is closed here; a failed
                # close only logs, so the person still sees why the start failed
                try:
                    self.endGlobal()
                except Exception as close_error:
                    debug(f'db_firestore: closing the client failed: {type(close_error).__name__}')
                raise RuntimeError(sentence(TITLE, e, NOT_FOUND, self.auth_type)) from e
            warning(
                f'Firestore: listing collections at start failed ({classify(e) or type(e).__name__}); '
                'continuing, the document tools may still work'
            )

    def endGlobal(self) -> None:
        """Close the Firestore client; it is let go first, so a close that raises leaves none behind."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
