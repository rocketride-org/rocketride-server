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
import unicodedata
from typing import Any, Optional

#: The whitespace around a team name, as a class body: every character Python's str.strip() removes (each c
#: with c.isspace()), which is how the server trims the name. Spelled out rather than \s: ECMAScript's \s, which
#: the node panel reads the pattern with, adds U+FEFF and leaves out U+001C to U+001F and U+0085. Each escape
#: reads alike in Python and ECMAScript.
_SPACE = r'\x09-\x0d\x1c-\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000'
_SPACES = f'[{_SPACE}]*'

#: The whitespace of _SPACE that is also a control character (\x09 to \x0d and \x1c to \x1f), which is the part a
#: name cannot hold: the name class below excludes \x00-\x1f and nothing else of _SPACE, so this is exactly the
#: whitespace a name must stop at. A trailing whitespace run is written to begin with one of these for that
#: reason -- see the name branch.
_CONTROL_SPACE = r'\x09-\x0d\x1c-\x1f'

#: The longest team name a scope may carry, in code points of the trimmed name once it is in Unicode's composed
#: form. It is the longest name a team that EXISTS can have -- the hosted side has always taken 64 -- and not the
#: limit a new team's name is held to, which is shorter (account.roots.TEAM_NAME_MAX_LENGTH): a scope has to be
#: able to name a team that is already there, whatever it was called when it was made.
SCOPE_NAME_MAX_LENGTH = 64

#: The scope words the server's resolver takes (ai.modules.task.door_scope.scope_word): @me, @team, @org or
#: @<team name>, any case, a team by its id (=team/<tid>, the kind in any case), and '', which an
#: old pipe may still store and which is read as @org. A team name is read trimmed, as
#: account.roots.check_team_name reads it: it is not empty, . or .., never starts with @ or =, never holds /, a
#: backslash or a control character, and is never a root word, so @spec, @public and the retired @user are refused
#: here as the server refuses them. A team id is one segment as account.roots.check_id holds it (not empty; no /,
#: backslash or control character; not starting with @, = or .); =user/, =org/ and every other identity are
#: refused (C16). The same text as the setting's services.json pattern (ECMA), written without inline flags so
#: Python reads it alike, and with no \s, which the two read otherwise (_SPACE). The name's own length is not in
#: the pattern: a length is counted differently by the two engines (code points here, UTF-16 units in the panel),
#: so scope_problem counts it and the leaf carries a maxLength.
#:
#: The name branch ends `(?:[control whitespace][whitespace]*)?` rather than a second `[whitespace]*`, and the
#: reason is cost. A name may hold whitespace, so a plain trailing `[whitespace]*` after it could take any
#: character the name itself could take: for a value of n spaces the two could be split n ways, and every split
#: is tried before the value is refused (measured at 1.76s for a 20,000-space value, 0.0048s at 1,024). What a
#: trailing run adds that the name cannot already match is only a run that STARTS at a control character, since
#: those are the whitespace the name class excludes -- so writing it that way takes the same strings with nothing
#: to try twice (0.0006s at 20,000). Equivalence is not asserted: test_door_scope_words holds the two forms to
#: the same verdict over generated values.
SCOPE_PATTERN = (
    rf'^(|@(?!{_SPACES}(?:[Ss][Pp][Ee][Cc]|[Pp][Uu][Bb][Ll][Ii][Cc]|[Uu][Ss][Ee][Rr]){_SPACES}$)'
    rf'(?!{_SPACES}\.\.?{_SPACES}$)'
    rf'{_SPACES}[^{_SPACE}@=/\\\x00-\x1f][^/\\\x00-\x1f]*(?:[{_CONTROL_SPACE}]{_SPACES})?'
    r'|=[Tt][Ee][Aa][Mm]/[^@=./\\\x00-\x1f][^/\\\x00-\x1f]*)$'
)
SCOPE_WORD = re.compile(SCOPE_PATTERN)

#: How the scope words read, for the sentence a wrong one gets
SCOPE_WORDS = '@org (the default), @team, @me, @<team name> or =team/<team id>; an empty scope is read as @org'


def scope_problem(scope: Any) -> Optional[str]:
    """Return why ``scope`` is no scope word the database door takes, or None when it is one.

    The server's own grammar, before anything is sent: empty, ``@me``, ``@team``, ``@org``, ``@<team name>`` or
    ``=team/<tid>``. Any other identity (``=user/...``, ``=org/...``), a path, ``@spec``, ``@public``, ``@user``
    and a bare word are none. Which team a name or id means, and whether the run may reach it, the server
    decides at the first call.

    Args:
        scope: The stored ``scope`` setting (None is read as empty).

    Returns:
        The sentence for the person, which lists every form the setting takes, or None.
    """
    # Step 1: a word the door takes, empty included (an old pipe may still store an empty scope, which is read
    # as @org)
    word = '' if scope is None else scope
    if isinstance(word, str) and SCOPE_WORD.fullmatch(word):
        # A name the pattern takes can still be longer than any team that exists, because the pattern says nothing
        # about length. Counted the way the server reads the name: trimmed, as account.roots.team_name_key trims
        # it, and in Unicode's composed form, so the same name counts the same however it was typed. The limit is
        # named and the name is not -- a value this long is as likely to be something pasted into the wrong field.
        if word.startswith('@'):
            name = unicodedata.normalize('NFC', word[1:].strip())
            if len(name) > SCOPE_NAME_MAX_LENGTH:
                return (
                    f'scope is not a scope word: a team name is at most {SCOPE_NAME_MAX_LENGTH} characters '
                    f'({SCOPE_WORDS})'
                )
        return None
    # Step 2: anything else, with every form the setting takes. A value from before scope words (`org`, `team`,
    # `user`) is refused here like any other: it is not rewritten and it gets no advice of its own, and the
    # sentence names @org, which is what the commonest of them has to become.
    return f'scope {scope!r} is not a scope word: write {SCOPE_WORDS}'


#: The word an empty or missing scope stands for on the managed database nodes
EMPTY_SCOPE_WORD = '@org'


def door_scope_word(scope: Any) -> str:
    """The word a managed database node hands its door: the configured scope, or ``@org`` when it is empty.

    The door reads an empty word as the CALLER'S OWN database (the bare door). The managed database nodes (SQL,
    vector, graph) are documented, and say in their own setting's description, that an empty scope is read as
    ``@org``, the organization's database every older pipeline used. A missing scope already resolves to the
    schema's default ``@org``; this makes an explicit empty one (``""``, or None) read the same, before the door
    is called. Any other word is handed over as written.

    Args:
        scope: The configured ``scope`` setting.

    Returns:
        The scope word for the door.
    """
    word = '' if scope is None else str(scope)
    return word if word else EMPTY_SCOPE_WORD


__all__ = [
    'EMPTY_SCOPE_WORD',
    'SCOPE_NAME_MAX_LENGTH',
    'SCOPE_PATTERN',
    'SCOPE_WORD',
    'SCOPE_WORDS',
    'door_scope_word',
    'scope_problem',
]
