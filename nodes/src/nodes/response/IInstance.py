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

from rocketlib import IInstanceBase, IJson
from ai.common.schema import Doc, Question, Answer
from ai.common.avi.descriptor import description_from_payload, nested_source
from rocketlib import AVI_ACTION, Entry

from .IValidator import STOP_REASON_RESULT_KEY, TOKENS_RESULT_KEY, configured_keys, reserved_key_error

# The four disjoint billing counts report_llm_tokens writes (llm_adapter.py); `model`, `calls` and
# `breakdown` are left out, so one answer and several sum to the same shape.
_BILLING_COUNTS = ('input', 'output', 'cache_read', 'cache_creation')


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
        # This call's result keys (see beginInstance)
        self._lane_name = None
        self._lanes = {}
        # Whether the current object's own fields (its hash, metadata, name, path)
        # are in the result: its first flush writes them, a later one does not
        self._described = False

    def beginInstance(self):
        """
        Read this call's result keys from its settings; refuse a reserved one.

        ``laneName`` is a per-call parameter; the generic service's ``lanes``
        mapping is the control's. Both are read here, once per binding.

        Raises:
            ValueError: A key the result object already uses.
        """
        settings = self.settings
        message = reserved_key_error(settings)
        if message:
            raise ValueError(message)
        self._lane_name, self._lanes = configured_keys(settings)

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
        # The new object's own fields are not in the result yet
        self._described = False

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
        # Get the key to write to
        key = self._getkey('answers')

        # If it isn't there, create it
        if key not in self.instance.currentObject.response:
            self.instance.currentObject.response[key] = []

        self._add_stop_reason(answer.agentStopReason)

        # A turn, and a failed model call or agent run, is written as one object under the same key,
        # as a JSON answer already is; Answer.fromResult reads it back. It reads only these keys (and
        # `role`/`content` in a message, `code`/`message`/`reason` in an error) as a turn or failure.
        if answer.message is not None or answer.error is not None:
            turn = answer.model_dump(include={'message', 'stopReason', 'error', 'tokens'})
            self.instance.currentObject.response[key].append({k: v for k, v in turn.items() if v is not None})
            return

        # A text or JSON answer stays a plain entry: a chat front end keeps only strings. Its tokens go beside it.
        if answer.isJson():
            self.instance.currentObject.response[key].append(answer.getJson())
        else:
            self.instance.currentObject.response[key].append(answer.getText())
        self._add_tokens(answer.tokens)

    def _add_stop_reason(self, stop_reason: Optional[str]) -> None:
        """Record why an agent's run stopped under the result's STOP_REASON_RESULT_KEY.

        One result object can hold several answers: the first reason other than ``done`` is kept, so a
        best-effort or failed run is not hidden by a finished one. Nothing is written for an answer that
        carries no reason (a model's answer, or an agent that does not report one).

        Args:
            stop_reason: ``Answer.agentStopReason``: ``done``, ``max_waves``, ``empty_plan``, ``error``, or None.
        """
        if not stop_reason:
            return
        response = self.instance.currentObject.response
        if response.get(STOP_REASON_RESULT_KEY) in (None, 'done'):
            response[STOP_REASON_RESULT_KEY] = stop_reason

    def _add_tokens(self, tokens: Optional[Dict[str, Any]]) -> None:
        """Add one text or JSON answer's token counts to the result's TOKENS_RESULT_KEY.

        Summed, since one result object can hold several answers. Nothing is written when the
        answer has no counts (a cached or short-circuited answer, an LLM that reports none), so a
        reader that finds no key knows the counts are missing, not zero. A failed model call is an
        error entry, which carries what the failed call billed inside it (llm_base.py), as a turn does.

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

        All three multimedia lanes behave identically: accumulate the stream across
        BEGIN/WRITE/END and emit a single entry ``{mime_type, <lane>, metadata}`` where
        ``<lane>`` is the base64 payload (key ``'image'``/``'audio'``/``'video'``) and
        ``metadata`` is the stream descriptor parsed from that stream's own BEGIN payload
        (present only when one arrived).

        State is per lane, which separates image from audio from video. Several streams on
        one lane within a single object — a producer fanning one scan out into several
        images — arrive already separated: ``IInstanceBase`` delivers each stream's END
        before the next BEGIN, so every one of them reaches :meth:`_emit_media` in turn.

        Args:
            lane (str): The media lane — ``'image'``, ``'audio'`` or ``'video'``.
            action (int): The AVI stream action (BEGIN/WRITE/END).
            mimeType (str): The media MIME type.
            data (bytes): The BEGIN descriptor payload, or a WRITE data chunk.
        """
        if action == AVI_ACTION.BEGIN:
            # BEGIN carries the stream descriptor, not media bytes.
            self._media_buffers[lane] = bytearray()
            self._media_descriptors[lane] = description_from_payload(data)

        elif action == AVI_ACTION.WRITE:
            self._media_buffers[lane] += data

        elif action == AVI_ACTION.END:
            # An empty stream has nothing to return, and the file sink creates no file for
            # one either, so it produces no entry rather than a blank one.
            if not self._media_buffers.get(lane):
                return
            self._emit_media(lane, mimeType)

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
        entry = {'mime_type': mimeType, lane: payload}
        detail = nested_source(self._media_descriptors.get(lane))
        if detail:
            entry['metadata'] = detail
        self.instance.currentObject.response[key].append(entry)

    def writeAudio(self, aviAction: int, mimeType: str, data: bytes):
        self._write_media('audio', aviAction, mimeType, data)

    def writeVideo(self, aviAction: int, mimeType: str, data: bytes):
        self._write_media('video', aviAction, mimeType, data)

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        self._write_media('image', action, mimeType, buffer)
