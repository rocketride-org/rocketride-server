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
baidu qianfan save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no provider. The node
holds no key: its service declares a ``qianfan`` credential, and a
connection's key is tested in Agent Connections, so nothing here calls Qianfan.
"""

from rocketlib import IValidatorBase, warning


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no provider."""

    def validateConfig(self, syntaxOnly: bool = False):
        """
        Validate the configuration for the Baidu Qianfan LLM node.

        The schema check, then the local checks: a model name that is blank
        once trimmed, and a token limit that is not above 0. A stored value of
        the wrong type is a warning, never an exception.

        Args:
            syntaxOnly: Run the schema check alone.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # syntaxOnly asks for that check alone.
        # The model leaves are per-call parameters, which self.config refuses: the
        # checks read the values a call that sets none of them runs with
        config = self.config.overlay(None)
        if syntaxOnly:
            return

        # The schema requires a custom model id and refuses one of whitespace alone.
        # get(), not attribute access: a model the view does not declare is
        # warned about below, never raised out of the save
        model = config.get('customModel') or config.get('model')
        if not isinstance(model, str) or not model.strip():
            warning('Baidu Qianfan model name must not be empty.')
            return

        modelTotalTokens = config.get('modelTotalTokens')
        if modelTotalTokens is not None:
            try:
                model_total_tokens = int(modelTotalTokens)
            except (TypeError, ValueError, OverflowError):
                # OverflowError: JSON's Infinity parses as a float int() refuses
                warning('Token limit must be greater than 0')
                return
            if model_total_tokens <= 0:
                warning('Token limit must be greater than 0')
