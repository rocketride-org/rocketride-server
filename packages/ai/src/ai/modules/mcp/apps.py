# Copyright 2026 Aparavi Software AG. MIT License.
"""MCP Apps (io.modelcontextprotocol/ui): embedded widget resources.

Widgets are single-file HTML bundles built by ``builder mcp-widgets:build``
from the vite workspace embedded at ``apps/`` next to this module, straight
into ``apps/dist/`` (the ai:build syncDir carries only that dist into the
server dist — the workspace's sources and node_modules are excluded). Each widget is served as
a ``ui://`` resource with the profile mimeType; tools opt in by registering
with ``ui_resource_uri`` (see tooling.py). Hosts without the UI extension see
the plain JSON tool results, unchanged.

The upload door every ``upload_file`` link points at lives here too (plan 4.4):
``PUT /mcp/upload/{nonce}``, for ``curl``, the dropper widget and Claude's file
transfers alike. The request carries no credential: the single-use link the
registry issued is the whole authorization. The route writes the body into the
store at the link's one path, as the caller the link was issued to, with the
Store's streaming writes (``open_write``, ``write_chunk``, ``close_write``), so
an upload of up to 500 MB is never held whole in memory. This is the ONE HTTP
door the DAP-only rule admits (plan 3.5), scoped to the MCP app surface;
identical on OSS.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable, List, Optional, Set
from urllib.parse import urlsplit

import mcp.types as types
from fastapi.responses import JSONResponse, Response
from starlette.requests import Request

from ai.web.response import ResultSuccess, error

from . import identity
from .registry import TaskRegistry

logger = logging.getLogger(__name__)

UI_MIME_TYPE = 'text/html;profile=mcp-app'
UI_EXTENSION_ID = 'io.modelcontextprotocol/ui'
# ChatGPT's alias for the widget domain (its docs: a compatibility alias for _meta.ui.domain).
OPENAI_WIDGET_DOMAIN_KEY = 'openai/widgetDomain'

DROPPER_URI = 'ui://rocketride/dropper.html'

_APPS_DIST = Path(__file__).parent / 'apps' / 'dist'


@dataclass(frozen=True)
class AppSpec:
    uri: str
    filename: str
    title: str
    needs_engine_origin: bool = False


APPS: List[AppSpec] = [
    AppSpec(
        uri=DROPPER_URI,
        filename='dropper.html',
        title='Drop a file',
        needs_engine_origin=True,
    ),
]


def extension_capability() -> dict:
    return {'mimeTypes': [UI_MIME_TYPE]}


def available_apps(apps_dir: Optional[Path] = None) -> List[AppSpec]:
    """Specs whose built HTML bundle actually exists on disk."""
    base = apps_dir if apps_dir is not None else _APPS_DIST
    return [spec for spec in APPS if (base / spec.filename).is_file()]


def spec_for_uri(uri: str) -> Optional[AppSpec]:
    """The registered spec for a ``ui://`` URI, or None."""
    return next((spec for spec in APPS if spec.uri == uri), None)


def origin_of(url: Optional[str]) -> Optional[str]:
    """Return ``scheme://host[:port]`` for an http(s) URL, or None.

    A CSP source must be a bare origin, and the engine URL can carry a path or
    userinfo when ``RR_MCP_ENGINE_URI`` is set by hand. The host is lowercased,
    userinfo, path, query and fragment are dropped, and a default port (80 for
    http, 443 for https) is left out. Anything that is not an http or https URL
    with a host, or has a bad port, gives None.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or '').lower()
    if scheme not in ('http', 'https') or not host:
        return None
    if ':' in host:
        host = f'[{host}]'
    if port is None or (scheme, port) in (('http', 80), ('https', 443)):
        return f'{scheme}://{host}'
    return f'{scheme}://{host}:{port}'


def ui_meta(spec: AppSpec, engine_origin: Optional[str], mcp_origin: Optional[str], ui_domain: Optional[str]) -> dict:
    """The ``_meta`` value for one widget resource.

    The same value goes on the ``resources/list`` entry and on the
    ``resources/read`` content item, so the two never differ. Hosts that follow
    the MCP Apps spec, ChatGPT among them, read it from the read result.

    Every widget declares a CSP. The bundles are single files with no outside
    scripts, styles, fonts or frames, so ``resourceDomains`` is empty, and
    ``frameDomains`` and ``baseUriDomains`` are left out so the host's default
    of none applies. Only the dropper talks to the network: it uploads to
    ``/mcp/upload/{nonce}`` on THIS server (``mcp_origin``), and the engine origin
    stays listed (plan 3.7). The two are one origin on an engine that mounts its
    own MCP module and differ when ``rocketride_uri`` names another engine, so
    its ``connectDomains`` holds each of them once, in that order.

    ``ui_domain`` (``MCP_UI_DOMAIN``) goes only under ChatGPT's own key,
    ``openai/widgetDomain``, never as ``ui.domain``: each host has its own
    domain format, and Claude shows an error instead of the app when
    ``ui.domain`` is not its hash of the connector URL. Hosts other than
    ChatGPT get no domain and use their default sandbox origin.
    """
    connect: List[str] = []
    if spec.needs_engine_origin:
        for url in (engine_origin, mcp_origin):
            origin = origin_of(url)
            if origin and origin not in connect:
                connect.append(origin)
    meta: dict = {'ui': {'csp': {'connectDomains': connect, 'resourceDomains': []}}}
    if ui_domain:
        meta[OPENAI_WIDGET_DOMAIN_KEY] = ui_domain
    return meta


def list_ui_resources(
    apps_dir: Optional[Path] = None,
    engine_origin: Optional[str] = None,
    mcp_origin: Optional[str] = None,
    ui_domain: Optional[str] = None,
) -> List[types.Resource]:
    """List the widget resources, each with the ``_meta`` its read result carries (``ui_meta``)."""
    return [
        types.Resource(
            uri=spec.uri,
            name=spec.title,
            mime_type=UI_MIME_TYPE,
            meta=ui_meta(spec, engine_origin, mcp_origin, ui_domain),
        )
        for spec in available_apps(apps_dir)
    ]


# Widget bundles are static after the build; cache reads per path with the
# mtime in the value, so the request path skips repeated blocking file I/O
# while a rebuilt bundle still invalidates naturally. Bounded by the number
# of specs (one entry per widget path).
_HTML_CACHE: dict = {}


def read_ui_resource(uri: str, apps_dir: Optional[Path] = None) -> Optional[str]:
    """Return the widget HTML for ``uri``, or None if unknown/not built."""
    base = apps_dir if apps_dir is not None else _APPS_DIST
    for spec in APPS:
        if spec.uri == uri:
            path = base / spec.filename
            try:
                mtime_ns = path.stat().st_mtime_ns
            except OSError:
                continue
            cached = _HTML_CACHE.get(str(path))
            if cached is None or cached[0] != mtime_ns:
                cached = (mtime_ns, path.read_text(encoding='utf-8'))
                _HTML_CACHE[str(path)] = cached
            return cached[1]
    return None


# ----------------------------------------------------------------------------
# Upload route: PUT or POST /mcp/upload/{nonce}
# ----------------------------------------------------------------------------

# The one public descendant of /mcp. It is registered AHEAD of the MCP Mount
# (Starlette matches routes in order), so a request to it never reaches
# handle_mcp -- and it is listed public because the request carries no
# credential: the link's nonce is its whole authorization, and AuthMiddleware
# would otherwise answer 401 before the nonce is ever looked at. See
# __init__.initModule step 4.
UPLOAD_PATH = '/mcp/upload/{nonce}'

# The store takes the body in writes of at most this much, so an upload is never held whole in memory.
WRITE_BYTES = 1024 * 1024

# How long an upload's answer waits for its engine client to close; a slower close finishes in the background.
CLOSE_TIMEOUT_SECONDS = 5

_GONE = 'This upload link is unknown, already used or expired. Call upload_file again for a new one.'


class UploadTooLarge(Exception):
    """More bytes arrived than the upload may carry (answered 413)."""


def upload_url(base_url: str, nonce: str) -> str:
    """The upload link for ``nonce`` on THIS MCP server's own origin (``identity.MCP_ORIGIN``)."""
    return f'{str(base_url).rstrip("/")}{UPLOAD_PATH.format(nonce=nonce)}'


async def save_stream(
    sdk: Any, path: str, chunks: AsyncIterator[bytes], *, max_bytes: int, size: Optional[int] = None
) -> int:
    """Stream ``chunks`` into the store at ``path`` as the SDK client's caller; return the bytes stored.

    The Store's streaming writes carry it: ``fs_open`` in write mode is its ``open_write``, each
    ``fs_write`` one ``write_chunk`` of at most ``WRITE_BYTES``, and ``fs_close`` the commit. A
    write that stops before its end (over ``max_bytes``, not the ``size`` an app declared, a client
    that hung up, a store error) is discarded, and the file keeps what it had.

    Raises:
        UploadTooLarge: More than ``max_bytes`` arrived.
        ValueError: ``size`` was declared and a different number of bytes arrived.
    """
    handle = (await sdk.fs_open(path, 'w'))['handle']
    written, buffer = 0, bytearray()
    try:
        async for chunk in chunks:
            written += len(chunk)
            if written > max_bytes:
                raise UploadTooLarge(f'The file is over the {max_bytes}-byte limit.')
            buffer += chunk
            if len(buffer) >= WRITE_BYTES:
                await sdk.fs_write(handle, bytes(buffer))
                buffer.clear()
        if size is not None and written != size:
            raise ValueError(f'{written} bytes arrived, not the {size} the app declared')
        if buffer:
            await sdk.fs_write(handle, bytes(buffer))
    except BaseException:
        with contextlib.suppress(Exception):
            await sdk.fs_close(handle, 'w', discard=True)
        raise
    await sdk.fs_close(handle, 'w')
    return written


def _mime_of(request: Request) -> str:
    """The request's media type, parameters stripped and lower-cased."""
    return (request.headers.get('content-type') or '').split(';')[0].strip().lower()


def _declared_length(request: Request) -> Optional[int]:
    """The ``Content-Length`` the request declares, or None (absent or malformed: the byte count decides)."""
    try:
        return int(request.headers['content-length'])
    except (KeyError, ValueError):
        return None


_PENDING_CLOSES: Set[asyncio.Task] = set()


def _finish_background_close(task: asyncio.Task) -> None:
    _PENDING_CLOSES.discard(task)
    if not task.cancelled():
        exc = task.exception()
        if exc is not None:
            logger.error('failed to close the upload route engine client', exc_info=exc)


async def _close_bounded(per_request: Any) -> None:
    """Await ``per_request.close()`` up to ``CLOSE_TIMEOUT_SECONDS``, shielding teardown."""
    close_task = asyncio.create_task(per_request.close())
    _PENDING_CLOSES.add(close_task)
    close_task.add_done_callback(_finish_background_close)
    try:
        await asyncio.wait_for(asyncio.shield(close_task), timeout=CLOSE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning('timed out closing the upload route engine client; finishing teardown in background')
    except Exception:  # noqa: BLE001 - logged by _finish_background_close; one failed close must not skip the rest
        pass


async def handle_upload(request: Request, engine_factory: Callable[[], Any], tasks: TaskRegistry) -> Response:
    """Serve ``PUT`` or ``POST /mcp/upload/{nonce}``: store the request body at the link's one path.

    1. Refuse what is not the file, without using the link: a query string (the link takes no
       parameters, so neither a path nor a credential can ride it), a multipart form, or a
       declared length over the link's limit. A link that is unknown, used or expired is 404.
    2. Use the link: one link, one upload, whatever happens next.
    3. Write the body into the store as the caller the link was issued to, through the engine
       client factory a tool call uses, so the write is theirs on the wire and against their rights.
    4. Answer ``{status: 'OK', data: {path, bytes}}`` once the whole file is stored, and note the
       upload for the app's retry that confirms a file transfer.

    Args:
        request: The incoming request; ``nonce`` is its path parameter.
        engine_factory: ``__init__._make_engine_factory``'s closure.
        tasks: The server's registry, which issued the link.

    Returns:
        Response: A JSON envelope; errors use the engine's error envelope.
    """
    if request.url.query:
        return error('The upload link takes no parameters: send the file as the body to the link as given.')
    nonce = str(request.path_params.get('nonce') or '')
    link = tasks.upload_link(nonce)
    if link is None:
        return error(_GONE, httpStatus=404)
    if _mime_of(request) == 'multipart/form-data':
        return error(
            "Send the file itself as the request body, not a form: curl -T <file> '<upload_url>'.", httpStatus=415
        )
    declared = _declared_length(request)
    if declared is not None and declared > link.max_bytes:
        return error(f'The file is over the {link.max_bytes}-byte limit of this link.', httpStatus=413)
    tasks.redeem_upload_link(nonce)  # used from here on; nothing was awaited since the look above

    auth_token = identity.CALLER_AUTH.set(link.caller_auth)
    bucket: list = []
    clients_token = identity.REQUEST_CLIENTS.set(bucket)
    try:
        stored = await engine_factory().with_sdk(
            lambda sdk: save_stream(sdk, link.path, request.stream(), max_bytes=link.max_bytes, size=link.size)
        )
    except UploadTooLarge as exc:
        return error(f'{exc} Nothing was saved, and this link is used: call upload_file again.', httpStatus=413)
    except Exception as exc:  # noqa: BLE001 - the store refused the write, or the body could not be read
        return error(f'Nothing was saved ({exc}), and this link is used: call upload_file again.')
    finally:
        try:
            for per_request in bucket:
                await _close_bounded(per_request)
        finally:
            identity.REQUEST_CLIENTS.reset(clients_token)
            identity.CALLER_AUTH.reset(auth_token)
    tasks.record_upload(link, stored)
    return JSONResponse(content=ResultSuccess(data={'path': link.path, 'bytes': stored}).model_dump(exclude_none=True))


def register_upload_route(server: Any, engine_factory: Callable[[], Any], tasks: TaskRegistry) -> None:
    """Register ``PUT`` and ``POST /mcp/upload/{nonce}`` as a public route on ``server``.

    Public because the request carries no credential; ``handle_upload`` checks the link itself.
    Must run BEFORE the MCP Mount is appended so the router reaches this route first.

    Args:
        server: The WebServer (or test double) exposing ``add_route``.
        engine_factory: The module's engine-client factory.
        tasks: The module's registry, the issuer of upload links.
    """

    async def mcp_upload(request: Request) -> Response:
        return await handle_upload(request, engine_factory, tasks)

    server.add_route(UPLOAD_PATH, mcp_upload, ['PUT', 'POST'], public=True)
