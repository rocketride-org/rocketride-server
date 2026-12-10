# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The forms a scan of a pipeline file's text has to get right, as cases.

An underflowing literal is ``0.0`` by the time json5 returns, and ``0.0`` is also what a plain ``0``
gives, so no walk over the parsed document can tell the two apart. Only the file's own text can, and
that is why this is a scan and not another walk.

**Every expectation in this file was measured against the json5 that will run** (0.10.0, the version
the committed lock pins), not taken from the JSON5 specification and not carried over from the
TypeScript client's scanner. The two differ in ways that matter:

* json5 0.10.0 **refuses** ``-0x10`` -- ``invalid literal for int() with base 10: '-0x10'`` -- while
  taking ``+0x10`` and ``0x10``. A negative hex literal therefore never reaches a scan of a file that
  parsed, and a scanner written to handle it would be handling a case that cannot arrive.
* Python reads a long integer exactly, so the TypeScript client's third message -- the one about an
  integer beyond 2^53 - 1 -- has no counterpart here and must not be copied.
* ``\\'`` is an escape in **both** quote kinds, so escapes are consumed as pairs regardless of which
  quote opened the string.

**The rule, and why it is not an exponent threshold.** Refuse a literal when it parses to a float
equal to ``0.0`` while its mantissa holds a digit 1-9. The boundary is a rounding decision, not a
decimal cut-off: measured, ``2.5e-324`` comes back as ``5e-324`` and ``2.47e-324`` comes back as
``0.0``, so no test on the exponent can draw the line. Checked over 14 literals in both directions
with no disagreement.

**The order the scan runs in matters, and it bounds this file.** The parse comes first, so a file that
does not parse gives a parse error, and the scan only ever sees text that json5 accepted. That is what
keeps the list of forms finite: the scanner does not have to be a JSON5 validator, only to step over
the strings and comments a *valid* file can hold.

This file is red until ``refuse_underflowing_literals`` exists. That is the point of writing it first.
"""

import json
import time

import json5

import pytest

from rocketride._json_numbers import parse_finite_float, refuse_underflowing_literals

#: A backslash, a double quote and a single quote, spelled rather than escaped. An escape written
#: directly in a case below is one more thing that can be eaten between here and the file on disk,
#: and this probe was wrong that way once already.
B = chr(92)
#: The two Unicode separators that end a `//` comment for json5, which is the half of the terminator
#: set a reader does not think of. U+0085, a form feed and a vertical tab are deliberately NOT here:
#: json5 refuses a file carrying one of those after a `//` comment, so none can reach the scan.
LS = chr(0x2028)
PS = chr(0x2029)
Q = chr(34)
S = chr(39)


# ---------------------------------------------------------------------------
# 1. Numeric literal forms json5 takes, and what the scan must do with each
# ---------------------------------------------------------------------------

#: ``(literal, must_refuse)``. Every one of these parses; the question is only the verdict.
LITERAL_FORMS = [
    # the ordinary ones, which must be left alone
    ('1', False),
    ('-1', False),
    ('+1', False),
    ('0', False),
    ('1.5', False),
    ('-1.5', False),
    ('+1.5', False),
    ('1e5', False),
    ('1E5', False),
    ('1e+5', False),
    ('1e-5', False),
    # json5's own decimal shapes, which plain JSON refuses and a JSON-only scanner would miss
    ('.5', False),
    ('-.5', False),
    ('+.5', False),
    ('5.', False),
    ('-5.', False),
    # hex, which json5 reads as an int: it cannot underflow, and float() RAISES on it, so a scanner
    # that hands every literal to float() turns a valid file into an error
    ('0x10', False),
    ('0X1F', False),
    ('+0x10', False),
    # a zero is a zero: these are legitimate and refusing them would break real files
    ('0.0', False),
    ('-0.0', False),
    ('0e-9999', False),
    ('0.00e-400', False),
    # the underflowing ones, which are the whole point
    ('1e-400', True),
    ('1.5e-400', True),
    ('1.5E-400', True),
    ('1e-324', True),
    ('-1e-400', True),
    # json5-only decimal shapes that underflow. These matter more than they look: plain JSON
    # refuses a leading or trailing dot, so the standard reader never sees one, and the scan is the
    # only thing between them and a value silently read as zero.
    ('.5e-400', True),
    ('-.5e-400', True),
    ('+.5e-400', True),
    ('5.e-400', True),
    # the same shape with a zero coefficient, which is a legitimate zero
    ('.0e-400', False),
    # an underflow needs no exponent at all
    ('0.' + '0' * 400 + '1', True),
    # a long integer: Python keeps it exactly, so unlike the TypeScript client there is nothing to say
    ('9' * 30, False),
]


@pytest.mark.parametrize(('literal', 'must_refuse'), LITERAL_FORMS, ids=[f[0][:18] for f in LITERAL_FORMS])
def test_a_literal_form_gets_the_verdict_measured_for_it(literal, must_refuse):
    """One document per form, so a verdict cannot come from the shape of the surrounding text."""
    text = '{"components": [], "n": %s}' % literal

    if must_refuse:
        with pytest.raises(ValueError, match='underflow'):
            refuse_underflowing_literals(text)
    else:
        refuse_underflowing_literals(text)


def test_the_refusal_names_the_literal_as_the_file_wrote_it():
    """`0.0` in a message would tell the reader nothing: the digits they typed are the point.

    It does NOT name the file, and that is deliberate rather than an omission: both readers already
    name the file when they turn this into their own refusal, so naming it here would name it twice
    -- "Invalid pipeline file 'clock.pipe': the number 1.5e-400 in clock.pipe underflows...". The
    file arriving in the message is covered end to end by the readers' own cases, in
    test_pipeline_file_numbers.py, which is where the wrap can actually be seen.
    """
    text = '{"components": [], "timeout": 1.5e-400}'

    with pytest.raises(ValueError) as refused:
        refuse_underflowing_literals(text)

    message = str(refused.value)
    assert '1.5e-400' in message, message
    assert 'clock.pipe' not in message, 'the file is the caller to name, not this one'


# ---------------------------------------------------------------------------
# 2. The boundary, which is a rounding decision and not a decimal cut-off
# ---------------------------------------------------------------------------

#: ``(literal, must_refuse)`` either side of the smallest subnormal, measured with ``float()``.
BOUNDARY = [
    ('1e-307', False),
    ('1e-310', False),
    ('1e-320', False),
    ('1e-323', False),
    ('5e-324', False),
    ('4.9e-324', False),
    ('4e-324', False),
    ('2.5e-324', False),
    ('2.47e-324', True),
    ('2.46e-324', True),
    ('1e-324', True),
    ('1e-400', True),
]


@pytest.mark.parametrize(('literal', 'must_refuse'), BOUNDARY, ids=[b[0] for b in BOUNDARY])
def test_the_boundary_sits_where_the_rounding_puts_it(literal, must_refuse):
    """`2.5e-324` survives and `2.47e-324` does not, which is half the smallest subnormal.

    Written out one literal at a time because the pair that straddle the line are the cases a reader
    would get wrong from the rule stated in words.
    """
    text = '{"components": [], "n": %s}' % literal

    if must_refuse:
        with pytest.raises(ValueError, match='underflow'):
            refuse_underflowing_literals(text)
    else:
        refuse_underflowing_literals(text)


# ---------------------------------------------------------------------------
# 3. Strings the scan has to step over
# ---------------------------------------------------------------------------

#: Whole documents, each holding a tiny number somewhere a scan must NOT read it as a literal. A value
#: carried as a string is exact and is none of this function's business.
CARRIED_AS_A_STRING = [
    ('a double-quoted string', '{' + Q + 'a' + Q + ': ' + Q + '1e-400' + Q + '}'),
    ('a single-quoted string, which json5 allows', '{' + S + 'a' + S + ': ' + S + '1e-400' + S + '}'),
    (
        'a single-quoted string holding a double quote',
        '{' + S + 'a' + S + ': ' + S + 'say ' + Q + '1e-400' + Q + S + '}',
    ),
    ('a double-quoted string holding an apostrophe', '{' + Q + 'a' + Q + ': ' + Q + 'don' + S + 't 1e-400' + Q + '}'),
    (
        'an escaped double quote inside a double-quoted string',
        '{' + Q + 'a' + Q + ': ' + Q + 'x' + B + Q + ' 1e-400' + Q + '}',
    ),
    (
        'an escaped single quote inside a single-quoted string',
        '{' + S + 'a' + S + ': ' + S + 'x' + B + S + ' 1e-400' + S + '}',
    ),
    (
        'an escaped single quote inside a DOUBLE-quoted string',
        '{' + Q + 'a' + Q + ': ' + Q + 'x' + B + S + ' 1e-400' + Q + '}',
    ),
    (
        'a doubled backslash, so the quote after it really closes',
        '{' + Q + 'a' + Q + ': ' + Q + 'x' + B + B + Q + ', ' + Q + 'b' + Q + ': 1}',
    ),
    ('a line continuation inside a string', '{' + Q + 'a' + Q + ': ' + Q + '1e-400' + B + chr(10) + 'more' + Q + '}'),
    ('a string that looks like a line comment', '{' + Q + 'a' + Q + ': ' + Q + '// 1e-400' + Q + '}'),
    ('a string that looks like a block comment', '{' + Q + 'a' + Q + ': ' + Q + '/* 1e-400 */' + Q + '}'),
    ('a KEY that is a tiny number', '{' + Q + '1e-400' + Q + ': 1}'),
]


@pytest.mark.parametrize(('label', 'text'), CARRIED_AS_A_STRING, ids=[c[0][:34] for c in CARRIED_AS_A_STRING])
def test_a_number_carried_in_a_string_is_not_a_literal(label, text):
    """Each of these parses, and each would be refused by a scan that lost track of the quoting."""
    refuse_underflowing_literals(text)


# ---------------------------------------------------------------------------
# 4. Comments the scan has to step over
# ---------------------------------------------------------------------------

#: json5 is in this code path FOR comments and trailing commas, so these are not exotic.
INSIDE_A_COMMENT = [
    ('a line comment ended by a newline', '{' + Q + 'a' + Q + ': 1} // 1e-400' + chr(10)),
    ('a line comment ended by the text, with no newline', '{' + Q + 'a' + Q + ': 1} // 1e-400'),
    ('a block comment', '{/* 1e-400 */ ' + Q + 'a' + Q + ': 1}'),
    ('a block comment spanning lines', '{/* 1e-400' + chr(10) + '   and more */ ' + Q + 'a' + Q + ': 1}'),
    (
        'an apostrophe in a line comment, which must not open a string',
        '{' + chr(10) + '// don' + S + 't 1e-400' + chr(10) + Q + 'a' + Q + ': 1}',
    ),
    ('an unbalanced double quote in a block comment', '{/* it' + S + 's ' + Q + ' 1e-400 */ ' + Q + 'a' + Q + ': 1}'),
    ('a star-slash inside a line comment', '{' + chr(10) + '// */ 1e-400' + chr(10) + Q + 'a' + Q + ': 1}'),
    ('a double-slash inside a block comment', '{/* // 1e-400 */ ' + Q + 'a' + Q + ': 1}'),
    # A legitimate zero after each Unicode separator: the comment ends there, so the value IS read,
    # and these are the controls that stop the two cases below passing by refusing everything.
    (
        'a legitimate zero after a U+2028 line separator',
        '{' + Q + 'components' + Q + ': [], // note' + LS + Q + 'z' + Q + ': 0e-9999}',
    ),
    (
        'a legitimate zero after a U+2029 paragraph separator',
        '{' + Q + 'components' + Q + ': [], // note' + PS + Q + 'z' + Q + ': 0.0}',
    ),
    (
        'a second block comment opener inside one, since comments do not nest',
        '{/* a /* 1e-400 */ ' + Q + 'x' + Q + ': 1}',
    ),
]


@pytest.mark.parametrize(('label', 'text'), INSIDE_A_COMMENT, ids=[c[0][:34] for c in INSIDE_A_COMMENT])
def test_a_number_inside_a_comment_is_not_a_literal(label, text):
    """A comment is not part of the document, so a number in one is not a value."""
    refuse_underflowing_literals(text)


#: A `//` comment ends at U+2028 and U+2029 as well as CR and LF, so what follows one of those is
#: document text and json5 reads it. Found in review; the scan ran to the next newline instead and
#: stepped over a literal the reader had accepted, which is the worst shape a miss can take -- a
#: clean report on a file that loads a silent zero.
AFTER_A_UNICODE_SEPARATOR = [
    ('U+2028 LINE SEPARATOR', LS),
    ('U+2029 PARAGRAPH SEPARATOR', PS),
]


@pytest.mark.parametrize(
    ('label', 'separator'), AFTER_A_UNICODE_SEPARATOR, ids=[s[0][:24] for s in AFTER_A_UNICODE_SEPARATOR]
)
def test_a_line_comment_ends_at_a_unicode_separator_so_what_follows_is_read(label, separator):
    """Measured against json5 before it was fixed: it reads `tiny` as `0.0` in both documents.

    The pair of legitimate zeros in the comment table above are the controls: the comment ends at the
    separator there too, and those values must still be accepted.
    """
    text = '{' + Q + 'components' + Q + ': [], // note' + separator + Q + 'tiny' + Q + ': 1e-400}'

    with pytest.raises(ValueError, match='underflow'):
        refuse_underflowing_literals(text)


def test_the_terminator_set_is_exactly_the_four_json5_honours():
    """The other three characters a "line boundary" notion would include, and why they are excluded.

    `str.splitlines()` splits on seven characters; json5 ends a `//` comment at four. For U+0085, a
    form feed and a vertical tab json5 **refuses the file outright**, so none can reach the scan, and
    treating one as a terminator would end the comment early and read the words inside it as
    document text. This case pins the set so that widening it is a deliberate act.
    """
    from rocketride._json_numbers import _LINE_ENDS

    assert _LINE_ENDS == chr(10) + chr(13) + LS + PS, repr(_LINE_ENDS)

    for excluded in (chr(0x85), chr(12), chr(11)):
        assert excluded not in _LINE_ENDS, repr(excluded)
        # And the reason: a comment holding one of these, with a would-be literal after it, is a
        # file json5 does not accept at all -- so the scan is never asked about it.
        text = '{' + Q + 'a' + Q + ': [], // note' + excluded + Q + 'tiny' + Q + ': 1e-400}'
        with pytest.raises(ValueError):
            json5.loads(text)


# ---------------------------------------------------------------------------
# 5. Where a literal starts and ends
# ---------------------------------------------------------------------------

#: json5 allows an unquoted key, and an identifier may hold digits -- so the digits in `a1` are not a
#: number, and `$a1e5` is a name rather than an exponent.
NOT_WHERE_A_LITERAL_STARTS = [
    ('an unquoted key with a digit', '{a1: 2}'),
    ('an unquoted key that reads like an exponent', '{$a1e5: 2}'),
    ('an unquoted key starting with an underscore', '{_1e5: 2}'),
    ('an unquoted key named Infinity', '{Infinity: 2}'),
]


@pytest.mark.parametrize(
    ('label', 'text'), NOT_WHERE_A_LITERAL_STARTS, ids=[c[0][:34] for c in NOT_WHERE_A_LITERAL_STARTS]
)
def test_digits_inside_a_name_are_not_a_literal(label, text):
    """All four parse, and all four hold digits that a scan must not read as a number."""
    refuse_underflowing_literals(text)


#: A literal can be closed by something other than whitespace or a comma, and the scan must still see
#: the whole of it -- and must not swallow what follows.
TERMINATORS = [
    ('a block comment, no space', '{' + Q + 'a' + Q + ': 1e-400/* x */}'),
    ('a line comment, no space', '{' + Q + 'a' + Q + ': 1e-400// x' + chr(10) + '}'),
    ('a closing brace', '{' + Q + 'a' + Q + ': 1e-400}'),
    ('a comma inside an array', '[1e-400, 1]'),
    ('a closing bracket', '[1, 1e-400]'),
    ('the end of the text', '1e-400'),
]


@pytest.mark.parametrize(('label', 'text'), TERMINATORS, ids=[t[0][:30] for t in TERMINATORS])
def test_a_literal_is_seen_whole_however_it_is_closed(label, text):
    """Each of these parses and each holds an underflow, so each must be refused."""
    with pytest.raises(ValueError, match='underflow'):
        refuse_underflowing_literals(text)


# ---------------------------------------------------------------------------
# 6. The controls, without which the cases above could pass by refusing everything
# ---------------------------------------------------------------------------


def test_an_ordinary_pipeline_file_is_not_refused():
    """The first control: the shapes a real file is made of, none of them underflowing."""
    text = (
        '{'
        + chr(10)
        + '  // a comment json5 allows'
        + chr(10)
        + '  '
        + Q
        + 'components'
        + Q
        + ': [{'
        + Q
        + 'id'
        + Q
        + ': '
        + Q
        + 'a'
        + Q
        + ', '
        + Q
        + 'config'
        + Q
        + ': {'
        + Q
        + 'retries'
        + Q
        + ': 3, '
        + Q
        + 'ratio'
        + Q
        + ': 0.5}}],'
        + chr(10)
        + '}'
    )

    refuse_underflowing_literals(text)


def test_the_empty_text_and_a_text_with_no_numbers_are_not_refused():
    """The second control: a scan that found a literal in nothing at all would be finding its own tail."""
    refuse_underflowing_literals('')
    refuse_underflowing_literals('{' + Q + 'a' + Q + ': ' + Q + 'b' + Q + '}')


def test_the_first_underflow_is_the_one_named_when_there_are_several():
    """A reader fixes one at a time, so the message names a place rather than summarising."""
    text = '{' + Q + 'a' + Q + ': 1e-400, ' + Q + 'b' + Q + ': 2e-400}'

    with pytest.raises(ValueError) as refused:
        refuse_underflowing_literals(text)

    assert '1e-400' in str(refused.value), str(refused.value)


def test_a_unicode_digit_is_not_read_as_a_number():
    """`str.isdigit()` would have been the obvious test, and it is the wrong one.

    Measured: U+0663 (Arabic-Indic three), U+00B2 (superscript two) and U+FF11 (fullwidth one) are
    all ``isdigit()``; json5 takes none of them as a value or a key; and ``float()`` takes two of
    the three, raising on the superscript. So a scan built on ``isdigit()`` would find a literal
    where the parser saw none, and raise on one of them. These can only reach a valid file inside a
    string or a comment, which is where this case puts them.
    """
    text = '{' + Q + 'a' + Q + ': ' + Q + '٣²１' + Q + ', // ٣²１' + chr(10) + Q + 'b' + Q + ': 1}'

    refuse_underflowing_literals(text)


# ---------------------------------------------------------------------------
# 7. The two readers agree, literal by literal
# ---------------------------------------------------------------------------
#
# This is the point of the row: a pipeline file must read the same way whether json5 is installed or
# not. The scan is the json5 path's rule and `parse_finite_float` is the standard reader's, so the
# two are held to each other here rather than each to its own table. A change to either that moves a
# verdict fails a case.
#
# Only the literals the standard reader actually sees can be compared, and which those are is asked
# rather than assumed: a form plain JSON refuses never reaches it, and an integer-shaped literal goes
# through `parse_int`, so the float rule never sees it either. Both exclusions are counted and
# asserted below, so this can never quietly become a comparison of nothing.


def _plain_json_takes(literal: str) -> bool:
    """Is this literal legal in plain JSON? Asked of the parser, not decided here."""
    try:
        json.loads('{"n": %s}' % literal)
    except ValueError:
        return False
    return True


def _reaches_parse_float(literal: str) -> bool:
    """Does the standard reader hand this literal to ``parse_float``, or to ``parse_int``?"""
    seen: list[str] = []
    json.loads('{"n": %s}' % literal, parse_float=lambda text: seen.append(text) or 0.0)
    return bool(seen)


COMPARABLE = [
    (literal, must_refuse)
    for literal, must_refuse in LITERAL_FORMS + BOUNDARY
    if _plain_json_takes(literal) and _reaches_parse_float(literal)
]


@pytest.mark.parametrize(('literal', 'must_refuse'), COMPARABLE, ids=[c[0][:18] for c in COMPARABLE])
def test_the_two_readers_give_the_same_verdict(literal, must_refuse):
    """The scan's verdict and the standard reader's hook, on one literal, compared.

    Both sides are exercised rather than one asserted against a table: the table says what should
    happen, the scan says what the json5 path does, and ``parse_finite_float`` says what the
    standard path does. All three have to agree.
    """
    text = '{"components": [], "n": %s}' % literal

    scan_refused = False
    try:
        refuse_underflowing_literals(text)
    except ValueError:
        scan_refused = True

    hook_refused = False
    try:
        parse_finite_float(literal)
    except ValueError:
        hook_refused = True

    assert scan_refused == must_refuse, f'the scan disagrees with the table on {literal}'
    assert hook_refused == must_refuse, f'parse_finite_float disagrees with the table on {literal}'


def test_the_agreement_table_is_not_empty_and_the_exclusions_are_the_expected_ones():
    """The guard on the case above: it must be comparing something, and the right something.

    Measured today: 28 literals are comparable, 15 are json5-only forms the standard reader never
    sees, and 4 are integer-shaped so ``parse_float`` never sees them. If a form moves between those
    groups this fails, which is the point -- the alternative is a parametrized case over an empty
    list, which passes while proving nothing.

    Five of those json5-only forms UNDERFLOW (``.5e-400`` and its siblings), which is the part worth
    noticing: plain JSON refuses a leading or trailing dot, so nothing but this scan stands between
    them and a value silently read as zero.
    """
    all_literals = [literal for literal, _ in LITERAL_FORMS + BOUNDARY]
    json5_only = [lit for lit in all_literals if not _plain_json_takes(lit)]
    integer_shaped = [lit for lit in all_literals if _plain_json_takes(lit) and not _reaches_parse_float(lit)]

    assert len(COMPARABLE) == 28, len(COMPARABLE)
    assert sorted(json5_only) == sorted(
        [
            '+1',
            '+1.5',
            '.5',
            '-.5',
            '+.5',
            '5.',
            '-5.',
            '0x10',
            '0X1F',
            '+0x10',
            '.5e-400',
            '-.5e-400',
            '+.5e-400',
            '5.e-400',
            '.0e-400',
        ]
    ), json5_only
    assert len(integer_shaped) == 4, integer_shaped
    assert len(COMPARABLE) + len(json5_only) + len(integer_shaped) == len(all_literals)


def test_the_overflow_shape_is_the_one_refusal_the_scan_leaves_to_the_walk():
    """Stated as a case so the division of labour is not folded in by someone tidying up.

    ``parse_finite_float`` refuses an overflow as well as an underflow. The scan does not, and must
    not: on the json5 path ``1e400`` arrives as ``inf`` and ``refuse_nonfinite`` names it from the
    parsed document, where the message can say where in the document it sits. A scan that also
    refused it would give the worse message and shadow the better one.
    """
    with pytest.raises(ValueError, match='outside the supported finite float range'):
        parse_finite_float('1e400')

    refuse_underflowing_literals('{"components": [], "big": 1e400}')


# ---------------------------------------------------------------------------
# 8. Cost: the scan runs over the whole text of every pipeline file a client reads
# ---------------------------------------------------------------------------


def _ordinary_pipeline_text(target_bytes: int) -> str:
    """Pipeline text of about ``target_bytes``: components, long strings, comments, real numbers."""
    parts = ['{', '  // a pipeline, the shape a client actually reads', '  ' + Q + 'components' + Q + ': [']
    index = 0
    size = 0
    while size < target_bytes:
        prose = 'a prompt that runs on, with punctuation: it is long, and it does not end quickly'
        block = (
            '    {'
            + Q
            + 'id'
            + Q
            + ': '
            + Q
            + 'component_%d' % index
            + Q
            + ', '
            + Q
            + 'config'
            + Q
            + ': {'
            + Q
            + 'retries'
            + Q
            + ': 3, '
            + Q
            + 'ratio'
            + Q
            + ': 0.5, '
            + Q
            + 'timeout'
            + Q
            + ': 1.5e-5, '
            + Q
            + 'prompt'
            + Q
            + ': '
            + Q
            + prose
            + Q
            + '},'
            + ' /* a block comment, because json5 is here for them */ },'
        )
        parts.append(block)
        size += len(block)
        index += 1
    parts.append('  ],')
    parts.append('}')
    return chr(10).join(parts)


def _plain_pass(text: str) -> int:
    """A plain pass over the same text, in the same language, doing the least per character."""
    count = 0
    for char in text:
        if char == Q:
            count += 1
    return count


def _best_of(call, *args, rounds: int = 3) -> float:
    """The lowest of several timings: one timing on a shared machine is mostly scheduler noise."""
    best = None
    for _ in range(rounds):
        started = time.perf_counter()
        call(*args)
        took = time.perf_counter() - started
        best = took if best is None else min(best, took)
    return best


def test_the_scan_costs_a_small_multiple_of_a_plain_pass_over_the_same_text():
    """A megabyte of ordinary pipeline text, bounded as a RATIO rather than in seconds.

    A wall-clock bound would be a fact about the machine that happened to run it. The ratio to a
    plain character pass is a fact about the scan: it says the work per character is constant.
    Measured here at about 4.3x. The bound is 25x, which is loose on purpose -- it is not there to
    catch a 20% slowdown but the change in kind that would reintroduce the cost: matching a pattern
    against a SLICE at every position, as the TypeScript scanner does, which turns a pass over a
    megabyte into a pass over a megabyte of slices.
    """
    text = _ordinary_pipeline_text(1_000_000)
    assert len(text) > 1_000_000, len(text)

    plain = _best_of(_plain_pass, text)
    scanned = _best_of(refuse_underflowing_literals, text)

    assert plain > 0, 'the baseline took no measurable time, so the ratio would be meaningless'
    assert scanned / plain < 25, f'{scanned / plain:.1f}x a plain pass (plain {plain:.4f}s, scan {scanned:.4f}s)'


#: The shapes that would betray a pattern with optional groups, or a slice taken per position. Each
#: is built at a size and at four times that size.
COSTLY_SHAPES = [
    ('a long run of digits', lambda n: '{' + Q + 'a' + Q + ': ' + '9' * n + '}'),
    ('a long run of quotes', lambda n: Q * n),
    ('a long run of slashes', lambda n: '/' * n),
    ('a long run of dots', lambda n: '.' * n),
    ('a long run of plus signs', lambda n: '+' * n),
    ('digits with embedded dots', lambda n: '{' + Q + 'a' + Q + ': ' + '1.' * (n // 2) + '}'),
    ('an unterminated string', lambda n: '{' + Q + 'a' + Q + ': ' + Q + 'x' * n),
    ('an unterminated block comment', lambda n: '{' + Q + 'a' + Q + ': 1 /*' + 'x' * n),
    ('many separate small numbers', lambda n: '[' + '1,' * (n // 2) + ']'),
    ('many backslashes in a string', lambda n: Q + (B * n) + Q),
]


@pytest.mark.parametrize(('label', 'build'), COSTLY_SHAPES, ids=[s[0][:30] for s in COSTLY_SHAPES])
def test_no_shape_makes_the_scan_superlinear(label, build):
    """Four times the input, not twice: one doubling cannot tell 2.5 from noise.

    Linear costs about 4x and quadratic about 16x, so the two are far apart and a bound of 8x sits
    between them with room for a loaded machine. Measured worst case over these shapes: 4.3x.
    """

    def scan(document):
        try:
            refuse_underflowing_literals(document)
        except ValueError:
            pass  # a refusal is the right answer for some of these; the cost is what is measured

    small = _best_of(scan, build(100_000), rounds=5)
    large = _best_of(scan, build(400_000), rounds=5)

    assert small > 0, 'the small run took no measurable time, so the factor would be meaningless'
    assert large / small < 8, f'{label}: 4x the input cost {large / small:.1f}x the time'
