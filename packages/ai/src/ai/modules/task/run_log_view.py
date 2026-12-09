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
What a served run-log record carries for the user reading it (F74, D62).

Controls whose runs share a continuum share one writer, and the stream
records each status once, as its first receiving control saw it: with that
control's measured usage (``advisoryUsage``) and, on a shared engine (the
record's additive ``shared`` stamp), that control's own counts and tokens. A
reader who is not that control's user (the record's stamped ``userId``) is
served the record without those figures: an absent figure is honest,
another user's shown as the reader's is not. A record with no stamped user
(a run with no caller), any other event, and a record written before the
``shared`` stamp (its counts and tokens stay as written) pass as they are.

Two read paths serve records: ``read`` (decoded events: ``reader_view``) and
``segment`` (a segment's stored JSONL, decoded by the client:
``reader_view_segment``). A segment's status lines are shallow deltas against
the previous status in the segment (the keyframe carries the base), so a
segment is filtered by decoding it from its start and re-encoding each status
line against what the client's decoder will hold, never line by line. A
segment that holds no other user's stamp is served as stored, byte for byte,
with nothing decoded. Who may read a log is decided elsewhere and is not
changed here.
"""

import json
import re
from typing import Any, Dict, List, Optional

from rocketride._log_codec import DELTA_KEY, SegmentDecoder, apply_shallow_delta, shallow_delta

from .run_log_seal import client_chunk, client_record

#: The status event a continuum records once
STATUS_EVENT = 'apaevt_status_update'

#: The per-control counts a shared engine's status record carries (TaskControl.project_status, step 2)
SHARED_COUNT_FIELDS = (
    'totalCount',
    'completedCount',
    'failedCount',
    'completedSize',
    'failedSize',
    'totalSize',
    'rateCount',
    'rateSize',
    'wordsCount',
    'wordsSize',
    'currentObject',
    'currentSize',
)

#: The markers of the only stored lines the segment view parses
_KEYFRAME = b'"keyframe"'
_STATUS = b'"apaevt_status_update"'

#: A stamped user id anywhere in stored JSON (the writer's compact form, or with spaces)
_USER_ID = re.compile(rb'"userId"\s*:\s*"((?:[^"\\]|\\.)*)"')


def reader_view_body(body: Any, reader_user_id: str) -> Any:
    """
    A status body as a reader may be served it: the same object, or a copy without another user's figures.

    Args:
        body: A full (decoded) status body.
        reader_user_id: The authenticated user of the read request.

    Returns:
        ``body`` itself when nothing is removed, else a copy.
    """
    if not isinstance(body, dict):
        return body
    owner = str(body.get('userId') or '')
    if not owner or owner == reader_user_id:
        return body
    removed = ['advisoryUsage']
    if body.get('shared') is True:
        removed += [*SHARED_COUNT_FIELDS, 'tokens']
    if not any(key in body for key in removed):
        return body
    return {key: value for key, value in body.items() if key not in removed}


def reader_view(event: Any, reader_user_id: str) -> Any:
    """
    A decoded run-log record as a reader may be served it (the ``read`` path).

    Args:
        event: One decoded record (the event message: ``event``, ``body``).
        reader_user_id: The authenticated user of the read request.

    Returns:
        The same object, or a copy whose status body is ``reader_view_body``'s.
    """
    # A sealed record (run_log_seal) as a client is served it: each token ``***``, escapes undone; no key. A record
    # written before sealing existed is served as stored: pipeline data is masked for runs recorded from then on
    event = client_record(event)
    if not isinstance(event, dict) or event.get('event') != STATUS_EVENT:
        return event
    body = event.get('body')
    served = reader_view_body(body, reader_user_id)
    return event if served is body else {**event, 'body': served}


def _stamped_users(data: bytes) -> set:
    """Every stamped user id in stored JSON, unescaped; an empty one (a status with no caller) stamps nobody."""
    users = set()
    for raw in _USER_ID.findall(data):
        try:
            user = json.loads(b'"' + raw + b'"')
        except ValueError:
            user = raw.decode('utf-8', 'replace')
        if user:
            users.add(user)
    return users


def _lines(data: bytes) -> List[bytes]:
    """Stored lines split on newline only, each keeping its newline (as both clients split a chunk)."""
    parts = data.split(b'\n')
    lines = [part + b'\n' for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _line(obj: Dict[str, Any], ending: str) -> str:
    """A record as the writer writes it (compact JSON), with the line's own ending."""
    return json.dumps(obj, separators=(',', ':'), default=str) + ending


def reader_view_segment(raw: bytes, start: int, end: int, reader_user_id: str) -> str:
    """
    The stored chunk ``raw[start:end]`` of one segment as a reader may be served it (the ``segment`` path).

    The chunk is whole lines; the client decodes the segment's chunks in
    order with its own decoder (keyframe seed, status deltas against the
    previous status). Served, the chunks decode to exactly the records
    ``reader_view`` serves from the decoded segment, record for record.

    Nothing is decoded, and the stored bytes are returned as they are, when
    the segment up to ``end`` holds no stamped user other than the reader
    (every log written before the stamp, and every single-user stream).
    Otherwise the segment's keyframe and status lines are decoded from its
    start up to ``end`` (at most the one segment, once; no other line is
    parsed): within the chunk, a keyframe's status base and each status line
    whose served body differs from what the client would decode from the
    stored line are re-encoded, as a delta against what the client's decoder
    holds (or whole when it holds nothing). Every other line is served as
    stored. The client follows the stored offsets, never the served length.

    Args:
        raw: The whole stored segment.
        start: The chunk's first byte (a line start).
        end: The byte after the chunk's last line.
        reader_user_id: The authenticated user of the read request.

    Returns:
        The chunk to serve, as text.
    """
    head = raw[:end]
    if not (_stamped_users(head) - {reader_user_id}):
        return client_chunk(raw[start:end].decode('utf-8'))

    decoder = SegmentDecoder()
    # What the client's decoder holds as its previous status after the lines served so far
    client_prev: Optional[Dict[str, Any]] = None
    served = []
    position = 0
    for stored_line in _lines(head):
        in_chunk = position >= start
        position += len(stored_line)
        # Only a keyframe or a status line moves the status state (trace lines keep their own); nothing else is parsed
        record = None
        if _KEYFRAME in stored_line or _STATUS in stored_line:
            try:
                record = json.loads(stored_line)
            except ValueError:
                record = None
        out: Optional[Dict[str, Any]] = None
        if isinstance(record, dict) and record.get('type') == 'keyframe':
            decoder.seed(record)
            status = record.get('status')
            viewed = reader_view_body(status, reader_user_id) if isinstance(status, dict) else status
            if in_chunk and viewed is not status:
                out = {**record, 'status': viewed}
            client_prev = viewed if isinstance(viewed, dict) and viewed else None
        elif isinstance(record, dict) and record.get('event') == STATUS_EVENT and isinstance(record.get('body'), dict):
            stored = record['body']
            viewed = reader_view_body(decoder.decode(record)['body'], reader_user_id)
            if in_chunk:
                # What the client would decode from the stored line, given what it holds
                would = apply_shallow_delta(client_prev or {}, stored[DELTA_KEY]) if DELTA_KEY in stored else stored
                if would != viewed:
                    body: Any = viewed
                    if isinstance(client_prev, dict):
                        delta = shallow_delta(client_prev, viewed)
                        if apply_shallow_delta(client_prev, delta) == viewed:
                            body = {DELTA_KEY: delta}
                    out = {**record, 'body': body}
            client_prev = viewed
        if in_chunk:
            line = stored_line.decode('utf-8')
            if out is None:
                served.append(line)
            else:
                text = line.rstrip('\r\n')
                served.append(_line(out, line[len(text) :]))
    # Last, on what is served: each sealed record's tokens ``***`` and escapes undone (run_log_seal.client_chunk)
    return client_chunk(''.join(served))
