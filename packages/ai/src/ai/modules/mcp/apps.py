# Copyright 2026 Aparavi Software AG. MIT License.
"""MCP Apps (io.modelcontextprotocol/ui): embedded widget resources.

Widgets are single-file HTML bundles built by ``builder mcp-widgets:build``
from the vite workspace embedded at ``apps/`` next to this module, straight
into ``apps/dist/`` (the ai:build syncDir carries only that dist into the
server dist — the workspace's sources and node_modules are excluded). Each widget is served as
a ``ui://`` resource with the profile mimeType; tools opt in by registering
with ``ui_resource_uri`` (see tooling.py). Hosts without the UI extension see
the plain JSON tool results, unchanged.

The dropper widget's upload door lives here too (plan 3.7): ``POST
/mcp/upload/{nonce}``. The widget runs in the host's sandbox and holds no
platform credential, so the request carries none -- the one-time nonce
``run_dropper_pipe`` minted is the whole authorization. The route redeems
it against the session's task tracker and forwards the bytes INTO that task
over the caller's own engine client (open -> write -> close on the caller's
control, which is what the SDK's ``send`` is), so ``spend.check`` bills the
caller exactly as a DAP call would. Before it forwards, the route asks the
engine ONCE whether the control id the nonce names is still live
(``get_task_status``), since a run restarted or terminated outside MCP never
reaches the tracker. This is the ONE HTTP door the DAP-only
rule admits (plan 3.5), scoped to the MCP app surface; identical on OSS.
"""

import asyncio
import logging
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import mcp.types as types
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile
from starlette.requests import Request

from ai.web.response import ResultError, ResultSuccess, error, formatException

from . import identity
from .errors import HARD_EXC_NAMES
from .registry import TaskRegistry, UploadLinksFull

logger = logging.getLogger(__name__)

UI_MIME_TYPE = 'text/html;profile=mcp-app'
UI_EXTENSION_ID = 'io.modelcontextprotocol/ui'
# ChatGPT's alias for the widget domain (its docs: a compatibility alias for _meta.ui.domain).
OPENAI_WIDGET_DOMAIN_KEY = 'openai/widgetDomain'

PIPELINES_TABLE_URI = 'ui://rocketride/pipelines-table.html'
DROPPER_URI = 'ui://rocketride/dropper.html'
TRACE_VIEWER_URI = 'ui://rocketride/trace-viewer.html'

_APPS_DIST = Path(__file__).parent / 'apps' / 'dist'


@dataclass(frozen=True)
class AppSpec:
    uri: str
    filename: str
    title: str
    needs_engine_origin: bool = False


APPS: List[AppSpec] = [
    AppSpec(
        uri=PIPELINES_TABLE_URI,
        filename='pipelines-table.html',
        title='Running pipelines',
    ),
    AppSpec(
        uri=DROPPER_URI,
        filename='dropper.html',
        title='Drop files',
        needs_engine_origin=True,
    ),
    AppSpec(
        uri=TRACE_VIEWER_URI,
        filename='trace-viewer.html',
        title='Pipeline trace',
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
# Upload route: POST /mcp/upload/{nonce}
# ----------------------------------------------------------------------------

# The one public descendant of /mcp. It is registered AHEAD of the MCP Mount
# (Starlette matches routes in order), so a request to it never reaches
# handle_mcp -- and it is listed public because the widget sends no
# credential: AuthMiddleware would otherwise answer 401 before the nonce is
# ever looked at. See __init__.initModule step 4.
UPLOAD_PATH = '/mcp/upload/{nonce}'

# A query-string credential is refused outright on this door, as the task
# data door and auth.authorize refuse it: the nonce IS the authorization and
# nothing else may ride the URL.
_REFUSED_QUERY_NAMES = frozenset({'auth', 'token'})

# Hard cap on one upload request, enforced BEFORE anything is buffered: the
# declared Content-Length is checked first, then the body is counted as it
# streams in and cut off at the cap (a chunked or under-declared body cannot
# get past it). The route holds a whole request in memory to forward it,
# and a nonce holder could otherwise send any size and each accepted upload
# mints the next link. The task data door streams and carries no cap of its
# own, so the value is this module's.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

# Wall-clock budget for the one liveness lookup the route makes before it
# forwards (the SDK's request carries no deadline of its own). A lookup that
# runs past it is a status call that got no answer: 503, nonce kept.
LIVENESS_TIMEOUT_SECONDS = 5

# Wall-clock budget for forwarding one upload part into the engine, matching the
# execution tools' per-call budget (tools/execution.py: DEFAULT_TIMEOUT_SECONDS).
FORWARD_TIMEOUT_SECONDS = 120

# Wall-clock budget for awaiting per-request client teardown before returning
# the HTTP response; any slow close continues in the background so a stalled
# socket's close handshake cannot hold the response open.
CLOSE_TIMEOUT_SECONDS = 5

# The code the engine's refusal of a gone control id carries (the task
# server's ``TaskError.PERMISSION_DENIED``): the one refusal that means the run ended
_GONE_CODE = 'TASK_PERMISSION_DENIED'


class UploadTooLarge(Exception):
    """The request body exceeds ``MAX_UPLOAD_BYTES`` (answered 413)."""


class LivenessUnknown(Exception):
    """The status lookup did not say the run is gone: no answer, or an engine error other than the coded refusal (answered 503, nonce kept)."""


class ForwardUnanswered(Exception):
    """Every forwarded part failed without an engine answer (transport or timeout); answered 503 without restoring the nonce because processing may have occurred."""


def upload_url(base_url: str, nonce: str) -> str:
    """Compose the widget's upload URL for ``nonce`` on THIS MCP server's origin.

    Args:
        base_url: The MCP server's own public origin (``identity.MCP_ORIGIN``,
            resolved once by ``__init__._resolve_mcp_origin``) -- the only
            server holding the nonce, so never the engine origin.
        nonce: A nonce from ``TaskRegistry.issue_upload_nonce``.

    Returns:
        str: ``{origin}/mcp/upload/{nonce}``; the nonce is the only
            URL-carried value and it is single-use.
    """
    return f'{str(base_url).rstrip("/")}{UPLOAD_PATH.format(nonce=nonce)}'


def _mime_of(request: Request) -> str:
    """The request's media type, parameters stripped and lower-cased."""
    return (request.headers.get('content-type') or 'application/octet-stream').split(';')[0].strip().lower()


def _filename_of(request: Request) -> str:
    """The ``Content-Disposition`` filename of a raw-body upload, else a generated one."""
    disposition = request.headers.get('content-disposition') or ''
    for part in disposition.split(';'):
        name, sep, value = part.strip().partition('=')
        if sep and name.strip().lower() == 'filename':
            value = value.strip().strip('"')
            if value:
                return value
    return f'content-{uuid.uuid4()}'


def _capped(request: Request) -> Request:
    """The same request, with its body counted and cut off at ``MAX_UPLOAD_BYTES``.

    Wraps the ASGI ``receive`` so BOTH read paths (``body()`` for a raw
    upload, ``form()`` for multipart, which spools every file part) stop
    before the cap is exceeded instead of buffering first and measuring
    after. ``Content-Length`` is checked by the caller beforehand; this is
    the guard for bodies that declare nothing or lie.
    """
    seen = 0

    async def receive() -> Any:
        nonlocal seen
        message = await request.receive()
        if message.get('type') == 'http.request':
            seen += len(message.get('body') or b'')
            if seen > MAX_UPLOAD_BYTES:
                raise UploadTooLarge(seen)
        return message

    return Request(request.scope, receive)


def _refusal(mcp_origin: str, status: int, error_body: Dict[str, Any], nonce: Optional[str]) -> Response:
    """An error envelope that still leaves the widget a link to retry with.

    ``nonce`` is the one live for the run: the unspent one when the request
    was refused before any read (a declared length over the cap) or put back
    after a status lookup that got no answer (503), a fresh one
    when the request spent its nonce (a body cut off mid-stream, a body that
    could not be read); ``None`` when the run has left the tracker or a fresh
    launch replaced it, and there is nothing further to authorize.
    """
    content = ResultError(error=error_body).model_dump(exclude_none=True)
    if nonce:
        content['upload_url'] = upload_url(mcp_origin, nonce)
    return JSONResponse(content=content, status_code=status)


def _too_large(mcp_origin: str, nonce: Optional[str]) -> Response:
    """The 413 envelope: the byte limit, and the link to retry with once the upload is split."""
    message = f'the upload exceeds the {MAX_UPLOAD_BYTES} byte limit of this door; split it into smaller uploads'
    return _refusal(mcp_origin, 413, {'error': message}, nonce)


def _replacement_nonce(tasks: TaskRegistry, address: str, caller_auth: Optional[str], instance: str) -> Optional[str]:
    """The next nonce for a redeemed one -- only while the run it named is still the one tracked.

    A fresh launch that took the address over meanwhile gets no link: it
    would carry this request's caller into a run that is not theirs. Nor
    does a run whose link went unused so long that it lost its slot while
    every slot is taken (``UploadLinksFull``): the request is answered, and
    ``run_dropper_pipe`` with ``use_existing`` asks for a link again.
    """
    try:
        return tasks.issue_upload_nonce(address, caller_auth, instance=instance)
    except (KeyError, UploadLinksFull):
        return None


def _declared_too_large(request: Request) -> bool:
    """True when ``Content-Length`` already exceeds the cap (refused before any read)."""
    try:
        return int(request.headers.get('content-length') or 0) > MAX_UPLOAD_BYTES
    except ValueError:  # a malformed header is left to the body counter
        return False


def _is_unanswered(exc: BaseException) -> bool:
    """True when ``exc`` means the status call never got the engine's answer.

    The module's hard-failure classes (``errors.HARD_EXC_NAMES``: connection,
    authentication, timeout) plus the two SDK ``RuntimeError`` forms raised
    BEFORE any response arrives: ``Server is not connected`` and ``Request
    failed: ...``. Every other exception is the engine's own refusal, which
    the SDK's ``call`` raises as a ``RuntimeError`` carrying the server's
    message.
    """
    if isinstance(exc, (ConnectionError, TimeoutError)) or type(exc).__name__ in HARD_EXC_NAMES:
        return True
    message = str(exc).lower()
    return type(exc) is RuntimeError and ('not connected' in message or message.startswith('request failed:'))


def _is_gone_refusal(exc: BaseException) -> bool:
    """True when ``exc`` is the engine's refusal of a control id it no longer serves to this caller.

    The task server's control lookup refuses a terminated, unknown or foreign
    control id with ``TASK_PERMISSION_DENIED``, and the SDK raises that
    refusal with the server's code on ``code``. Only that code reads as the
    run being gone; a call that got no answer or any other engine error does not.

    Args:
        exc: What the status call raised.

    Returns:
        bool: True for the coded permission refusal.
    """
    return not _is_unanswered(exc) and getattr(exc, 'code', None) == _GONE_CODE


async def _control_is_live(client: Any, control_id: str) -> bool:
    """Ask the engine, once, whether it still serves ``control_id`` to this caller.

    ``rrext_get_task_status`` resolves the id through the same
    ``TaskServer.control_by_id`` gate the data OPEN does: an answer means the
    open will find the control (a restarted run keeps its id); a terminated
    one, a foreign id and an unknown id are all refused with the code
    ``TASK_PERMISSION_DENIED`` (``_is_gone_refusal``), which here reads
    "gone". Any other engine error says nothing about the run, so its
    liveness is unknown and its links stay. The body is not interpreted: a
    dormant control is still the caller's and its next request starts it.

    Args:
        client: The caller's engine client (``engine_factory()``).
        control_id: The control id the redeemed nonce was minted for.

    Returns:
        bool: True when the engine answered the status; False when it refused the id as gone.

    Raises:
        LivenessUnknown: the lookup got no answer (transport, timeout), or
            the engine answered with an error other than the coded refusal.
    """
    try:
        await asyncio.wait_for(client.get_task_status(control_id), timeout=LIVENESS_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - classified: the coded refusal vs everything else
        # Only the engine's coded refusal of the id says the run is gone and its links may go
        if _is_gone_refusal(exc):
            return False
        # No answer, or an engine error that says nothing of the run: unknown, so the link is kept
        raise LivenessUnknown(str(exc) or type(exc).__name__) from exc
    return True


def _allocate_keys(keys: List[str]) -> List[str]:
    """One result key per submitted field, in submission order.

    A field name that appears once keeps its name; a repeated name gets the
    task data door's ``_0``, ``_1`` suffixes -- allocated against the WHOLE
    submitted namespace, so ``file``, ``file``, ``file_0`` becomes ``file_1``,
    ``file_2``, ``file_0`` and no generated key can shadow a submitted one
    (the result map would otherwise silently drop an object).
    """
    counts = Counter(keys)
    taken = set(keys)
    out: List[str] = []
    next_index: Dict[str, int] = {}
    for key in keys:
        if counts[key] == 1:
            out.append(key)
            continue
        index = next_index.get(key, 0)
        while f'{key}_{index}' in taken:
            index += 1
        candidate = f'{key}_{index}'
        taken.add(candidate)
        next_index[key] = index + 1
        out.append(candidate)
    return out


async def _parts_of(request: Request) -> List[Tuple[str, str, bytes, str]]:
    """Split the request into ``(unique_key, filename, payload, mimetype)`` parts.

    Multipart bodies yield one part per field in submission order -- a file
    field under its filename and content type, a string field as
    ``text/plain`` -- keyed by ``_allocate_keys`` the way the task data door
    keys them, so the widget's result map reads the same. Any other body is a
    single raw object. The body is read through ``_capped`` on both paths.

    Raises:
        UploadTooLarge: the body passed ``MAX_UPLOAD_BYTES`` while streaming in.
    """
    capped = _capped(request)
    if _mime_of(request) != 'multipart/form-data':
        body = await capped.body()
        return [('content', _filename_of(request), body, _mime_of(request))]

    form = await capped.form()
    items = list(form.multi_items())
    parts: List[Tuple[str, str, bytes, str]] = []
    for unique_key, (key, value) in zip(_allocate_keys([key for key, _ in items]), items):
        if isinstance(value, UploadFile):
            payload = await value.read()
            parts.append(
                (unique_key, value.filename or unique_key, payload, value.content_type or 'application/octet-stream')
            )
        else:
            parts.append((unique_key, f'{unique_key}-{uuid.uuid4()}', str(value).encode('utf-8'), 'text/plain'))
    return parts


async def _forward_part(client: Any, control_id: str, part: Tuple[str, str, bytes, str]) -> Tuple[str, Any]:
    """Send one part into the run on the caller's control; an exception is the result.

    The data OPEN names the CONTROL ID (plan section 1), the run the nonce
    was minted for -- never the address, which a later run would answer.
    """
    unique_key, filename, payload, mimetype = part
    try:
        outcome = await asyncio.wait_for(
            client.send(control_id, payload, objinfo={'name': filename, 'size': len(payload)}, mimetype=mimetype),
            timeout=FORWARD_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - reported per object, as the task data door does
        return unique_key, exc
    return unique_key, outcome


async def _forward_upload(client: Any, control_id: str, request: Request) -> Dict[str, Any]:
    """Forward every part of ``request`` into the run ``control_id`` and build the result map.

    The map is the shape the widget renders -- ``{objectsRequested,
    objectsCompleted, resultTypes, objects}`` -- with each object's pipe
    result under its field key, ``status: 'OK'`` stamped on success and the
    formatted exception on failure. Parts are sent concurrently, as the task
    data door sends them.
    """
    parts = await _parts_of(request)
    result: Dict[str, Any] = {
        'objectsRequested': len(parts),
        'objectsCompleted': 0,
        'resultTypes': {},
        'objects': {},
    }
    outcomes = await asyncio.gather(*(_forward_part(client, control_id, part) for part in parts))
    if outcomes and all(isinstance(outcome, Exception) and _is_unanswered(outcome) for _, outcome in outcomes):
        first_exc = outcomes[0][1]
        raise ForwardUnanswered(str(first_exc) or type(first_exc).__name__) from first_exc
    for unique_key, outcome in outcomes:
        if isinstance(outcome, Exception):
            result['objects'][unique_key] = formatException(outcome).model_dump()
            continue
        outcome = dict(outcome) if isinstance(outcome, dict) else {'result': outcome}
        result['resultTypes'].update(outcome.pop('result_types', None) or {})
        outcome['status'] = 'OK'
        result['objects'][unique_key] = outcome
        result['objectsCompleted'] += 1
    return result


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


async def handle_upload(
    request: Request, engine_factory: Callable[[], Any], tasks: TaskRegistry, mcp_origin: str
) -> Response:
    """Serve ``POST /mcp/upload/{nonce}``.

    Steps:

    1. Refuse a URL-carried credential (400): the nonce is the authorization.
       Refuse a dead nonce (404) before anything else is judged. Refuse a
       declared body over ``MAX_UPLOAD_BYTES`` (413) without spending the
       live nonce, so the same link retries.
    2. Redeem the nonce (404 when unknown, already used, or its task is no
       longer tracked -- the three are indistinguishable on purpose).
    3. Bind the credential the nonce was minted under and build the caller's
       engine client through the same factory a tool call uses, so the
       upload is the caller's on the wire and in the ledger. The client is
       closed when the request ends, exactly as ``handle_mcp`` closes its
       per-request clients.
    3b. Confirm the run is still live: ONE ``get_task_status`` on the control
       id the nonce names, over that client (``_control_is_live``). The
       coded refusal ``TASK_PERMISSION_DENIED`` (the run was restarted or
       terminated outside MCP) answers 404 with no link and drops that run's
       remaining nonces; no answer (transport, timeout) or any other engine
       error answers 503 and puts the nonce back, so the same link retries.
    4. Forward the parts (open -> write -> close per object, via ``send``);
       a body that passes the cap while streaming in is answered 413 and a
       body that cannot be read 400 -- both with the next link while the run
       is still the one tracked (the nonce they rode is spent, as any
       answered request spends it).
    5. Answer the standard engine envelope ``{status: 'OK', data}`` plus the
       NEXT ``upload_url`` on this server's origin: the redeemed nonce is
       spent, and the widget's "drop more files" needs a fresh one. No next
       URL is issued once the task has left the tracker or a fresh launch has
       taken its address over (the control id the nonce was minted for must
       still be the one tracked there; a ``use_existing`` re-add keeps it).

    Args:
        request: The incoming request; ``nonce`` is its path parameter.
        engine_factory: ``__init__._make_engine_factory``'s closure.
        tasks: The server's task tracker, where the nonce was minted.
        mcp_origin: This server's own public origin, for the next link.

    Returns:
        Response: A JSON envelope; errors use the engine's error envelope.
    """
    # 1. no credential rides this URL
    refused = _REFUSED_QUERY_NAMES.intersection(request.query_params.keys())
    if refused:
        return error(
            f'{sorted(refused)[0]!r} is not a parameter on this door: the nonce in the path is the only '
            'authorization and no credential rides the URL',
            httpStatus=400,
        )
    nonce = str(request.path_params.get('nonce') or '')
    unknown = error(
        'unknown or already used upload nonce; call run_dropper_pipe again for a fresh upload_url',
        httpStatus=404,
    )
    # a dead nonce is 404 whatever the body declares: it is never echoed back
    # as a link to retry with
    if not tasks.has_upload_nonce(nonce):
        return unknown
    if _declared_too_large(request):
        return _too_large(mcp_origin, nonce)  # the nonce is untouched: the same link retries

    # 2. one nonce, one upload
    bound = tasks.consume_upload_nonce(nonce)
    if bound is None:  # redeemed by a concurrent request between the peek and here
        return unknown
    address, instance, caller_auth = bound['token'], bound['instance'], bound['caller_auth']

    # 3. the caller's own engine client, 4. forward
    auth_token = identity.CALLER_AUTH.set(caller_auth)
    bucket: list = []
    clients_token = identity.REQUEST_CLIENTS.set(bucket)
    try:
        client = engine_factory()

        # 3b. the run outside the tracker's sight: one status lookup, no poll
        try:
            live = await _control_is_live(client, instance)
        except LivenessUnknown as exc:
            # a flaky status call spends no link: the same nonce retries
            if not tasks.restore_upload_nonce(nonce, bound):
                return unknown  # the tracker let the run go meanwhile; the nonce died with it
            message = f'could not confirm the run is still live ({exc}); retry the same upload_url'
            return _refusal(mcp_origin, 503, {'error': message}, nonce)
        if not live:
            tasks.drop_run_upload_nonces(address, instance)
            return error(
                'the run this upload_url was minted for has ended or was restarted; '
                'call run_dropper_pipe again for a fresh upload_url',
                httpStatus=404,
            )

        try:
            data = await _forward_upload(client, instance, request)
        except UploadTooLarge:
            # this request spent its nonce; while the SAME run is still tracked,
            # hand out the next link with the refusal
            return _too_large(mcp_origin, _replacement_nonce(tasks, address, caller_auth, instance))
        except ForwardUnanswered as exc:
            # At least one part was dispatched to the engine and may have already been processed
            # before the reply was lost or timed out; do not restore the nonce or invite replay.
            message = (
                f'could not confirm upload delivery to the engine ({exc}); '
                'processing may have already occurred, so this upload_url was not restored'
            )
            return _refusal(mcp_origin, 503, {'error': message}, None)
        except Exception as exc:  # noqa: BLE001 - the body could not be read or split
            # the door's error envelope (400), plus the same replacement link the
            # 413 branch gives: the nonce is spent, and a widget left without a
            # link has no retry
            return _refusal(
                mcp_origin,
                400,
                formatException(exc).model_dump(exclude_none=True).get('error') or {'error': str(exc)},
                _replacement_nonce(tasks, address, caller_auth, instance),
            )
    finally:
        try:
            for per_request in bucket:
                await _close_bounded(per_request)
        finally:
            identity.REQUEST_CLIENTS.reset(clients_token)
            identity.CALLER_AUTH.reset(auth_token)

    # 5. the envelope and the next nonce -- bound to the instance the redeemed
    # nonce named: none when that instance left the tracker or a fresh launch
    # replaced it while the upload ran
    content = ResultSuccess(data=data).model_dump(exclude_none=True)
    replacement = _replacement_nonce(tasks, address, caller_auth, instance)
    if replacement:
        content['upload_url'] = upload_url(mcp_origin, replacement)
    return JSONResponse(content=content)


def register_upload_route(
    server: Any, engine_factory: Callable[[], Any], tasks: TaskRegistry, mcp_origin: Callable[[], str]
) -> None:
    """Register ``POST /mcp/upload/{nonce}`` as a public route on ``server``.

    Public because the widget carries no credential; the nonce is checked by
    ``handle_upload`` itself. Must run BEFORE the MCP Mount is appended so the
    router reaches this route first.

    Args:
        server: The WebServer (or test double) exposing ``add_route``.
        engine_factory: The module's engine-client factory.
        tasks: The module's task tracker.
        mcp_origin: Zero-arg callable answering this server's own public origin
            (the rotated link's base). Read per request, before the engine
            client is built, so a server started on port 0 names the port it bound.
    """

    async def mcp_upload(request: Request) -> Response:
        return await handle_upload(request, engine_factory, tasks, mcp_origin())

    server.add_route(UPLOAD_PATH, mcp_upload, ['POST'], public=True)
