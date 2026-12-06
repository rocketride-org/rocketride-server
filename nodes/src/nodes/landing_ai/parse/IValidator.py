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
resolver (``self.config``: the API key is required, model and region are
enums), then the one check that needs no provider: the key is not only
spaces (the schema refuses an empty one, not a blank one). Nothing here calls
ADE or installs anything: a key ADE refuses is reported when the pipeline
first parses.
"""

from rocketlib import IValidatorBase, warning

from ..landing_ai_base import no_api_key_sentence, resolve_api_key


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the blank-key check (warn-only); no provider call."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config and, unless ``syntaxOnly``, that the API key is not blank.

        Args:
            syntaxOnly (bool): True checks the shape only.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The schema check: a config that does not fit raises ConfigError here.
        # syntaxOnly asks for that check alone
        config = self.config
        if syntaxOnly:
            return

        # A key of spaces passes the schema; the start refuses it with the same sentence
        if not resolve_api_key(config):
            warning(no_api_key_sentence('Landing.ai Parse'))
