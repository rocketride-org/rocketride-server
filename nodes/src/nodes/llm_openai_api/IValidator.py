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
openai api save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no provider. The node
holds no key: its service declares a credential (``openai_compatible``, or
``nebius`` for the Nebius preset), and a connection's key is tested in Agent
Connections, so nothing here calls the server.
"""

from rocketlib import IValidatorBase, warning


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no provider."""

    def validateConfig(self, syntaxOnly: bool = False):
        """
        Validate the configuration for OpenAI-compatible API LLM node.

        Args:
            syntaxOnly: Run the schema check alone.
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # syntaxOnly asks for that check alone.
        # The model leaves are per-call parameters, which self.config refuses: the
        # checks read the values a call that sets none of them runs with
        config = self.config.overlay(None)
        if syntaxOnly:
            return

        # Only validate tokens > 0 if provided
        modelTotalTokens = config.get('modelTotalTokens')
        if modelTotalTokens is not None and modelTotalTokens <= 0:
            warning('Token limit must be greater than 0')
