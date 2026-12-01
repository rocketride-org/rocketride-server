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
The HTTP relay: a request from an engine, sent on with the real key (egress proxy plan §6.1).

``/h/<provider>/<path>`` is relayed to the provider's upstream with the label
swapped for the account's real key. What it guarantees:

- **The node never holds a key.** The label arrives in ``x-rr-credential``
  (from the base classes' client hooks) or, for a client with no hook, in the
  provider's own slot. The relay deletes every credential-shaped header the
  engine sent and writes the real key into the provider's slot. A label
  anywhere else (a body, another header) is sent on as it is, so a node cannot
  get a key written into a message it sends.
- **Nothing is buffered.** The request body streams upstream as it arrives and
  the response streams back as it arrives, each SSE event on its own; bodies
  are relayed as raw bytes, never decoded or re-encoded.
- **A refusal never reaches the upstream.** An unknown provider, a missing or
  malformed label, an engine the proxy does not recognise, or a label its
  engine may not use is answered here with a JSON error, before anything is
  sent on.
- **An account cannot aim the proxy inward.** In the cloud the upstream client
  is built ``public_only``: an account's origin is reached over TLS, at a
  public address checked as the CONNECT listener checks one, and connected to
  at the address that passed.

Redirect rewriting, the usage taps, ``stream_options.include_usage``, OAuth
refresh and re-signing are added with E3 (plan §15).
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit

import anyio
import httpcore
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from .catalog import Catalog, Provider
from .destination import DestinationRefused, Resolver, resolve_destination
from .identity import Grant, Identity, IdentityError
from .label import LabelError, parse_label
from .usage import MAX_JSON, Usage, add_stream_usage, make_tap

_log = logging.getLogger(__name__)

#: The header the base classes' hooks carry the label in.
CREDENTIAL_HEADER = 'x-rr-credential'

#: The header the base classes' hooks carry the engine's per-launch token in.
ENGINE_HEADER = 'x-rr-engine'

#: Hop-by-hop headers (RFC 9110 §7.6.1), never relayed in either direction.
HOP_BY_HOP = frozenset(
    {
        'connection',
        'keep-alive',
        'proxy-authenticate',
        'proxy-authorization',
        'proxy-connection',
        'te',
        'trailer',
        'transfer-encoding',
        'upgrade',
    }
)

#: Request headers that carry a credential or the proxy's own proof; never sent upstream.
CREDENTIAL_SHAPED = frozenset({'authorization', 'x-api-key', 'api-key', CREDENTIAL_HEADER, ENGINE_HEADER})

#: Methods that carry no body unless the engine said it sends one.
_BODYLESS = frozenset({'GET', 'HEAD', 'DELETE', 'OPTIONS'})

#: The encodings a usage tap can read from its copy (usage.py's decoder).
_TAP_ENCODINGS = frozenset({'gzip', 'x-gzip', 'deflate', 'identity'})

#: The last path segment of the endpoints that take ``stream_options.include_usage``
#: (``/v1/chat/completions``, ``/v1/completions``). The Responses API refuses
#: the field (its ``stream_options`` has ``include_obfuscation`` only) and
#: reports usage in ``response.completed`` unasked.
_INCLUDE_USAGE_ENDPOINT = 'completions'

#: A label as it may sit in a path the engine sent, plain or with its ``~``
#: escaped; masked in the audit line (label.py's three parts).
_LABEL_SHAPED = re.compile(r'[0-9a-f]{32}(?:~|%7e)[A-Za-z0-9_-]{1,64}(?:~|%7e)[a-z0-9_.]*', re.IGNORECASE)

#: The longest text one audit field keeps.
_AUDIT_FIELD_MAX = 1024


def _printable(text: str) -> str:
    """
    Text an audit field can carry: one token, on one line, of bounded length.

    Args:
        text: The text, which may come from the engine or the provider.

    Returns:
        The text cut to :data:`_AUDIT_FIELD_MAX`, every space or control character made ``_``.
    """
    return ''.join(c if c.isprintable() and not c.isspace() else '_' for c in text[:_AUDIT_FIELD_MAX])


def _audit_target(url: str) -> Tuple[str, str]:
    """
    The origin and path an audit line names for the URL a request went to.

    Args:
        url: The upstream URL, which carries the key when the provider takes
            it in the query.

    Returns:
        ``(scheme://host[:port], path)``: the origin without any user info, the
        path without its query, a label-shaped part of it masked; both empty
        when the URL does not parse.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return '', ''
    host = parts.netloc.rpartition('@')[2]
    origin = f'{parts.scheme}://{host}' if host else ''
    return _printable(origin), _printable(_LABEL_SHAPED.sub('<label>', parts.path))


@dataclass
class Traffic:
    """
    What one relayed request moved, handed to the meter when its response ends.

    It carries what the server needs to book the request on its control and
    to write its audit line, and nothing that could open the account: no key,
    no label, no header and no body.

    Attributes:
        provider: The provider's catalog name.
        status: The status the engine got: the upstream's, or the proxy's own
            when the upstream was not reached.
        bytes_out: Request body bytes sent upstream.
        bytes_in: Response body bytes relayed back, as they travelled (encoded).
        usage: The provider's own token counts, when a tap could read them.
        engine_id: The calling engine launch, as the identity recognised it.
        control_id: The control the label names (``=control/<hex>``), from the grant.
        node_id: The node whose credential was used: the label's account part.
        method: The request's method.
        origin: The upstream's ``scheme://host[:port]``, without any user info.
        path: The upstream path, without its query; a label-shaped part masked.
        started: When the relay took the request, in seconds since the epoch.
        duration: Seconds from then until the response ended.
    """

    provider: str
    status: int
    bytes_out: int = 0
    bytes_in: int = 0
    usage: Optional[Usage] = None
    engine_id: str = ''
    control_id: str = ''
    node_id: str = ''
    method: str = ''
    origin: str = ''
    path: str = ''
    started: float = 0.0
    duration: float = 0.0

    def audit(self) -> str:
        """
        The request's audit line (plan §11, "Audit").

        Returns:
            ``name=value`` fields on one line: time, control, node, engine,
            provider, method, origin, path, status, bytes, duration and usage.
            Never a body, a header, a key or a label.
        """
        when = datetime.fromtimestamp(self.started, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        usage = 'none'
        if self.usage is not None:
            u = self.usage
            usage = (
                f'{_printable(u.model) or "unknown"}'
                f'/in:{u.input}/out:{u.output}/cache_read:{u.cache_read}/cache_write:{u.cache_write}'
            )
        fields = (
            ('time', when),
            ('control', self.control_id),
            ('node', self.node_id),
            ('engine', self.engine_id),
            ('provider', self.provider),
            ('method', self.method),
            ('origin', self.origin),
            ('path', self.path),
            ('status', self.status),
            ('bytes_out', self.bytes_out),
            ('bytes_in', self.bytes_in),
            ('duration_ms', round(self.duration * 1000)),
            ('usage', usage),
        )
        return ' '.join(f'{name}={value}' for name, value in fields)

    def counters(self) -> Dict[str, int]:
        """
        The traffic as metering counters, named as plan §11 names them.

        Returns:
            Token counters from the usage, plus ``egress.bytes_out:<provider>``
            and ``egress.bytes_in:<provider>``; zero counts left out.
        """
        counts = dict(self.usage.counters()) if self.usage else {}
        if self.bytes_out:
            counts[f'egress.bytes_out:{self.provider}'] = self.bytes_out
        if self.bytes_in:
            counts[f'egress.bytes_in:{self.provider}'] = self.bytes_in
        return counts


#: Called once per request sent on, when its response ends or the upstream could
#: not be reached: (the grant, the traffic).
Meter = Callable[[Grant, Traffic], None]

#: Connect, read (no byte for this long), write and pool-wait limits, in seconds (plan §6.1).
DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=30.0)


def _error(status: int, code: str, message: str) -> JSONResponse:
    """
    The proxy's own refusal, never the upstream's.

    Args:
        status: The HTTP status.
        code: A stable error code.
        message: A sentence for the user.

    Returns:
        The JSON response.
    """
    return JSONResponse({'error': code, 'message': message}, status_code=status, headers={'x-rr-proxy': 'refused'})


def _label_from_slot(provider: Provider, request: Request) -> Optional[str]:
    """
    The label a client with no hook carries in the provider's own slot.

    Args:
        provider: The provider's catalog entry.
        request: The engine's request.

    Returns:
        The label's text, or None when the slot is empty.
    """
    placement = provider.placement
    if placement.kind == 'header':
        value = request.headers.get(placement.name)
        if value is None:
            return None
        if placement.prefix and value[: len(placement.prefix)].lower() == placement.prefix.lower():
            value = value[len(placement.prefix) :]
        return value.strip() or None
    return request.query_params.get(placement.name) or None


def _upstream_headers(request: Request, provider: Provider, secret: str) -> List[Tuple[str, str]]:
    """
    The headers sent upstream: the engine's, less hop-by-hop and credential-shaped ones, plus the key.

    Args:
        request: The engine's request.
        provider: The provider's catalog entry.
        secret: The real key.

    Returns:
        The header list.
    """
    # Step 1: everything the engine sent that is neither hop-by-hop, nor a
    # credential, nor the provider's own slot, nor ``host`` (httpx sets it)
    drop = HOP_BY_HOP | CREDENTIAL_SHAPED | {'host'}
    if provider.placement.kind == 'header':
        drop = drop | {provider.placement.name.lower()}
    headers = [(k, v) for k, v in request.headers.items() if k.lower() not in drop]

    # Step 2: the real key in the provider's header slot
    if provider.placement.kind == 'header':
        headers.append((provider.placement.name, f'{provider.placement.prefix}{secret}'))
    return headers


def _upstream_query(request: Request, provider: Provider, secret: str) -> str:
    """
    The query string sent upstream, with the key in the provider's query slot.

    Args:
        request: The engine's request.
        provider: The provider's catalog entry.
        secret: The real key.

    Returns:
        The encoded query string, without its ``?``.
    """
    # Step 1: the query as the engine sent it, from the scope: ``request.url``
    # is rebuilt from the decoded path, so a %3F in the path would move into
    # its query. A header placement leaves it exactly as it came
    query = (request.scope.get('query_string') or b'').decode('latin-1')
    if provider.placement.kind != 'query':
        return query

    # Step 2: a query placement replaces whatever the engine put in the slot
    pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != provider.placement.name]
    pairs.append((provider.placement.name, secret))
    return urlencode(pairs)


def _response_headers(headers: Iterable[Tuple[bytes, bytes]]) -> List[Tuple[bytes, bytes]]:
    """
    The upstream's response headers as raw bytes, less hop-by-hop ones, names lowercased.

    Args:
        headers: The upstream's raw headers.

    Returns:
        The header list, ready for an ASGI response.
    """
    return [(k.lower(), v) for k, v in headers if k.lower().decode('latin-1') not in HOP_BY_HOP]


def _tap_accept_encoding(value: Optional[str]) -> str:
    """
    The ``Accept-Encoding`` sent upstream when a usage tap reads the response: only encodings the tap can decode.

    Args:
        value: The engine's own header, or None.

    Returns:
        The engine's list less what the tap cannot read (``br``, ``zstd`` …),
        or ``identity`` when nothing is left.
    """
    if not value:
        return 'identity'
    kept = [part.strip() for part in value.split(',') if part.split(';', 1)[0].strip().lower() in _TAP_ENCODINGS]
    return ', '.join(kept) if kept else 'identity'


def _takes_include_usage(upstream_path: str) -> bool:
    """
    Whether an upstream endpoint accepts ``stream_options.include_usage``.

    Args:
        upstream_path: The path sent upstream, without the provider's prefix.

    Returns:
        True for chat completions and completions; False for everything else,
        the Responses API among them.
    """
    path = upstream_path.split('?', 1)[0].rstrip('/')
    return path.rsplit('/', 1)[-1] == _INCLUDE_USAGE_ENDPOINT


def _rewrite_location(value: str, origin: str, provider: str, proxy_base: str) -> str:
    """
    Point a redirect on the account's own origin back through the proxy.

    A redirect to any other origin is left as it is: the engine follows it
    through open egress, without a key.

    Args:
        value: The upstream's ``Location``.
        origin: The account's upstream origin.
        provider: The provider's catalog name.
        proxy_base: The proxy's base URL as the engine reached it.

    Returns:
        The ``Location`` to relay: as it came when it does not parse
        (``http://a]b/x``, which httpx accepts and ``urlsplit`` refuses).
    """
    # Step 1: an absolute URL on the account's own origin goes through the
    # proxy. A scheme-relative one (``//host/path``) is on the origin's scheme,
    # so it is the same origin when its host is
    try:
        parts = urlsplit(value)
        own = urlsplit(origin)
    except ValueError:
        return value
    if parts.netloc:
        scheme = parts.scheme or own.scheme
        if (scheme.lower(), parts.netloc.lower()) != (own.scheme.lower(), own.netloc.lower()):
            return value
        lead = f'{parts.scheme}:' if parts.scheme else ''
        rest = value[len(f'{lead}//{parts.netloc}') :]
        return f'{proxy_base.rstrip("/")}/h/{provider}/{rest.lstrip("/")}'

    # Step 2: a path on the upstream's root is a path under the provider's prefix
    if value.startswith('/') and not value.startswith('//'):
        return f'/h/{provider}{value}'

    # Step 3: a relative path already resolves under the provider's prefix
    return value


class _RelayedResponse(StreamingResponse):
    """
    The upstream's response on its way to the engine, released however the sending ends.

    Starlette sends ``http.response.start`` before it starts the body. An
    engine that hangs up at that send (the send raises, or the task is
    cancelled) leaves the body generator unstarted, so its ``finally`` never
    runs; this response runs the release itself once the sending is over.
    """

    def __init__(
        self, content: AsyncIterator[bytes], release: Callable[[], Awaitable[None]], *, status_code: int
    ) -> None:
        """
        Args:
            content: The body, relayed as it arrives.
            release: Releases the upstream response and tells the meter; safe to call more than once.
            status_code: The upstream's status.
        """
        super().__init__(content, status_code=status_code)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """
        Send the response, then release the upstream on every path, a failure or cancellation included.

        Raises:
            BaseException: Whatever the sending raised, cancellation included, after the release.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._release()


def create_http_app(
    *,
    identity: Identity,
    catalog: Catalog,
    client: httpx.AsyncClient,
    peer_of: Callable[[Request], Optional[str]] = lambda request: request.client.host if request.client else None,
    meter: Optional[Meter] = None,
) -> FastAPI:
    """
    The relay's ASGI app.

    Args:
        identity: Recognises the calling engine and resolves its labels.
        catalog: Where each provider's key goes.
        client: The upstream client, shared by every request: its pool holds
            the expensive connections to providers. Built with
            ``follow_redirects=False`` and no automatic decompression in play,
            since bodies are relayed raw.
        peer_of: The address a request's connection comes from.
        meter: Called once per request sent on, when its response ends or
            the upstream could not be reached (with the proxy's own status),
            with the grant and what moved. It runs on the proxy's loop and
            must not block; an error in it is logged and never reaches the
            engine.

    Returns:
        The app, to serve on the proxy's own listener.
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route(
        '/h/{provider_name}/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']
    )
    async def relay(provider_name: str, path: str, request: Request) -> Response:
        """Relay one request to its provider with the real key."""
        # Step 1: the provider; the request's time and duration start here
        started, clock = time.time(), time.perf_counter()
        provider = catalog.get(provider_name)
        if provider is None:
            return _error(404, 'unknown_provider', f'The proxy knows no provider named {provider_name!r}')

        # Step 2: the label, from the hook's header or the provider's slot
        text = request.headers.get(CREDENTIAL_HEADER) or _label_from_slot(provider, request)
        if not text:
            return _error(401, 'no_credential', 'The request carries no credential label')
        try:
            label = parse_label(text)
        except LabelError:
            return _error(401, 'bad_credential', 'The request carries a malformed credential label')

        # Step 3: the calling engine, then what its label may reach
        try:
            engine = await identity.engine_for(request.headers.get(ENGINE_HEADER), peer_of(request))
            grant = await identity.grant(engine, label, provider.name)
        except IdentityError as error:
            return _error(error.status, error.code, str(error))
        if grant.provider != provider.name:
            return _error(403, 'wrong_provider', f'Account {label.account!r} is not a {provider.name} account')

        # Step 4: the upstream request. The path is taken raw, so an escaped
        # character (a %2F in an object key) reaches the upstream as the engine
        # sent it; a body streams only when the engine sends one
        raw_path = request.scope.get('raw_path', b'').decode('latin-1') or request.url.path
        prefix = f'/h/{provider.name}/'
        upstream_path = raw_path[len(prefix) :] if raw_path.startswith(prefix) else path
        query = _upstream_query(request, provider, grant.secret)
        url = f'{grant.origin.rstrip("/")}/{upstream_path}' + (f'?{query}' if query else '')
        has_body = (
            request.method not in _BODYLESS
            or 'content-length' in request.headers
            or 'transfer-encoding' in request.headers
        )
        headers = _upstream_headers(request, provider, grant.secret)
        # What the meter books and the audit line names: the control and node
        # from the grant, the target without its query (a query slot holds the key)
        origin, audit_path = _audit_target(url)
        traffic = Traffic(
            provider.name,
            0,
            engine_id=engine.engine_id,
            control_id=grant.control_id,
            node_id=grant.account,
            method=request.method,
            origin=origin,
            path=audit_path,
            started=started,
        )

        def tell() -> None:
            # Once per request, from its end or from a failure to reach the
            # upstream; a meter that fails never reaches the engine
            traffic.duration = time.perf_counter() - clock
            if meter is not None:
                try:
                    meter(grant, traffic)
                except Exception:
                    _log.exception('The egress meter failed for %s', provider.name)

        def unreached(answer: JSONResponse) -> JSONResponse:
            # The proxy's own answer is the status the engine got
            traffic.status = answer.status_code
            tell()
            return answer

        # A tap can read only what it can decode: ask for nothing else
        if provider.usage:
            headers = [(k, v) for k, v in headers if k.lower() != 'accept-encoding']
            headers.append(('accept-encoding', _tap_accept_encoding(request.headers.get('accept-encoding'))))

        # A small streaming JSON request to an OpenAI-compatible endpoint that
        # takes the option is asked to report its usage; any other body
        # streams through untouched
        content = None
        length = request.headers.get('content-length', '')
        prepared_length = 0
        if (
            provider.include_usage
            and request.method == 'POST'
            and _takes_include_usage(upstream_path)
            and request.headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json'
            and length.isdigit()
            and int(length) <= MAX_JSON
        ):
            original = await request.body()
            content = add_stream_usage(original) or original
            headers = [(k, v) for k, v in headers if k.lower() != 'content-length']
            headers.append(('content-length', str(len(content))))
            # Counted once the provider has it (below): a request refused or
            # unreachable before sending sent none of this body
            prepared_length = len(content)
        elif has_body:

            async def counted() -> AsyncIterator[bytes]:
                async for chunk in request.stream():
                    traffic.bytes_out += len(chunk)
                    yield chunk

            content = counted()

        upstream = client.build_request(request.method, url, headers=headers, content=content)

        # Step 5: send; a failure to reach the upstream is the proxy's to report,
        # and still metered and audited: part of the body may have gone out
        try:
            response = await client.send(upstream, stream=True)
            # A prepared body is all on the wire once the provider answers
            traffic.bytes_out += prepared_length
        except DestinationRefused as error:
            return unreached(_error(403, 'destination_refused', str(error)))
        except httpx.TimeoutException:
            return unreached(_error(504, 'upstream_timeout', f'{provider.name} did not answer in time'))
        except httpx.TransportError:
            return unreached(_error(502, 'upstream_unreachable', f'{provider.name} could not be reached'))

        # Step 6: the response, relayed raw as it arrives. The tap reads each
        # chunk before it is sent on; the upstream connection is released
        # and the meter told however the engine's side ends
        traffic.status = response.status_code
        tap = None
        released = False

        async def release() -> None:
            # Once only: the body's end, the response's own end and a failure
            # building it each call it, and the meter is told once per request
            nonlocal released
            if released:
                return
            released = True
            # Shielded: an engine that hangs up cancels this task, and the
            # upstream must still be released and the traffic still metered
            with anyio.CancelScope(shield=True):
                await response.aclose()
            # A tap that fails costs the usage, never the meter's bytes; the
            # body it read is never logged
            if tap is not None:
                try:
                    traffic.usage = tap.finish()
                except Exception as error:
                    _log.debug('The %s usage tap failed: %s', provider.name, type(error).__name__)
            tell()

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw():
                    traffic.bytes_in += len(chunk)
                    # Fed before the yield: an engine that hangs up while this
                    # waits there closes the generator at the yield, and the
                    # provider has billed the usage in this chunk all the same
                    if tap is not None:
                        tap.feed(chunk)
                    yield chunk
            finally:
                await release()

        try:
            tap = make_tap(
                provider.usage,
                provider.name,
                response.headers.get('content-type', ''),
                response.headers.get('content-encoding', ''),
            )

            # Repeated headers (several Set-Cookie) are kept: the raw list, not a dict;
            # a redirect on the account's own origin comes back through the proxy
            raw = _response_headers(response.headers.raw)
            proxy_base = str(request.base_url)
            raw = [
                (k, _rewrite_location(v.decode('latin-1'), grant.origin, provider.name, proxy_base).encode('latin-1'))
                if k == b'location'
                else (k, v)
                for k, v in raw
            ]
            relayed = _RelayedResponse(body(), release, status_code=response.status_code)
            relayed.raw_headers = raw
        except BaseException:
            # The provider has answered but nothing reaches the engine: the
            # upstream is still released and the request still metered
            await release()
            raise
        return relayed

    return app


class _PublicBackend(httpcore.AsyncNetworkBackend):
    """
    Opens upstream connections to public addresses only, and to the very address it checked.

    Each name is resolved once, here, and checked as the CONNECT listener
    checks a destination (:func:`resolve_destination`); the connection opens
    to an address that passed, so a name cannot be re-pointed between the
    check and the connection. TLS still names and verifies the URL's host:
    httpcore starts it on the returned stream with that name.
    """

    def __init__(
        self,
        extra_refused: Iterable[str] = (),
        *,
        resolver: Resolver = socket.getaddrinfo,
        inner: Optional[httpcore.AsyncNetworkBackend] = None,
    ) -> None:
        """
        Args:
            extra_refused: The cluster's pod and service ranges, refused as well.
            resolver: ``socket.getaddrinfo`` or a stand-in.
            inner: The backend that opens the connection; httpcore's anyio one by default.
        """
        self._refused = tuple(extra_refused)
        self._resolver = resolver
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Optional[Iterable[Any]] = None,
    ) -> httpcore.AsyncNetworkStream:
        """
        Resolve and check the host, then connect to the first address that answers.

        Args:
            host: The upstream's host, as the URL names it.
            port: The upstream's port.
            timeout: The connect timeout. It bounds the name's resolution, and
                each address's connect gets what remains of it.
            local_address: The local address to connect from.
            socket_options: Options for the socket.

        Returns:
            The connected stream.

        Raises:
            DestinationRefused: The host does not resolve, or an address it resolves to is refused.
            httpcore.ConnectTimeout: The host did not resolve within the timeout,
                or the last address tried did not answer within what remained.
            httpcore.ConnectError: No address answered.
        """
        # Step 1: resolve and check, on the proxy's worker pool (resolution
        # blocks). The connect timeout bounds the lookup as well: httpcore sets
        # no deadline of its own around this call, so a stalled resolver would
        # otherwise hold the request past it
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            addresses = await asyncio.wait_for(
                loop.run_in_executor(
                    None, lambda: resolve_destination(host, port, extra_refused=self._refused, resolver=self._resolver)
                ),
                timeout,
            )
        except asyncio.TimeoutError:
            raise httpcore.ConnectTimeout(f'{host} did not resolve within the connect timeout') from None
        remaining = None if timeout is None else max(timeout - (loop.time() - started), 0.0)

        # Step 2: connect to a checked address, never to the name again
        failure: Optional[Exception] = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    str(address), port, timeout=remaining, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as error:
                failure = error
        raise failure or httpcore.ConnectError(f'{host} has no address to connect to')

    async def connect_unix_socket(
        self, path: str, timeout: Optional[float] = None, socket_options: Optional[Iterable[Any]] = None
    ) -> httpcore.AsyncNetworkStream:
        """
        Refused: an upstream is reached over TCP only.

        Raises:
            DestinationRefused: Always.
        """
        raise DestinationRefused('The proxy reaches an upstream over TCP only')

    async def sleep(self, seconds: float) -> None:
        """Wait between connection retries, as the inner backend waits."""
        await self._inner.sleep(seconds)


class _PublicTransport(httpx.AsyncHTTPTransport):
    """The upstream transport when only public addresses may be reached, and only over TLS."""

    def __init__(self, *, http2: bool, verify: object, limits: httpx.Limits, extra_refused: Iterable[str]) -> None:
        """
        Args:
            http2: Use HTTP/2 where the provider offers it.
            verify: TLS verification: True, or an ``ssl.SSLContext``.
            limits: The pool's limits.
            extra_refused: The cluster's pod and service ranges, refused as well.
        """
        super().__init__(verify=verify, http2=http2, limits=limits, trust_env=False)
        # httpx's transport takes no network backend: its pool is built again,
        # with the same settings and the checking backend
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=verify, trust_env=False),
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=True,
            http2=http2,
            network_backend=_PublicBackend(extra_refused),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """
        Send a request over TLS; plain http would carry the real key in the clear.

        Raises:
            DestinationRefused: The URL is not https (or wss).
        """
        if request.url.scheme not in ('https', 'wss'):
            raise DestinationRefused(
                f'The proxy sends a key over TLS only, not to {request.url.scheme}://{request.url.host}'
            )
        return await super().handle_async_request(request)


def create_upstream_client(
    *,
    http2: bool = True,
    verify: object = True,
    public_only: bool = False,
    extra_refused: Iterable[str] = (),
) -> httpx.AsyncClient:
    """
    The client the relay sends upstream with, one per proxy.

    Args:
        http2: Use HTTP/2 where the provider offers it (needs the ``h2`` package).
        verify: TLS verification: True, or an ``ssl.SSLContext`` shared by the process.
        public_only: Reach public addresses only, over TLS. The server turns it
            on in the cloud, where an account names its own origin and the
            proxy's pod can reach the metadata address and the cluster's own
            services. Each host is resolved once, checked as the CONNECT
            listener checks one, and connected to at an address that passed;
            a refusal reaches the engine as ``403 destination_refused``. Off,
            an OSS or on-prem install's accounts may name a server on its own
            network (a local model server, a Qdrant on the LAN).
        extra_refused: With ``public_only``, the cluster's pod and service
            ranges, refused as well.

    Returns:
        The client.
    """
    try:
        import h2  # noqa: F401
    except ImportError:
        http2 = False
    limits = httpx.Limits(max_connections=None, max_keepalive_connections=200, keepalive_expiry=60.0)
    transport = (
        _PublicTransport(http2=http2, verify=verify, limits=limits, extra_refused=extra_refused)
        if public_only
        else None
    )
    return httpx.AsyncClient(
        http2=http2,
        verify=verify,
        follow_redirects=False,
        timeout=DEFAULT_TIMEOUT,
        limits=limits,
        trust_env=False,
        transport=transport,
    )
