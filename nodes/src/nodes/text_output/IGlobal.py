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

from typing import Optional

from rocketlib import IGlobalBase

from .smb import SmbTarget

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'smb'


class IGlobal(IGlobalBase):
    """
    Global state for the Text Output node: one caller's SMB share and its sessions.

    The server, the store path on it and the login are the node's SMB share
    connection's, fetched when the control starts; the anonymize switch is the
    node's own. They are checked, and the share is signed in to on sessions of
    this global's own, so no other configuration in the process can reach them.
    """

    target: Optional[SmbTarget] = None

    def beginGlobal(self) -> None:
        """Fetch the SMB share connection, check it and the node's settings, and sign in.

        Raises:
            CredentialRefused: No connection could be had.
            ValueError: A value is missing or not valid; nothing is opened.
            Exception: The sign-in or the share check failed; what was opened is closed again.
        """
        target = SmbTarget(self.config, self.server.credentials(CONNECTION_TYPE).fields)
        # Checks first, then the sign-in; a failed start closes what it opened
        target.open()
        self.target = target

    def endGlobal(self) -> None:
        """Close this global's SMB connections and sessions."""
        target, self.target = self.target, None
        if target is not None:
            target.close()
