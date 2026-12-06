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
Firestore save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no Google service: a
collection is recommended, and the node names its project. Nothing here leaves
the process (R418). The node holds no key: its Firestore connection's service
account key is checked when the connection is saved (the proxy's
``google-service-account-datastore`` flow), and a run whose node has no
connection is refused at start, naming the node.
"""

from rocketlib import IValidatorBase, warning

#: The start's refusal of a node with no project (IGlobal.NO_PROJECT), warned at save.
_NO_PROJECT = "Firestore: no Google Cloud project: set the node's Project ID"


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no Google service; the key is the connection's."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, its local checks.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The stored values, parameters included: a save-time check reads what
        # the form holds (the collection a call may override is one of them)
        config = self._resolved()
        if syntaxOnly:
            return

        # The start refuses a blank project: the node holds no key file to read one from
        if not str(config.get('projectId') or '').strip():
            warning(_NO_PROJECT)
        if not str(config.get('collection') or '').strip():
            warning('collection is recommended')
