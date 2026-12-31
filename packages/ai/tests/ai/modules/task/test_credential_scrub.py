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

"""
What a credential fetch handed out, masked in text and never in pipeline data.

Every form a value is masked in has a case here (``credential_scrub.FORMS``, and the values a fetch derives:
a JSON secret's members, a multi-line secret's lines, an HTTP Basic pair), and so has each cut that can split a value
(a capped trace's preview, a lane's text the engine cut at its limit). Pipeline data is never masked, and each
masking entry point has a case proving it. The scrubber writes nothing to any log, a miss and a failure included.
The scan's cost per line is bounded against a plain substring pass over the same forms.
"""

import base64
import io
import json
import logging
import uuid
from contextlib import redirect_stderr, redirect_stdout
from statistics import median
from time import perf_counter, thread_time
from unittest.mock import Mock

import pytest

from ai.modules.task import credential_scrub

from ...instruction_count import instructions_run

#: A secret long enough to be held, with characters the encodings treat apart: a space, both quotes, a slash, a plus,
#: an ampersand and a non-ASCII letter (and its base64 holds a / or +, which base64's URL-safe form changes)
SECRET = 'sk-tést/0123+abcd ef"gh\'ij&kl=mn?~~~'


@pytest.fixture
def control():
    """A fresh control key, its values dropped afterwards."""
    key = 'control-' + uuid.uuid4().hex
    yield key
    credential_scrub.release_control(key)


def _value(n):
    """A distinct test value long enough to be held."""
    return f'placeholder-token-{n:06d}'


# ---------------------------------------------------------------------------
# Every form, one case each
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(('name', 'encode'), credential_scrub.FORMS, ids=[name for name, _ in credential_scrub.FORMS])
def test_a_value_is_masked_in_each_form_it_leaves_in(control, name, encode):
    """Each way out of FORMS: the value written that way, inside other text, reads *** and the text around it stays."""
    credential_scrub.register_values(control, [SECRET])
    line = f'request failed: {encode(SECRET)} was refused'

    assert credential_scrub.mask(line, [control]) == 'request failed: *** was refused', name


#: The forms that change only a value's line breaks: the one-line test secret is its plain form in them
LINE_BREAK_FORMS = {'line breaks flattened by the engine', 'line breaks flattened by the engine in a trace'}

#: The form that changes only a value's trailing blanks: the test secret, which ends in none, is its plain form in it
TRIMMED_FORM = 'trailing blanks trimmed at a line end'


def test_every_form_but_the_first_changes_the_test_secret_so_each_case_tests_an_encoding():
    """
    The cases above are not the plain value again: every form but "as given" writes the test secret differently.
    The line-break forms write a one-line value as it is, so they are held to a multi-line one here (and have their
    own cases below, in the engine's spellings); the trimmed form is held to a value ending in a blank.
    """
    names = [name for name, _encode in credential_scrub.FORMS]
    assert LINE_BREAK_FORMS <= set(names) and TRIMMED_FORM in names and len(set(names)) == len(names)
    for name, encode in credential_scrub.FORMS[1:]:
        value = 'first-pw\r\nsecond' if name in LINE_BREAK_FORMS else SECRET + ' ' if name == TRIMMED_FORM else SECRET
        assert encode(value) != value, name


def test_a_value_quote_escaped_by_the_repr_of_a_longer_string_is_masked(control):
    """
    The value's own repr picks double quotes and escapes nothing, but a longer string that also holds a double quote
    is written single-quoted with each ' escaped: an exception's args, printed by a node, are such a string.
    """
    password = "Pa'ssw0rd!x"
    credential_scrub.register_values(control, [password])
    printed = repr(ValueError('login failed for "bob" with ' + password).args)
    assert "Pa\\'ssw0rd!x" in printed, 'the case writes the value as the repr does'

    masked = credential_scrub.mask(printed, [control])

    assert 'ssw0rd' not in masked and '***' in masked


def test_a_value_with_a_backslash_quote_escaped_by_a_longer_strings_repr_is_masked(control):
    """The same repr doubles the value's own backslashes too."""
    password = "C:\\s3cr'et-key"
    credential_scrub.register_values(control, [password])
    printed = repr(('says "no" to ' + password,))

    assert 's3cr' not in credential_scrub.mask(printed, [control])


def test_two_held_values_that_overlap_in_the_text_are_both_masked_whole(control):
    """One pass over the original text: the first value's mask never cuts into an overlapping second value."""
    credential_scrub.register_values(control, ['AAAA1111BBBB'])
    credential_scrub.register_values(control, ['BBBB2222CCCC'])

    assert credential_scrub.mask('x AAAA1111BBBB2222CCCC y', [control]) == 'x *** y'


def test_a_value_that_repeats_itself_is_masked_whole_where_the_line_repeats_it(control):
    """Occurrences one period apart run together: the whole run is masked, and nothing past it."""
    credential_scrub.register_values(control, ['xy' * 20])

    assert credential_scrub.mask('pre ' + 'xy' * 55 + ' post', [control]) == 'pre *** post'
    assert credential_scrub.mask('pre ' + 'xy' * 55 + 'x post', [control]) == 'pre ***x post'


def test_two_occurrences_overlapping_at_a_shift_that_is_no_multiple_of_the_period_are_masked_whole(control):
    """
    ``a*10 b a*10`` matches itself at shifts 11 and 12: occurrences 12 apart overlap by nine characters, and the run
    one period apart (11) is not what joins them. Both are masked, as one span.
    """
    value = 'a' * 10 + 'b' + 'a' * 10
    credential_scrub.register_values(control, [value])
    text = 'a' * 10 + 'b' + 'a' * 11 + 'b' + 'a' * 10

    assert text.find(value) == 0 and text.find(value, 1) == 12
    assert credential_scrub.mask(f'x {text} y', [control]) == 'x *** y'


def test_a_value_that_overlaps_itself_all_along_a_line_costs_no_more_than_one_occurrence_of_it():
    """
    One long value of one repeated character, in two lines of the same length: once, then filler; and a line of the
    same character, where it occurs at every one of 49153 offsets. Both lines pay the same setup for the value (its
    period, built once per line it occurs in), so only the scan differs. Searching again after every match costs the
    value's length at each of those offsets; a scan that only extends the run costs about one pass over the line, as
    the single occurrence does. 4x allows noise.
    """
    key = 'control-' + uuid.uuid4().hex
    value = 'a' * 16384
    try:
        credential_scrub.register_values(key, [value])

        def once(line):
            assert credential_scrub.mask(line, [key]) == '***' + 'b' * 49152

        def overlapping(line):
            assert credential_scrub.mask(line, [key]) == '***'

        single, repeated = _medians((once, [value + 'b' * 49152]), (overlapping, ['a' * 65536]))
        assert repeated < 4 * single, (single, repeated)
    finally:
        credential_scrub.release_control(key)


def test_a_capped_traces_preview_cut_inside_a_value_has_that_tail_masked(control):
    """A trace over its cap keeps a preview cut at a byte count: the start of a value the cut split is masked."""
    credential_scrub.register_values(control, [SECRET])
    body = {
        'trace': {'truncated': True, 'originalBytes': 2_000_000, 'preview': '{"data": "lots of text ' + SECRET[:12]}
    }

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert body['trace']['preview'] == '{"data": "lots of text ***'
    assert body['trace']['originalBytes'] == 2_000_000


def test_an_event_takes_the_held_forms_once_however_many_strings_it_holds(control, monkeypatch):
    """The lock and the merge are paid once per event, never per string a trace or a status carries."""
    credential_scrub.register_values(control, [SECRET])

    class _CountingLock:
        """The module's lock, counting each time it is taken."""

        def __init__(self, lock):
            self.lock, self.taken = lock, 0

        def __enter__(self):
            self.taken += 1
            return self.lock.__enter__()

        def __exit__(self, *exc):
            return self.lock.__exit__(*exc)

    counting = _CountingLock(credential_scrub._lock)
    monkeypatch.setattr(credential_scrub, '_lock', counting)
    body = {'trace': {'rows': [{'text': f'row {n} {SECRET}'} for n in range(200)]}}

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert counting.taken == 1, counting.taken
    assert all(row['text'].endswith('***') for row in body['trace']['rows'])


def test_a_member_of_a_secret_that_is_a_json_document_is_masked_on_its_own(control):
    """A key file's private key printed alone, not the whole document."""
    document = json.dumps({'type': 'service_account', 'private_key': 'placeholder-private-key-body', 'n': 3})
    credential_scrub.register_values(control, credential_scrub.handed_forms([document], []))

    assert credential_scrub.mask('key placeholder-private-key-body', [control]) == 'key ***'


def test_a_line_of_a_multi_line_secret_is_masked_on_its_own(control):
    """A PEM body line, printed alone (engine output arrives a line per event); the armour line is common text."""
    # Built from parts and a placeholder body: no key-shaped text in the source for a secret scanner to flag
    kind = ' '.join(('PRIVATE', 'KEY'))
    begin, end = f'-----BEGIN {kind}-----', f'-----END {kind}-----'
    body = 'placeholder-pem-body-line-0123456789-abcdefghijklmnop'
    pem = f'{begin}\n{body}\n{end}'
    credential_scrub.register_values(control, credential_scrub.handed_forms([pem], []))

    assert credential_scrub.mask(f'line: {body}', [control]) == 'line: ***'
    assert credential_scrub.mask(begin, [control]) == begin


# ---------------------------------------------------------------------------
# The spellings percent-encoders write
# ---------------------------------------------------------------------------

#: A secret and one spelling of it, each written out as the named encoder writes it (never computed by the module)
PERCENT_SPELLINGS = [
    # urllib.parse.quote with its default safe: the slash stays, the plus and the equals sign are encoded
    ('quote, slash kept', 'ab/cd+ef=gh01', 'ab/cd%2Bef%3Dgh01'),
    ('quote, slash kept, a space', 'ab/cd ef+gh01', 'ab/cd%20ef%2Bgh01'),
    # JavaScript's encodeURIComponent leaves ! ' ( ) * as they are
    ('encodeURIComponent', "it's(a)key*1!+x/y", "it's(a)key*1!%2Bx%2Fy"),
    # An encoder that writes its hex digits in lower case
    ('lower-case hex', 'ab/cd+ef=gh01', 'ab%2fcd%2bef%3dgh01'),
    ('lower-case hex, slash kept', 'ab/cd+ef=gh01', 'ab/cd%2bef%3dgh01'),
    ('lower-case hex, form-encoded', 'ab/cd ef+gh01', 'ab%2fcd+ef%2bgh01'),
    # aiohttp's URL library, for a secret of any control: ! stays, the slash is encoded
    ('aiohttp re-quoted', 'Prx!pw/2026-x', 'Prx!pw%2F2026-x'),
    # requests re-quotes every URL it prepares (requests.utils.requote_uri): reserved characters, brackets and a %
    # stay; a space, a quote and non-ASCII are encoded
    ('requests re-quoted', 'ab/cd+ef gh01', 'ab/cd+ef%20gh01'),
    ('requests re-quoted, brackets and a percent', 'k[1]=a%-b c#d', 'k[1]=a%-b%20c#d'),
    ('requests re-quoted, non-ASCII', 'café:p@ss w0rd', 'caf%C3%A9:p@ss%20w0rd'),
    # ...an escape of an unreserved character is decoded, and an escape that is not hex makes every % encoded
    ('requests re-quoted, an unreserved escape', 'pw%41bc d/ef', 'pwAbc%20d/ef'),
    ('requests re-quoted, an escape that is not hex', 'pw%zz%2F d/e', 'pw%25zz%252F%20d/e'),
    # JavaScript's encodeURI keeps the same reserved characters, but encodes brackets and every %
    ('encodeURI', 'k[1]=a%-b c#d', 'k%5B1%5D=a%25-b%20c#d'),
]


@pytest.mark.parametrize(('name', 'secret', 'spelled'), PERCENT_SPELLINGS, ids=[row[0] for row in PERCENT_SPELLINGS])
def test_a_value_is_masked_as_each_common_percent_encoder_writes_it(control, name, secret, spelled):
    """A secret with a slash and a character that needs encoding, in a URL some client built, reads ***."""
    credential_scrub.register_values(control, [secret])

    assert credential_scrub.mask(f'GET https://api.example.invalid/v1?key={spelled}&n=1 failed', [control]) == (
        'GET https://api.example.invalid/v1?key=***&n=1 failed'
    ), name


def test_a_value_no_encoder_changes_holds_no_form_twice():
    """A form is held once: a value every encoder writes as it is costs the scan its plain form and its base64."""
    value = 'placeholder0123456789'
    encoded = base64.b64encode(value.encode('ascii')).decode('ascii')
    assert '+' not in encoded and '/' not in encoded, 'the URL-safe base64 of the case is its base64'

    assert credential_scrub.forms_of(value) == {value, encoded}


# ---------------------------------------------------------------------------
# A multi-line secret in text the engine flattened
# ---------------------------------------------------------------------------

#: A multi-line secret whose lines are each too short to be held alone, and the engine's spelling of it: the engine
#: writes a warning's or an error's text with a space for each line-break character, and a trace with * for each \n
FLATTENED = [
    ('LF', 'first-pw\nsecond\nthird', 'first-pw second third'),
    ('CR LF', 'first-pw\r\nsecond\r\nthird', 'first-pw  second  third'),
    ('form feed and vertical tab', 'first-pw\fsecond\vthird', 'first-pw second third'),
    ('LF, joined as a trace', 'first-pw\nsecond\nthird', 'first-pw*second*third'),
    ('CR LF, joined as a trace', 'first-pw\r\nsecond\r\nthird', 'first-pw *second *third'),
]


@pytest.mark.parametrize(('name', 'secret', 'flattened'), FLATTENED, ids=[row[0] for row in FLATTENED])
def test_a_multi_line_secret_is_masked_where_the_engine_flattened_its_line_breaks(control, name, secret, flattened):
    """An error's text reaches the server with its line breaks replaced: the secret is masked in that spelling."""
    credential_scrub.register_values(control, credential_scrub.handed_forms([secret], []))
    body = {'message': f'Error*login failed with {flattened} at node.py:12'}

    credential_scrub.mask_event('apaevt_status_error', body, [control])

    assert body['message'] == 'Error*login failed with *** at node.py:12', name


def test_a_pem_key_in_flattened_text_is_masked_whole_its_short_last_line_included(control):
    """
    A PEM key's last body line is shorter than a line held alone, and the key ends in a line break the writer of the
    text may have trimmed: in an error's flattened text the whole key reads ***, that last line with it.
    """
    # Built from parts and a placeholder body: no key-shaped text in the source for a secret scanner to flag
    kind = ' '.join(('PRIVATE', 'KEY'))
    lines = [f'-----BEGIN {kind}-----', 'placeholder-pem-body-line-0123456789-abcdefghijklmnop', 'tail9w==']
    lines.append(f'-----END {kind}-----')
    credential_scrub.register_values(control, credential_scrub.handed_forms(['\n'.join(lines) + '\n'], []))
    body = {'message': 'Error*cannot load the key ' + ' '.join(lines)}

    credential_scrub.mask_event('apaevt_status_error', body, [control])

    assert body['message'] == 'Error*cannot load the key ***'


# ---------------------------------------------------------------------------
# A trace text the engine cut at its limit
# ---------------------------------------------------------------------------


def _lane_trace(member, text):
    """A leave trace of the text or table lane as the engine writes it at the FULL trace level."""
    trace = {'lane': member, 'result': 'continue', 'data': {'length': 9000, member: text}}
    return {'op': 'leave', 'pipeId': 1, 'trace': trace}


@pytest.mark.parametrize('member', ['text', 'table'])
@pytest.mark.parametrize('filler', ['x', 'é'], ids=['ascii', 'two-byte characters'])
def test_a_value_the_engines_trace_limit_cut_has_its_tail_masked(control, member, filler):
    """
    The engine cuts a lane's text at 2,000 bytes and flags nothing: a value the cut split leaves its start at the end
    of the text, which is masked. The limit is counted in bytes of UTF-8, so a text of fewer characters is cut too.
    """
    secret = 'cut-secret-0123456789-abcdefgh'  # gitleaks:allow (a fixture)
    kept = secret[:22]
    credential_scrub.register_values(control, [secret])
    lead = 'row ' + filler * ((2000 - len(kept) - 4) // len(filler.encode('utf-8')))
    text = lead + kept
    assert len(text.encode('utf-8')) == 2000, 'the text is as long as the engine leaves a cut one'
    body = _lane_trace(member, text)

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert body['trace']['data'][member] == lead + '***'
    assert body['trace']['data']['length'] == 9000


def test_a_trace_text_shorter_than_the_engines_limit_keeps_an_ending_that_begins_a_value(control):
    """A text the engine did not cut ends where its writer ended it: an ending that begins a held value is no cut."""
    secret = 'cut-secret-0123456789-abcdefgh'  # gitleaks:allow (a fixture)
    credential_scrub.register_values(control, [secret])
    text = 'x' * 1977 + secret[:22]
    body = _lane_trace('text', text)

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert len(text.encode('utf-8')) == 1999 and body['trace']['data']['text'] == text


def test_a_cut_that_leaves_fewer_characters_of_a_value_than_the_shortest_tail_shows_them(control):
    """The limit of the cut-tail rule: a tail shorter than MIN_TAIL is not masked (it would mask ordinary endings)."""
    secret = 'cut-secret-0123456789-abcdefgh'  # gitleaks:allow (a fixture)
    credential_scrub.register_values(control, [secret])
    text = 'x' * (2000 - credential_scrub.MIN_TAIL + 1) + secret[: credential_scrub.MIN_TAIL - 1]
    body = _lane_trace('text', text)

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert body['trace']['data']['text'] == text


def test_a_text_that_may_end_inside_a_value_has_that_tail_masked(control, monkeypatch):
    """mask_cut masks what mask does, and a tail of MIN_TAIL characters or more that begins a held value."""
    credential_scrub.register_values(control, [SECRET])

    assert credential_scrub.mask_cut(f'wrote {SECRET} then {SECRET[:6]}', [control]) == 'wrote *** then ***'
    assert credential_scrub.mask(f'wrote {SECRET} then {SECRET[:6]}', [control]) == f'wrote *** then {SECRET[:6]}'
    assert credential_scrub.mask_cut(f'then {SECRET[:3]}', [control]) == f'then {SECRET[:3]}'
    assert credential_scrub.mask_cut('', [control]) == ''
    assert credential_scrub.mask_cut(None, [control]) is None

    def broken(_keys):
        raise RuntimeError('cannot read the held values')

    monkeypatch.setattr(credential_scrub, '_snapshot', broken)
    assert credential_scrub.mask_cut(f'fail {SECRET[:6]}', [control]) == credential_scrub.WITHHELD


#: A value of several lines whose last line is shorter than MIN_LINE_LENGTH: on its own, that line is held by no form
_KEY = '\n'.join([f'key-line-{n:02d}-' + 'q' * 40 for n in range(6)] + ['key-end-9z'])


def test_a_text_that_may_begin_inside_a_value_has_that_head_masked(control):
    """mask_cut masks a head of MIN_TAIL characters or more that ends a held value: what of a value of several lines a
    text begins with, its short last line included, where mask leaves that line showing.
    """
    credential_scrub.register_values(control, credential_scrub.handed_forms([_KEY, SECRET], []))
    rest = _KEY.partition('\n')[2]

    assert credential_scrub.mask_cut(f'{rest}\nrefused', [control]) == '***\nrefused'
    assert 'key-end-9z' in credential_scrub.mask(f'{rest}\nrefused', [control])
    assert credential_scrub.mask_cut(f'{SECRET[-6:]} then {SECRET[:6]}', [control]) == '*** then ***'
    assert credential_scrub.mask_cut(f'{SECRET[-3:]} then', [control]) == f'{SECRET[-3:]} then'
    # A head that runs into a whole value is one masked span with it
    assert credential_scrub.mask_cut(f'{SECRET[-6:]}{SECRET} then', [control]) == '*** then'


def test_the_longest_cut_head_is_masked_whichever_form_it_ends(control):
    """Two held values end alike: the head is read against each, and the longer match is the one masked."""
    credential_scrub.register_values(control, ['one-0123-wxyz-wxyz', '456789-two-wxyz'])
    forms = credential_scrub.held_forms([control])

    assert credential_scrub._mask_cut_ends('wxyz-wxyz text', forms) == '*** text'
    assert credential_scrub._mask_cut_ends('wo-wxyz text', forms) == '*** text'
    assert credential_scrub._mask_cut_ends('xyz text', forms) == 'xyz text'


def test_the_longest_cut_tail_is_masked_whichever_form_it_begins(control):
    """Two held values begin alike: the tail is read against each, and the longer match is the one masked."""
    credential_scrub.register_values(control, ['abcd-abcd-one-0123', 'abcd-two-456789'])
    forms = credential_scrub.held_forms([control])

    assert credential_scrub._mask_cut_tail('text abcd-abcd-one', forms) == 'text ***'
    assert credential_scrub._mask_cut_tail('text abcd-tw', forms) == 'text ***'
    assert credential_scrub._mask_cut_tail('text abc', forms) == 'text abc'
    assert credential_scrub._mask_cut_tail('abcd-abcd', forms) == '***'


#: A cut value and a shorter held value that overlaps it: one that begins it, and one that ends where it begins
_CUT = 'abcdefgh' + '0123456789' * 10  # gitleaks:allow (a fixture)
_OVERLAPS = {
    'a held value begins the cut one': ('abcdefgh', _CUT[:60]),
    'a held value ends inside the cut one': ('pre-held-abcdefgh', 'pre-held-' + _CUT[:51]),
}


@pytest.mark.parametrize('member', ['text', 'table'])
@pytest.mark.parametrize(('held', 'ending'), list(_OVERLAPS.values()), ids=list(_OVERLAPS))
def test_a_cut_value_overlapped_by_another_held_value_is_masked_to_the_end(control, member, held, ending):
    """The cut tail is read in the text as it arrived: masking the overlapping value first would hide its start."""
    credential_scrub.register_values(control, [held, _CUT])
    text = 'x' * (2000 - len(ending)) + ending
    body = _lane_trace(member, text)

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert body['trace']['data'][member] == 'x' * (2000 - len(ending)) + '***'


@pytest.mark.parametrize(('held', 'ending'), list(_OVERLAPS.values()), ids=list(_OVERLAPS))
def test_a_capped_preview_cut_inside_a_value_another_held_value_overlaps_is_masked_to_the_end(control, held, ending):
    """The preview's cut tail is read before any whole form is masked, as a lane text's is."""
    credential_scrub.register_values(control, [held, _CUT])
    body = {'trace': {'truncated': True, 'originalBytes': 2_000_000, 'preview': '{"data": "lots of text ' + ending}}

    credential_scrub.mask_event('apaevt_trace', body, [control])

    assert body['trace']['preview'] == '{"data": "lots of text ***'


# ---------------------------------------------------------------------------
# A node's output line the engine's output sink cut
# ---------------------------------------------------------------------------

#: A held value of plain characters, so each cut through it is read against its written form alone
CUT_SECRET = 'cut-secret-0123456789-abcdefgh'  # gitleaks:allow (a fixture)


def _pieces(control, pieces, cuts, stream='console'):
    """
    The output events of a node line's pieces, as the stdio reader delivers them, masked in order with one carry.

    Args:
        control: The control whose values mask them.
        pieces: ``(text, goes_on)`` per piece: True for a piece the sink ended, False for the last one, None for a plain
            line (no cut member at all, as an engine with no ``>CUT`` frame sends every line).
        cuts: The engine's carry, kept across the calls.
        stream: The output category ('console' for stdout, 'stderr').

    Returns:
        The bodies, as masking left them.
    """
    bodies = []
    for text, goes_on in pieces:
        body = {'category': stream, 'output': f'{text}\n'}
        if goes_on is not None:
            body['cut'] = goes_on
        credential_scrub.mask_event('output', body, [control], cuts)
        bodies.append(body)
    return bodies


@pytest.mark.parametrize('at', range(1, len(CUT_SECRET)))
def test_a_value_the_sink_cut_at_its_longest_line_is_masked_on_both_sides_of_the_cut(control, at):
    """
    The sink ends a node line at its longest and the rest arrives as the next piece: the end of the first piece is
    masked at once when it is a held value's start of MIN_TAIL characters or more, and the rest of the value is masked
    at the head of the next piece, wherever the cut falls.
    """
    credential_scrub.register_values(control, [CUT_SECRET])
    cuts = {}

    first, last = _pieces(
        control, [('x' * 40 + ' key ' + CUT_SECRET[:at], True), (CUT_SECRET[at:] + ' done', False)], cuts
    )

    shown = CUT_SECRET[:at] if at < credential_scrub.MIN_TAIL else '***'
    assert first == {'category': 'console', 'output': 'x' * 40 + f' key {shown}\n'}
    assert last == {'category': 'console', 'output': '*** done\n'}
    # The last piece ended the line: nothing is carried to the next one
    assert cuts == {}


def test_a_partial_line_flushed_in_short_pieces_shows_no_more_than_the_shortest_tail(control):
    """
    A node that writes a value a few characters at a time, slower than the sink's partial wait, has each few ended as
    a piece of its own: every piece after the first MIN_TAIL characters of the value is masked, its last one too.
    """
    credential_scrub.register_values(control, [CUT_SECRET])
    cuts = {}
    chunks = [CUT_SECRET[i : i + 3] for i in range(0, len(CUT_SECRET), 3)]

    bodies = _pieces(control, [(chunk, True) for chunk in chunks[:-1]] + [(chunks[-1], False)], cuts)

    outputs = [body['output'] for body in bodies]
    assert outputs == [chunks[0] + '\n'] + ['***\n'] * (len(chunks) - 1)
    assert cuts == {}


def test_a_cut_on_one_stream_never_joins_a_piece_of_the_other(control):
    """The carry is kept per stream: stderr's next line is no continuation of stdout's cut, and is masked on its own."""
    credential_scrub.register_values(control, [CUT_SECRET])
    cuts = {}

    (first,) = _pieces(control, [('key ' + CUT_SECRET[:10], True)], cuts, 'console')
    (other,) = _pieces(control, [(CUT_SECRET[10:] + ' plain', None)], cuts, 'stderr')
    (last,) = _pieces(control, [(CUT_SECRET[10:], False)], cuts, 'console')

    assert first['output'] == 'key ***\n'
    assert other['output'] == CUT_SECRET[10:] + ' plain\n'
    assert last['output'] == '***\n'


def test_an_engine_that_marks_no_cut_has_each_line_masked_as_before(control):
    """
    Lines with no cut member (an engine that writes no ``>CUT`` frame) are masked whole-form only, line by line: an
    ending that begins a value and a line that begins with the rest of it read as written, and nothing is carried.
    """
    credential_scrub.register_values(control, [CUT_SECRET])
    cuts = {}

    first, last = _pieces(control, [('key ' + CUT_SECRET[:12], None), (CUT_SECRET[12:] + ' done', None)], cuts)

    assert first == {'category': 'console', 'output': 'key ' + CUT_SECRET[:12] + '\n'}
    assert last == {'category': 'console', 'output': CUT_SECRET[12:] + ' done\n'}
    assert cuts == {}


def test_node_text_spelled_like_a_cut_frame_is_a_plain_line_and_carries_nothing(control):
    """
    A node line that reads like the sink's frame reaches the server escaped, as a plain line with no cut member: it is
    masked as any line is, and the line after it is no continuation of it.
    """
    credential_scrub.register_values(control, [CUT_SECRET])
    cuts = {}

    first, last = _pieces(control, [('\\>CUT*1*key ' + CUT_SECRET[:12], None), (CUT_SECRET[12:] + ' done', None)], cuts)

    assert first['output'] == '\\>CUT*1*key ' + CUT_SECRET[:12] + '\n'
    assert last['output'] == CUT_SECRET[12:] + ' done\n'
    assert cuts == {}


def test_a_cut_piece_with_nothing_held_carries_nothing_and_loses_its_member(control):
    """With no value held the pieces read as written; the cut member is the server's own and never goes on."""
    cuts = {}

    first, last = _pieces(control, [('key ' + CUT_SECRET[:12], True), (CUT_SECRET[12:], False)], cuts)

    assert first == {'category': 'console', 'output': 'key ' + CUT_SECRET[:12] + '\n'}
    assert last == {'category': 'console', 'output': CUT_SECRET[12:] + '\n'}
    assert cuts == {}


def test_a_user_and_secret_in_an_http_basic_header_are_masked(control):
    """base64 of user:password in an Authorization header: the pair is held, in its base64 form among the rest."""
    credential_scrub.register_values(control, credential_scrub.handed_forms(['placeholder-password'], ['svc-user']))
    header = 'Authorization: Basic ' + base64.b64encode(b'svc-user:placeholder-password').decode('ascii')

    assert credential_scrub.mask(header, [control]) == 'Authorization: Basic ***'


def test_a_value_shorter_than_the_floor_is_not_held(control):
    """A short value would mask common text."""
    credential_scrub.register_values(control, ['short'])

    assert credential_scrub.held_count(control) == 0
    assert credential_scrub.mask('a short line', [control]) == 'a short line'


def test_another_controls_values_never_mask_this_controls_text(control):
    other = 'control-' + uuid.uuid4().hex
    credential_scrub.register_values(other, [SECRET])
    try:
        assert credential_scrub.mask(f'x {SECRET}', [control]) == f'x {SECRET}'
    finally:
        credential_scrub.release_control(other)


# ---------------------------------------------------------------------------
# Text is masked; pipeline data never is
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(('event', 'member'), sorted((e, m[0]) for e, m in credential_scrub.TEXT_MEMBERS.items()))
def test_each_text_event_is_masked_where_the_server_reads_it(control, event, member):
    credential_scrub.register_values(control, [SECRET])
    body = {member: f'saw {SECRET}', 'traceId': 7}

    credential_scrub.mask_event(event, body, [control])

    assert body == {member: 'saw ***', 'traceId': 7}


@pytest.mark.parametrize('event', ['apaevt_flow', 'apaevt_sse', 'apaevt_status_info', 'apaevt_status_update', 'data'])
def test_an_event_that_carries_pipeline_data_or_values_read_by_code_is_never_masked(control, event):
    """Negative control: the same value in data reads as it was written."""
    credential_scrub.register_values(control, [SECRET])
    body = {'message': SECRET, 'output': SECRET, 'data': {'text': SECRET}}

    credential_scrub.mask_event(event, body, [control])

    assert body == {'message': SECRET, 'output': SECRET, 'data': {'text': SECRET}}


def test_a_reply_masks_its_own_two_error_members_and_never_its_answer(control):
    """
    The close's error (the top of the body) and the tool result's error are failure text and are masked. Every other
    member is the pipeline's output: a field named ``error`` anywhere inside it is data and arrives as written.
    """
    credential_scrub.register_values(control, [SECRET])
    body = {
        'error': f'the object failed: {SECRET}',
        'result': {'answer': SECRET, 'error': f'the API said {SECRET}', 'rows': [{'error': SECRET}]},
        'items': [{'error': SECRET}],
        'answer': {'error': SECRET},
    }

    masked = credential_scrub.mask_errors(body, [control])

    assert masked == {
        'error': 'the object failed: ***',
        'result': {'answer': SECRET, 'error': 'the API said ***', 'rows': [{'error': SECRET}]},
        'items': [{'error': SECRET}],
        'answer': {'error': SECRET},
    }
    assert body['result']['error'] == f'the API said {SECRET}', 'the body itself is not changed'


def test_status_notes_are_masked_member_by_member_and_their_keys_kept(control):
    credential_scrub.register_values(control, [SECRET])
    body = {'notes': [{'text': SECRET, 'level': 2}, SECRET]}

    credential_scrub.mask_event('apaevt_status_user', body, [control])

    assert body == {'notes': [{'text': '***', 'level': 2}, '***']}


# ---------------------------------------------------------------------------
# Nothing written to any log, a miss and a failure included
# ---------------------------------------------------------------------------


def test_the_scrubber_writes_nothing_anywhere_a_miss_and_a_failure_included(control, caplog, monkeypatch):
    """Registering, masking, missing and failing print and log nothing, so no value can leave through the scrubber."""
    caplog.set_level(logging.DEBUG)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        credential_scrub.register_values(control, credential_scrub.handed_forms([SECRET], ['svc-user']))
        credential_scrub.mask(f'hit {SECRET}', [control])
        # A miss: a value nobody registered, in a control's text
        credential_scrub.mask('miss placeholder-unregistered-value', [control])
        credential_scrub.mask_event('output', {'output': SECRET}, [control])
        credential_scrub.mask_errors({'error': SECRET}, [control])

        # A failure: the scan cannot run; the text is withheld whole, never returned or logged as it was
        def broken(_keys):
            raise RuntimeError(f'cannot read {SECRET}')

        monkeypatch.setattr(credential_scrub, '_snapshot', broken)
        assert credential_scrub.mask(f'fail {SECRET}', [control]) == credential_scrub.WITHHELD
        body = {'output': f'fail {SECRET}'}
        credential_scrub.mask_event('output', body, [control])
        assert body == {'output': credential_scrub.WITHHELD}

    assert out.getvalue() == '' and err.getvalue() == ''
    assert caplog.records == []


# ---------------------------------------------------------------------------
# How long values are held
# ---------------------------------------------------------------------------


def test_a_control_holds_at_most_its_cap_of_fetches_and_the_oldest_go_first(control, monkeypatch):
    monkeypatch.setattr(credential_scrub, 'MAX_GROUPS_PER_CONTROL', 3)
    for n in range(5):
        credential_scrub.register_values(control, [_value(n)])

    assert credential_scrub.mask(_value(0), [control]) == _value(0)
    assert credential_scrub.mask(_value(1), [control]) == _value(1)
    assert [credential_scrub.mask(_value(n), [control]) for n in (2, 3, 4)] == ['***'] * 3


def test_a_value_fetched_again_moves_to_the_newest_place_and_outlives_the_cap(control, monkeypatch):
    monkeypatch.setattr(credential_scrub, 'MAX_GROUPS_PER_CONTROL', 2)
    credential_scrub.register_values(control, [_value(0)])
    credential_scrub.register_values(control, [_value(1)])
    credential_scrub.register_values(control, [_value(0)])  # an IGlobal built again
    credential_scrub.register_values(control, [_value(2)])

    assert credential_scrub.mask(_value(0), [control]) == '***'
    assert credential_scrub.mask(_value(1), [control]) == _value(1)


def test_a_form_two_fetches_share_stays_until_the_last_of_them_goes(control, monkeypatch):
    monkeypatch.setattr(credential_scrub, 'MAX_GROUPS_PER_CONTROL', 2)
    shared, other = 'placeholder-shared-password', 'placeholder-other-token'
    credential_scrub.register_values(control, [shared])
    credential_scrub.register_values(control, [shared, other])
    credential_scrub.register_values(control, [_value(9)])  # the first group goes

    assert credential_scrub.mask(f'{shared} {other}', [control]) == '*** ***'


def test_the_held_forms_stay_longest_first_as_they_come_and_go(control, monkeypatch):
    monkeypatch.setattr(credential_scrub, 'MAX_GROUPS_PER_CONTROL', 4)
    for n, length in enumerate((12, 40, 9, 25, 31, 18)):
        credential_scrub.register_values(control, [('x' * (length - 4)) + f'{n:04d}'])

    ordered = credential_scrub._held[control].ordered
    assert [len(form) for form in ordered] == sorted((len(form) for form in ordered), reverse=True)
    assert credential_scrub.held_count(control) == len(ordered)


def test_masking_a_line_with_several_controls_values_sorts_nothing(monkeypatch):
    """The per-line cost: forms are merged from each control's ordered list, never sorted at the line."""
    first, second = 'control-' + uuid.uuid4().hex, 'control-' + uuid.uuid4().hex
    short, longer = 'placeholder-abc-123', 'placeholder-abc-123-and-more'
    credential_scrub.register_values(first, [short])
    credential_scrub.register_values(second, [longer])

    def no_sort(*args, **kwargs):
        raise AssertionError('a masked line sorted the held forms')

    monkeypatch.setattr(credential_scrub, 'sorted', no_sort, raising=False)
    try:
        # The longer form is masked whole, before the shorter one inside it
        assert credential_scrub.mask(f'got {longer} and {short}', [first, second]) == 'got *** and ***'
    finally:
        credential_scrub.release_control(first)
        credential_scrub.release_control(second)


def test_a_controls_values_outlive_its_end_while_an_engine_may_print_them(control):
    """An engine pins its holders: their values mask its text until the engine lets go, then they are dropped."""
    credential_scrub.register_values(control, [SECRET])
    credential_scrub.pin(control, 'engine-a')
    credential_scrub.pin(control, 'engine-b')

    credential_scrub.release_control(control)
    assert credential_scrub.mask(SECRET, [control]) == '***', 'the control ended; two engines may still print it'

    credential_scrub.unpin(control, 'engine-a')
    assert credential_scrub.mask(SECRET, [control]) == '***', 'one engine still may'

    credential_scrub.unpin(control, 'engine-b')
    assert credential_scrub.held_count(control) == 0


# ---------------------------------------------------------------------------
# The cost of a masked line, against a plain pass
# ---------------------------------------------------------------------------


def _connection_forms():
    """What a realistic connection registers: three secrets (one a JSON key file) and four plain fields."""
    key_file = json.dumps({'client_email': 'svc@example.invalid', 'private_key': 'placeholder-' + 'k' * 64})
    # Placeholder values built from parts: no key-shaped literal in the source for a secret scanner to flag
    api_key, client_secret = 'placeholder-' + 'api-key-0123456789', 'placeholder-' + 'client-secret-abcdef'
    fields = {
        'apikey': api_key,
        'clientSecret': client_secret,
        'keyFile': key_file,
        'user': 'svc-user',
        'clientId': 'client-id-0123',
        'host': 'db.example.invalid',
        'port': '5432',
    }
    secrets = ('apikey', 'clientSecret', 'keyFile')
    return credential_scrub.handed_forms(
        [fields[name] for name in secrets], credential_scrub.user_values(fields, secrets)
    )


def _service_account_key():
    """
    The worst realistic key: a service account's JSON key file, its private key a 28-line PEM.

    Built from placeholder text: no key-shaped value in the source for a secret scanner to flag.
    """
    kind = ' '.join(('PRIVATE', 'KEY'))
    body = '\n'.join(f'placeholder{n:02d}' + 'x' * 53 for n in range(26)) + '\nplaceholdertail=='
    pem = f'-----BEGIN {kind}-----\n{body}\n-----END {kind}-----\n'
    return json.dumps(
        {
            'type': 'service_account',
            'project_id': 'placeholder-project-123',
            'private_key_id': 'placeholder' + '0' * 29,
            'private_key': pem,
            'client_email': 'svc-account@placeholder-project-123.iam.gserviceaccount.com',
            'client_id': '123456789012345678901',
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token',
            'auth_provider_x509_cert_url': 'https://www.googleapis.com/oauth2/v1/certs',
            'client_x509_cert_url': 'https://www.googleapis.com/robot/v1/metadata/x509/svc-account',
            'universe_domain': 'googleapis.com',
        }
    )


def test_a_service_account_key_registers_a_bounded_number_of_forms(control):
    """
    The count the scan pays per line: the key, its non-URL members, its PEM's lines, each in every form.

    No Basic pair (a service account connection has no user-like plain field), and the four URL members are not
    held. About 40 values, each in the forms that differ for it (a body line of letters and digits has two, the
    key file and its PEM have each of them), deduplicated: a few hundred forms at most.
    """
    fields = {'serviceAccountKey': _service_account_key(), 'projectId': 'placeholder-project-123'}
    values = credential_scrub.handed_forms(
        [fields['serviceAccountKey']], credential_scrub.user_values(fields, ['serviceAccountKey'])
    )
    credential_scrub.register_values(control, values)

    held = credential_scrub.held_count(control)
    assert not any(value.startswith('https://') for value in values), 'URL members are public and not held'
    # The PEM's lines come twice (the key file's own escaped lines and its member's), once when held
    assert 25 <= len(set(values)) <= 45, len(set(values))
    assert held <= 300, held


def test_a_key_files_public_members_are_never_held_and_its_secret_ones_are(control):
    """
    Only the secret members of a key file are held (its private key): the account type, the project id, the key's id,
    the client's email and the domain read as written in every diagnostic of the control.
    """
    key_file = _service_account_key()
    credential_scrub.register_values(control, credential_scrub.handed_forms([key_file], []))
    key_id = json.loads(key_file)['private_key_id']
    diagnostic = (
        'POST https://bigquery.googleapis.com/v2: 403 caller is not a service_account user of placeholder-project-123 '
        f'(svc-account@placeholder-project-123.iam.gserviceaccount.com, key {key_id})'
    )

    assert credential_scrub.mask(diagnostic, [control]) == diagnostic
    body_line = json.loads(key_file)['private_key'].splitlines()[1]
    assert credential_scrub.mask(f'pem {body_line}', [control]) == 'pem ***'


#: Real key-file shapes, each with the member whose value is secret (built from parts: no key-shaped literal)
_P = 'placeholder-'
KEY_FILE_SHAPES = [
    (
        'aws credential process',
        {'AccessKeyId': 'AKIA' + 'X' * 16, 'SecretAccessKey': _P + 'aws-secret-1'},
        'aws-secret-1',
    ),
    ('aws session', {'AccessKeyId': 'ASIA' + 'X' * 16, 'SessionToken': _P + 'aws-session-1'}, 'aws-session-1'),
    (
        'aws snake case',
        {'aws_access_key_id': 'AKIA' + 'Y' * 16, 'aws_secret_access_key': _P + 'aws-snake-1'},
        'aws-snake-1',
    ),
    ('aws snake session', {'aws_session_token': _P + 'aws-snake-session'}, 'aws-snake-session'),
    ('auth token', {'auth_token': _P + 'auth-token-1', 'account': 'acme'}, 'auth-token-1'),
    ('secret key', {'access_key': _P + 'access-key-1', 'secret_key': _P + 'secret-key-1'}, 'secret-key-1'),
    ('passphrase', {'passphrase': _P + 'pass-phrase-1', 'user': 'svc'}, 'pass-phrase-1'),
    ('client key', {'client_key': _P + 'client-key-body-1', 'host': 'db.example.invalid'}, 'client-key-body-1'),
    (
        'oauth client',
        {'installed': {'client_id': '1234.apps.example', 'client_secret': _P + 'client-secret-1'}},
        'client-secret-1',
    ),
    ('authorized user', {'refresh_token': _P + 'refresh-1', 'type': 'authorized_user'}, 'refresh-1'),
]


@pytest.mark.parametrize(('name', 'document', 'secret'), KEY_FILE_SHAPES, ids=[shape[0] for shape in KEY_FILE_SHAPES])
def test_the_secret_member_of_each_real_key_file_shape_is_held(control, name, document, secret):
    credential_scrub.register_values(control, credential_scrub.handed_forms([json.dumps(document)], []))

    assert credential_scrub.mask(f'printed {_P}{secret}', [control]) == 'printed ***', name


def test_a_key_files_hostname_account_type_project_and_ids_read_as_written(control):
    """Names ending in id, uri or url, and URL values, are public whatever they sit under."""
    document = {
        'type': 'service_account',
        'project_id': 'placeholder-project-123',
        'client_id': '123456789012345678901',
        'aws_access_key_id': 'AKIA' + 'Z' * 16,
        'token_uri': 'https://oauth2.example.invalid/token',
        'host': 'db.example.invalid',
        'token': {'access_token': _P + 'tok-1', 'scope': 'https://www.example.invalid/auth/cloud-platform'},
    }
    credential_scrub.register_values(control, credential_scrub.handed_forms([json.dumps(document)], []))
    diagnostic = (
        'service_account of placeholder-project-123, client 123456789012345678901, key AKIA' + 'Z' * 16 + ' via '
        'https://oauth2.example.invalid/token on db.example.invalid, scope https://www.example.invalid/auth/cloud-platform'
    )

    assert credential_scrub.mask(diagnostic, [control]) == diagnostic
    assert credential_scrub.mask(f'bearer {_P}tok-1', [control]) == 'bearer ***'


@pytest.mark.parametrize(
    ('secret', 'trace_of'),
    [
        # JSON text in a tool's args: the value escaped once in the trace string, twice in the capped preview
        ('pa"ss\\word1', lambda pw: {'args': json.dumps({'password': pw}), 'blob': 'x' * 1_100_000}),
        # An exception's repr in a trace string
        ("it'sAsecret99", lambda pw: {'err': repr(('bad "x" ' + pw,)), 'blob': 'x' * 1_100_000}),
    ],
    ids=['json-args', 'exception-repr'],
)
def test_a_value_escaped_inside_a_trace_string_is_masked_in_the_capped_preview(control, secret, trace_of):
    """The capped preview serializes the trace, escaping every string once more: each form's escaped form is masked."""
    from ai.modules.task.task_engine import cap_trace_payload

    credential_scrub.register_values(control, [secret])
    body = {'trace': cap_trace_payload(trace_of(secret))}
    assert body['trace'].get('truncated'), 'the trace is over its cap, as the case needs'

    credential_scrub.mask_event('apaevt_trace', body, [control])

    preview = body['trace']['preview']
    core = secret[-6:]
    assert core not in preview, preview[:200]
    assert '***' in preview


# A ratio of two times, so both sides must run untraced: `full` takes it out of the quick suite, which runs under
# --cov of packages/ai/src/ai. There the masked side (credential_scrub.py, inside the measured source) pays the
# coverage tracer on every line and the plain side (a loop in this file, outside it) pays nothing: the ratio reads
# about 2.3 for code that measures 1.5 untraced, and 4.63 was read on a CI runner against the bound of 3.
# @pytest.mark.no_cover does not help: under xdist the tracer stays installed in the test (2.3 with it too).
# The tests marked `full` run with --no-cov (ai:test-full). No CI job runs them, for now: run that task by hand.
@pytest.mark.full
def test_masking_a_line_with_a_service_account_key_costs_a_bounded_ratio_of_a_plain_pass(control):
    """
    The worst realistic key, against the least any value scan does: one substring test per held form, same set.
    The 3x ratio allows the lock, the merge and noise. Trace lines are long: half the lines are 2 KB, so the searches
    themselves dominate both sides. The least of many short alternated passes (``_least``), which load cannot move.
    """
    fields = {'serviceAccountKey': _service_account_key()}
    credential_scrub.register_values(control, credential_scrub.handed_forms([fields['serviceAccountKey']], []))
    forms = list(credential_scrub._held[control].ordered)
    lines = [f'trace {n}: ' + 'node output, nothing secret here ' * 64 for n in range(25)]
    lines += [f'2026-12-09 01:00:{n:02d} INFO node wrote line {n}, nothing secret' for n in range(25)]

    def plain(line):
        for form in forms:
            if form in line:
                pass

    def masked(line):
        credential_scrub.mask(line, [control])

    plain_time, masked_time = _least((plain, lines), (masked, lines))
    assert masked_time < 3 * plain_time, (len(forms), plain_time, masked_time)


def _least(*cases, rounds=101):
    """
    The least wall time of one pass over each ``(run, lines)`` case, over ``rounds`` passes alternated on this worker.

    Load only ever adds time to a pass (another process takes the core, the cache comes back cold), never takes it
    away, so the least of many short passes is the one load did not touch, on each side alike, and the ratio of the
    two is the code's own. A pass is a fraction of a millisecond to a few milliseconds, well inside a scheduler's
    slice, so many of them run untouched even beside a heavy run; one wall-clock pair, or a median of three long
    chunks, is moved by whatever ran beside it.
    """
    for run, lines in cases:
        _pass_time(run, lines)
    least = [float('inf')] * len(cases)
    for _ in range(rounds):
        for index, (run, lines) in enumerate(cases):
            least[index] = min(least[index], _pass_time(run, lines))
    return least


def _pass_time(run, lines):
    """The wall time of one pass of ``run`` over ``lines`` (a high-resolution clock: a pass is short)."""
    started = perf_counter()
    for line in lines:
        run(line)
    return perf_counter() - started


def _measure(run, lines, repetitions):
    started = thread_time()
    for _ in range(repetitions):
        for line in lines:
            run(line)
    return thread_time() - started


def _medians(*cases):
    """
    The median thread time of each ``(run, lines)`` case, alternated on this worker with the same repetitions.

    Thread CPU time excludes scheduling delays from other workers; enough repetitions to span several Windows
    CPU-clock ticks (which can be 15.6 ms), the same count for every case.
    """
    for run, lines in cases:
        _measure(run, lines, 1)
    repetitions = 1
    while _measure(*cases[0], repetitions) < 0.125:
        repetitions *= 2
    samples = [[] for _ in cases]
    for _ in range(3):
        for index, (run, lines) in enumerate(cases):
            samples[index].append(_measure(run, lines, repetitions))
    return [median(sample) for sample in samples]


def test_masking_a_line_costs_a_bounded_ratio_of_a_plain_pass_over_the_same_forms(control, monkeypatch):
    """
    The scan runs on every text line a node writes, so its cost is bounded against the least any value scan does:
    one substring test per held form. Most lines quote nothing; one in ten here quotes a value.

    The cost is counted in bytecode instructions (``instructions_run``), which load does not change: the scan runs
    about 1.1x the plain pass (2.6x where RE2 is missing), and one that escapes the forms into a pattern for each
    line 2.2x or more. Building the matcher is C code, which that count does not see, so a build per line is caught
    by counting the builds.
    """
    credential_scrub.register_values(control, _connection_forms())
    forms = list(credential_scrub._held[control].ordered)
    # Three secrets in every form the scan holds, and the key file's secret member in its own: 46 today
    assert len(forms) > 30, 'a realistic connection holds dozens of forms'
    lines = [f'2026-12-08 12:00:{n:02d} INFO node wrote line {n} of its output, nothing secret here' for n in range(90)]
    lines += [f'error: the API refused placeholder-api-key-0123456789 at step {n}' for n in range(10)]

    def plain():
        for line in lines:
            for form in forms:
                if form in line:
                    pass

    def masked():
        for line in lines:
            credential_scrub.mask(line, [control])

    build = Mock(wraps=credential_scrub._compile_matcher)
    monkeypatch.setattr(credential_scrub, '_compile_matcher', build)
    masked()
    plain_work, masked_work = instructions_run(plain), instructions_run(masked)
    assert build.call_count == 1, f'the matcher was built {build.call_count} times'
    bound = 3 if credential_scrub._re2 is None else 1.5
    assert masked_work < bound * plain_work, (plain_work, masked_work)


@pytest.mark.full
def test_masking_grows_linearly_with_the_line(control):
    """Four times the line must not approach quadratic (16x) growth; 8x allows normal noise."""
    credential_scrub.register_values(control, _connection_forms())
    short = ['node output, nothing secret here ' * 8 for _ in range(50)]
    long = ['node output, nothing secret here ' * 32 for _ in range(50)]

    def masked(line):
        credential_scrub.mask(line, [control])

    small, large = _medians((masked, short), (masked, long))
    assert large < 8 * small, (small, large)


@pytest.mark.full
def test_a_control_that_holds_nothing_costs_less_than_reading_the_line(control):
    """
    A run with no credential (most runs) pays one quick check per text event, nothing per form: less than the
    plain pass the server already makes over every engine line, parsing it as a JSON frame. 2x allows noise.
    """
    frames = [
        json.dumps({'event': 'output', 'body': {'output': f'node output line {n}, nothing secret'}}) for n in range(200)
    ]

    def parse(frame):
        json.loads(frame)

    def masked(frame):
        credential_scrub.mask_event('output', {'output': frame}, [control])

    parse_time, masked_time = _medians((parse, frames), (masked, frames))
    assert masked_time < 2 * parse_time, (parse_time, masked_time)


def test_a_held_value_used_as_a_key_is_masked_in_an_answer_and_an_event_member(control):
    """Failing first: mappings' keys were left as they were, so a held value used as a key reached the client."""
    credential_scrub.register_values(control, ['sk-held-key-0123456789'])

    forms = credential_scrub.held_forms([control])
    served = credential_scrub.mask_answer({'sk-held-key-0123456789': 'ok', 'plain': 'kept'}, forms)
    member = credential_scrub.mask_strings({'nested': {'sk-held-key-0123456789': 1}}, [control])

    assert served == {'***': 'ok', 'plain': 'kept'}
    assert member == {'nested': {'***': 1}}


def test_a_json_text_answer_after_leading_whitespace_is_masked_as_json(control):
    """Failing first: JSON text after a leading space was masked as plain text, leaving an escape json cannot read."""
    credential_scrub.register_values(control, ['n12345678'])
    # JSON text holding the escape \n just before the held value's spelling, opened after a space
    answer = {'x': ' {"x":"\\n12345678"}', 'k': ' {"k":"n12345678"}'}

    served = credential_scrub.mask_answer(answer, credential_scrub.held_forms([control]))

    # Still JSON once masked: plain-text masking would leave the escape \*** behind, which json cannot read
    assert isinstance(json.loads(served['x']), dict)
    # And the held value itself, as a member's value, reads *** in it
    assert json.loads(served['k'])['k'] == '***'


def test_a_held_value_that_is_itself_json_is_never_written_back(control):
    """
    Failing first: a held value that is JSON text, masked whole, no longer parsed, and the fallback wrote the
    parsed text back with nothing of it masked.
    """
    held = '{"v": "tok-0123456789abcdef"}'
    credential_scrub.register_values(control, [held])

    forms = credential_scrub.held_forms([control])
    served = credential_scrub.mask_answer({'whole': held, 'nested': '{"cred": ' + held + '}'}, forms)

    assert 'tok-0123456789abcdef' not in json.dumps(served)


def test_an_answer_is_masked_with_the_forms_read_when_it_was_checked(control):
    """
    Failing first: the answer was masked with the control's forms read a second time, off the loop; a release in
    between (the control ending) left that read empty, and the answer went out as it was.
    """
    credential_scrub.register_values(control, ['sk-held-key-0123456789'])
    forms = credential_scrub.held_forms([control])
    # The control ends before the masking thread runs: nothing pins it, so its values go
    credential_scrub.release_control(control)

    assert credential_scrub.mask_answer({'x': 'sk-held-key-0123456789'}, forms) == {'x': '***'}


def test_lines_of_and_handed_forms_mask_full_pem_bundles_and_rsa_8192_keys(control):
    """Multi-cert PEM bundles and RSA-8192 keys keep every key body line masked past 52 lines."""
    # 1. Cert + cert + private key PEM bundle where certificates alone exceed 52 lines
    cert1 = [
        '-----BEGIN CERTIFICATE-----',
        *[f'CERT1BODY{i:04d}' + ('A' * 51) for i in range(30)],
        '-----END CERTIFICATE-----',
    ]
    cert2 = [
        '-----BEGIN CERTIFICATE-----',
        *[f'CERT2BODY{i:04d}' + ('B' * 51) for i in range(30)],
        '-----END CERTIFICATE-----',
    ]
    key_body = [f'PRIVKEYLN{i:04d}' + ('K' * 51) for i in range(50)]
    priv_begin = '-----BEGIN ' + 'PRIVATE KEY-----'
    priv_end = '-----END ' + 'PRIVATE KEY-----'
    rsa_begin = '-----BEGIN ' + 'RSA PRIVATE KEY-----'
    rsa_end = '-----END ' + 'RSA PRIVATE KEY-----'
    priv_key = [priv_begin, *key_body, priv_end]
    pem_bundle = '\n'.join(cert1 + cert2 + priv_key)

    bundle_values = credential_scrub.handed_forms([pem_bundle], [])
    credential_scrub.register_values(control, bundle_values)
    for line in key_body:
        assert line in bundle_values
        assert credential_scrub.mask(f'stderr: {line}', [control]) == 'stderr: ***'

    # 2. Standalone RSA-8192-length private key (99 body lines): every body line is masked
    rsa_body = [f'RSA8192LN{i:04d}' + ('R' * 51) for i in range(99)]
    rsa_pem = '\n'.join([rsa_begin, *rsa_body, rsa_end])
    rsa_values = credential_scrub.handed_forms([rsa_pem], [])
    credential_scrub.register_values(control, rsa_values)
    for line in rsa_body:
        assert line in rsa_values
        assert credential_scrub.mask(f'stderr: {line}', [control]) == 'stderr: ***'

    # 3. Duplicate lines are deduplicated and JSON secret members keep all lines masked
    padded = '\n'.join(['duplicate-line-0123456789'] * 100 + [f'unique-line-{i:04d}-xyz' for i in range(80)])
    deduped = credential_scrub.lines_of(padded)
    assert len(deduped) == 81
    assert deduped[0] == 'duplicate-line-0123456789'
    assert deduped[-1] == 'unique-line-0079-xyz'

    pretty = json.dumps(
        {
            **{f'meta_{i:03d}': f'public-metadata-value-{i:03d}' for i in range(65)},
            'private_key': '\n'.join(f'm04-line-{i:04d}-abcdef' for i in range(80)),
        },
        indent=2,
    )
    pretty_values = credential_scrub.handed_forms([pretty], [])
    assert 'm04-line-0052-abcdef' in pretty_values
    assert 'm04-line-0079-abcdef' in pretty_values


def test_register_values_keeps_longest_first_order_without_quadratic_insertion(control):
    """Batching thousands of forms into register_values keeps longest-first order without O(M^2) insort."""
    batch1 = [f'token-a-{i:04d}-' + ('x' * (i % 40)) for i in range(500)]
    batch2 = [f'token-b-{i:04d}-' + ('y' * (i % 40)) for i in range(500)]
    credential_scrub.register_values(control, batch1)
    credential_scrub.register_values(control, batch2)
    ordered = credential_scrub._held[control].ordered
    assert [len(form) for form in ordered] == sorted((len(form) for form in ordered), reverse=True)
    assert credential_scrub.held_count(control) == len(ordered)


def test_matcher_handles_shared_prefixes_shards_metachars_and_surrogate_fallback(control, monkeypatch):
    """Per-control RE2 matcher handles >24-char shared prefixes, sharding, metachars, NUL, and lone-surrogate fallback."""
    monkeypatch.setattr(credential_scrub, '_MATCHER_SHARD', 4)
    shared = 'shared-prefix-0123456789-abcdefgh-'
    secrets = [
        shared + 'tail-one',
        shared + 'tail-two',
        'regex.*+?[a](b)|c^$\\0123',
        'nul\x00secret-01234567',
        'café-äöü-token-01234567',
    ]
    credential_scrub.register_values(control, secrets)

    forms = credential_scrub.held_forms([control])
    if credential_scrub._re2 is not None:
        assert isinstance(forms, credential_scrub._Forms) and forms._matchers is not None
        assert len(forms._matchers[0]._shards) > 1

    # Shared prefix false positive (prefix present, neither tail present) leaves text untouched
    assert credential_scrub.mask(f'seen {shared}other-tail', [control]) == f'seen {shared}other-tail'
    # Each secret masked accurately
    for secret in secrets:
        assert credential_scrub.mask(f'pre {secret} post', [control]) == 'pre *** post'
    # Lone surrogate in text falls back cleanly to Python substring scan and still masks
    assert credential_scrub.mask(f'bad \ud800 {shared}tail-two ok', [control]) == 'bad \ud800 *** ok'

    # Registering a new secret invalidates the cached matcher so the new secret is masked immediately
    credential_scrub.register_values(control, ['brand-new-secret-999999'])
    assert credential_scrub.mask('got brand-new-secret-999999', [control]) == 'got ***'


def test_matcher_falls_back_cleanly_when_re2_is_unavailable(control, monkeypatch):
    """When RE2 is unavailable, held_spans falls back to the plain substring scan with identical results."""
    monkeypatch.setattr(credential_scrub, '_re2', None)
    credential_scrub.register_values(control, [SECRET])
    assert credential_scrub.mask(f'err: {SECRET}!', [control]) == 'err: ***!'


def test_matcher_multi_control_and_eviction(control, monkeypatch):
    """Multi-control snapshots honor each control's min_len and evictions invalidate the cached matcher."""
    other = 'control-' + uuid.uuid4().hex
    monkeypatch.setattr(credential_scrub, 'MAX_GROUPS_PER_CONTROL', 2)
    try:
        credential_scrub.register_values(control, ['short-01'])
        credential_scrub.register_values(other, ['much-longer-secret-0123456789'])
        assert credential_scrub.mask('short-01', [control, other]) == '***'
        assert credential_scrub.mask('much-longer-secret-0123456789', [control, other]) == '***'

        # Evicting the first group invalidates control's matcher so evicted values are no longer masked
        credential_scrub.register_values(control, ['second-02'])
        credential_scrub.register_values(control, ['third-003'])
        assert credential_scrub.mask('short-01 and third-003', [control]) == 'short-01 and ***'
    finally:
        credential_scrub.release_control(other)


def test_snapshot_deduplicates_shared_controls_and_clears_merged_cache_on_drop():
    """Shared-engine controls holding identical or overlapping keys produce deduplicated forms and drop cleanly."""
    controls = [f'control-shared-{i}-{uuid.uuid4().hex}' for i in range(50)]
    extra = f'control-extra-{uuid.uuid4().hex}'
    try:
        shared_secrets = [f'shared-rot-{r:02d}-secret-012345' for r in range(20)]
        for key in controls:
            for secret in shared_secrets:
                credential_scrub.register_values(key, [secret])

        one_forms = credential_scrub.held_forms([controls[0]])
        fifty_forms = credential_scrub.held_forms(controls)
        assert len(fifty_forms) == len(one_forms)
        assert len(fifty_forms) == len(set(fifty_forms))

        # Partially overlapping controls also deduplicate and cache cleanly
        credential_scrub.register_values(extra, [shared_secrets[0], 'extra-only-secret-987654'])
        merged = credential_scrub.held_forms([*controls, extra])
        assert len(merged) == len(set(merged))
        assert [len(f) for f in merged] == sorted((len(f) for f in merged), reverse=True)
        assert (
            credential_scrub.mask(f'{shared_secrets[-1]} and extra-only-secret-987654', [*controls, extra])
            == '*** and ***'
        )
        assert len(credential_scrub._merged_cache) == 1
        # Order-independent cache hit and caller mutation isolation
        reordered = credential_scrub.held_forms([extra, *controls])
        assert len(credential_scrub._merged_cache) == 1
        reordered.clear()
        assert credential_scrub.mask('extra-only-secret-987654', [*controls, extra]) == '***'

        # Dropping a control clears _merged_cache so no dropped secret lingers
        credential_scrub.release_control(extra)
        assert not credential_scrub._merged_cache
        assert credential_scrub.mask('extra-only-secret-987654', [*controls, extra]) == 'extra-only-secret-987654'
    finally:
        for key in controls:
            credential_scrub.release_control(key)
        credential_scrub.release_control(extra)


def test_holds_any_matches_held_forms_truthiness(control):
    """holds_any() is a lock-free truthiness check covering single string, iterable, and OPERATOR_KEY."""
    assert not credential_scrub.holds_any(control)
    assert not credential_scrub.holds_any([control])
    credential_scrub.register_values(control, [SECRET])
    assert credential_scrub.holds_any(control)
    assert credential_scrub.holds_any([control])
    credential_scrub.release_control(control)
    assert not credential_scrub.holds_any([control])


def test_mask_answer_does_not_parse_json_when_no_held_form_matches(control, monkeypatch):
    """Strings starting with '{'/'[' never call json.loads() unless a held form collides with a JSON escape."""
    held = 'held-value-' + 'x' * 12
    credential_scrub.register_values(control, [held])
    forms = credential_scrub.held_forms([control])
    loads_calls = 0
    real_loads = json.loads

    def counting_loads(*args, **kwargs):
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(credential_scrub.json, 'loads', counting_loads)

    payload = {'arr': '[1,2,3]', 'obj': '  {"a": "plain"}', 'hit': f'{{"key": "{held}"}}'}
    served = credential_scrub.mask_answer(payload, forms)
    assert served == {'arr': '[1,2,3]', 'obj': '  {"a": "plain"}', 'hit': '{"key": "***"}'}
    assert loads_calls == 0

    # Even backslash run precedes a literal backslash, not an escape, so no json.loads is needed
    credential_scrub.register_values(control, ['n12345678'])
    forms = credential_scrub.held_forms([control])
    even_served = credential_scrub.mask_answer({'even': '{"a": "\\\\n12345678"}'}, forms)
    assert even_served == {'even': '{"a": "\\\\***"}'}
    assert loads_calls == 0

    # Invalid JSON with an escape-adjacent match falls back cleanly to plain masked text without raising
    assert credential_scrub.mask_answer({'bad': '{not valid "\\n12345678"'}, forms) == {'bad': '{not valid "\\***"'}


def test_mask_strings_handles_deep_nesting_without_recursion_error(control):
    """R14-C11-03-b2: deep dicts and lists (>1000 levels) mask iteratively."""
    secret = 'fake-deep-test-' + '0' * 12
    credential_scrub.register_values(control, [secret])

    depth = 1200
    node = f'key={secret}'
    for _ in range(depth):
        node = {'a': node}
    masked = credential_scrub.mask_strings(node, [control])
    cur = masked
    for _ in range(depth):
        cur = cur['a']
    assert cur == 'key=***'

    list_node = f'item={secret}'
    for _ in range(depth):
        list_node = [list_node]
    masked_list = credential_scrub.mask_strings(list_node, [control])
    cur_list = masked_list
    for _ in range(depth):
        cur_list = cur_list[0]
    assert cur_list == 'item=***'

    forms = credential_scrub.held_forms([control])
    ans_node = json.dumps({'secret': secret})
    for _ in range(depth):
        ans_node = {'a': ans_node}
    masked_ans = credential_scrub.mask_answer(ans_node, forms)
    cur_ans = masked_ans
    for _ in range(depth):
        cur_ans = cur_ans['a']
    assert json.loads(cur_ans)['secret'] == '***'


def test_mask_strings_and_mask_answer_handle_cyclic_containers_safely(control):
    """Cyclic containers fail safely (withhold/raise) instead of allocating without bound."""
    secret = 'fake-cycle-test-' + '0' * 12
    credential_scrub.register_values(control, [secret])

    cyclic_list: list = [f'leak={secret}']
    cyclic_list.append(cyclic_list)
    assert credential_scrub.mask_strings(cyclic_list, [control]) == credential_scrub.WITHHELD

    cyclic_dict: dict = {'k': f'leak={secret}'}
    cyclic_dict['self'] = cyclic_dict
    forms = credential_scrub.held_forms([control])
    with pytest.raises(credential_scrub.MaskingFailed):
        credential_scrub.mask_answer(cyclic_dict, forms)

    # Shared non-cyclic DAG references are still walked and masked cleanly in every branch
    shared = {'token': f'leak={secret}'}
    dag = {'first': shared, 'second': shared}
    assert credential_scrub.mask_strings(dag, [control]) == {
        'first': {'token': 'leak=***'},
        'second': {'token': 'leak=***'},
    }
