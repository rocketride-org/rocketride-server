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

"""
The text lane decodes a body in the charset its MIME type declares (``DataConn._write_text``).

A sender that opens a pipe as ``text/plain; charset=ISO-8859-1`` sends bytes in
that charset, and the text a node receives is those bytes decoded the same
way. A type that declares no charset is UTF-8, and so is a charset name Python
does not know at all. A codec Python knows that is no plain text charset fails
the first write, naming it, rather than being read as something else. The
charset is the type's own parameter, never text inside another's quoted value.
A multi-byte character cut by a chunk boundary arrives whole in any charset.
"""

import codecs
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from .test_data_conn import _make_conn


def _pipe(mime_type):
    """
    A text-lane pipe binding opened with ``mime_type``, nothing written yet.

    Args:
        mime_type: The MIME type the pipe was opened with (None: none sent).

    Returns:
        The binding, its engine pipe a MagicMock that records each writeText.
    """
    return SimpleNamespace(
        pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False, mime_type=mime_type
    )


@pytest.mark.parametrize(
    'mime_type, body, text',
    [
        ('text/plain; charset=ISO-8859-1', b'caf\xe9', 'café'),
        ('text/plain; charset="windows-1252"', b'\x93q\x94', '“q”'),
        ("text/plain; Charset='latin-1'", b'caf\xe9', 'café'),
        ('text/plain; charset=utf-8', 'café'.encode('utf-8'), 'café'),
        ('text/plain', 'café'.encode('utf-8'), 'café'),
        (None, 'café'.encode('utf-8'), 'café'),
    ],
)
def test_the_declared_charset_decodes_the_body(mime_type, body, text):
    """The body reaches the lane as the text it encodes in the declared charset, UTF-8 when none is declared."""
    conn = _make_conn()
    pipe = _pipe(mime_type)
    conn._write_text(pipe, body)
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with(text)


def test_an_undeclared_latin1_body_still_fails_as_utf8():
    """With no charset declared the body is UTF-8, so a Latin-1 byte is invalid and fails the write."""
    conn = _make_conn()
    with pytest.raises(UnicodeDecodeError):
        conn._write_text(_pipe('text/plain'), b'caf\xe9!')


@pytest.mark.parametrize('charset', ['no-such-charset', 'unknown-8bit', 'binary', 'x-user-defined'])
def test_a_charset_python_does_not_know_reads_the_body_as_utf8(charset):
    """Senders declare names no codec has (libmagic's ``unknown-8bit`` and ``binary``): the body is read as UTF-8."""
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')
    conn._write_text(pipe, 'café'.encode('utf-8'))
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with('café')


def test_a_body_in_an_unknown_charset_that_is_not_utf8_fails_as_utf8():
    """Read as UTF-8, a byte that is no UTF-8 still fails the write."""
    conn = _make_conn()
    with pytest.raises(UnicodeDecodeError):
        conn._write_text(_pipe('text/plain; charset=unknown-8bit'), b'caf\xe9!')


@pytest.mark.parametrize('charset', ['windows-874', 'Windows-874', 'windows_874'])
def test_windows_874_is_read_as_cp874(charset):
    """Python knows the Thai Windows code page as cp874 only: the name senders write decodes in it."""
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')
    conn._write_text(pipe, 'กข'.encode('cp874'))
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with('กข')


@pytest.mark.parametrize(
    'mime_type',
    [
        'text/plain; x="; charset=utf-16"; charset=latin-1',
        'text/plain; note="charset=utf-16"; charset=latin-1',
        "text/plain; charset*=us-ascii''latin-1",
    ],
)
def test_the_charset_is_the_types_own_parameter_never_text_inside_a_quoted_value(mime_type):
    """A quoted value may hold ``;`` and ``charset=``: only the real ``charset`` parameter declares the charset."""
    conn = _make_conn()
    pipe = _pipe(mime_type)
    conn._write_text(pipe, b'caf\xe9')
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with('café')


@pytest.mark.parametrize(
    'charset',
    [
        # Codecs that are not text encodings: they decompress or transform bytes (zlib with no bound on its output)
        'zlib',
        'zlib_codec',
        'bz2',
        'base64',
        'hex',
        'quopri',
        'uu',
        'rot13',
        # Text codecs that let ASCII bytes stand for any character, or that read no body at all
        'unicode_escape',
        'Unicode-Escape',
        'raw_unicode_escape',
        'utf-7',
        'UTF7',
        'idna',
        'punycode',
        'undefined',
    ],
)
def test_a_codec_that_is_not_a_plain_text_charset_fails_the_first_write_naming_it(charset):
    """A codec Python knows but that is no plain text charset is refused like an unknown one, before any byte is decoded."""
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')
    with pytest.raises(LookupError, match=charset):
        conn._write_text(pipe, b'x\\u0041+AEE-')
    assert pipe.text_decoder is None
    pipe.pipe.writeText.assert_not_called()


@pytest.mark.parametrize('charset', ['mbcs', 'oem'])
def test_a_host_code_page_is_refused_where_python_knows_it_and_is_utf8_elsewhere(charset):
    """
    ``mbcs`` and ``oem`` exist on Windows only: refused there, and read as UTF-8 like any unknown name elsewhere.

    Args:
        charset: The Windows code page codec's name.
    """
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')

    # Whether this host's Python has the codec decides which rule the name falls under
    try:
        codecs.lookup(charset)
        known = True
    except LookupError:
        known = False

    # A codec Python knows is refused before any byte is decoded
    if known:
        with pytest.raises(LookupError, match=charset):
            conn._write_text(pipe, b'plain')
        assert pipe.text_decoder is None
        pipe.pipe.writeText.assert_not_called()
        return

    # A name no codec answers to is read as UTF-8
    conn._write_text(pipe, b'plain')
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with('plain')


def test_a_compressed_body_declared_as_zlib_is_never_expanded():
    """``charset=zlib`` is refused: the body is never decompressed, so its size stays the bytes that arrived."""
    import zlib

    conn = _make_conn()
    pipe = _pipe('text/plain; charset=zlib')
    with pytest.raises(LookupError, match='zlib'):
        conn._write_text(pipe, zlib.compress(b'a' * 1_000_000))
    pipe.pipe.writeText.assert_not_called()


@pytest.mark.parametrize(
    'charset, body, text',
    [
        ('ascii', b'plain', 'plain'),
        ('utf-8-sig', b'\xef\xbb\xbfcaf\xc3\xa9', 'café'),
        ('UTF-16', 'café'.encode('utf-16'), 'café'),
        ('cp65001', 'café'.encode('utf-8'), 'café'),
        ('x-mac-japanese', '日'.encode('shift_jis'), '日'),
    ],
)
def test_every_plain_text_charset_is_still_decoded(charset, body, text):
    """Text charsets under any of their names, aliases included, still decode the body."""
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')
    conn._write_text(pipe, body)
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with(text)


@pytest.mark.parametrize(
    'charset, character',
    [
        ('utf-16-le', '\U0001f600'),  # a surrogate pair: four bytes
        ('shift_jis', '日'),  # two bytes
        ('utf-8', '日'),  # three bytes
    ],
)
def test_a_character_split_between_chunks_arrives_whole(charset, character):
    """A multi-byte character cut by a chunk boundary is decoded once both halves have arrived."""
    conn = _make_conn()
    pipe = _pipe(f'text/plain; charset={charset}')
    body = f'a{character}b'.encode(charset)

    # Cut one byte into the character, so neither chunk holds it whole
    cut = len('a'.encode(charset)) + 1
    conn._write_text(pipe, body[:cut])
    conn._write_text(pipe, body[cut:])
    conn._flush_text(pipe)
    pipe.pipe.writeText.assert_called_once_with(f'a{character}b')
