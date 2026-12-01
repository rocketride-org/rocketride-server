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

Redirect rewriting, the usage taps, ``stream_options.include_usage``, OAuth
refresh and re-signing are added with E3 (plan §15).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import AsyncIterator, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit

import anyio
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .catalog import Catalog, Provider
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


@dataclass
class Traffic:
    """
    What one relayed request moved, handed to the meter when its response ends.

    Attributes:
        provider: The provider's catalog name.
        status: The upstream's status.
        bytes_out: Request body bytes sent upstream.
        bytes_in: Response body bytes relayed back, as they travelled (encoded).
        usage: The provider's own token counts, when a tap could read them.
    """

    provider: str
    status: int
    bytes_out: int = 0
    bytes_in: int = 0
    usage: Optional[Usage] = None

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


#: Called once per relayed request, when its response ends: (the grant, the traffic).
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
    # Step 1: a header placement leaves the query exactly as it came
    if provider.placement.kind != 'query':
        return request.url.query

    # Step 2: a query placement replaces whatever the engine put in the slot
    pairs = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True) if k != provider.placement.name]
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
        The ``Location`` to relay.
    """
    # Step 1: an absolute URL on the account's own origin goes through the proxy
    parts = urlsplit(value)
    if parts.scheme and parts.netloc:
        own = urlsplit(origin)
        if (parts.scheme.lower(), parts.netloc.lower()) != (own.scheme.lower(), own.netloc.lower()):
            return value
        rest = value[len(f'{parts.scheme}://{parts.netloc}') :]
        return f'{proxy_base.rstrip("/")}/h/{provider}/{rest.lstrip("/")}'

    # Step 2: a path on the upstream's root is a path under the provider's prefix
    if value.startswith('/') and not value.startswith('//'):
        return f'/h/{provider}{value}'

    # Step 3: a relative path already resolves under the provider's prefix
    return value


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
        meter: Called once per relayed request when its response ends, with
            the grant and what moved. It runs on the proxy's loop and must
            not block; an error in it is logged and never reaches the engine.

    Returns:
        The app, to serve on the proxy's own listener.
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route(
        '/h/{provider_name}/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS']
    )
    async def relay(provider_name: str, path: str, request: Request) -> Response:
        """Relay one request to its provider with the real key."""
        # Step 1: the provider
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
        traffic = Traffic(provider.name, 0)

        # A tap can read only what it can decode: ask for nothing else
        if provider.usage:
            headers = [(k, v) for k, v in headers if k.lower() != 'accept-encoding']
            headers.append(('accept-encoding', _tap_accept_encoding(request.headers.get('accept-encoding'))))

        # A small streaming JSON request to an OpenAI-compatible API is asked to
        # report its usage; any other body streams through untouched
        content = None
        length = request.headers.get('content-length', '')
        if (
            provider.include_usage
            and request.method == 'POST'
            and request.headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json'
            and length.isdigit()
            and int(length) <= MAX_JSON
        ):
            original = await request.body()
            content = add_stream_usage(original) or original
            headers = [(k, v) for k, v in headers if k.lower() != 'content-length']
            headers.append(('content-length', str(len(content))))
            traffic.bytes_out = len(content)
        elif has_body:

            async def counted() -> AsyncIterator[bytes]:
                async for chunk in request.stream():
                    traffic.bytes_out += len(chunk)
                    yield chunk

            content = counted()

        upstream = client.build_request(request.method, url, headers=headers, content=content)

        # Step 5: send; a failure to reach the upstream is the proxy's to report
        try:
            response = await client.send(upstream, stream=True)
        except httpx.TimeoutException:
            return _error(504, 'upstream_timeout', f'{provider.name} did not answer in time')
        except httpx.TransportError:
            return _error(502, 'upstream_unreachable', f'{provider.name} could not be reached')

        # Step 6: the response, relayed raw as it arrives. The tap reads each
        # chunk after it has been sent on; the upstream connection is released
        # and the meter told however the engine's side ends
        traffic.status = response.status_code
        tap = make_tap(
            provider.usage,
            provider.name,
            response.headers.get('content-type', ''),
            response.headers.get('content-encoding', ''),
        )

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw():
                    traffic.bytes_in += len(chunk)
                    yield chunk
                    if tap is not None:
                        tap.feed(chunk)
            finally:
                # Shielded: an engine that hangs up cancels this task, and the
                # upstream must still be released and the traffic still metered
                with anyio.CancelScope(shield=True):
                    await response.aclose()
                if tap is not None:
                    traffic.usage = tap.finish()
                if meter is not None:
                    try:
                        meter(grant, traffic)
                    except Exception:
                        _log.exception('The egress meter failed for %s', provider.name)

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
        relayed = StreamingResponse(body(), status_code=response.status_code)
        relayed.raw_headers = raw
        return relayed

    return app


def create_upstream_client(*, http2: bool = True, verify: object = True) -> httpx.AsyncClient:
    """
    The client the relay sends upstream with, one per proxy.

    Args:
        http2: Use HTTP/2 where the provider offers it (needs the ``h2`` package).
        verify: TLS verification: True, or an ``ssl.SSLContext`` shared by the process.

    Returns:
        The client.
    """
    try:
        import h2  # noqa: F401
    except ImportError:
        http2 = False
    return httpx.AsyncClient(
        http2=http2,
        verify=verify,
        follow_redirects=False,
        timeout=DEFAULT_TIMEOUT,
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=200, keepalive_expiry=60.0),
        trust_env=False,
    )
