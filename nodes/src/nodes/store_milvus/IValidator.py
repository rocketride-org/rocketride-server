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
Milvus save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), and the semantic check is the collection's name.
Nothing is probed: where the server is and its key belong to the node's
connection in the keyring, which a save does not open. A connection is
tested from the Agent Connections screens (``rrext_credentials`` ``test``).
"""

import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

# Milvus collection names: 1-255 chars, letters, digits and underscores, not starting with a digit
NAME_PATTERN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,254}$')
RULES_TEXT = (
    'Rules: 1) length 1-255, 2) Letters (A-Z, a-z), digits (0-9), and underscores only, '
    '3) start with a letter or underscore, 4) subsequent characters may be letters, digits, or underscores.'
)


def check_collection(config: Mapping) -> None:
    """
    Check the collection's name as Milvus takes it; no existence lookup.

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node.

    Args:
        config: The resolved node config (``collection``).
    """
    collection = (config['collection'] or '').strip()
    if not NAME_PATTERN.match(collection):
        warning(f'Invalid collection name. {RULES_TEXT}')


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the collection's name."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config.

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
        check_collection(config)
