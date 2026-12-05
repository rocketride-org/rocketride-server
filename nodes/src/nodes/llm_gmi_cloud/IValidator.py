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
GMI Cloud save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the checks that need no provider. The node
holds no key and no endpoint: its service declares a ``gmi`` credential, whose
host template keeps every connection under gmi-serving.com, and a
connection's key is tested in Agent Connections, so nothing here calls GMI Cloud.
"""

from rocketlib import IValidatorBase, warning

# Substrings that indicate a vision/multimodal model (case-insensitive).
# Used to warn the user when a custom model name looks like a vision model.
_VISION_HINTS = ('vl', 'vision', 'visual', 'multimodal')


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the checks that need no provider."""

    def validateConfig(self, syntaxOnly: bool = False):
        """
        Validate the configuration for the GMI Cloud LLM node.

        The schema check, then one local check: a model name that looks like a
        vision/multimodal model is warned about (a vision node takes images).
        A stored value of the wrong type is skipped, never an exception.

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

        # Vision heuristic: the listed models are text models, so this speaks to a custom model id
        # get(), not attribute access: a model the view does not declare is no
        # reason to raise out of the save, and a non-text one is skipped below
        model = config.get('customModel') or config.get('model')
        if isinstance(model, str) and any(hint in model.lower() for hint in _VISION_HINTS):
            warning('This model appears to be a vision/multimodal model. For image input, use a vision node instead.')
