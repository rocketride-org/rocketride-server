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

from ai.common.door_scope_words import OLD_SCOPES as _OLD_SCOPES
from ai.common.door_scope_words import SCOPE_WORD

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


def scope_problem(scope: Any) -> Optional[str]:
    """
    Say what is wrong with a scope value, or None when it is one of the resolver's words.

    Args:
        scope: The configured ``scope`` (None is read as the empty word).

    Returns:
        The sentence to report, naming the new spelling for an old value, or None.
    """
    word = '' if scope is None else scope
    if isinstance(word, str) and SCOPE_WORD.fullmatch(word):
        return None
    shown = word.strip().lower() if isinstance(word, str) else ''
    if shown in _OLD_SCOPES:
        return (
            f'Database {word!r} is the old spelling, from before the vector door: use {_OLD_SCOPES[shown]}. '
            'The words are @org (the organization), @team (your default team), @me (your own), @<team name> and '
            '=team/<team id>; an empty scope is read as @org.'
        )
    return (
        'Database must be @org (the organization), @team (your default team), @me (your own), '
        '@<team name> (a team you are a member of) or =team/<team id> (a team by its id); an empty scope is '
        'read as @org. Another identity (=user/..., =org/...), a path, @spec, @public and @user are not '
        'database scopes.'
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
