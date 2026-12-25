# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The scope word grammar the database doors share (ai.common.door_scope_words).

Two things are held here that nothing held before. The pattern's name branch was
rewritten so that a value of many spaces cannot be split between two runs that
can both take it, and a rewrite of a shipped grammar is only safe if it takes
the same strings -- so the two forms are run against each other over generated
values rather than reasoned about. And a name the pattern takes can still be
longer than any team that exists, which the pattern cannot say, so the judge
counts it.
"""

import random
import re
import time
import unicodedata

import pytest

from ai.common import door_scope_words
from ai.common.door_scope_words import (
    SCOPE_NAME_MAX_LENGTH,
    SCOPE_PATTERN,
    SCOPE_WORD,
    door_scope_word,
    scope_problem,
)

#: The name branch as it was written before this change: optional whitespace, a first character that
#: is neither whitespace nor a separator, then anything but a separator, then a second whitespace
#: run. The two runs overlap on every whitespace character that is not a control character, which is
#: what made a long value expensive -- see the module.
_OLD_NAME_BRANCH = (
    rf'{door_scope_words._SPACES}[^{door_scope_words._SPACE}@=/\\\x00-\x1f]'
    rf'[^/\\\x00-\x1f]*{door_scope_words._SPACES}'
)
_NEW_NAME_BRANCH = (
    rf'{door_scope_words._SPACES}[^{door_scope_words._SPACE}@=/\\\x00-\x1f]'
    rf'[^/\\\x00-\x1f]*(?:[{door_scope_words._CONTROL_SPACE}]{door_scope_words._SPACES})?'
)


def _old_pattern() -> str:
    """The whole pattern as it read before the rewrite, so the two can be compared as wholes."""
    assert SCOPE_PATTERN.count(_NEW_NAME_BRANCH) == 1, 'the rewritten name branch is not in the pattern'
    return SCOPE_PATTERN.replace(_NEW_NAME_BRANCH, _OLD_NAME_BRANCH)


def _generated_values(count: int) -> list:
    """Values built to land on the seam between the name and the whitespace that may follow it.

    The alphabet carries whitespace of both kinds on purpose: the control ones (a tab) are the
    whitespace a name cannot hold, and they are the only reason the trailing run exists at all. A
    corpus of letters alone would agree whatever either form said.
    """
    control_space = ['\t', '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1f']
    plain_space = [' ', '\x85', '\xa0', ' ', ' ', ' ', ' ', ' ', '　']
    alphabet = (
        list('ab@=/\\.')
        + control_space
        + plain_space
        + ['中', '\U0001f600', '\x01', '\x1b', 'team', 'spec', 'public', 'user', 'SPEC']
    )
    prefixes = ['', '@', '=team/', '=TEAM/', '@ ', ' @', '@\t', '@a']
    values = [
        '',
        '@org',
        '@me',
        '@team',
        '@spec',
        '@PUBLIC',
        '@user',
        '@.',
        '@..',
        '@a b',
        '@a/b',
        '@b \t',
        '@a\tname',
        '=team/abc',
        '@ name ',
        '@name\t',
        '@　name　',
    ]
    generator = random.Random(20261208)
    for _ in range(count):
        body = ''.join(generator.choice(alphabet) for _ in range(generator.randint(0, 7)))
        values.append(generator.choice(prefixes) + body)
    return values


def test_the_rewritten_name_branch_takes_exactly_what_the_old_one_took():
    """The rewrite is a cost change, so it has to be a verdict-for-verdict match.

    Deleting the trailing run outright would have been simpler and is wrong: a tab is whitespace AND
    a control character, so the name class excludes it and only a trailing run can take it. That
    error passes a corpus of letters and spaces and fails on '@b \\t', which is why the corpus holds
    whitespace of both kinds.
    """
    old = re.compile(_old_pattern())
    new = re.compile(SCOPE_PATTERN)
    values = _generated_values(2000)

    disagreed = [v for v in values if (old.search(v) is not None) != (new.search(v) is not None)]

    assert not disagreed, f'{len(disagreed)} of {len(values)} values changed verdict, e.g. {disagreed[:3]!r}'
    # And the corpus is not vacuous: it has to contain values of both verdicts to prove anything
    taken = [v for v in values if new.search(v) is not None]
    assert 50 < len(taken) < len(values) - 50, f'{len(taken)} of {len(values)} taken: a one-sided corpus'


@pytest.mark.full
def test_a_value_of_many_spaces_is_refused_without_searching_every_way_to_split_it():
    """The reason for the rewrite, measured.

    The two forms on '@a' + n spaces + '/', which is refused either way -- the cost is in how many
    ways the engine tries before saying so:

        n        before      after
        1,024    0.0048s     0.0000s
        5,000    0.1007s     0.0002s
        20,000   1.7584s     0.0006s

    The bound asserted is 0.5s, about a thousand times the measured figure and a third of the old
    one, so this fails on a return to quadratic cost and not on a slow machine. The resolver's own
    guard caps a value at 1,024 characters before the search; this value is past that cap on purpose,
    because the pattern is also read by the panel and by anything else that compiles it.
    """
    value = '@a' + ' ' * 20000 + '/'
    compiled = re.compile(SCOPE_PATTERN)

    started = time.perf_counter()
    assert compiled.search(value) is None, 'the value is meant to be refused'
    took = time.perf_counter() - started

    assert took < 0.5, f'the search took {took:.4f}s, which is the old quadratic cost returning'


@pytest.mark.parametrize(
    'label, character',
    [
        ('latin', 'a'),
        ('han', '中'),
        ('beyond the bmp', '\U0001f600'),
    ],
)
def test_a_name_of_the_longest_length_is_taken_and_one_longer_is_not(label, character):
    """64 code points pass and 65 do not, whatever script the name is written in.

    The limit is 64 because that is the longest name a team that EXISTS can have; a new team's name
    is held to less. Counted in code points, not UTF-16 units: a character beyond the BMP is two
    units, so counting units would refuse a 64-character name in emoji that the server takes.
    """
    assert scope_problem('@' + character * SCOPE_NAME_MAX_LENGTH) is None, f'{label}: 64 was refused'

    problem = scope_problem('@' + character * (SCOPE_NAME_MAX_LENGTH + 1))

    assert problem is not None, f'{label}: 65 was taken'
    assert str(SCOPE_NAME_MAX_LENGTH) in problem


def test_the_name_is_counted_as_the_server_reads_it_trimmed_and_composed():
    """Two names of 64 characters that do not look like it: one padded, one written decomposed.

    The server trims the name before it means anything, and Unicode writes the same name two ways --
    64 'e' with a combining acute is 128 code points typed and 64 composed. Counting either of those
    raw would refuse a name the server accepts.
    """
    padded = '@' + ' ' * 20 + 'a' * SCOPE_NAME_MAX_LENGTH + '\t'
    decomposed = '@' + 'é' * SCOPE_NAME_MAX_LENGTH

    assert len(unicodedata.normalize('NFD', decomposed)) > SCOPE_NAME_MAX_LENGTH + 1, 'the case is not decomposed'
    assert scope_problem(padded) is None, 'a trimmed name of 64 was refused'
    assert scope_problem(decomposed) is None, 'a decomposed name of 64 was refused'
    # And the control: one character more of the same name is refused, so the counting is real
    assert scope_problem('@' + 'é' * (SCOPE_NAME_MAX_LENGTH + 1)) is not None


def test_the_refusal_of_a_long_name_names_the_limit_and_not_the_name():
    """A value this long is as likely to be something pasted into the wrong field as a team name."""
    secret = 'rr_' + 'S3cret' * 30

    problem = scope_problem('@' + secret)

    assert problem is not None
    assert secret not in problem, f'the refusal repeated the value: {problem}'
    assert f'at most {SCOPE_NAME_MAX_LENGTH} characters' in problem


def test_the_pattern_is_anchored_at_both_ends_and_the_judge_matches_it_whole():
    """The resolver searches with this pattern while the judge full-matches it.

    A search with an unanchored pattern would take any value with a scope word somewhere inside it,
    so the anchors are what make the two agree. One difference is left and it is Python's: `$`
    matches before a final newline here and only at the very end in the panel's engine. It shows on
    the branches that have no trailing whitespace of their own -- an empty value and `=team/<id>`,
    whose id may hold no control character -- so a plain Python search (``SCOPE_WORD``) takes
    `=team/t1` with a newline after it and the panel does not. The judge full-matches, which refuses
    it, and the resolver compiles `$` as the end of the value (``rocketlib.config._schema_pattern``),
    which refuses it too: the scope setting has no hole.

    A trailing newline after `@<name>` is a different thing and not a divergence: a newline is
    whitespace by _SPACE, so both engines read it as whitespace around the name and the server
    trims it, as it trims a space.
    """
    assert SCOPE_PATTERN.startswith('^') and SCOPE_PATTERN.endswith('$')

    # The divergence, pinned so that closing it is a deliberate act and not a surprise
    assert SCOPE_WORD.search('=team/t1\n') is not None, 'the known difference has changed'
    assert SCOPE_WORD.fullmatch('=team/t1\n') is None
    assert scope_problem('=team/t1\n') is not None, 'the judge must refuse a trailing newline'

    # And the name branch, where a newline is simply whitespace the server trims
    assert scope_problem('@org\n') is None
    assert scope_problem('@a name\n') is None


@pytest.mark.parametrize(
    'value',
    [' @name', '  @name', '\t@name', '\u3000@name', '\xa0@name', '\n@name', ' =team/t1', ' ', '  '],
)
def test_a_scope_cannot_begin_with_whitespace(value):
    """The entry test for the length rule reads `word.startswith('@')`, which this is what makes sound.

    If the pattern took whitespace before the `@`, that test would skip such a value and a name of
    any length would pass behind a single space -- unchecked wherever the leaf's maxLength does not
    run, which is the validator path that does not pass the resolver. It cannot: the `@` branch
    begins at `^`, so whitespace in front of it matches no branch, and a value of whitespace alone
    is not the empty scope either. Whitespace AFTER the `@` is a different thing and is taken, since
    the server trims the name.
    """
    assert SCOPE_WORD.fullmatch(value) is None
    assert SCOPE_WORD.search(value) is None, 'not even a search takes it, so the resolver agrees'
    assert scope_problem(value) is not None

    # The forms the pattern DOES take are these, and every one that carries a name starts with '@'
    assert scope_problem('@  spaced  ') is None
    assert scope_problem('=team/t1') is None
    assert scope_problem('') is None


def test_the_count_trims_by_the_same_characters_the_server_looks_a_name_up_by():
    """The count has to be of the name the server will look up, or the two disagree at the edges.

    `scope_problem` trims with `str.strip`, which is what `account.roots.team_name_key` and
    `check_team_name` trim with, so the count matches the lookup by construction. What is not
    obvious is whether that set is the pattern's own whitespace class: a character trimmed by one
    and not the other would be counted in a name the server drops it from, or dropped from a name
    the pattern read as part of it. Measured over every code point rather than argued -- the class
    was written to be `str.isspace()`, and this is what holds it there.
    """
    space_class = re.compile(f'[{door_scope_words._SPACE}]')
    strip_only, class_only = [], []
    for point in range(0x110000):
        char = chr(point)
        in_class = space_class.fullmatch(char) is not None
        if char.isspace() != in_class:
            (strip_only if char.isspace() else class_only).append(f'U+{point:04X}')

    assert not strip_only, f'trimmed by str.strip but not whitespace to the pattern: {strip_only}'
    assert not class_only, f'whitespace to the pattern but not trimmed by str.strip: {class_only}'


# ---- the word a managed database node hands its door ------------------------


@pytest.mark.parametrize('empty', ['', None])
def test_an_empty_scope_is_handed_to_the_door_as_org(empty):
    """An explicit empty scope is @org, as the setting says, never the empty word the door reads as the caller's own."""
    assert door_scope_word(empty) == '@org'


def test_a_missing_scope_is_unchanged_it_resolves_to_the_schema_default_org():
    """A missing scope resolves to the schema's default, @org, before the node reads it, and is handed over as it is."""
    from ai.common.node_config import node_schema

    for provider in ('rocketride.rocketride_sql', 'rocketride.rocketride_vector', 'rocketride.rocketride_graph'):
        schema = node_schema(provider)
        if schema is None:
            pytest.skip(f'{provider} service definition is not loaded')
        default = next(field.get('default') for field in schema['properties'] if field.get('name') == 'scope')
        assert default == '@org' and door_scope_word(default) == '@org'


@pytest.mark.parametrize('word', ['@org', '@team', '@me', '@Development', '=team/t-1'])
def test_every_other_scope_word_is_handed_to_the_door_as_written(word):
    assert door_scope_word(word) == word
