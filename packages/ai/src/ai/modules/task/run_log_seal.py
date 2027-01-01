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
Sealed spans in the run log: a secret value stored encrypted where it occurs, read back masked or, for replay, whole.

The run log keeps pipeline data as it was, so a run can be replayed, except that every credential value a node was
handed is stored sealed: the span of text it occupies becomes one token, AES-256-GCM under the org's run-log key,
bound to the org and the stream. A client never sees a token: every read a client makes shows ``***`` in its place,
and needs no key, so it works for any run, however old, and after any restart (:func:`client_text`). Replay, inside
the server only, opens the tokens (:func:`open_text`).

**The token**, in place of the span's characters::

    U+E000 "rr2." gen "." nonce "." ciphertext U+E001

``gen`` is the decimal generation of the org's run-log key; ``nonce`` (12 bytes) and ``ciphertext`` are base64url
without padding. U+E000 and U+E001 are private-use characters.

**The escape.** A stored record is written so node data can never look like a token: before a span is sealed, every
literal U+E000, U+E001 or U+E002 in a stored string becomes U+E002 followed by that character (:func:`escape`). A
reader undoes it while it walks the string, so node output holding those characters, or a whole forged token,
reads back exactly as written and is never parsed as a token. A U+E000 with no well-formed token after it (only a
corrupted segment holds one) and a U+E002 at a string's end are kept literally; nothing raises.

**Which records.** Every record a writer of this version writes carries ``"seal": 1`` (:data:`SEAL_STAMP`), and
only such a record is read this way. A record written before carries none and is read as written: pipeline data is
masked in the run log only for runs recorded from this version on. The reader tells old from new by the record,
never by a date.

**The key.** Each org's run-log key is 32 random bytes, the secret of one internal keyring row
(``keyring.RUN_LOG_KEY_TYPE``, one row per generation), sealed like any credential. A rotation of the keyring's
master re-wraps it with every other row, so every sealed span stays openable; a new generation is an explicit act
that keeps the old ones (:meth:`RunLogKeys.new_generation`). Only this module reads those rows.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import re
import secrets
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from rocketride._json_numbers import dumps_json

from .credential_scrub import MASK, held_spans, replace_spans

#: The stamp every record of a sealing writer carries: ``{"seal": 1}``
SEAL_STAMP = 'seal'

#: The stamp's value for this version of the format
SEAL_VERSION = 1

#: A token's first and last characters, and the escape character (private use: absent from ordinary text)
TOKEN_START, TOKEN_END, ESCAPE = '', '', ''

#: A token, exactly: ``U+E000 rr2.<gen>.<nonce>.<ciphertext> U+E001``
TOKEN = re.compile('rr2\\.([1-9][0-9]{0,5})\\.([A-Za-z0-9_-]{16})\\.([A-Za-z0-9_-]{22,})')

#: What a reader walks a stored string for: an escape pair (group 1, the escaped character) or a token (group 2)
_READ = re.compile('(.)|(' + TOKEN.pattern + ')', re.DOTALL)

#: What the associated data of a token starts with
_AAD_PREFIX = b'rr-log|'

#: A run-log key row's name: ``run-log-key-g<generation>``
_ROW_NAME = re.compile(r'run-log-key-g([1-9][0-9]{0,5})')


# ==== The escape and the client's view (no key) ===============================


def _has_private(text: str) -> bool:
    return TOKEN_START in text or TOKEN_END in text or ESCAPE in text


def escape(text: str) -> str:
    """``text`` as a sealed record stores it: each literal U+E000, U+E001 or U+E002 preceded by U+E002."""
    if not _has_private(text):
        return text
    return (
        text.replace(ESCAPE, ESCAPE + ESCAPE)
        .replace(TOKEN_START, ESCAPE + TOKEN_START)
        .replace(TOKEN_END, ESCAPE + TOKEN_END)
    )


def read_text(text: str, on_token: Callable[['re.Match'], str]) -> str:
    """
    A stored string of a sealed record, its escapes undone and each token replaced by ``on_token(its match)``.

    A U+E000 that starts no well-formed token, and a U+E002 with nothing after it, are kept as they are.

    Args:
        text: The stored string.
        on_token: What a token becomes (``groups()``: 1 the escape, 2 the token, 3 gen, 4 nonce, 5 ciphertext).

    Returns:
        The string.
    """
    if TOKEN_START not in text and ESCAPE not in text:
        return text
    return _READ.sub(lambda match: match.group(1) if match.group(1) is not None else on_token(match), text)


def client_text(text: str) -> str:
    """A stored string of a sealed record as a client is served it: every token ``***``, escapes undone; no key."""
    return read_text(text, lambda _match: MASK)


def _entries(container: Any):
    return iter(container.items()) if isinstance(container, Mapping) else enumerate(container)


def _walk(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return change(value)
    if not isinstance(value, (Mapping, list)):
        return value
    root: Any = {} if isinstance(value, Mapping) else [None] * len(value)
    active: Set[int] = {id(value)}
    stack: List[Tuple[Any, Any, Any]] = [(value, root, _entries(value))]
    while stack:
        src, dst, it = stack[-1]
        try:
            key, item = next(it)
        except StopIteration:
            stack.pop()
            active.discard(id(src))
            continue
        if isinstance(item, str):
            dst[key] = change(item)
        elif isinstance(item, (Mapping, list)):
            item_id = id(item)
            if item_id in active:
                raise ValueError('cyclic container in run_log_seal._walk')
            child: Any = {} if isinstance(item, Mapping) else [None] * len(item)
            dst[key] = child
            active.add(item_id)
            stack.append((item, child, _entries(item)))
        else:
            dst[key] = item
    return root


def is_sealed_record(record: Any) -> bool:
    """Whether a stored record was written by a sealing writer (``"seal": 1``): only such a record is read as sealed."""
    return isinstance(record, dict) and record.get(SEAL_STAMP) == SEAL_VERSION


def client_record(record: Any) -> Any:
    """
    A decoded run-log record as a client is served it: a sealed record's tokens ``***`` and escapes undone.

    A record written before this version (no ``seal`` stamp) is served exactly as stored, as it always was.

    Args:
        record: One decoded record.

    Returns:
        The same object when nothing changes, else a copy.
    """
    if not is_sealed_record(record):
        return record
    return _walk(record, client_text)


def client_chunk(text: str) -> str:
    """
    A chunk of stored run-log lines as a client is served it: each sealed record's tokens ``***``, escapes undone.

    Only a line that holds a private-use character (as stored: escaped by JSON or not) and a ``seal`` stamp is
    parsed; every other line is served as stored. A line that does not parse is served as stored too: it holds no
    record a client could decode either. The line's own ending is kept.

    Args:
        text: Whole lines, as a segment stores them.

    Returns:
        The chunk to serve.
    """
    seal_markers = ('\\ue000', '\\ue002', TOKEN_START, ESCAPE)
    nonfinite_markers = ('NaN', 'Infinity')
    has_overflow = _EXP_OVERFLOW_RE.search(text) is not None
    if not any(marker in text for marker in (*seal_markers, *nonfinite_markers)) and not has_overflow:
        return text
    served: List[str] = []
    for line in text.splitlines(keepends=True):
        maybe_sealed = '"seal"' in line and any(marker in line for marker in seal_markers)
        maybe_nonfinite = any(marker in line for marker in nonfinite_markers) or (
            has_overflow and _EXP_OVERFLOW_RE.search(line) is not None
        )
        if not maybe_sealed and not maybe_nonfinite:
            served.append(line)
            continue
        body = line.rstrip('\r\n')
        ending = line[len(body) :]
        try:
            record = json.loads(body)
        except ValueError:
            served.append(line)
            continue
        if is_sealed_record(record):
            record = client_record(record)
        elif not _has_nonfinite_float(record):
            served.append(line)
            continue
        served.append(dumps_json(record, separators=(',', ':'), default=str) + ending)
    return ''.join(served)


_EXP_OVERFLOW_RE = re.compile(r'\d[eE]\+?0*(?:30[89]|3[1-9]\d|[4-9]\d{2}|\d{4,})')


def _has_nonfinite_float(value: Any) -> bool:
    stack = [value]
    while stack:
        cur = stack.pop()
        if isinstance(cur, float) and not math.isfinite(cur):
            return True
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return False


def backstop(value: Any) -> Any:
    """
    A message about to reach a client, any well-formed token in its strings ``***``: the connection's last check.

    Every reader already serves a token as ``***`` (:func:`client_record`, :func:`client_chunk`), and live events and
    answers never hold one, so this changes nothing on any path this module knows; it is there for a path nobody
    has written yet. It matches only the exact token grammar, so text that merely holds the private-use characters
    is never touched. It cannot tell a forged token from a real one (opening one needs its record's stream, which a
    connection does not know), so a well-formed token is masked either way: a forgery hides only its own text.
    Bytes are not read: a raw read of a stored segment serves its stored bytes, as the file holds them (sealed
    tokens, never a value in the open).

    Args:
        value: The outbound message, or a member of it.

    Returns:
        The same object when nothing in it is a token, else a copy with each token ``***``.
    """
    if isinstance(value, str):
        return TOKEN.sub(MASK, value) if TOKEN_START in value else value
    if not isinstance(value, (Mapping, list)):
        return value

    # Iterative post-order walk preserving copy-on-write identity:
    # frame = [orig, entries_iter, copy_or_none, pending_key, pending_child]
    active: Set[int] = {id(value)}
    stack: List[List[Any]] = [[value, _entries(value), None, None, None]]
    while True:
        frame = stack[-1]
        orig, it, copy_obj, _, _ = frame
        try:
            key, item = next(it)
        except StopIteration:
            result = orig if copy_obj is None else copy_obj
            stack.pop()
            active.discard(id(orig))
            if not stack:
                return result
            parent = stack[-1]
            p_orig, _, p_copy, p_key, p_child = parent
            if result is not p_child:
                if p_copy is None:
                    p_copy = dict(p_orig) if isinstance(p_orig, Mapping) else list(p_orig)
                    parent[2] = p_copy
                p_copy[p_key] = result
            continue

        if isinstance(item, str):
            if TOKEN_START in item:
                new_item = TOKEN.sub(MASK, item)
                if new_item is not item:
                    if copy_obj is None:
                        copy_obj = dict(orig) if isinstance(orig, Mapping) else list(orig)
                        frame[2] = copy_obj
                    copy_obj[key] = new_item
        elif isinstance(item, (Mapping, list)):
            item_id = id(item)
            if item_id in active:
                raise ValueError('cyclic container in run_log_seal.backstop')
            active.add(item_id)
            frame[3] = key
            frame[4] = item
            stack.append([item, _entries(item), None, None, None])


# ==== Sealing and opening =====================================================


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def associated_data(org_id: str, stream: str) -> bytes:
    """What a token is bound to: its org and its stream, so a span copied anywhere else does not open."""
    return _AAD_PREFIX + org_id.encode('utf-8') + b'|' + stream.encode('utf-8')


def seal_token(generation: int, key: bytes, aad: bytes, plaintext: str) -> str:
    """
    One span sealed as a token.

    Args:
        generation: The org's run-log key generation the key is.
        key: That 32-byte key.
        aad: :func:`associated_data` of the record's org and stream.
        plaintext: The span's text exactly as it stood.

    Returns:
        The token.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode('utf-8'), aad)
    return f'{TOKEN_START}rr2.{generation}.{_b64(nonce)}.{_b64(sealed)}{TOKEN_END}'


def open_token(match: 're.Match', key: bytes, aad: bytes) -> Optional[str]:
    """
    A token's text, opened under ``key``; None when it does not open (another key, another record, or tampered).

    Args:
        match: The token's match in :data:`_READ` (or :data:`TOKEN`, shifted: use :func:`token_parts`).
        key: The key of the token's generation.
        aad: The record's :func:`associated_data`.

    Returns:
        The span's text, or None.
    """
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    _generation, nonce, sealed = token_parts(match)
    try:
        return AESGCM(key).decrypt(_unb64(nonce), _unb64(sealed), aad).decode('utf-8')
    except (InvalidTag, binascii.Error, ValueError, UnicodeDecodeError):
        return None


def token_parts(match: 're.Match') -> Tuple[int, str, str]:
    """A token match's ``(generation, nonce, ciphertext)``, from a :data:`_READ` match or a :data:`TOKEN` match."""
    groups = match.groups()
    if match.re is TOKEN:
        return int(groups[0]), groups[1], groups[2]
    return int(groups[2]), groups[3], groups[4]


def seal_copies(value: Any, forms: Sequence[str], seal: Callable[[str], str]) -> Tuple[Any, Any]:
    """
    ``(the client's copy, the stored copy)`` of one event value: one scan per string.

    In the client's copy each held span reads ``***``; in the stored copy each string is escaped (:func:`escape`)
    and each held span is ``seal(its text)``. Mappings' keys and values, and lists, are walked (a key's held span
    reads ``***`` in both copies); numbers, flags and None as they are.

    Args:
        value: The value (an event's body, a member).
        forms: The held forms to look for, longest first (``credential_scrub._snapshot``).
        seal: What a span's text becomes in the stored copy (:func:`seal_token`, bound).

    Returns:
        The two copies; the same object for a copy where nothing changed.
    """
    # The shortest held form: a text shorter than it cannot hold one, so it is never scanned
    if forms:
        min_len = getattr(forms, '_min_len', None)
        if min_len is None:
            min_len = min(len(form) for form in forms)
    else:
        min_len = 0

    def _seal_str(text: str) -> Tuple[str, str]:
        spans = held_spans(text, forms) if forms and text and len(text) >= min_len else []
        if not spans:
            return text, escape(text)
        return replace_spans(text, spans, lambda _held: MASK), replace_spans(text, spans, seal, escape)

    if isinstance(value, str):
        return _seal_str(value)
    if not isinstance(value, (Mapping, list)):
        return value, value

    root_c: Any = {} if isinstance(value, Mapping) else [None] * len(value)
    root_s: Any = {} if isinstance(value, Mapping) else [None] * len(value)
    active: Set[int] = {id(value)}
    stack: List[Tuple[Any, Any, Any, Any]] = [(value, root_c, root_s, _entries(value))]
    while stack:
        src, dst_c, dst_s, it = stack[-1]
        try:
            raw_key, item = next(it)
        except StopIteration:
            stack.pop()
            active.discard(id(src))
            continue
        if isinstance(src, Mapping) and forms and isinstance(raw_key, str) and len(raw_key) >= max(min_len, 1):
            # A key holding a held value is masked in both copies: readers never unseal a key
            spans = held_spans(raw_key, forms)
            key = replace_spans(raw_key, spans, lambda _held: MASK) if spans else raw_key
        else:
            key = raw_key
        if isinstance(item, str):
            dst_c[key], dst_s[key] = _seal_str(item)
        elif isinstance(item, (Mapping, list)):
            item_id = id(item)
            if item_id in active:
                raise ValueError('cyclic container in run_log_seal.seal_copies')
            child_c: Any = {} if isinstance(item, Mapping) else [None] * len(item)
            child_s: Any = {} if isinstance(item, Mapping) else [None] * len(item)
            dst_c[key], dst_s[key] = child_c, child_s
            active.add(item_id)
            stack.append((item, child_c, child_s, _entries(item)))
        else:
            dst_c[key] = dst_s[key] = item
    return root_c, root_s


def escape_record(record: Any) -> Any:
    """A record as a sealing writer stores it with nothing to seal: every string escaped, stamped ``"seal": 1``."""
    stored = _walk(record, escape)
    if isinstance(stored, dict):
        stored[SEAL_STAMP] = SEAL_VERSION
    return stored


def open_text(text: str, opener: Callable[['re.Match'], Optional[str]], unopened: List[int]) -> str:
    """
    A stored string of a sealed record for replay: each token opened by ``opener``, escapes undone.

    A token ``opener`` cannot open reads ``***``, and its generation is added to ``unopened`` (for the
    once-per-chapter sentence); nothing raises and no token is ever left in the text.

    Args:
        text: The stored string.
        opener: Opens one token match (the org's key of its generation), or answers None.
        unopened: Collects the generation of each token that did not open.

    Returns:
        The string, its values whole where they opened.
    """

    def one(match: 're.Match') -> str:
        opened = opener(match)
        if opened is None:
            unopened.append(token_parts(match)[0])
            return MASK
        return opened

    return read_text(text, one)


# ==== The org's run-log keys (internal keyring rows) =========================


class RunLogKeys:
    """
    Each org's run-log keys, read from (and, for the first, made in) the keyring; cached in memory per generation.

    Every call may block on the keyring (a database or a file): the server calls them off its event loop. Only this
    class reads rows of ``keyring.RUN_LOG_KEY_TYPE``; every other keyring reader refuses or skips them.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: Dict[Tuple[str, int], bytes] = {}
        self._current: Dict[str, int] = {}

    @staticmethod
    def _admin():
        from ai.credentials.keyring import keyring_backend

        backend = keyring_backend()
        if (
            backend is None
            or not callable(getattr(backend, 'list', None))
            or not callable(getattr(backend, 'create', None))
        ):
            return None
        return backend

    @staticmethod
    def _rows(backend: Any, org_id: str) -> Dict[int, Any]:
        """The org's run-log key rows by generation: org scope, the internal type, a generation name and field."""
        from ai.credentials.keyring import RUN_LOG_KEY_TYPE

        found: Dict[int, Any] = {}
        for row in backend.list(org_id=org_id, scope_kind='org', scope_id=org_id, provider=RUN_LOG_KEY_TYPE):
            named = _ROW_NAME.fullmatch(str(getattr(row, 'name', '') or ''))
            if (
                getattr(row, 'provider', None) != RUN_LOG_KEY_TYPE
                or getattr(row, 'org_id', None) != org_id
                or getattr(row, 'scope_kind', None) != 'org'
                or getattr(row, 'scope_id', None) != org_id
                or named is None
            ):
                continue
            generation = int(named.group(1))
            if (getattr(row, 'fields', None) or {}).get('generation') == generation:
                found[generation] = row
        return found

    @staticmethod
    def _read_key(backend: Any, row: Any) -> Optional[bytes]:
        from ai.credentials.keyring import secret_fields

        try:
            fields = secret_fields(backend.secret(row.id)) or {}
            key = _unb64(str(fields.get('key') or ''))
        except Exception:
            return None
        return key if len(key) == 32 else None

    def _make(self, backend: Any, org_id: str, generation: int) -> None:
        from ai.credentials.keyring import RUN_LOG_KEY_TYPE

        backend.create(
            org_id=org_id,
            scope_kind='org',
            scope_id=org_id,
            provider=RUN_LOG_KEY_TYPE,
            name=f'run-log-key-g{generation}',
            secret=json.dumps({'key': _b64(secrets.token_bytes(32))}),
            origin='',
            fields={'generation': generation},
            scopes={},
            created_by=None,
        )

    def for_sealing(self, org_id: str) -> Optional[Tuple[int, bytes]]:
        """
        The org's current key ``(generation, key)``, making generation 1 when the org has none; None without a keyring.

        Two servers making the first key at once: the second ``create`` meets the name taken and reads the first's.

        Args:
            org_id: The org.

        Returns:
            ``(generation, key)``, or None when there is no keyring that can hold one (the caller masks instead).
        """
        if not org_id:
            return None
        with self._lock:
            generation = self._current.get(org_id)
            if generation is not None:
                return generation, self._keys[(org_id, generation)]
        backend = self._admin()
        if backend is None:
            return None
        rows = self._rows(backend, org_id)
        if not rows:
            try:
                self._make(backend, org_id, 1)
            except Exception:
                # Another server made it first (the name taken), or the keyring refused: read what is there
                pass
            rows = self._rows(backend, org_id)
        for generation in sorted(rows, reverse=True):
            key = self._read_key(backend, rows[generation])
            if key is not None:
                with self._lock:
                    self._keys[(org_id, generation)] = key
                    self._current[org_id] = generation
                return generation, key
        return None

    def cached(self, org_id: str) -> Optional[Tuple[int, bytes]]:
        """The org's current key if this server already read it, without touching the keyring (never blocks)."""
        with self._lock:
            generation = self._current.get(org_id)
            return (generation, self._keys[(org_id, generation)]) if generation is not None else None

    def key(self, org_id: str, generation: int) -> Optional[bytes]:
        """The org's key of ``generation`` (replay), or None when the org has no such row (deleted, or lost)."""
        with self._lock:
            cached = self._keys.get((org_id, generation))
        if cached is not None:
            return cached
        backend = self._admin()
        if backend is None or not org_id:
            return None
        row = self._rows(backend, org_id).get(generation)
        key = self._read_key(backend, row) if row is not None else None
        if key is not None:
            with self._lock:
                self._keys[(org_id, generation)] = key
        return key

    def new_generation(self, org_id: str) -> int:
        """
        Make the org a new run-log key, kept beside every older one; new runs seal under it. An operator's act only.

        Args:
            org_id: The org.

        Returns:
            The new generation.

        Raises:
            RuntimeError: There is no keyring that can hold one.
        """
        backend = self._admin()
        if backend is None:
            raise RuntimeError('There is no keyring to hold a run-log key')
        generation = max(self._rows(backend, org_id), default=0) + 1
        self._make(backend, org_id, generation)
        with self._lock:
            self._current.pop(org_id, None)
        return generation

    def forget(self) -> None:
        """Drop every cached key (tests, and a keyring that was replaced)."""
        with self._lock:
            self._keys.clear()
            self._current.clear()


#: The server's one cache of run-log keys
KEYS = RunLogKeys()
