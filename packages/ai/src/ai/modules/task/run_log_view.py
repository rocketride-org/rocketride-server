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
with nothing decoded, to a reader who may see every line.

Which lines are served at all is the reader's ``view``, decided once per
request by the log command from the one rule (``ai.account.models.run_view``):
``'full'`` serves every line; ``'own-lines'`` (a member of a team or org who
holds no view of its runs) serves only the lines whose stored ``userId`` is the
reader's, and never a line without one (a keyframe, a line written before the
stamp). ``visible_line`` decides it, FIRST on every record of both paths: a
line the reader may not see is never shaped by what follows it. Who may read
a log at all is decided by the log command.
"""

import hashlib
import json
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from rocketride._json_numbers import dumps_json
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
    'requestsInFlight',
)

#: The markers of the only stored lines the segment view parses
_KEYFRAME = b'"keyframe"'
_STATUS = b'"apaevt_status_update"'

#: A stamped user id anywhere in stored JSON (the writer's compact form, or with spaces)
_USER_ID = re.compile(rb'"userId"\s*:\s*"((?:[^"\\]|\\.)*)"')

#: A reader who may see every line of the stream (its own tree, the team view, an org admin)
VIEW_FULL = 'full'

#: A member who reads only the lines stamped with their own user id
VIEW_OWN_LINES = 'own-lines'

#: The event that carries a trace's frames (its leave lines may be deltas against their enter)
_FLOW_EVENT = 'apaevt_flow'


def visible_line(record: Any, reader_user_id: str, view: str) -> bool:
    """
    Whether a reader in ``view`` is served one decoded run-log record at all.

    Args:
        record: One decoded record (an event message, or a keyframe line); a
            line that did not decode is None.
        reader_user_id: The authenticated user of the read request.
        view: ``VIEW_FULL`` or ``VIEW_OWN_LINES``.

    Returns:
        True for every record in the full view; in the own-lines view only
        for a record whose stored ``userId`` is the reader's (a record with
        none, a keyframe among them, is never served to it).
    """
    if view == VIEW_FULL:
        return True
    body = record.get('body') if isinstance(record, dict) else None
    owner = str(body.get('userId') or '') if isinstance(body, dict) else ''
    return bool(owner) and bool(reader_user_id) and owner == reader_user_id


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


def reader_view(event: Any, reader_user_id: str, *, view: str) -> Any:
    """
    A decoded run-log record as a reader may be served it (the ``read`` path).

    Args:
        event: One decoded record (the event message: ``event``, ``body``).
        reader_user_id: The authenticated user of the read request.
        view: The reader's view of the stream (``VIEW_FULL`` or
            ``VIEW_OWN_LINES``), decided once per request.

    Returns:
        None when the reader is not served this record (``visible_line``);
        else the same object, or a copy whose status body is
        ``reader_view_body``'s.
    """
    if not visible_line(event, reader_user_id, view):
        return None
    # A sealed record (run_log_seal) as a client is served it: each token ``***``, escapes undone; no key. A record
    # written before sealing existed is served as stored: pipeline data is masked for runs recorded from then on
    event = client_record(event)
    if not isinstance(event, dict) or event.get('event') != STATUS_EVENT:
        return event
    body = event.get('body')
    served = reader_view_body(body, reader_user_id)
    return event if served is body else {**event, 'body': served}


_STAMPED_USERS_CACHE_MAX = 16
_STAMPED_USERS_CACHE_MIN_BYTES = 65536
_STAMPED_USERS_LOCK = threading.Lock()
_STAMPED_USERS_CACHE: 'OrderedDict[Tuple[int, bytes], FrozenSet[str]]' = OrderedDict()


def _stamped_users(data: bytes) -> set:
    """Every stamped user id in stored JSON, unescaped; an empty one (a status with no caller) stamps nobody."""
    users = set()
    # Deduplicate raw regex matches before json.loads so 25k identical userIds decode once (R14-C07-05-b2).
    for raw in set(_USER_ID.findall(data)):
        try:
            user = json.loads(b'"' + raw + b'"')
        except ValueError:
            user = raw.decode('utf-8', 'replace')
        if user:
            users.add(user)
    return users


def _cached_stamped_users(raw: bytes) -> FrozenSet[str]:
    """Content-addressed bounded LRU cache of stamped users across a whole segment."""
    key = (len(raw), hashlib.sha256(raw).digest())
    with _STAMPED_USERS_LOCK:
        cached = _STAMPED_USERS_CACHE.get(key)
        if cached is not None:
            _STAMPED_USERS_CACHE.move_to_end(key)
            return cached
    users = frozenset(_stamped_users(raw))
    with _STAMPED_USERS_LOCK:
        _STAMPED_USERS_CACHE[key] = users
        _STAMPED_USERS_CACHE.move_to_end(key)
        while len(_STAMPED_USERS_CACHE) > _STAMPED_USERS_CACHE_MAX:
            _STAMPED_USERS_CACHE.popitem(last=False)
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
    return dumps_json(obj, separators=(',', ':'), default=str) + ending


def reader_view_segment(raw: bytes, start: int, end: int, reader_user_id: str, *, view: str) -> str:
    """
    The stored chunk ``raw[start:end]`` of one segment as a reader may be served it (the ``segment`` path).

    The chunk is whole lines; the client decodes the segment's chunks in
    order with its own decoder (keyframe seed, status deltas against the
    previous status, a trace leave's data against its enter). Served, the
    chunks decode to exactly the records ``reader_view`` serves from the
    decoded segment, record for record.

    A reader in the full view is served the stored bytes as they are, with
    nothing decoded, when the segment up to ``end`` holds no stamped user
    other than the reader (every log written before the stamp, and every
    single-user stream). Otherwise the segment is decoded from its start up
    to ``end`` (at most the one segment, once). Each line is first judged by
    ``visible_line`` on its decoded record: a line the reader may not see is
    left out, in this chunk and in every earlier one alike, so the client's
    decoder never holds it. Within the chunk, a keyframe's status base and
    each status line whose served body differs from what the client would
    decode from the stored line are re-encoded, as a delta against what the
    client's decoder holds (or whole when it holds nothing); for a reader
    served only their own lines, a trace leave the client would decode
    differently (its stored delta's base was left out) is served whole.
    Every other line is served as stored. The full view parses only the
    keyframe and status lines; the own-lines view parses every line. The
    client follows the stored offsets, never the served length.

    Args:
        raw: The whole stored segment.
        start: The chunk's first byte (a line start).
        end: The byte after the chunk's last line.
        reader_user_id: The authenticated user of the read request.
        view: The reader's view of the stream (``VIEW_FULL`` or
            ``VIEW_OWN_LINES``), decided once per request.

    Returns:
        The chunk to serve, as text.
    """
    full = view == VIEW_FULL
    # Fast path for single-user large segments: cache the full segment's stamped-user set
    # by cryptographic content digest so chunked fetches do not re-scan raw[:end] O(K^2)
    # times from byte 0 (R14-C07-05-b2). If another user appears anywhere in the segment,
    # fall through to the exact raw[:end] prefix check so chunks before that user still fast-path.
    if full and len(raw) >= _STAMPED_USERS_CACHE_MIN_BYTES and not (_cached_stamped_users(raw) - {reader_user_id}):
        return client_chunk(raw[start:end].decode('utf-8'))

    head = raw[:end]
    # The stored bytes, masked as a client is served them (client_chunk), only to a reader who may see every line:
    # an own-lines reader is never served a line without their stamp, which this path would serve unread
    if full and not (_stamped_users(head) - {reader_user_id}):
        return client_chunk(raw[start:end].decode('utf-8'))

    # The stored truth: every parsed line, in order (what the writer encoded against)
    decoder = SegmentDecoder()
    # What the client's decoder holds as its previous status after the lines served so far
    client_prev: Optional[Dict[str, Any]] = None
    # The trace frames the client's decoder holds from the lines served so far (the own-lines view)
    client = SegmentDecoder()
    served = []
    position = 0
    for stored_line in _lines(head):
        in_chunk = position >= start
        position += len(stored_line)
        # Parsed: a keyframe or a status line (they move the status state; trace lines keep their own), and in
        # the own-lines view every line (its stamped user decides whether it is served)
        record = None
        if not full or _KEYFRAME in stored_line or _STATUS in stored_line:
            try:
                record = json.loads(stored_line)
            except ValueError:
                record = None
        is_keyframe = isinstance(record, dict) and record.get('type') == 'keyframe'
        decoded = record
        if is_keyframe:
            decoder.seed(record)
        elif isinstance(record, dict):
            decoded = decoder.decode(record)

        # Visibility first (plan section 10): a line this reader may not see is never served, nor shaped below
        if not visible_line(decoded, reader_user_id, view):
            continue

        out: Optional[Dict[str, Any]] = None
        if is_keyframe:
            status = record.get('status')
            viewed = reader_view_body(status, reader_user_id) if isinstance(status, dict) else status
            if in_chunk and viewed is not status:
                out = {**record, 'status': viewed}
            client_prev = viewed if isinstance(viewed, dict) and viewed else None
        elif isinstance(record, dict) and record.get('event') == STATUS_EVENT and isinstance(record.get('body'), dict):
            stored = record['body']
            viewed = reader_view_body(decoded['body'], reader_user_id)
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
        elif not full and isinstance(record, dict) and record.get('event') == _FLOW_EVENT:
            # What the client decodes from the stored line, given the frames it holds (a leave's delta base may
            # be a frame this reader was not served): served whole when that is not the stored truth
            would = client.decode(record)
            if in_chunk and would != decoded:
                out = decoded
        if in_chunk:
            line = stored_line.decode('utf-8')
            if out is None:
                served.append(line)
            else:
                text = line.rstrip('\r\n')
                served.append(_line(out, line[len(text) :]))
    # Last, on what is served: each sealed record's tokens ``***`` and escapes undone (run_log_seal.client_chunk)
    return client_chunk(''.join(served))
