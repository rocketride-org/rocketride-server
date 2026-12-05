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
Landing.ai Parse save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``: the model is an enum), and that is the whole check.
The node holds no key and no region: both are the ``landing_ai`` connection's,
and a connection's key is tested in Agent Connections. Nothing here calls ADE
or installs anything: a key ADE refuses is reported when the pipeline first
parses.
"""

from rocketlib import IValidatorBase


class IValidator(IValidatorBase):
    """Schema check through the resolver; no provider call."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config against the schema.

        Args:
            syntaxOnly (bool): True checks the shape only; this node has no other check.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # Every check this node has needs no provider, so syntaxOnly changes nothing
        self.config
