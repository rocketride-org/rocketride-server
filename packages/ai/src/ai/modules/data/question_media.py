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

"""A question as it arrives on the questions lane, its inline media stored in the caller's ``.tmp``.

Every Question a client sends reaches the pipeline through one place: the
questions lane of ``DataConn._write_sync``, whichever way it came (an open,
its writes and a close; a streamed write put together; a one-frame request;
the HTTP door's loopback client). ``question_of`` is what that place builds
the Question with.

A question never carries inline media onward: its content
becomes context and history, is sent again on every round and is logged and
traced. So a media item whose value holds base64 ``data``, in the question's
``items`` or in a history entry, is decoded here, written to the caller's
``.tmp`` through the files door, and its value replaced by
``{mimeType, path}`` before any node sees the question. A media value's
``file`` is the client's own field and never honoured here.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any, Iterator, List, Optional, Tuple

from rocketlib import debug
from rocketlib.doors import FILES_TMP, DoorError, NodeFiles
from rocketride.mixins.chat import MEDIA_ITEM_TYPES, tmp_file_name

from ai.common.media.parts import INLINE_MAX_BYTES
from ai.common.schema import MediaValue, Question, is_media_item

#: The code a refused question carries over DAP (``TaskError.INVALID_ARGUMENT``): the caller's to fix, not to retry.
QUESTION_REFUSED_CODE = 'TASK_INVALID_ARGUMENT'

#: The most inline media items one question may carry, its history's included: each becomes a file of its own in the
#: caller's ``.tmp``.
INLINE_MAX_ITEMS = 32


class QuestionRefused(ValueError):
    """
    A question the server refuses before any node sees it: inline media that is not base64, too large, or has no type.

    The DAP error response carries ``code`` (the DAP base copies a string
    ``code`` onto the packet), so a caller classifies it without reading the prose.
    """

    code = QUESTION_REFUSED_CODE


def _media_items(question: Question) -> Iterator[Tuple[str, Any]]:
    """
    Every media item of a question, with where it is: its own items, then each history entry's, in order.

    Args:
        question: The question as parsed.

    Yields:
        ``(where, item)``: ``items[0]``, ``history[1].content[2]``, and the item model.
    """
    for index, item in enumerate(question.items or []):
        if is_media_item(item):
            yield f'items[{index}]', item
    for entry_index, entry in enumerate(question.history or []):
        if isinstance(entry.content, str):
            continue
        for index, item in enumerate(entry.content):
            if is_media_item(item):
                yield f'history[{entry_index}].content[{index}]', item


def _raw_media_values(raw: Any) -> Iterator[Tuple[str, str, Any]]:
    """
    Every media value of a question's wire form, with where it is and its item type.

    Read only to word a refusal when the question does not parse.

    Args:
        raw: The question's JSON, as ``json.loads`` gives it.

    Yields:
        ``(where, type, value)`` for each item of a media type, whatever its value is.
    """
    if not isinstance(raw, dict):
        return
    lists: List[Tuple[str, Any]] = [('items', raw.get('items'))]
    history = raw.get('history')
    if isinstance(history, list):
        lists += [
            (f'history[{h}].content', entry.get('content'))
            for h, entry in enumerate(history)
            if isinstance(entry, dict)
        ]
    for prefix, items in lists:
        if not isinstance(items, list):
            continue
        for index, item in enumerate(items):
            if isinstance(item, dict) and item.get('type') in MEDIA_ITEM_TYPES:
                yield f'{prefix}[{index}]', item['type'], item.get('value')


def _parse_refusal(text: Optional[str], error: Exception) -> ValueError:
    """
    What a question that does not parse is refused with.

    An inline media value without a ``mimeType`` is named in plain words; any
    other failure is the parser's own.

    Args:
        text: The question's text, or None when it was not UTF-8.
        error: What the parser raised.

    Returns:
        The refusal to raise.
    """
    try:
        raw = json.loads(text) if text is not None else None
    except ValueError:
        raw = None
    for where, kind, value in _raw_media_values(raw):
        if isinstance(value, dict) and 'data' in value:
            mime_type = value.get('mimeType')
            if not isinstance(mime_type, str) or not mime_type.strip():
                return QuestionRefused(
                    f'{where}: an inline {kind} item needs its mimeType (image/png, audio/mpeg, ...)'
                )
    return ValueError(str(error))


def _decoded(where: str, kind: str, data: str) -> bytes:
    """
    The bytes of one inline media value: base64, or a ``data:`` URL holding base64, as the SDKs take it.

    Args:
        where: Where the item is, for the refusal.
        kind: Its type, for the refusal.
        data: Its ``data``.

    Returns:
        The bytes, at most ``INLINE_MAX_BYTES``.

    Raises:
        QuestionRefused: Not base64, empty, or larger than ``INLINE_MAX_BYTES``.
    """
    # Step 1: the base64 text, without a data: URL's header and without the whitespace a line-wrapped encoder adds
    comma = data.find(',') if data.startswith('data:') else -1
    text = re.sub(r'\s+', '', data[comma + 1 :] if comma >= 0 else data)
    limit = f'{INLINE_MAX_BYTES // (1024 * 1024)} MiB'

    # Step 2: too large by its length alone, before anything is decoded (4 characters carry 3 bytes)
    if len(text) // 4 * 3 > INLINE_MAX_BYTES + 2:
        raise QuestionRefused(f'{where}: an inline {kind} item may be at most {limit}; store it and send its path')

    # Step 3: the bytes, strictly: a character outside the alphabet or a bad padding is refused, not skipped
    try:
        content = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as e:
        raise QuestionRefused(f"{where}: the inline {kind} item's data is not base64 ({e})") from None
    if not content:
        raise QuestionRefused(f"{where}: the inline {kind} item's data holds no bytes")
    if len(content) > INLINE_MAX_BYTES:
        raise QuestionRefused(f'{where}: an inline {kind} item may be at most {limit}; store it and send its path')
    return content


def _tmp_door(caller: Any) -> NodeFiles:
    """
    The caller's ``.tmp`` door, through the binding the request runs in.

    Args:
        caller: The ``_caller`` the server stamped on the request.

    Returns:
        The files door on the caller's ``.tmp`` (client path ``.tmp/<name>``).

    Raises:
        QuestionRefused: The request names no binding or no user: there is no ``.tmp`` to store the media in.
    """
    binding = caller.get('correlationId') if isinstance(caller, dict) else None
    user_id = caller.get('userId') if isinstance(caller, dict) else None
    if not isinstance(binding, str) or not binding or not isinstance(user_id, str) or not user_id:
        raise QuestionRefused(
            "This question carries inline media, which is stored in the caller's .tmp before it runs, and this "
            'request names no user, so it has no .tmp: store the file first and send its path, or use a key '
            'that belongs to a user'
        )
    return NodeFiles(binding, folder=FILES_TMP)


def _remove(door: NodeFiles, names: List[str]) -> None:
    """Delete the files this question stored before it failed; best effort, a file left behind is only in ``.tmp``."""
    for name in names:
        try:
            door.delete(name)
        except Exception as e:  # noqa: BLE001 - the failure being raised is the one the caller needs
            debug(f'question media: could not remove .tmp/{name}, stored for a question that failed: {e}')


def question_of(data: bytes, caller: Any, files: Optional[NodeFiles] = None) -> Question:
    """
    The Question a questions-lane write carries, its inline media stored in the caller's ``.tmp`` and given by path.

    Nothing is stored unless every inline value is good: each is decoded and
    checked first. A store that fails partway removes what it had stored.

    Args:
        data: The write's bytes: the question's JSON in UTF-8.
        caller: The ``_caller`` the server stamped on the request (its ``correlationId`` and ``userId``).
        files: The ``.tmp`` door to store in; None for the caller's own (``_tmp_door``).

    Returns:
        The question, every media item's value a ``{mimeType, path}`` or whatever it was when it held no ``data``.

    Raises:
        QuestionRefused: Inline media without a mimeType, not base64, empty or larger than 16 MiB; more than
            ``INLINE_MAX_ITEMS`` inline items; a caller with no ``.tmp``; or a store that failed.
        ValueError: The question does not parse (the parser's own words).
    """
    # Step 1: the question, parsed
    text: Optional[str] = None
    try:
        text = data.decode('utf-8')
        question = Question.model_validate_json(text)
    except Exception as e:
        raise _parse_refusal(text, e) from None

    # Step 2: a local file is the client's to upload, never the server's to read
    inline = []
    for where, item in _media_items(question):
        item.value.file = None
        if item.value.data is not None:
            inline.append((where, item))
    if not inline:
        return question
    if len(inline) > INLINE_MAX_ITEMS:
        raise QuestionRefused(
            f'a question may carry at most {INLINE_MAX_ITEMS} inline media items, and this one carries '
            f'{len(inline)}: store the files and send their paths'
        )

    # Step 3: every inline value decoded and checked before anything is stored, so a bad one leaves nothing behind
    contents = [_decoded(where, item.type, item.value.data) for where, item in inline]

    # Step 4: each stored under a name of its own in .tmp's one layout, in order, and its value replaced by its path
    door = files if files is not None else _tmp_door(caller)
    stored: List[str] = []
    try:
        for (where, item), content in zip(inline, contents):
            mime_type = item.value.mimeType
            name = tmp_file_name(mime_type)
            # Named before the write: a commit that fails may still have stored the file, so it is removed too
            stored.append(name)
            door.write(name, content)
            item.value = MediaValue(mimeType=mime_type, path=f'{FILES_TMP}/{name}')
    except DoorError as e:
        _remove(door, stored)
        raise QuestionRefused(
            f"{where}: the inline {item.type} item could not be stored in the caller's .tmp: {e}"
        ) from None
    except BaseException:
        _remove(door, stored)
        raise
    return question
