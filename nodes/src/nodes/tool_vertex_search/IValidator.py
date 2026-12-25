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
Vertex AI Vector Search save-time validation.

The engine imports this module alone in CONFIG mode: the check is the
resolver (``self.config``), which holds the stored config to the schema. The
node holds no key and no project: it fetches its Google connection's service
account key when the pipeline starts, and works in the connection's project
(its Project ID, else the one its key names).
Its location and index ids may be left empty, and are then the ones the
connection allows, which only the start reads. Nothing here imports
google-auth or reaches Google.
"""

from rocketlib import IValidatorBase


class IValidator(IValidatorBase):
    """Schema check through the resolver; the key is the connection's, so there is nothing more to check offline."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config against the schema.

        Args:
            syntaxOnly (bool): Run the schema check alone (it is the only check).

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here
        _ = self.config
