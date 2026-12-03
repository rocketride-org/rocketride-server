# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Usage taps: the provider's own token counts, read from a copy of the response (egress proxy plan §11).

The relay hands every response chunk to a tap as it passes, after the chunk
has been sent on: a tap never holds the bytes back. When the response ends the
tap reports a :class:`Usage` (tokens in and out, cache reads and writes, and
the model), or None when the response carried none it could read.

What a tap reads, per ``usage`` kind (a credential type's named parser):

- ``openai``: a JSON body's ``usage`` (chat, completions, embeddings, and the
  Responses API's shape), or an SSE stream's final chunk with ``usage``
  (present when the request asked for ``stream_options.include_usage``, which
  the relay adds where the type's parser says to) and the Responses API's
  ``response.completed`` event.
- ``anthropic``: a JSON body's ``usage``, or an SSE stream's ``message_start``
  (input and cache counts) and ``message_delta`` (the final output count).
- ``gemini``: ``usageMetadata`` in a JSON body or in the last SSE chunk.

Counts are normalised so that ``input`` excludes cached tokens on every
provider: OpenAI's ``prompt_tokens`` and Gemini's ``promptTokenCount`` include
the cached part, Anthropic's ``input_tokens`` does not.

A tap never raises: a body it cannot decode or parse reports None, and the
relay then reports bytes only. A gzip or deflate body is decoded from the copy;
the relay asks the upstream for no other encoding when a tap is in place.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple

#: The taps a credential type's ``usage`` parser reads with.
USAGE_KINDS = ('openai', 'anthropic', 'gemini')

#: The largest JSON body a tap keeps a copy of, in bytes; over it, bytes only.
MAX_JSON = 8 * 1024 * 1024

#: The largest single SSE event a tap keeps while it waits for the event's end.
MAX_EVENT = 1024 * 1024


@dataclass
class Usage:
    """
    One response's token counts, as the provider reported them.

    Attributes:
        provider: The credential type's name.
        model: The model the provider says answered, or ``''``.
        input: Input tokens, cached ones excluded.
        output: Output tokens, reasoning ones included.
        cache_read: Input tokens served from the provider's cache.
        cache_write: Input tokens written to the provider's cache.
    """

    provider: str
    model: str = ''
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def counters(self) -> Dict[str, int]:
        """
        The usage as metering counters, named as plan §11 names them.

        Returns:
            ``{'llm.input:<provider>:<model>': n, …}``, zero counts left out.
        """
        suffix = f'{self.provider}:{self.model or "unknown"}'
        counts = {
            f'llm.input:{suffix}': self.input,
            f'llm.output:{suffix}': self.output,
            f'llm.cache_read:{suffix}': self.cache_read,
            f'llm.cache_write:{suffix}': self.cache_write,
        }
        return {name: count for name, count in counts.items() if count > 0}


def _int(value: object) -> int:
    """A count from a provider's JSON: an int, or 0 for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


# ==== Reading one provider's shapes ==================================================


def _openai_usage(body: dict, usage: Usage) -> bool:
    """
    Fill ``usage`` from an OpenAI-shaped object; True when it held counts.

    Chat and completions say ``prompt_tokens``/``completion_tokens``; the
    Responses API says ``input_tokens``/``output_tokens``; embeddings report
    only ``prompt_tokens``.
    """
    counts = body.get('usage')
    if not isinstance(counts, dict):
        return False
    if isinstance(body.get('model'), str):
        usage.model = body['model']
    if 'input_tokens' in counts or 'output_tokens' in counts:
        details = counts.get('input_tokens_details') or {}
        cached = _int(details.get('cached_tokens')) if isinstance(details, dict) else 0
        usage.input = max(_int(counts.get('input_tokens')) - cached, 0)
        usage.output = _int(counts.get('output_tokens'))
    else:
        details = counts.get('prompt_tokens_details') or {}
        cached = _int(details.get('cached_tokens')) if isinstance(details, dict) else 0
        usage.input = max(_int(counts.get('prompt_tokens')) - cached, 0)
        usage.output = _int(counts.get('completion_tokens'))
    usage.cache_read = cached
    return True


def _anthropic_usage(counts: object, usage: Usage) -> bool:
    """Fill ``usage`` from an Anthropic ``usage`` object; True when it held counts."""
    if not isinstance(counts, dict):
        return False
    if 'input_tokens' in counts:
        usage.input = _int(counts.get('input_tokens'))
    if 'cache_read_input_tokens' in counts:
        usage.cache_read = _int(counts.get('cache_read_input_tokens'))
    if 'cache_creation_input_tokens' in counts:
        usage.cache_write = _int(counts.get('cache_creation_input_tokens'))
    if 'output_tokens' in counts:
        usage.output = _int(counts.get('output_tokens'))
    return True


def _gemini_usage(body: dict, usage: Usage) -> bool:
    """Fill ``usage`` from a Gemini response's ``usageMetadata``; True when it held counts."""
    counts = body.get('usageMetadata')
    if not isinstance(counts, dict):
        return False
    if isinstance(body.get('modelVersion'), str):
        usage.model = body['modelVersion']
    cached = _int(counts.get('cachedContentTokenCount'))
    usage.input = max(_int(counts.get('promptTokenCount')) - cached, 0)
    usage.output = _int(counts.get('candidatesTokenCount')) + _int(counts.get('thoughtsTokenCount'))
    usage.cache_read = cached
    return True


# ==== Decoding the copy ==============================================================


class _Decoder:
    """Undo a gzip or deflate body, chunk by chunk; anything else it cannot read."""

    def __init__(self, encoding: str) -> None:
        """
        Args:
            encoding: The response's ``Content-Encoding``, lowercased (``''`` for none).
        """
        self.broken = False
        if encoding in ('', 'identity'):
            self._inflate = None
        elif encoding in ('gzip', 'x-gzip'):
            self._inflate = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == 'deflate':
            self._inflate = zlib.decompressobj()
        else:
            self._inflate = None
            self.broken = True

    def __call__(self, chunk: bytes) -> bytes:
        """
        The decoded bytes of one chunk (``b''`` once broken).

        One chunk inflates to at most :data:`MAX_JSON` + 1 bytes. A chunk with
        more in it (a compression bomb: 64 KiB of gzip can hold 64 MiB) breaks
        the decoder, so the copy never costs more memory than the cap.
        """
        if self.broken:
            return b''
        if self._inflate is None:
            return chunk
        try:
            data = self._inflate.decompress(chunk, MAX_JSON + 1)
        except zlib.error:
            self.broken = True
            return b''
        if self._inflate.unconsumed_tail:
            self.broken = True
            return b''
        return data


# ==== The taps =======================================================================


class Tap:
    """Reads a response's usage from a copy of its bytes. Never raises."""

    def __init__(self, kind: str, provider: str, encoding: str) -> None:
        """
        Args:
            kind: The type's ``usage`` tap.
            provider: The credential type's name.
            encoding: The response's ``Content-Encoding``.
        """
        self.kind = kind
        self.usage = Usage(provider)
        self._decode = _Decoder(encoding)
        self._found = False

    def feed(self, chunk: bytes) -> None:
        """Read one chunk, just before it is sent on (so a disconnect at the send still counts it)."""
        raise NotImplementedError

    def finish(self) -> Optional[Usage]:
        """The usage, or None when the response carried none the tap could read."""
        raise NotImplementedError


class JsonTap(Tap):
    """A whole JSON body, kept up to :data:`MAX_JSON` bytes and read at its end."""

    def __init__(self, kind: str, provider: str, encoding: str) -> None:
        super().__init__(kind, provider, encoding)
        self._parts: List[bytes] = []
        self._size = 0
        self._over = False

    def feed(self, chunk: bytes) -> None:
        """Keep a copy of the decoded chunk, unless the body is over the cap."""
        if self._over:
            return
        data = self._decode(chunk)
        self._size += len(data)
        if self._size > MAX_JSON:
            self._over = True
            self._parts = []
            return
        self._parts.append(data)

    def finish(self) -> Optional[Usage]:
        """Parse the body and read its usage."""
        if self._over or self._decode.broken:
            return None
        try:
            body = json.loads(b''.join(self._parts))
        except (ValueError, UnicodeDecodeError, RecursionError):
            # RecursionError: nesting deeper than the parser's limit ([[[[…)
            return None
        if not isinstance(body, dict):
            return None
        if self.kind == 'openai':
            found = _openai_usage(body, self.usage)
        elif self.kind == 'anthropic':
            if isinstance(body.get('model'), str):
                self.usage.model = body['model']
            found = _anthropic_usage(body.get('usage'), self.usage)
        else:
            found = _gemini_usage(body, self.usage)
        return self.usage if found else None


def _sse_events(buffer: bytearray) -> Iterator[Tuple[str, str]]:
    """
    Take every complete event off the front of ``buffer``.

    Yields:
        ``(event name, data)`` per event; the name is ``''`` when the event has none.
    """
    while True:
        # an event ends at a blank line, in either line-ending style
        ends = [i for i in (buffer.find(b'\n\n'), buffer.find(b'\r\n\r\n')) if i >= 0]
        if not ends:
            return
        end = min(ends)
        width = 4 if buffer[end : end + 4] == b'\r\n\r\n' else 2
        raw = bytes(buffer[:end])
        del buffer[: end + width]
        name, data = '', []
        for line in raw.decode('utf-8', 'replace').splitlines():
            if line.startswith('event:'):
                name = line[6:].strip()
            elif line.startswith('data:'):
                data.append(line[5:].lstrip(' '))
        yield name, '\n'.join(data)


class SseTap(Tap):
    """A server-sent event stream, read event by event as it passes."""

    def __init__(self, kind: str, provider: str, encoding: str) -> None:
        super().__init__(kind, provider, encoding)
        self._buffer = bytearray()

    def feed(self, chunk: bytes) -> None:
        """Read the events this chunk completes."""
        if self._decode.broken:
            return
        self._buffer.extend(self._decode(chunk))
        for name, data in _sse_events(self._buffer):
            self._event(name, data)
        if len(self._buffer) > MAX_EVENT:
            # an event this large carries no usage worth waiting for
            self._buffer.clear()

    def _event(self, name: str, data: str) -> None:
        """Read one event."""
        if not data or data == '[DONE]':
            return
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            # RecursionError: nesting deeper than the parser's limit ([[[[…)
            return
        if not isinstance(body, dict):
            return

        if self.kind == 'openai':
            # Chat streams name the model on every chunk and carry usage on the
            # last one; the Responses API sends response.completed
            if isinstance(body.get('model'), str):
                self.usage.model = body['model']
            response = body.get('response')
            if (name == 'response.completed' or body.get('type') == 'response.completed') and isinstance(
                response, dict
            ):
                self._found = _openai_usage(response, self.usage) or self._found
            elif body.get('usage'):
                self._found = _openai_usage(body, self.usage) or self._found
        elif self.kind == 'anthropic':
            kind = body.get('type') or name
            if kind == 'message_start' and isinstance(body.get('message'), dict):
                message = body['message']
                if isinstance(message.get('model'), str):
                    self.usage.model = message['model']
                self._found = _anthropic_usage(message.get('usage'), self.usage) or self._found
            elif kind == 'message_delta':
                self._found = _anthropic_usage(body.get('usage'), self.usage) or self._found
        else:
            # every Gemini chunk carries the running totals; the last one wins
            self._found = _gemini_usage(body, self.usage) or self._found

    def finish(self) -> Optional[Usage]:
        """The usage the stream reported, or None."""
        if self._buffer and not self._decode.broken:
            # a stream whose last event lacked its blank line
            self._buffer.extend(b'\n\n')
            for name, data in _sse_events(self._buffer):
                self._event(name, data)
        return self.usage if self._found else None


def make_tap(kind: str, provider: str, content_type: str, content_encoding: str) -> Optional[Tap]:
    """
    The tap for one response, or None when there is nothing to read.

    Args:
        kind: The type's ``usage`` tap (``''`` for none).
        provider: The credential type's name.
        content_type: The response's ``Content-Type``.
        content_encoding: The response's ``Content-Encoding``.

    Returns:
        A tap, or None.
    """
    if kind not in USAGE_KINDS:
        return None
    media = content_type.split(';', 1)[0].strip().lower()
    encoding = content_encoding.strip().lower()
    if media == 'text/event-stream':
        return SseTap(kind, provider, encoding)
    if media == 'application/json' or media.endswith('+json'):
        return JsonTap(kind, provider, encoding)
    return None


def add_stream_usage(body: bytes) -> Optional[bytes]:
    """
    Ask an OpenAI-compatible stream to report its usage (``stream_options.include_usage``).

    Args:
        body: A JSON request body.

    Returns:
        The rewritten body, or None to send the original: not JSON (or nested
        past the parser's limit), not a stream, already asking (either way), or
        not re-encodable as UTF-8.
    """
    try:
        request = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: nesting deeper than the parser's limit ([[[[…)
        return None
    if not isinstance(request, dict) or request.get('stream') is not True:
        return None
    options = request.get('stream_options')
    if options is None:
        options = {}
    if not isinstance(options, dict) or 'include_usage' in options:
        return None
    request['stream_options'] = {**options, 'include_usage': True}
    try:
        return json.dumps(request, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        # a lone surrogate escape ("\ud83d") parses but has no UTF-8 form; the
        # original body goes as it is
        return None
