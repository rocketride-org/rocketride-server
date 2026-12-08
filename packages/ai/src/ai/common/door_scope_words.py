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
The scope words the RocketRide database nodes take: one check for rocketride_sql, rocketride_vector and rocketride_graph.

Import-light (the standard library alone), so a node's IValidator imports it
in CONFIG mode. The pattern is the same text as each node's ``scope`` setting
pattern in its services.json (ECMA), written without inline flags so Python
reads it alike; each node's tests hold its services.json to it.
"""

import re
from typing import Any, Optional

#: The whitespace around a team name, as a class body: every character Python's str.strip() removes (each c
#: with c.isspace()), which is how the server trims the name. Spelled out rather than \s: ECMAScript's \s, which
#: the node panel reads the pattern with, adds U+FEFF and leaves out U+001C to U+001F and U+0085. Each escape
#: reads alike in Python and ECMAScript.
_SPACE = r'\x09-\x0d\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000'
_SPACES = f'[{_SPACE}]*'

#: The scope words the server's resolver takes (ai.modules.task.door_scope.scope_word): @me, @team, @org or
#: @<team name>, any case, a team by its id (=team/<tid>, the kind in any case), and '', which an
#: old pipe may still store and the pipe conversion rewrites to @org. A team name is read trimmed, as
#: account.roots.check_team_name reads it: it is not empty, . or .., never starts with @ or =, never holds /, a
#: backslash or a control character, and is never a root word, so @spec, @public and the retired @user are refused
#: here as the server refuses them. A team id is one segment as account.roots.check_id holds it (not empty; no /,
#: backslash or control character; not starting with @, = or .); =user/, =org/ and every other identity are
#: refused (C16). The same text as the setting's services.json pattern (ECMA), written without inline flags so
#: Python reads it alike, and with no \s, which the two read otherwise (_SPACE).
SCOPE_PATTERN = (
    rf'^(|@(?!{_SPACES}(?:[Ss][Pp][Ee][Cc]|[Pp][Uu][Bb][Ll][Ii][Cc]|[Uu][Ss][Ee][Rr]){_SPACES}$)'
    rf'(?!{_SPACES}\.\.?{_SPACES}$)'
    rf'{_SPACES}[^{_SPACE}@=/\\\x00-\x1f][^/\\\x00-\x1f]*{_SPACES}'
    r'|=[Tt][Ee][Aa][Mm]/[^@=./\\\x00-\x1f][^/\\\x00-\x1f]*)$'
)
SCOPE_WORD = re.compile(SCOPE_PATTERN)

#: How the scope words read, for the sentence a wrong one gets
SCOPE_WORDS = '@org (the default), @team, @me, @<team name> or =team/<team id>; an empty scope is read as @org'

#: The values of the setting before scope words, each with the word that replaced it (task_convert's doorScope
#: rule writes the same ones), so the sentence names the new spelling
OLD_SCOPES = {'org': '@org', 'team': '@team', 'user': '@me'}


def scope_problem(scope: Any) -> Optional[str]:
    """Return why ``scope`` is no scope word the database door takes, or None when it is one.

    The server's own grammar, before anything is sent: empty, ``@me``, ``@team``, ``@org``, ``@<team name>`` or
    ``=team/<tid>``. Any other identity (``=user/...``, ``=org/...``), a path, ``@spec``, ``@public``, ``@user``
    and a bare word are none. Which team a name or id means, and whether the run may reach it, the server
    decides at the first call.

    Args:
        scope: The stored ``scope`` setting (None is read as empty).

    Returns:
        The sentence for the person, naming the new spelling of an old value, or None.
    """
    # Step 1: a word the door takes, empty included (an old pipe's empty scope, which the pipe conversion rewrites to
    # @org before the door is asked)
    word = '' if scope is None else scope
    if isinstance(word, str) and SCOPE_WORD.fullmatch(word):
        return None
    # Step 2: a value from before scope words is named with the word that replaced it
    old = word.strip().lower() if isinstance(word, str) else ''
    if old in OLD_SCOPES:
        return f'scope {scope!r} is not a scope word: it is now written {OLD_SCOPES[old]} ({SCOPE_WORDS})'
    return f'scope {scope!r} is not a scope word: write {SCOPE_WORDS}'


__all__ = ['OLD_SCOPES', 'SCOPE_PATTERN', 'SCOPE_WORD', 'SCOPE_WORDS', 'scope_problem']
