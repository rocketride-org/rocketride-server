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
Google Cloud Storage save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``). The node holds no key: its service account key is
checked when its Google Cloud Storage connection is saved (the proxy's
``google-service-account-storage-read`` flow), and a run whose connection is
missing or lists no bucket is refused at start, naming the node.
"""

from rocketlib import IValidatorBase


class IValidator(IValidatorBase):
    """Schema check through the resolver; the key is the connection's to check."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config against the node's schema.

        Args:
            syntaxOnly (bool): True checks the shape only (the same check: the node holds no credential).

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # Reading the resolved config is the schema check
        _ = self.config
