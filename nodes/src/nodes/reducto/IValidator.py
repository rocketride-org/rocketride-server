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
Reducto save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), and the semantic check is the Python dictionary
syntax of the advanced-mode options. Nothing is sent to Reducto: the node holds
no key (its connection does), so there is none to prove at save time.
"""

import ast
from typing import Mapping

from rocketlib import IValidatorBase

ADVANCED_OPTION_FIELDS = ('options', 'advanced_options', 'experimental_options')


def check_option_dicts(config: Mapping) -> None:
    """
    Check that every filled advanced-mode option field is a Python dictionary literal.

    Args:
        config: The resolved node config.

    Raises:
        ValueError: A field is not a dictionary literal; the message names it.
    """
    if not config['parse_mode']:
        return
    for field_name in ADVANCED_OPTION_FIELDS:
        value = (config[field_name] or '').strip()
        if not value:
            continue
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError) as e:
            raise ValueError(f'Reducto {field_name} contains invalid Python dictionary syntax: {e}') from e
        if not isinstance(parsed, dict):
            raise ValueError(f'Reducto {field_name} must be a Python dictionary, got {type(parsed).__name__}')


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the option syntax."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: its shape and the option dictionaries; no network either way.

        Args:
            syntaxOnly (bool): Accepted for the engine's interface; the checks are the same.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
            ValueError: An advanced-mode option field is not a Python dictionary.
        """
        # The schema check: a config that does not fit raises ConfigError here
        _ = self.config
        # The mode and the option fields are params, which self.config refuses: the stored values are in the full view
        check_option_dicts(self._resolved())
