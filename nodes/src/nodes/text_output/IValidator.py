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
Text Output save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the share's rule for the node's own setting
(the anonymize switch). The server, the store path and the login are the
node's SMB share connection's, which only a start fetches and checks, so saving
never signs in.
"""

from rocketlib import IValidatorBase

from .smb import SmbTarget


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the share's rule for the node's own setting."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and the node's own settings; nothing is connected.

        Args:
            syntaxOnly (bool): The checks are the same either way: none connects.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
            ValueError: A setting is missing or not valid.
        """
        SmbTarget(self.config, {}).check_node_settings()
