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
glm save-time validation.

The engine imports this module alone in CONFIG mode: the check is the
resolver (``self.config``). The node holds no key: its service declares a
``zai`` credential, and a connection's key is tested in Agent Connections, so
nothing here calls Z.ai. Validation runs on the server's event loop, so it
leaves the process for nothing: no request, no SDK client, no ``depends``.
"""

from rocketlib import IValidatorBase


class IValidator(IValidatorBase):
    """Schema check through the resolver; nothing here calls the provider."""

    def validateConfig(self, syntaxOnly: bool = False):
        """
        Validate the GLM configuration against the node's schema.

        A config that does not fit raises ``ConfigError``. A refused key, an
        unknown model or an unreachable API is named by the first call
        instead (``glm.Chat.map_exception``).

        Args:
            syntaxOnly: Run the schema check alone (it is the only check).
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # The model leaves are per-call parameters, which self.config refuses: the
        # check reads the values a call that sets none of them runs with
        self.config.overlay(None)
