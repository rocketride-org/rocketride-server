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
RocketRide cloud vector store save-time validation.

The engine imports this module alone in CONFIG mode: the schema check is the
resolver (``self.config``), and the semantic checks are the table name rule
and the scope word. Nothing here connects anywhere: the node reaches its
database only through the instance's vector door (``self.vector``), which a
validator has no instance for, so the first door call of a run is where an
unreachable or refused database is reported.

The two rules live here, import-light, so the IGlobal and the driver share
them with the save-time check.
"""

import re
from typing import Any, Mapping, Optional

from rocketlib import IValidatorBase, warning

# The one judge of a scope word, shared with the other two database nodes. This node kept a copy of it with
# its own wording until the scope rule was made single: what the copy said that this one does not was a gloss
# on each word and a list of what is NOT a scope (=user/..., a path, @spec, @public, @user) -- and the leaf's
# own pattern now refuses every one of those while the config resolves, so the copy's extra sentence described
# only values that no longer reach a validator. The team-name length rule lives here too, so it now runs for
# this node as well.
from ai.common.door_scope_words import scope_problem

# Valid unquoted PostgreSQL identifier: letter/underscore start, alphanumeric/underscore body, max 63 chars.
# The collection names a table in the scope's database (C10: the names it had before the doors, unchanged).
VALID_TABLE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')


def table_problem(collection: Any) -> Optional[str]:
    """
    Say what is wrong with a table (collection) name, or None when it is valid.

    Args:
        collection: The configured or per-call collection name.

    Returns:
        The sentence to report, or None.
    """
    table = (collection or '').strip() if isinstance(collection, str) else ''
    if VALID_TABLE.fullmatch(table):
        return None
    return (
        'Table name must be <=63 chars; start with letter/underscore; only letters, digits, underscore; '
        'no spaces or special characters (- . / \\ \' " ` ( ) [ ] { } , ; : * + = | & # @ % ^ ! ? ~ $)'
    )


class IValidator(IValidatorBase):
    """Schema check through the resolver, then the table name and the scope word."""

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the stored config: the schema, the table name and the scope word.

        Both semantic checks are static (nothing connects), so they run with
        ``syntaxOnly`` too. A problem is reported with ``warning()``, never
        raised: the user is still editing the node.

        Args:
            syntaxOnly (bool): True checks the shape only; the checks here have no network part.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        # The stored values, parameters included: a save-time check reads what
        # the form holds (the collection a call may override is one of them)
        config: Mapping = self._resolved()
        for problem in (table_problem(config['collection']), scope_problem(config['scope'])):
            if problem is not None:
                warning(problem)
