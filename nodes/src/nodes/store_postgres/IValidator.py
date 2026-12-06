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
PostgreSQL vector store save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), then the table's name. The node holds no address,
user or password: its service declares a ``postgres`` credential, and a
connection is tested from the Agent Connections screens. A save runs on the
server's event loop, so nothing here opens a database connection (R418), even
when the node's connection is bound: the login and the pgvector extension are
checked when the store opens (``postgres.Store.__init__``).

``VALID_TABLE`` is shared with the store, which refuses the same names.
"""

import re
from typing import Mapping

from rocketlib import IValidatorBase, warning

# Valid unquoted PostgreSQL identifier: letter/underscore start, alphanumeric/underscore body, max 63 chars
VALID_TABLE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')


def check_table(config: Mapping) -> bool:
    """
    Check the table's (collection's) name as the node uses it: a safe unquoted identifier.

    Reports a problem with ``warning()`` and never raises: the user is still
    editing the node.

    Args:
        config: The resolved node config (``collection``).

    Returns:
        Whether the name is usable.
    """
    table = (config['collection'] or '').strip()
    if VALID_TABLE.fullmatch(table):
        return True
    warning(
        'Table name must be <=63 chars; start with letter/underscore; only letters, digits, underscore; '
        'no spaces or special characters (- . / \\ \' " ` ( ) [ ] { } , ; : * + = | & # @ % ^ ! ? ~ $)'
    )
    return False


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the table's name."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: its shape, then, unless ``syntaxOnly``, the table's name.

        Nothing here leaves the process (R418): a save runs on the server's
        event loop, so the node's connection is not opened even when it is bound.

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
        check_table(config)
