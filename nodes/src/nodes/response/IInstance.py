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

from typing import Any, Dict, List, Optional
import math
import os
import base64
import hashlib

from rocketlib import IInstanceBase, IJson, warning
from rocketlib.doors import DoorError
from rocketride.mixins.chat import tmp_file_name
from ai.common.schema import Doc, Question, Answer
from ai.common.avi.descriptor import description_from_payload, nested_source
from ai.common.media import INLINE_MAX_BYTES, TMP_PREFIX, UNSTORED_MAX_BYTES
from ai.common.media.router import link_expiry, stored_copy
from rocketlib import AVI_ACTION, Entry

from .IValidator import TOKENS_RESULT_KEY, configured_keys, reserved_key_error

# The four disjoint billing counts report_llm_tokens writes (llm_adapter.py); `model`, `calls` and
# `breakdown` are left out, so one answer and several sum to the same shape.
_BILLING_COUNTS = ('input', 'output', 'cache_read', 'cache_creation')

# How long a by-reference link lives, in seconds, when the call's settings name no validity: the default of the
# Return Image, Audio and Video services' `linkValidity` (they offer 5 minutes, 15 minutes and 1 hour; an hour
# is the server's cap).
_LINK_DEFAULT = 300


def _link_seconds(value: Any) -> int:
    """The link validity a setting names, in seconds; none named is the default.

    The settings view holds ``linkValidity`` only where it is reachable: a Return Image, Audio or Video
    service returning by reference. There the view has already refused every value but the offered choices
    (``resolveConfig`` a saved one, ``ConfigView.overlay`` a call's), so no other value reaches this node. By
    value, and on a service that declares no validity, the setting is absent, and a stream switched to by
    reference at ``INLINE_MAX_BYTES`` takes the default.

    Args:
        value: ``settings.get('linkValidity')``: one of the offered choices, or None.

    Returns:
        The seconds, as an int (a saved choice may be written as a whole float, which the view accepts).
    """
    return _LINK_DEFAULT if value is None else int(value)


def _stored_name(description: Any) -> Optional[str]:
    """The file a stream's producer stored it in, when its BEGIN description says so in a form this node trusts.

    The media base (``ai.common.media``) names the stored copy in the lane's BEGIN as top-level ``path``,
    beside ``origin: "generated"`` and the stream's ``size``. A node that changes a stream describes its
    own output (``forward_enriched_image`` and the nodes built like it) with the input's description
    nested under ``source``, so a changed stream carries no top-level ``path``. All three are required:
    without a declared size the stream cannot be checked against the file at its END.

    Args:
        description: The stream's BEGIN description, as parsed.

    Returns:
        The path inside the caller's ``.tmp`` (``<id>.<ext>``), or None: no path, not one of the
        caller's own ``.tmp`` (a scope word, ``..``, a backslash, an empty segment), not generated, or no
        size.
    """
    if not isinstance(description, dict) or description.get('origin') != 'generated':
        return None
    size = description.get('size')
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        return None
    path = description.get('path')
    if not isinstance(path, str) or not path.startswith(TMP_PREFIX):
        return None
    name = path[len(TMP_PREFIX) :]
    if not name or '\\' in name or name[0] in '@=' or any(part in ('', '.', '..') for part in name.split('/')):
        return None
    return name


def _json_safe(value: Any) -> Any:
    """A value with every whole number the result object cannot hold replaced by None.

    The result object takes a whole number in the 64-bit ranges, or one outside them that a double holds exactly,
    and raises for any other, so a count such as ``10**400`` in an answer's own ``tokens``, or an id such as
    ``12345678901234567890123`` in a JSON item, would fail the write of that answer.

    Args:
        value: A value from an answer's dump.

    Returns:
        The same value, with such numbers (at any depth in dicts and lists) as None.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        try:
            return value if -(2**63) <= value < 2**64 or float(value) == value else None
        except OverflowError:
            return None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


# The largest whole number the result object takes: the engine stores one as a 32-bit int
# (IJson.cpp), and assigning a larger one raises. Measured: 2**31 - 1 is stored, 2**31 is refused.
_MAX_COUNT = 2**31 - 1


def _count(value: Any) -> int:
    """One billing count as a whole number; a value that is not a usable number counts as none.

    An answer written from outside is parsed without a check on its counts (``Answer.tokens`` is a
    dict of anything), and its text is in the result by the time the counts are summed: a count
    such as ``"unknown"`` or ``10**400`` must not fail the write after it.

    Args:
        value: The count as the answer carries it.

    Returns:
        The count, or 0 for None, a bool, a string, NaN, an infinity or a number beyond ``_MAX_COUNT``.
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, float):
        # Checked on a float only: math.isfinite() overflows on a whole number too large for one
        if not math.isfinite(value):
            return 0
        value = int(value)
    if not isinstance(value, int) or abs(value) > _MAX_COUNT:
        return 0
    return value


def _sum(total: Any, count: Any) -> int:
    """Two counts added, kept within what the result object holds however many answers are summed."""
    return max(-_MAX_COUNT, min(_MAX_COUNT, _count(total) + _count(count)))


class IInstance(IInstanceBase):
    text: str = ''

    def __init__(self, *args, **kwargs):
        """Start with no media buffered, no result keys read and no object described."""
        super().__init__(*args, **kwargs)
        # Per-lane buffers + descriptors; per-instance, not class-level mutables (shared).
        self._media_buffers = {}
        self._media_descriptors = {}
        # Per-lane open writes to .tmp of the streams returned by reference: {handle, name}
        self._media_writes = {}
        # Per-lane streams whose producer already stored them (see _stored_name, stored_copy):
        # {name, size, received, copy, digest}
        self._media_stored = {}
        # Lanes whose by-value stream stays by value past the limit: the caller's .tmp refused the switch
        self._media_inline = set()
        # What the object holds unstored over all such streams (at most UNSTORED_MAX_BYTES), and their result
        # entries as (result key, index in that key's array)
        self._unstored_total = 0
        self._unstored_entries = []
        # The lane the object was refused at for passing that bound: every later media WRITE or END is refused
        self._unstored_refused = None
        # This call's result keys (see beginInstance)
        self._lane_name = None
        self._lanes = {}
        # How a media stream is returned (see beginInstance): by value unless the call's settings say otherwise
        self._by_reference = False
        self._link_seconds = _LINK_DEFAULT
        # Whether the current object's own fields (its hash, metadata, name, path)
        # are in the result: its first flush writes them, a later one does not
        self._described = False

    def beginInstance(self):
        """
        Read this call's result keys from its settings; refuse a reserved one.

        ``laneName`` is a per-call parameter; the generic service's ``lanes``
        mapping is the control's. Both are read here, once per binding, with
        how the Return Image, Audio and Video services return a stream
        (``returnBy``, and ``linkValidity`` for by reference); the services
        that declare neither return by value.

        Raises:
            ValueError: A key the result object already uses.
        """
        settings = self.settings
        message = reserved_key_error(settings)
        if message:
            raise ValueError(message)
        self._lane_name, self._lanes = configured_keys(settings)
        self._by_reference = settings.get('returnBy') == 'reference'
        self._link_seconds = _link_seconds(settings.get('linkValidity'))

    def _getkey(self, type: str):
        # Allow the key to be overriden by
        #   connConfig: {
        #       laneName: "defdoc"
        #   }
        #   connConfig: {
        #       lanes: {
        #           laneId: "documents"
        #           laneName: "defdoc"
        #       }
        #   }

        # If we are using the new stye:
        if self._lane_name is not None:
            # Grab the key name
            key = self._lane_name
        elif self._lanes:
            # If we are using the old style, grab the key
            key = self._lanes.get(type, type)
        else:
            key = type

        # Add the type so we can track it result_types
        if 'result_types' not in self.instance.currentObject.response:
            self.instance.currentObject.response['result_types'] = {}
        self.instance.currentObject.response['result_types'][key] = type

        # Return the key
        return key

    def open(self, object: Entry):
        """
        Initialize the instance for a new object.

        Resets chunk and table IDs to start fresh for this object's processing.

        Args:
            object (Entry): The object to initialize processing for.
        """
        self.text = ''  # Reset the text buffer
        # Per-lane media buffers + descriptors; each lane's BEGIN (re)initializes its entry.
        self._media_buffers = {}
        self._media_descriptors = {}
        # A write the previous object left open (close discards it already) is never committed
        self._discard_media_writes()
        self._media_stored = {}
        self._media_inline = set()
        self._unstored_total = 0
        self._unstored_entries = []
        self._unstored_refused = None
        # The new object's own fields are not in the result yet
        self._described = False

    def close(self):
        """
        Discard every stream still being written to .tmp: it never ended, so it is never committed.

        Runs for every object after the flush pass, completed, failed or
        cancelled alike. A stream that received every byte it declared has
        already been ended by the base's settle (which runs before this body
        and commits it through the END handler); what is left open here is
        a stream cut off, a failed object's or a cancelled request's, and
        its partly written file is dropped, as a by-value stream's buffer is.
        A stream its producer stored and that never ended is forgotten: this
        node wrote nothing for it.
        """
        self._discard_media_writes()
        self._media_stored = {}

    def flush(self):
        """
        Write what arrived since the previous flush into the result object.

        The text gathered since the previous flush becomes one entry and the
        gathering starts again, so a flush with no new text writes no text.
        The object's own fields (its hash entry, metadata, name and path) are
        written by its first flush only. The result is output, so it is written
        here and never from close(): a cancelled request skips the flush pass,
        and its result is the cancellation.
        """
        # Step 1: the object's hash entry, on its first flush only
        first = not self._described
        self._described = True
        if (
            first
            and self.instance.currentObject.hasComponentId
            and self.IGlobal.config.node.provider == 'rocketride.response_hash'
        ):
            key = self._getkey('hash')
            if key not in self.instance.currentObject.response:
                self.instance.currentObject.response[key] = []
            self.instance.currentObject.response[key].append(self.instance.currentObject.componentId)

        # Step 2: the text since the previous flush, as one entry, and the gathering starts again
        if self.text:
            text, self.text = self.text, ''
            key = self._getkey('text')
            if key not in self.instance.currentObject.response:
                self.instance.currentObject.response[key] = []
            self.instance.currentObject.response[key].append(text)

        # Step 3: the object's metadata, name and path, on its first flush only
        if first:
            self._describe_object()

    def _describe_object(self) -> None:
        """Copy the current object's metadata (less tika's), name and folder into the result."""
        # Copy over the metadata info
        if self.instance.currentObject.hasMetadata:
            # Create the dict we will return
            metadata = {}

            # Copy over the keys
            for k, v in self.instance.currentObject.metadata.items():
                if 'tika' in k.lower():
                    continue
                metadata[k] = v

            # Set it
            self.instance.currentObject.response['metadata'] = metadata

        # Copy over the name
        if self.instance.currentObject.hasName:
            self.instance.currentObject.response['name'] = self.instance.currentObject.name

        # Copy over the path
        if self.instance.currentObject.hasPath:
            # Get the object path
            path = self.instance.currentObject.path

            # Strip the name
            directory = os.path.dirname(path)

            # Save it
            self.instance.currentObject.response['path'] = directory

    def writeText(self, text: str):
        # Save it out so we can write it into the text array
        self.text += text + '\n\n'

    def writeTable(self, table: str):
        # Get the key to write to (official lane name is "table")
        key = self._getkey('table')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        # Add the table
        self.instance.currentObject.response[key].append(table)

    def writeJson(self, data: IJson):
        # Get the key to write to (official lane name is "json")
        key = self._getkey('json')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        # Add the json
        self.instance.currentObject.response[key].append(IJson.toDict(data))

    def writeDocuments(self, documents: List[Doc]):
        # Get the key to write to
        key = self._getkey('documents')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        # Add the documents
        for document in documents:
            self.instance.currentObject.response[key].append(document.toDict())

    def writeQuestions(self, questions: Question):
        # Get the key to write to
        key = self._getkey('questions')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        # Add the documents
        self.instance.currentObject.response[key].append(questions.model_dump())

    def writeAnswers(self, answer: Answer):
        """
        Append one answer to the result, under the answers key: the whole Answer, in its items form.

        Every answer is written as its dump, ``{answer: [items], expectJson,
        tokens, stopReason?, error?}``, which ``Answer.fromEntry`` reads back
        (the items form). Several answers on one object are several
        entries under the one key, in the order they arrived, and the token
        counts of each are also summed under the result's ``tokens`` key.

        The one exception is an answer of the ``messages`` turn path, the one
        that carries ``message``: it is written as the turn entry,
        ``{message, stopReason?, error?, tokens?}``, and its counts stay inside
        it. A failed answer carries no ``message`` on either path, so a turn's
        failure is written in the items form like any other failure; it reads
        back to the same Answer.

        Args:
            answer: The answer to write.
        """
        # Get the key to write to
        key = self._getkey('answers')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        # A turn answer is written as the turn entry under the same key; Answer.fromEntry reads it back.
        if answer.message is not None:
            turn = answer.model_dump(include={'message', 'stopReason', 'error', 'tokens'})
            self.instance.currentObject.response[key].append({k: v for k, v in turn.items() if v is not None})
            return

        # Every other answer is its whole dump, in plain JSON values only (inline media is base64 text), so
        # the engine's conversion of the result takes it; a whole number the result cannot hold, a count or
        # one in a JSON item, does not fail it
        entry = _json_safe(answer.model_dump(mode='json'))
        self.instance.currentObject.response[key].append(entry)
        self._add_tokens(answer.tokens)

    def _add_tokens(self, tokens: Optional[Dict[str, Any]]) -> None:
        """Add one answer's token counts (an answer not of the turn path) to the result's TOKENS_RESULT_KEY.

        Summed, since one result object can hold several answers. Nothing is written when the
        answer has no counts (a cached or short-circuited answer, an LLM that reports none), so a
        reader that finds no key knows the counts are missing, not zero. A failed call's answer
        carries what the call billed (llm_base.py), and that is added too.

        Args:
            tokens: ``Answer.tokens``: ``{input, output, cache_read, cache_creation, model, ...}`` or None.
        """
        if not tokens:
            return
        response = self.instance.currentObject.response
        total = response.get(TOKENS_RESULT_KEY) or {}
        response[TOKENS_RESULT_KEY] = {k: _sum(total.get(k), tokens.get(k)) for k in _BILLING_COUNTS}

    def _write_media(self, lane: str, action: int, mimeType: str, data: bytes):
        """Shared handler for the image/audio/video stream lanes.

        All three multimedia lanes behave identically. By value (the default):
        accumulate the stream across BEGIN/WRITE/END and emit a single entry
        ``{mimeType, <lane>, metadata}`` where ``<lane>`` is the base64 payload
        (key ``'image'``/``'audio'``/``'video'``) and ``metadata`` is the stream
        descriptor parsed from that stream's own BEGIN payload (present only when
        one arrived). By reference: each chunk is written to the caller's ``.tmp``
        as it arrives, and the END emits ``{mimeType, path, url, urlExpires,
        metadata}`` (:meth:`_emit_media_reference`). A by-value stream that reaches
        ``INLINE_MAX_BYTES`` is switched to by reference at that chunk, so no more than
        the limit is ever held; when the caller's ``.tmp`` refuses the switch, it
        stays by value up to ``UNSTORED_MAX_BYTES``, past which the object fails. By reference, a stream whose BEGIN says
        its producer already stored it (:func:`_stored_name`), in a file the media
        base of this run stored (``stored_copy``, by the run's binding), is neither written
        again nor held, only counted: that file is returned, or the object fails
        when it is not this stream (:meth:`_emit_stored_reference`).

        State is per lane, which separates image from audio from video. Several streams on
        one lane within a single object — a producer fanning one scan out into several
        images — arrive already separated: ``IInstanceBase`` delivers each stream's END
        before the next BEGIN, so every one of them reaches :meth:`_emit_media` in turn.

        Args:
            lane (str): The media lane — ``'image'``, ``'audio'`` or ``'video'``.
            action (int): The AVI stream action (BEGIN/WRITE/END).
            mimeType (str): The media MIME type.
            data (bytes): The BEGIN descriptor payload, or a WRITE data chunk.

        Raises:
            RuntimeError: The object was refused for what it held with no ``.tmp``: a WRITE or END on any media
                lane is refused for the rest of the object, nothing of it held and no entry made.
        """
        if self._unstored_refused is not None and action in (AVI_ACTION.WRITE, AVI_ACTION.END):
            raise RuntimeError(self._unstored_refusal(self._unstored_refused))
        if action == AVI_ACTION.BEGIN:
            # A stream on this lane still being written was cut off (the base settles a complete one
            # before this BEGIN): its file is dropped, as its buffer would be
            self._discard_media_write(lane)
            self._media_stored.pop(lane, None)
            self._media_inline.discard(lane)
            # BEGIN carries the stream descriptor, not media bytes.
            self._media_buffers[lane] = bytearray()
            self._media_descriptors[lane] = description_from_payload(data)
            # By reference, a stream the media base of this run stored from the start is returned from that
            # file; a path any other producer names is not trusted, and the stream gets a file of its own
            name = _stored_name(self._media_descriptors[lane]) if self._by_reference else None
            copy = stored_copy(self.caller.correlationId, name) if name is not None else None
            if copy is not None:
                size = self._media_descriptors[lane]['size']
                self._media_stored[lane] = {
                    'name': name,
                    'size': size,
                    'received': 0,
                    'copy': copy,
                    'digest': hashlib.sha256(),
                }

        elif action == AVI_ACTION.WRITE:
            if lane in self._media_stored:
                # Counted and hashed for the check at END; nothing of it is held or written
                self._media_stored[lane]['received'] += len(data)
                self._media_stored[lane]['digest'].update(data)
            else:
                self._take_media_chunk(lane, mimeType, data)

        elif action == AVI_ACTION.END:
            # A stream its producer stored: that file, after checking it is this stream
            if lane in self._media_stored:
                self._emit_stored_reference(lane, mimeType)
                return
            # A stream written to .tmp is committed and returned by reference
            if lane in self._media_writes:
                self._emit_media_reference(lane, mimeType)
                return
            # An empty stream has nothing to return, and the file sink creates no file for
            # one either, so it produces no entry rather than a blank one.
            if not self._media_buffers.get(lane):
                return
            self._emit_media(lane, mimeType)

    def _take_media_chunk(self, lane: str, mimeType: str, data: bytes) -> None:
        """Keep one chunk of a stream: in its buffer while it is returned by value, else in its .tmp file.

        The file is opened at the first chunk that goes to it, so an empty stream makes no file. A by-value
        stream whose buffer and this chunk reach ``INLINE_MAX_BYTES`` opens its file here: the buffer is written
        first, then the chunk, and the buffer is released. When the caller's ``.tmp`` refuses that switch (a
        caller the files door cannot store for, such as one with no user identity), the stream stays by value
        past the limit, base64 like any by-value stream, and a warning says so, up to ``UNSTORED_MAX_BYTES``:
        a chunk past that releases what is held and fails the object.

        Args:
            lane (str): The media lane.
            mimeType (str): The media MIME type (names the file's extension).
            data (bytes): The chunk.

        Raises:
            RuntimeError: The stream stayed by value for want of a ``.tmp`` and passed ``UNSTORED_MAX_BYTES``.
        """
        # Step 1: a stream already going to its file keeps going there
        if lane in self._media_writes:
            if data:
                self._write_media_chunk(lane, data)
            return

        # Step 2: refused the switch: held, up to the ceiling
        if lane in self._media_inline:
            self._hold_unstored(lane, data)
            return

        # Step 3: by value and still under the limit: held
        buffer = self._media_buffers[lane]
        if not self._by_reference and len(buffer) + len(data) < INLINE_MAX_BYTES:
            buffer += data
            return

        # Step 4: by reference (nothing was held), or past the limit: nothing in this chunk is held
        if not data:
            return
        if self._by_reference:
            self._open_media_write(lane, mimeType)
            self._write_media_chunk(lane, data)
        elif not self._switch_to_reference(lane, mimeType, data):
            self._hold_unstored(lane, data)

    @staticmethod
    def _unstored_refusal(lane: str) -> str:
        """The sentence of an object refused for what it holds with no ``.tmp``: the object's total, at `lane`."""
        return (
            f"response: the object's media held with no .tmp passed {UNSTORED_MAX_BYTES} bytes at the {lane} "
            'stream, and the caller has no .tmp to store it in'
        )

    def _hold_unstored(self, lane: str, data: bytes) -> None:
        """Hold a chunk of a by-value stream the caller's ``.tmp`` refused to store, up to ``UNSTORED_MAX_BYTES``.

        The bound is the object's: what it holds unstored over all its streams (those already in its result
        included), so several streams under it cannot add up past it.

        Args:
            lane (str): The media lane, in ``_media_inline``.
            data (bytes): The chunk.

        Raises:
            RuntimeError: The object would pass ``UNSTORED_MAX_BYTES``: every stream it held unstored is released,
                the entries of its earlier such streams taken out of the result, and the refusal holds for the
                rest of the object (:meth:`_write_media` refuses every later media WRITE and END).
        """
        buffer = self._media_buffers[lane]
        if self._unstored_total + len(data) > UNSTORED_MAX_BYTES:
            for held in self._media_inline:
                self._media_buffers[held] = bytearray()
            # By index, highest first: the engine's result array (IJson) takes an entry out by its index only
            # (`del`, as a list does), and taking one out shifts the entries after it
            response = self.instance.currentObject.response
            for key, index in sorted(self._unstored_entries, key=lambda entry: entry[1], reverse=True):
                del response[key][index]
            self._unstored_entries = []
            self._unstored_refused = lane
            raise RuntimeError(self._unstored_refusal(lane))
        self._unstored_total += len(data)
        buffer += data

    def _switch_to_reference(self, lane: str, mimeType: str, data: bytes) -> bool:
        """Move a by-value stream that reached the limit to its .tmp file, with the chunk that reached it.

        The file is opened and its first bytes written inside the fallback: the held bytes, or this chunk when
        nothing is held (a first chunk that alone reaches the limit). A refusal by the files door
        (``DoorError``) at either step leaves the stream by value for the rest of it, with the held bytes
        untouched: a stream returned by value never fails for want of a ``.tmp``. Once a first write landed, the
        caller can store, so a later failure (the chunk after the held bytes, a cancel) is raised as it is.

        Args:
            lane (str): The media lane.
            mimeType (str): The stream's MIME type.
            data (bytes): The chunk that reached the limit.

        Returns:
            True when the stream now goes to its file (the held bytes and this chunk written, the buffer
            released), False when it stays by value (this chunk not written and not held).
        """
        buffer = self._media_buffers[lane]
        try:
            self._open_media_write(lane, mimeType)
            self._write_media_chunk(lane, buffer if buffer else data)
        except DoorError as e:
            # Nothing is open: a refused open opened nothing, and a refused write was discarded by
            # _write_media_chunk
            self._media_inline.add(lane)
            # What it held before the limit is held unstored from now on, and counts toward the object's bound
            self._unstored_total += len(buffer)
            warning(
                f'response: the {lane} stream reached {INLINE_MAX_BYTES} bytes and the caller has no .tmp to store it '
                f'in ({e}); it is returned by value (base64) instead'
            )
            return False
        self._media_buffers[lane] = bytearray()
        if buffer:
            self._write_media_chunk(lane, data)
        return True

    def _emit_stored_reference(self, lane: str, mimeType: str) -> None:
        """Return the file a stream's producer stored, after checking it is this stream.

        The file is this stream when every byte its description declared arrived, the file holds exactly
        that many (``stat``: present, a file, that size), and the stream's bytes are the ones the media base
        stored in it (their SHA-256 is the one it recorded, ``stored_copy``). Nothing of the stream was held
        or written, so when the check fails there is nothing else to return: the object fails, rather than
        return a file that is not the stream.

        Args:
            lane (str): The media lane, whose stream was counted.
            mimeType (str): The media MIME type.

        Raises:
            RuntimeError: The stored file is not this stream: the lengths differ, it is not there, this run
                cannot open it, or its bytes are not the stream's.
        """
        # Step 1: the stream and the file agree on their length
        stored = self._media_stored.pop(lane)
        received, path = stored['received'], TMP_PREFIX + stored['name']
        problem = None
        if received != stored['size']:
            problem = f'{received} bytes arrived of the {stored["size"]} its description declared'
        else:
            try:
                info = self.files.tmp.stat(stored['name'])
            except DoorError as e:
                info, problem = None, f'it cannot be opened from this run ({e})'
            if info is not None:
                if not info.get('exists') or info.get('type') not in ('file', 'both'):
                    problem = 'it is not there'
                elif info.get('size') != received:
                    problem = f'it holds {info.get("size")} bytes and the stream {received}'
                elif stored['copy'].digest != stored['digest'].hexdigest():
                    problem = 'its bytes are not the ones the media base stored'
        if problem is not None:
            raise RuntimeError(
                f'response: the {lane} stream names the stored file {path}, which is not this stream: {problem}'
            )

        # Step 2: it is this stream: that file, with a link of this node's validity, and no second copy
        self._append_reference(lane, mimeType, stored['name'])

    def _open_media_write(self, lane: str, mimeType: str) -> None:
        """Open the .tmp file one stream is written to, under a name no other stream has.

        The name is ``<random id><ext>`` directly inside ``.tmp``, so files never collide.

        Args:
            lane (str): The media lane.
            mimeType (str): The stream's MIME type.
        """
        name = tmp_file_name(mimeType)
        handle = self.files.tmp.open_write(name)
        self._media_writes[lane] = {'handle': handle, 'name': name}

    def _write_media_chunk(self, lane: str, data: bytes) -> None:
        """Append bytes to a stream's .tmp file; a write that fails drops the file and raises.

        A write refused partway (the request cancelled, the channel lost) leaves nothing behind: what was
        written is discarded, never committed, and the failure is raised as it was.

        Args:
            lane (str): The media lane, whose write is open.
            data (bytes): The bytes (the door splits them into its own frames).
        """
        try:
            self.files.tmp.write_chunk(self._media_writes[lane]['handle'], data)
        except BaseException:
            self._discard_media_write(lane)
            raise

    def _discard_media_write(self, lane: str) -> None:
        """Drop a stream's open .tmp write without committing it; best-effort, nothing when none is open.

        A discard that cannot reach the server is done by the binding's end, which discards an open
        write too.

        Args:
            lane (str): The media lane.
        """
        write = self._media_writes.pop(lane, None)
        if write is None:
            return
        try:
            self.files.tmp.discard_write(write['handle'])
        except Exception as e:
            warning(f'response: could not discard the unfinished {lane} stream {write["name"]}: {e}')

    def _discard_media_writes(self) -> None:
        """Drop every stream's open .tmp write (see :meth:`_discard_media_write`)."""
        for lane in list(self._media_writes):
            self._discard_media_write(lane)

    def _emit_media_reference(self, lane: str, mimeType: str) -> None:
        """Commit one stream's .tmp file and append it to the response by reference (:meth:`_append_reference`).

        Args:
            lane (str): The media lane, whose write is open.
            mimeType (str): The media MIME type.
        """
        # Commit the file; a commit that fails is dropped as well, and the commit's failure is raised
        write = self._media_writes[lane]
        try:
            self.files.tmp.close_write(write['handle'])
        except BaseException:
            self._discard_media_write(lane)
            raise
        del self._media_writes[lane]
        self._media_buffers[lane] = bytearray()
        self._append_reference(lane, mimeType, write['name'])

    def _append_reference(self, lane: str, mimeType: str, name: str) -> None:
        """Append a stored stream to the response by reference.

        The entry is the item model's media value form, ``{mimeType, path, url, urlExpires}``, plus
        ``metadata`` exactly as :meth:`_emit_media` adds it. ``path`` is the caller's own path for the file
        (``.tmp/<id><ext>``), which lasts (a caller holding a key limited to endpoints can name it by that path
        only within the same request); ``url`` is a GET link valid for the configured time, and
        ``urlExpires`` when it stops working (UTC). A link the store cannot give (a local store with no base
        URL) leaves both out, with a warning: the path alone still names the file and reads it, though that
        store mints no link from it either.

        Args:
            lane (str): The media lane.
            mimeType (str): The media MIME type.
            name (str): The file's path inside the caller's ``.tmp``.
        """
        # Step 1: the path, and a link that expires no earlier than it says (the time is taken before asking)
        door = self.files.tmp
        entry = {'mimeType': mimeType, 'path': TMP_PREFIX + name}
        expires = link_expiry(self._link_seconds)
        try:
            url = door.get_url(name, expires_in=self._link_seconds)
        except DoorError as e:
            url = ''
            warning(f'response: no link for {entry["path"]}, returned by its path only: {e}')
        if url:
            entry['url'] = url
            entry['urlExpires'] = expires

        # Step 2: the producer's description, as by value
        detail = nested_source(self._media_descriptors.get(lane))
        if detail:
            entry['metadata'] = detail

        key = self._getkey(lane)
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []
        self.instance.currentObject.response[key].append(entry)

    def _emit_media(self, lane: str, mimeType: str) -> None:
        """Append one completed stream to the response, labelled with its own descriptor.

        Args:
            lane (str): The media lane — ``'image'``, ``'audio'`` or ``'video'``.
            mimeType (str): The media MIME type.
        """
        key = self._getkey(lane)
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        payload = base64.b64encode(self._media_buffers.get(lane, bytearray())).decode('utf-8')
        self._media_buffers[lane] = bytearray()

        # WHAT THE PRODUCER SENT, as it sent it: this node does not curate a stream's
        # description, because there is no shape to curate it into. A caller sees the keys
        # that producer chose, and no `metadata` key at all for a stream that came with no
        # description. Nothing is filtered on the way out: no producer puts the object's
        # identity in a stream's description, and a filter here would be another fixed key
        # list - the guarantee lives on what producers send (test_embedded_media_join)
        entry = {'mimeType': mimeType, lane: payload}
        detail = nested_source(self._media_descriptors.get(lane))
        if detail:
            entry['metadata'] = detail
        self.instance.currentObject.response[key].append(entry)
        if lane in self._media_inline:
            # Its bytes stay held in the result: taken out again, by its index, if the object passes its bound
            self._unstored_entries.append((key, len(self.instance.currentObject.response[key]) - 1))

    def writeAudio(self, aviAction: int, mimeType: str, data: bytes):
        self._write_media('audio', aviAction, mimeType, data)

    def writeVideo(self, aviAction: int, mimeType: str, data: bytes):
        self._write_media('video', aviAction, mimeType, data)

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        self._write_media('image', action, mimeType, buffer)
