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
Shell static file handler.

Serves the shell web application (Module Federation host) from
``dist/server/static/shell/`` and the versioned files of deployed
artifacts (app bundles, pipe store files) from the file store.

Directory layout:
  - ``static/shell/index.html``              — SPA entry point
  - ``static/shell/static/``                 — JS/CSS bundles
  - ``static/shell/themes/``                 — theme JSON files
  - ``static/shell/favicon.svg``             — favicon

Routes:
  GET  /shell/{file_path}       — shell assets (JS, CSS, themes)
  POST /artifacts/session       — mint the artifact-serving cookie
  GET  /apps/{file_path}        — app versions, store-backed (artifact_static)
  GET  /pipelines/{file_path}   — pipe versions, store-backed (artifact_static)
  GET  /sitemap.xml             — sitemap of the listed public pages (hosted SaaS only)
  GET /robots.txt          — robots policy (+ sitemap pointer on hosted SaaS)
  GET /llms.txt            — llmstxt.org page index (hosted SaaS only)

Public pages themselves (``/`` and every path the page aggregate claims)
are served by ``pages.public_page``; their list comes from published app
manifests (``public_pages``), never from constants here.

The three crawler files key off ``RR_APP_URL`` — the env var that pins the
public base URL of the hosted SaaS deployment. When it is unset (OSS,
self-hosted, desktop and staging engines) /sitemap.xml and /llms.txt return
404 and /robots.txt disallows all crawling, as before public pages (plan
sections 4 and 8); an engine that serves published pages without it warns
once (``warn_published_pages_without_app_url``). Absolute URLs are never
derived from request headers.
"""

import hashlib
import math
import os
import posixpath
import re
import sys
import time
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit
from xml.sax.saxutils import escape

from fastapi import HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse

from ai.web import Request
from ai.web.middleware import is_editor_webview_origin, route_path

from rocketlib import warning

from . import data_sources, public_pages
from .contract import Page, own_title, page_instant
from .settings import app_url

# Engine binary directory — all static paths are relative to this.
_root_dir = os.path.dirname(sys.executable)

# Shell root: dist/server/static/shell/ — SPA, themes, JS/CSS bundles.
_shell_root = os.path.join(_root_dir, 'static', 'shell')


# Crawler files are cheap to regenerate but change rarely — let shared
# caches hold them for an hour (same max-age convention as task/fetch.py).
CACHE_CONTROL = 'public, max-age=3600'


def _resolve_safe(base_dir: str, requested_path: str) -> Path:
    """
    Resolve a requested path within a base directory, guarding against
    path traversal attacks.

    Args:
        base_dir: Absolute path to the allowed root directory.
        requested_path: Relative path from the URL (may contain ``../``).

    Returns:
        Resolved Path within base_dir, or base_dir/index.html as fallback.
    """
    try:
        file_path = (Path(base_dir) / requested_path).resolve()
        root_path = Path(base_dir).resolve()

        # Traversal attempt — fall back to index.html
        if not file_path.is_relative_to(root_path):
            return root_path / 'index.html'

        return file_path
    except Exception:
        # Any resolution error — safe fallback
        return Path(base_dir) / 'index.html'


def capture_candidate(request: Request) -> Optional[Path]:
    """Where the prerendered capture for a navigation request is, whether or not the build carries it.

    ``<shell>/_prerender/index.html`` for '/', ``<shell>/_prerender/<route>/index.html``
    otherwise (the layout the CDN's router used). Never for /shell/* paths,
    and never with a query string: an OAuth callback lands on '/' with
    ?code/?state/?error, and invite or verification links carry a token the
    app must read. Crawlers fetch the canonical URL, which has none.

    Args:
        request: The navigation request.

    Returns:
        The capture's path inside ``_prerender``, or None when no capture may
        serve this request.
    """
    path = route_path(request.scope)
    if path.startswith('/shell/') or request.url.query:
        return None
    route = path.strip('/')
    prerender_root = (Path(_shell_root) / '_prerender').resolve()
    relative = '_prerender/index.html'
    if route:
        relative = f'_prerender/{route}/index.html'
    capture = _resolve_safe(_shell_root, relative)
    if capture.is_relative_to(prerender_root):
        return capture
    return None


def _capture_for(request: Request) -> Optional[Path]:
    """The prerendered capture for a navigation request when the build carries it, else None (see ``capture_candidate``)."""
    capture = capture_candidate(request)
    if capture is not None and capture.is_file():
        return capture
    return None


def shell_document_path(request: Request, *, capture: bool = True) -> Path:
    """The HTML document a browser navigating to this path boots from.

    The route's prerendered capture when the shell build carries one (see
    ``_capture_for``) and ``capture`` allows it, else the SPA ``index.html``:
    what ``shell_static`` serves for the same navigation.

    Raises:
        HTTPException: 503 when the shell has not been built.
    """
    index_path = Path(_shell_root) / 'index.html'
    if not index_path.is_file():
        raise HTTPException(status_code=503, detail='Shell UI not built. Run: ./builder shell:build')
    if capture:
        capture_path = _capture_for(request)
        if capture_path:
            return capture_path
    return index_path


async def shell_static(request: Request):
    """
    Serve static files for the shell SPA with client-side routing fallback.

    Handles both ``GET /`` (serves index.html) and ``GET /shell/{path}``
    (strips the prefix and resolves within the shell root directory).

    Args:
        request: Incoming HTTP request.

    Returns:
        FileResponse for the matched file, or the index.html fallback for
        non-asset routes. A /shell/static/* miss or traversal is a 404.

    Raises:
        HTTPException: 404 for a /shell/static/* miss or traversal; 503 if the
            shell has not been built.
    """
    # Not built (or built only partway): say so before any path handling, so
    # asset URLs get the 503 that names the build command instead of a bare 404.
    if not (Path(_shell_root) / 'index.html').is_file():
        raise HTTPException(status_code=503, detail='Shell UI not built. Run: ./builder shell:build')

    # Map the path the router matched (root_path stripped: the one the auth
    # middleware decided on) into the shell directory.
    # "/" → index.html
    # "/shell/static/js/main.js" → static/js/main.js
    # "/shell/themes/dark.json" → themes/dark.json
    raw_path = route_path(request.scope).lstrip('/')

    # Strip the "shell/" prefix for shell-specific routes
    if raw_path.startswith('shell/'):
        raw_path = raw_path[len('shell/') :]

    # Default bare "/" to index.html
    if not raw_path:
        raw_path = 'index.html'

    # Resolve safely within the shell root
    file_path = _resolve_safe(_shell_root, raw_path)

    # Prerendered marketing page, when the shell build carries a capture for
    # this route (see _capture_for). Only '/' reaches here with a non-/shell/
    # path, and a capture is served only if it exists, so no route list is
    # mirrored.
    capture = _capture_for(request)
    if capture is not None:
        return FileResponse(capture)

    # Content-hashed bundles under /shell/static/ are not navigation routes: a
    # miss must 404 rather than fall through to the index.html SPA response
    # below. Behind the immutable, edge-cached /shell/static/* CloudFront
    # behavior, a 200 index.html under a .js/.css URL is cached as
    # HTML-under-a-JS-URL and breaks app boot for every viewer until the cache
    # clears. A real 404 keeps the miss uncacheable as an asset.
    #
    # Decided on the RESOLVED path and BEFORE the serve step: _resolve_safe
    # answers a traversal (e.g. a percent-encoded %2e%2e, which survives edge
    # path matching and is decoded only here) with index.html, so a check after
    # serving would never be reached. Same rule as artifact_static's
    # "resolve before authorizing, refuse traversal".
    #
    # The trigger uses the stripped path, not the raw URL: '/shell//static/x.js',
    # '/shell/%2e/static/x.js' and '/shell/a/../static/x.js' all land in static/
    # but none starts with '/shell/static/'. Two views, either one triggers:
    # the leading segment (catches static/../.. walking out) and the normalized
    # path (catches a walk back in).
    segments = [s for s in raw_path.split('/') if s not in ('', '.')]
    normalized = posixpath.normpath('/' + raw_path).lstrip('/')
    is_static = segments[:1] == ['static'] or normalized.split('/', 1)[0] == 'static'
    if is_static:
        static_root = (Path(_shell_root) / 'static').resolve()
        if not (file_path.is_relative_to(static_root) and file_path.is_file()):
            raise HTTPException(status_code=404, detail='Not found')

    # Serve the file if it exists. Everything under static/ is content-hashed
    # (a new build changes the name), so the browser may keep it for good.
    if file_path.exists() and file_path.is_file():
        if is_static:
            return FileResponse(file_path, headers={'Cache-Control': 'public, max-age=31536000, immutable'})
        # A theme keeps its name when its colours change, so a kept copy would show the old ones
        if segments[:1] == ['themes']:
            return FileResponse(file_path, headers={'Cache-Control': 'no-cache'})
        return FileResponse(file_path)

    # SPA fallback: serve index.html for any unmatched route so that
    # client-side routing (React Router, etc.) can handle it.
    index_path = Path(_shell_root) / 'index.html'
    if index_path.exists() and index_path.is_file():
        return FileResponse(index_path, headers={'Cache-Control': 'no-cache'})

    # Shell hasn't been built yet
    raise HTTPException(
        status_code=503,
        detail='Shell UI not built. Run: ./builder shell:build',
    )


# =============================================================================
# ARTIFACT SERVING — the identity behind every /apps/* and /pipelines/* fetch
# =============================================================================
# OSS is single-tenant — every version serves openly. SaaS gates each version
# behind the caller's entitlement: the browser carries the user token in a
# cookie (minted by artifacts_session, path '/') and artifact_static resolves
# the caller's servable versions from it before streaming any file.

# The cookie the browser attaches to every artifact fetch (set by artifacts_session).
_APP_COOKIE = 'rr_apps_token'

# The URL prefix each kind serves under -> the registry kind it names.
_KIND_OF_PREFIX = {'apps': 'app', 'pipelines': 'pipe'}

# How long one caller's servable-version verdict stands (HARD expiry, below).
# A verdict reached because authentication itself failed (``_AuthUnavailable``)
# is never cached (#972).
_APP_AUTH_TTL = 300.0


class _AuthUnavailable(Exception):
    """``account.authenticate`` did not answer: the caller's identity is unknown, not anonymous."""


def _is_saas() -> bool:
    """True when the loaded account edition gates artifact serving (SaaS)."""
    from ai.account import account

    return 'saas' in getattr(account, 'capabilities', ())


def _is_auth_denial(result) -> bool:
    """True when ``authenticate`` answered with a definite denial (401/403).

    ``authenticate`` returns an ``(int, str)`` error tuple on failure. Only
    401/403 are a verdict; any other code (5xx, unavailable, unknown) is an
    outage, so callers answer anonymously WITHOUT caching (#972).
    """
    return isinstance(result, tuple) and bool(result) and result[0] in (401, 403)


async def _authenticated(token: str) -> Optional[Any]:
    """The AccountInfo behind a cookie token, or None for anonymous or a denied token.

    ``authenticate()`` returns an ``(int, str)`` error tuple on failure. A
    definite denial (401/403) is anonymous rather than a hard deny, so public
    versions resolve without a session.

    Raises:
        _AuthUnavailable: Authentication raised, or answered something that is
            neither an identity nor a denial (``None`` included). That is an
            outage, not a verdict: the caller answers anonymously and caches
            nothing (#972).
    """
    from ai.account import account

    if not token:
        return None
    try:
        if hasattr(account, 'authenticate_headless'):
            info = await account.authenticate_headless(token)
        else:
            info = await account.authenticate(token)
    except Exception as e:
        raise _AuthUnavailable(str(e)) from e
    if hasattr(info, 'userId'):
        return info
    # A token was presented, so no answer at all (None) is no verdict either
    if not _is_auth_denial(info):
        raise _AuthUnavailable(f'authenticate returned {info!r}')
    return None


async def _authenticated_or_anonymous(token: str) -> Optional[Any]:
    """``_authenticated``, with an outage answered as anonymous: for callers that cache nothing."""
    try:
        return await _authenticated(token)
    except _AuthUnavailable:
        return None


def _app_field(entry, name: str):
    """One field off a catalog entry (dict or pydantic model)."""
    return entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)


async def _apps_for_token(token: str) -> list:
    """The caller-visible app manifest entries — the shell's own resolution.

    An authenticated caller gets their full entitled set; an anonymous caller
    (or an unverifiable token) gets the PUBLIC set only — so public apps (the
    pre-auth landing/home) resolve without a session, private ones do not.
    """
    from ai.account import account
    from ai.account.base import InventoryUnavailableError

    info = await _authenticated_or_anonymous(token)
    if info is not None:
        # AccountInfo carries ONE selected organization (singular field); the
        # resolver wants a list. A plural-field lookup here always returned []
        # and silently dropped every org/team entitlement.
        org = getattr(info, 'organization', None)
        organizations = [org.model_dump() if hasattr(org, 'model_dump') else org] if org else []
        sys_perms = list(getattr(info, 'sysPermissions', []) or [])
        try:
            return await account.get_apps_for_user(info.userId, organizations, sys_perms)
        except TypeError:
            # Older signature without sys_permissions.
            try:
                return await account.get_apps_for_user(info.userId, organizations)
            except InventoryUnavailableError:
                # The registry did not answer: nothing resolves for this caller.
                return []
        except InventoryUnavailableError:
            return []
    return await account.get_public_apps()


async def _app_entry_info(token: str, app_id: str) -> Optional[dict]:
    """The resolution document of one app for one caller, or None.

    "What will be served": the SAME manifest entry the shell's connect
    resolves (scope-walk winner), reduced to the safe subset and the
    versioned entry URL clients would construct from it. Deliberately
    minimal — no org ids, no build metadata, no developer facts — because
    anonymous callers reach this. A visible entry WITHOUT a registry
    version (a dev-overlay-only preview) returns None: nothing versioned
    would serve, and the probe must say so. The same holds for a version
    the caller cannot actually fetch (unbuilt or unentitled) — the answer
    is resolved against the SAME servable map ``_serve_versioned`` uses, so
    the probe can never advertise an entry URL that would 404.
    """
    for entry in await _apps_for_token(token):
        if _app_field(entry, 'id') != app_id:
            continue
        registry_version = _app_field(entry, 'registryVersion')
        if not registry_version:
            return None
        version = int(registry_version)
        if version not in await _version_dirs_for(token, 'app', app_id, want=version):
            return None
        return {
            'appId': app_id,
            'name': _app_field(entry, 'name') or app_id,
            'version': str(_app_field(entry, 'version') or ''),
            'registryVersion': version,
            'entry': f'/apps/{app_id}/v{version}/remoteEntry.js',
        }
    return None


async def _pipe_entry_info(token: str, pipe_id: str) -> Optional[dict]:
    """The resolution document of one pipe for one caller, or None — the app document's shape.

    The version is the publication the published-rung resolver answers the
    caller with (``pipe_deploy.resolve_pipe_version``: the caller's pins, or
    the public row for anonymous), checked against the SAME servable map the
    versioned route uses. ``entry`` is the version's serving root; the store
    files hang off it at the paths the catalog row names.
    """
    from ai.account import account
    from ai.account.pipe_deploy import resolve_pipe_version

    pin = await resolve_pipe_version(await _authenticated_or_anonymous(token), pipe_id)
    if pin is None:
        return None
    version = int(pin.version)
    if version not in await _version_dirs_for(token, 'pipe', pipe_id, want=version):
        return None
    name = pipe_id
    try:
        for entry in await account.deployments_versions(pin.deployment.org_id, pipe_id):
            if int(entry.get('version', 0)) == version:
                metadata = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
                manifest = metadata.get('manifest') if isinstance(metadata.get('manifest'), dict) else {}
                name = str(manifest.get('name') or pipe_id)
    except Exception:
        pass  # the name is display only; the version and entry are the answer
    return {
        'pipeId': pipe_id,
        'name': name,
        'version': '',
        'registryVersion': version,
        'entry': f'/pipelines/{pipe_id}/v{version}/',
    }


async def _resolution_of(kind: str, token: str, artifact_id: str) -> Optional[dict]:
    """What a fetch of ``artifact_id`` would serve this caller, per kind, or None."""
    if kind == 'app':
        return await _app_entry_info(token, artifact_id)
    return await _pipe_entry_info(token, artifact_id)


# =============================================================================
# VERSIONED SERVING — store-backed, immutable per version, both kinds
# =============================================================================
# /<prefix>/<id>/v<N>/<rest> streams the registry version's serving tree from
# the STORE (deployed and seeded alike — files serve versioned ONLY; the
# unversioned form redirects to the caller's current version). Bytes are
# IMMUTABLE per version, but the browser cache is capped at an hour so a
# logged-out or revoked caller stops reusing a bundle without asking; the
# entitlement VERDICT is cached with a HARD expiry — deliberately never slid —
# so a pulled publish stops serving within minutes no matter how hot the
# traffic is. The reverse move (a publish that ADDS a version — deploy, fleet
# bump) converges immediately instead: a request for a version MISSING from a
# warm map forces one re-resolution, refractory-limited below.

_VERSION_SEG = re.compile(r'^v(\d{1,9})$')
_APP_ID_SEG = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.\-]*$')
_BUNDLE_CACHE = 'private, max-age=3600, immutable'
# Pipe store files (/pipelines/<id>/v<N>/*) come from untrusted listing publishers and
# share the shell's origin: isolate every response from scripts/origin state, and force
# downloads for everything except passive raster images so active types (HTML, SVG,
# XHTML, JS, XML, etc.) never render as documents on the RocketRide origin.
# Allow inline styles so SVG icons rendered via <img> keep <style> animations/fills in
# browsers that enforce an SVG response's own CSP (scripts, framing, origin access, and
# external fetches stay blocked by default-src 'none' and sandbox).
_PIPE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
_PIPE_INLINE_TYPES = frozenset({'image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/avif'})

# A version's serving tree is third-party content on the MAIN origin, for apps
# and pipes alike. A page-type file (HTML, SVG, XML, PDF) renders as a page when
# its URL is opened, and an HTML, SVG or XML page can run the developer's script
# with the shell's origin and the signed-in user's storage. An app's own script
# runs there anyway once the app is opened, so its page-type files open as pages
# for the people the app is served to (the home page shows some in frames). The
# exception is a file shown to people the app is withheld from: the icon and
# readme of a subscription app (ServingGrant.previews). That one, a pipe's
# page-type file, and any file whose extension the table below does not list are
# served as a download in an opaque-origin sandbox. The file keeps its real type,
# so an <img> still shows an SVG icon. The inline types get no sandbox: a worker
# takes its CSP from its script's response. nosniff comes from the server's
# global middleware.
_INLINE_BUNDLE_TYPES = frozenset(
    {
        'text/javascript',
        'text/css',
        'application/json',
        'application/wasm',
        'text/plain',
    }
)
_INLINE_BUNDLE_PREFIXES = ('font/', 'audio/', 'video/', 'image/')
_PAGE_BUNDLE_TYPES = frozenset(
    {
        'text/html',
        'image/svg+xml',
        'application/xml',
        'application/xhtml+xml',
        'application/pdf',
    }
)
_SANDBOXED_DOWNLOAD_HEADERS = {'Content-Security-Policy': 'sandbox', 'Content-Disposition': 'attachment'}

# Each file's type, fixed here rather than read from the host's mimetypes
# table: on Windows that table comes from the registry, so the same file could
# get different headers on different hosts. Any other extension is served as
# application/octet-stream, a sandboxed download.
_BUNDLE_TYPES_BY_EXTENSION = {
    '.js': 'text/javascript',
    '.mjs': 'text/javascript',
    '.cjs': 'text/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
    '.map': 'application/json',
    '.wasm': 'application/wasm',
    '.woff': 'font/woff',
    '.woff2': 'font/woff2',
    '.ttf': 'font/ttf',
    '.otf': 'font/otf',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
    '.avif': 'image/avif',
    '.ico': 'image/vnd.microsoft.icon',
    '.svg': 'image/svg+xml',
    '.html': 'text/html',
    '.htm': 'text/html',
    '.txt': 'text/plain',
    '.mp4': 'video/mp4',
    '.webm': 'video/webm',
    '.mp3': 'audio/mpeg',
    '.wav': 'audio/wav',
    '.ogg': 'audio/ogg',
    '.xml': 'application/xml',
    '.xhtml': 'application/xhtml+xml',
    '.pdf': 'application/pdf',
}


def _bundle_media_type(name: str) -> str:
    """The served type of one serving-tree file, the same on every host (see above)."""
    dot = name.rfind('.')
    known = _BUNDLE_TYPES_BY_EXTENSION.get(name[dot:].lower()) if dot > 0 else None
    return known or 'application/octet-stream'


def _bundle_headers(media_type: str, pages_open: bool = False) -> dict:
    """Response headers for one serving-tree file of the given type (see above); ``pages_open`` leaves a page a page."""
    headers = {'Cache-Control': _BUNDLE_CACHE, 'Vary': 'Service-Worker'}
    inline = media_type in _INLINE_BUNDLE_TYPES or (
        media_type.startswith(_INLINE_BUNDLE_PREFIXES) and 'svg' not in media_type
    )
    if pages_open and media_type in _PAGE_BUNDLE_TYPES:
        # Another caller may get the same file sandboxed: a browser keeps one answer per sign-in
        headers['Vary'] = 'Service-Worker, Cookie'
    elif not inline:
        headers.update(_SANDBOXED_DOWNLOAD_HEADERS)
    return headers


# sha256('<token>.<kind>.<id>') -> {'dirs': {version: serving_dir}, 'expiry',
# 'resolvedAt', 'floor', 'appId', 'subscription', 'org'} — HARD expiry; every
# deploy change also drops the artifact's entries (invalidate_app_serving,
# keyed by id). 'subscription' names the versions served only to a subscriber
# of the caller's 'org': the binding walk is cached here, the subscription
# itself never is (below).
_version_dir_cache: dict = {}
# How long a CONFIRMED subscription answers for a subscription app's bytes
# without asking again: the spend gate's own window. A cancellation stops the
# serving within it; a refusal is never remembered, so a caller who
# subscribes is served on the next request.
_SUBSCRIPTION_ALLOW_SECONDS = 5.0
# (org id, app id) -> time.time() of the last confirmed subscription
_subscription_allowed: dict = {}
# BASE floor between miss-forced re-resolutions of one caller's map: a map
# younger than its key's CURRENT floor answers as-is even when it lacks the
# requested version. A FRUITLESS forced walk (the wanted version still
# absent afterwards) doubles the key's floor, capped at the hard expiry; a
# walk that satisfies the caller resets it to this base — so a real publish
# (forward, backward, or several bumps inside one window) converges on the
# first ask, while a nonexistent-version prober decays to one DB walk per
# minutes per key.
_VERSION_MISS_REFRACTORY = 5.0


async def _version_dirs_for(
    token: str, kind: str, artifact_id: str, want: Optional[int] = None, path: Optional[str] = None
) -> dict:
    """Registry version -> servable dir for a caller, per kind: :func:`_verdict_for` without the previews."""
    dirs, _previews = await _verdict_for(token, kind, artifact_id, want=want, path=path)
    return dirs


async def _verdict_for(
    token: str, kind: str, artifact_id: str, want: Optional[int] = None, path: Optional[str] = None
) -> Tuple[dict, Optional[dict]]:
    """Hard-expiry cached: registry version -> servable dir for a caller, per kind, and the previews of that verdict.

    SaaS resolves the caller's entitled set (anonymous = public only);
    OSS resolves every servable version (open serving — single-tenant).

    ``want`` is the version the caller is about to look up: a warm map that
    LACKS it is re-resolved on the spot (bounded by the key's escalating
    refractory floor — see _VERSION_MISS_REFRACTORY) rather than answered
    stale — so a fresh publish/fleet bump serves as soon as clients ask for
    the new version instead of 404ing until the hard expiry. Entitlement
    stays conservative both ways: the refresh can only ADD what the DB now
    grants, and revocation still converges on the hard expiry as before.

    When authenticating the token fails (an outage, not a denial), the caller
    gets the anonymous map and nothing is cached.

    A SUBSCRIPTION app of another org is served only to a subscriber
    (``app_deploy.entitled_serving``). The cached verdict holds the binding
    walk and which versions need the subscription; the subscription itself
    is asked on the way out (``_subscribed_dirs``), remembered only when
    confirmed and only for ``_SUBSCRIPTION_ALLOW_SECONDS``. So a refused
    caller who subscribes is served at once, and a cancelled one stops being
    served within seconds, whatever the verdict's age.

    ``path`` is the file the caller asks for under ``want`` (``/``-joined
    segments): a subscription version's icon and readme are served without
    the subscription (``ServingGrant.previews``).

    The previews (version -> those files) come from the very verdict the dirs
    do, never from a second look at the cache, which a deploy change may have
    dropped or replaced meanwhile. None when the token could not be checked:
    which files are previews is not known then.
    """
    key = hashlib.sha256(f'{token}.{kind}.{artifact_id}'.encode('utf-8')).hexdigest()
    now = time.time()
    hit = _version_dir_cache.get(key)
    if hit is not None and hit['expiry'] > now:  # no slide — HARD expiry
        # A hit only answers when it can satisfy the caller: an absent
        # ``want`` on a map old enough to re-resolve falls through to a
        # fresh DB walk below (the miss-refresh); a map younger than the
        # key's current floor answers stale to keep the miss path from
        # becoming a per-request walk.
        if want is None or want in hit['dirs'] or now - hit['resolvedAt'] < hit['floor']:
            return await _subscribed_dirs(hit, artifact_id, want, path), hit.get('previews') or {}

    from ai.account.app_deploy import ServingGrant, entitled_serving, entitled_version_dirs, open_version_dirs

    if _is_saas():
        try:
            info = await _authenticated(token)
        except _AuthUnavailable:
            # Not a verdict: the anonymous (public only) map, uncached, so the
            # caller's own map is resolved again as soon as authentication answers
            return await entitled_version_dirs(None, artifact_id, kind), None
        grant = await entitled_serving(info, artifact_id, kind)
    else:
        # OSS serving is open: no binding walk and no subscription
        grant = ServingGrant(await open_version_dirs(artifact_id, kind))
    dirs = grant.dirs

    # The key's NEXT floor: a miss-forced walk that still lacks the wanted
    # version was fruitless — double the floor (capped at the TTL) so a
    # prober decays; any walk that satisfies the caller (or a plain
    # cold/expired resolution) resets to the base, so a real publish always
    # converges on the first ask.
    fruitless = hit is not None and hit['expiry'] > now and want is not None and want not in dirs
    floor = min(hit['floor'] * 2, _APP_AUTH_TTL) if fruitless else _VERSION_MISS_REFRACTORY
    entry = _version_dir_cache[key] = {
        'dirs': dirs,
        'expiry': now + _APP_AUTH_TTL,
        'resolvedAt': now,
        'floor': floor,
        'appId': artifact_id,
        'subscription': grant.subscription,
        'org': grant.org_id,
        'previews': grant.previews or {},
    }
    # Bounded: expired first, then soonest-to-expire (the hard expiry makes
    # soonest-expiry the least recently resolved, so this is LRU-shaped).
    if len(_version_dir_cache) > 4096:
        for k in [k for k, v in _version_dir_cache.items() if v['expiry'] <= now]:
            _version_dir_cache.pop(k, None)
        if len(_version_dir_cache) > 4096:
            overflow = len(_version_dir_cache) - 4096
            for k in sorted(_version_dir_cache, key=lambda k: _version_dir_cache[k]['expiry'])[:overflow]:
                _version_dir_cache.pop(k, None)
    return await _subscribed_dirs(entry, artifact_id, want, path), entry['previews']


async def serving_dirs(token: str, kind: str, artifact_id: str, want: Optional[int] = None) -> dict:
    """
    Registry version -> servable dir of every version of one artifact this caller may be served now: the bundle route's own answer.

    The one entitlement a by-reference app pipe run asks (R252,
    ``ai.modules.task.app_pipe``): the same cached verdict the versioned
    serving route reads (``_version_dirs_for``), with its hard expiry, its
    invalidation on every deploy change (``invalidate_app_serving``) and its
    subscription asked on the way out. SaaS resolves the caller's entitled
    set; OSS every servable version (open serving).
    Known gap, the bundle route's too: a team-membership change raises no
    deploy event and waits out the hard expiry.

    Args:
        token: The caller's credential, as the serving cookie carries it.
        kind: ``'app'`` or ``'pipe'``.
        artifact_id: The registry name.
        want: The version about to be used (a warm map lacking it re-resolves).

    Returns:
        version -> serving dir.
    """
    return await _version_dirs_for(token, kind, artifact_id, want=want)


async def _subscribed_dirs(
    entry: dict, artifact_id: str, want: Optional[int] = None, path: Optional[str] = None
) -> dict:
    """One caller's servable map with the subscription asked: the versions a subscriber alone is served are withheld from anyone else.

    The verdict's own map is returned untouched when no version needs a
    subscription (every free and paywall app, every pipe, every OSS
    answer). Otherwise the caller's org must hold the subscription now: a
    confirmation is remembered per (org, app) for
    ``_SUBSCRIPTION_ALLOW_SECONDS``, a refusal is not remembered at all.
    A refused caller still gets ``want`` when ``path`` is that version's
    icon or readme (``entry['previews']``): the store shows both to the
    people deciding whether to subscribe.

    Args:
        entry: The caller's cached verdict (``_version_dir_cache``).
        artifact_id: The app's registry name.
        want: The version the caller asks a file of, or None.
        path: That file, as ``/``-joined segments under the serving dir.

    Returns:
        version -> serving dir of what may be served to this caller now.
    """
    from ai.account.app_deploy import org_subscribed

    # Step 1: nothing here is served under a subscription
    gated = entry.get('subscription') or frozenset()
    if not gated:
        return entry['dirs']

    # Step 2: a subscription confirmed within the window answers
    org_id = str(entry.get('org') or '')
    allow_key = (org_id, artifact_id)
    now = time.time()
    confirmed = _subscription_allowed.get(allow_key)
    if confirmed is None or now - confirmed >= _SUBSCRIPTION_ALLOW_SECONDS:
        # Step 3: ask; only a confirmation is remembered
        if not await org_subscribed(org_id, artifact_id):
            _subscription_allowed.pop(allow_key, None)
            served = {version: where for version, where in entry['dirs'].items() if version not in gated}
            # Step 4: the icon and readme of a withheld version still serve
            if want in gated and path and path in (entry.get('previews') or {}).get(want, ()):
                served[want] = entry['dirs'][want]
            return served
        if len(_subscription_allowed) > 4096:
            for stale in [k for k, at in _subscription_allowed.items() if now - at >= _SUBSCRIPTION_ALLOW_SECONDS]:
                _subscription_allowed.pop(stale, None)
        _subscription_allowed[allow_key] = now
    return entry['dirs']


def invalidate_app_serving(artifact_id: str) -> None:
    """Drop every cached serving verdict for one artifact (app or pipe), across all callers.

    Called on every APP deployment change (``broadcast_app_changed`` — build
    stamps, publish/disable/remove, review transitions): the next request
    for the artifact re-resolves instead of answering from a verdict the
    change made stale. Without it a caller that asked for a version while it
    was still building kept its escalated miss floor after the version
    became servable, 404ing for up to the TTL (#2461); and a disable or
    revocation waited out the hard expiry. In-process only, like the deploy
    events that trigger it. ONE cache keyed by the registry id, so a pipe's
    verdicts drop the same way. The miss floor itself is untouched:
    nonexistent-version probers still decay between changes.
    """
    for key in [k for k, entry in _version_dir_cache.items() if entry.get('appId') == artifact_id]:
        _version_dir_cache.pop(key, None)


def _safe_segments(rest: List[str]) -> None:
    """Refuse path segments that must never become STORE paths or Location echoes.

    Raises:
        HTTPException: 404 on an empty, dot, backslash or drive segment.
    """
    for seg in rest:
        if not seg or seg in ('.', '..') or '\\' in seg or ':' in seg:
            raise HTTPException(status_code=404, detail='Not found')


async def read_store_object(path: str) -> bytes:
    """One store object's bytes exactly as they were stored, through the store's handle API.

    ``read_bytes`` is the store's text pair: a backend that keeps text as
    UTF-8 (Azure) gives back whole only what ``write_bytes`` wrote. An
    object written raw (``write_object``, the file store's ``write``) is
    read here byte for byte, on every backend.

    Args:
        path: The store path.

    Returns:
        The bytes.
    """
    from ai.account.store import Store

    store = Store.instance()._store
    opened = await store.open_read(path)
    context = opened.get('context')
    # Every backend's open_read answers the size: stop there instead of asking past the end
    # (S3 and Azure answer that request with a range error they turn into an empty chunk)
    size = opened.get('size')
    try:
        chunks: List[bytes] = []
        offset = 0
        while size is None or offset < size:
            chunk = await store.read_chunk(path, context, offset)
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
        return b''.join(chunks)
    finally:
        await store.close_read(path, context)


# One byte range (``bytes=0-99``, ``bytes=100-``, ``bytes=-100``); anything else is served whole
_BYTE_RANGE = re.compile(r'bytes=([0-9]{0,18})-([0-9]{0,18})', re.IGNORECASE)


def _byte_range(request: Request, etag: str = '') -> Optional[Tuple[Optional[int], Optional[int]]]:
    """The one range a GET asks for as ``(first, last)``, either None when left out.

    None means the whole file: no range, several, a malformed one, or an
    ``If-Range`` that names anything but this file's ``etag``.
    """
    if request.method != 'GET' or request.headers.get('if-range', etag) != etag:
        return None
    match = _BYTE_RANGE.fullmatch(request.headers.get('range', '').strip())
    if match is None:
        return None
    first, last = (int(group) if group else None for group in match.groups())
    if first is None and last is None:
        return None
    if first is not None and last is not None and last < first:
        return None
    return first, last


class _StoreRangeResponse(StreamingResponse):
    """A 206 read from the store as it is sent; ``close`` runs however the send ends, a client that left included."""

    def __init__(self, chunks: AsyncIterator[bytes], close: Callable[[], Awaitable[None]], **kwargs: Any) -> None:
        """Send ``chunks``, then run ``close``; ``kwargs`` are StreamingResponse's own."""
        super().__init__(chunks, **kwargs)
        self._close = close

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        """Send the response, then close the store handle."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._close()


async def _open_store_range(
    path: str, first: Optional[int], last: Optional[int]
) -> Tuple[Optional[AsyncIterator[bytes]], Callable[[], Awaitable[None]], int, int, int]:
    """Open one byte range of a store object; its bytes are read one chunk at a time, as they are sent.

    The first chunk is read here, so an object that cannot be read raises
    before any header is sent.

    Args:
        path: The store path.
        first: The first byte, or None for a suffix (the final ``last`` bytes).
        last: The last byte, inclusive, or None for the end of the object.

    Returns:
        ``(chunks, close, first byte, byte after the last, object size)``. The caller must run ``close``.
        ``chunks`` is None when the range lies outside the object; nothing is open then.

    Raises:
        Exception: the object is missing or gave fewer bytes than its size promises.
    """
    from ai.account.store import Store, run_to_end

    store = Store.instance()._store
    opened = await store.open_read(path)
    context = opened.get('context')

    async def close() -> None:
        await run_to_end(store.close_read(path, context))

    async def read(offset: int) -> bytes:
        chunk = await store.read_chunk(path, context, offset, min(stop - offset, 4_194_304))
        if not chunk:
            raise EOFError(path)
        return chunk

    async def chunks(chunk: bytes) -> AsyncIterator[bytes]:
        offset = start
        while True:
            yield chunk
            offset += len(chunk)
            if offset >= stop:
                return
            chunk = await read(offset)

    try:
        size = opened['size']
        if first is None:
            start, stop = max(size - last, 0), size
        else:
            start, stop = first, size if last is None else min(last + 1, size)
        opening = await read(start) if start < stop else b''
    except BaseException:
        await close()
        raise
    if not opening:
        await close()
        return None, close, start, stop, size
    return chunks(opening), close, start, stop, size


async def _store_object_size(path: str) -> int:
    """The size of a store object, read without its bytes. Raises when it is missing."""
    from ai.account.store import Store, run_to_end

    store = Store.instance()._store
    opened = await store.open_read(path)
    await run_to_end(store.close_read(path, opened.get('context')))
    return opened['size']


async def _serve_versioned(request: Request, kind: str, artifact_id: str, version: int, rest: List[str]) -> Response:
    """Stream one immutable file of a version's serving tree, for either kind.

    ONE answer (404) for unauthorized, unbuilt, and absent alike — the
    route must not be an existence oracle for private versions. The serving
    dir (``app_deploy.serving_dir_of``) is the only store surface reachable
    here: an app's ``source/`` and ``bundle/`` live outside every dir the
    resolvers return.

    A single byte range is answered 206 (416 when it lies outside the file),
    after the same access check; video players need it to start and to seek.
    HEAD asks the store for the size only.
    """
    _safe_segments(rest)
    # Never a service worker (the browser marks a registration fetch with
    # `Service-Worker: script`): one would sit on the MAIN origin and intercept
    # requests after the version is revoked. Same oracle-free 404 as a miss.
    if 'service-worker' in request.headers:
        raise HTTPException(status_code=404, detail='Not found', headers={'Vary': 'Service-Worker'})
    path = '/'.join(rest)
    dirs, previews = await _verdict_for(
        request.cookies.get(_APP_COOKIE, ''), kind, artifact_id, want=version, path=path
    )
    pages_open = kind == 'app' and previews is not None and path not in previews.get(version, ())
    serving_dir = dirs.get(version)
    if not serving_dir:
        # Never stored: what refuses a caller now (no binding yet, no
        # subscription yet) may serve them a moment later
        if kind == 'app':
            data_sources.drop_public_apps_naming(artifact_id, version)
        raise HTTPException(status_code=404, detail='Not found', headers={'Cache-Control': 'no-store'})

    from ai.account.store import Store

    # Each serving tree is read the way its one writer wrote it: a pipe's store/ files raw
    # (the file store's write), an app's dist/ through write_bytes, so through read_bytes
    where = f'{serving_dir}/{path}'
    media_type = _bundle_media_type(rest[-1])
    # A browser keeps a partial answer only with a strong validator. A version's files never change, so the
    # version names them. Media only: other types are compressed on the way out, which is another representation.
    etag = f'"{kind}-v{version}"' if media_type.startswith(('video/', 'audio/')) else ''
    wanted = _byte_range(request, etag)
    chunks, data = None, b''
    try:
        if request.method == 'HEAD':
            size = await _store_object_size(where)
        elif wanted is not None:
            chunks, close, start, stop, size = await _open_store_range(where, *wanted)
        elif kind == 'pipe':
            data = await read_store_object(where)
        else:
            data = await Store.instance()._store.read_bytes(where)
    except Exception:
        raise HTTPException(status_code=404, detail='Not found')
    if wanted is not None and chunks is None:
        return Response(status_code=416, headers={'Content-Range': f'bytes */{size}', 'Cache-Control': 'no-store'})
    headers = {**_bundle_headers(media_type, pages_open), 'Accept-Ranges': 'bytes'}
    if etag:
        headers['ETag'] = etag
    if media_type == 'text/html':
        # Pages reach search through the shell; an HTML file of the build (a snapshot's raw template, wherever
        # the manifest put it, .htm or any case included) is never one to index.
        headers['X-Robots-Tag'] = 'noindex'
    if kind == 'pipe':
        headers['Content-Security-Policy'] = _PIPE_CSP
        headers['X-Content-Type-Options'] = 'nosniff'
        # A compressed name (.gz, .svgz) has no type in the fixed table, so it is already a download
        if media_type not in _PIPE_INLINE_TYPES:
            headers['Content-Disposition'] = 'attachment'
    if chunks is not None:
        headers['Content-Range'] = f'bytes {start}-{stop - 1}/{size}'
        headers['Content-Length'] = str(stop - start)
        return _StoreRangeResponse(chunks, close, status_code=206, media_type=media_type, headers=headers)
    response = Response(content=data, media_type=media_type, headers=headers)
    if request.method == 'HEAD':
        # Media is never compressed, so its size is what a GET sends; for other types the length is left out
        if etag:
            response.headers['Content-Length'] = str(size)
        else:
            del response.headers['Content-Length']
    return response


async def artifacts_session(request: Request):
    """Mint the artifact-serving cookie from the caller's Authorization header.

    The token is VALIDATED before any cookie is set, so a cookie only ever
    carries a token that authenticated (SameSite=Lax restricts when a cookie
    is SENT, not whether a Set-Cookie response is accepted, so an
    unauthenticated cross-site POST never sets the session that later
    same-site fetches use). artifact_static re-validates on every serve —
    this is defense in depth, not the only gate. Called by the shell right
    after a successful connect, so a valid session always mints cleanly. The
    cookie's path is '/': it rides /apps/* and /pipelines/* alike.

    An editor webview (the VS Code extension's pages, ``is_editor_webview_origin``)
    is not served by this server, so its bundle fetches are cross-site and a
    ``SameSite=Lax`` cookie would never be sent with them: a gated app could not
    load there at all. For that origin alone the cookie is ``SameSite=None``,
    which a browser keeps only with ``Secure`` (and accepts ``Secure`` on
    ``https`` and on ``localhost``). It is that webview's own cookie jar: a
    website in the user's browser can neither send that origin nor reach that
    jar, so every browser session keeps ``Lax`` exactly as before.
    """
    auth = request.headers.get('authorization', '')
    token = auth[7:].strip() if auth[:7].lower() == 'bearer ' else auth.strip()
    if not token:
        return JSONResponse({'ok': False})
    if await _authenticated_or_anonymous(token) is None:
        raise HTTPException(status_code=401, detail='Invalid token')
    # This cookie carries a bearer token, so it must be Secure on any HTTPS
    # path. request.url.scheme is the TRUSTED scheme of the direct connection
    # (https only on a genuine TLS socket); X-Forwarded-Proto is client-settable
    # and may therefore only UPGRADE the cookie to Secure — a real request
    # behind a TLS-terminating proxy arrives as http with X-Forwarded-Proto:
    # https. It must NEVER downgrade: an attacker sending `X-Forwarded-Proto:
    # http` on a genuine https request cannot strip Secure and coax the browser
    # into replaying the token over plaintext. Take the first hop of a possibly
    # comma-joined header (client, proxy1, proxy2).
    forwarded = request.headers.get('x-forwarded-proto', '').split(',')[0].strip().lower()
    secure = request.url.scheme == 'https' or forwarded == 'https'
    webview = is_editor_webview_origin(request.headers.get('origin', ''))
    resp = JSONResponse({'ok': True})
    resp.set_cookie(
        key=_APP_COOKIE,
        value=token,
        path='/',
        httponly=True,
        secure=secure or webview,
        samesite='none' if webview else 'lax',
    )
    return resp


async def artifact_static(request: Request):
    """
    Serve the files of deployed artifacts: ``GET /apps/{path}`` and ``GET /pipelines/{path}``.

    ONE handler, two prefixes; the prefix names the kind (``_KIND_OF_PREFIX``)
    and the registry row's kind picks the serving dir. Three shapes:

    - ``<id>/v<N>/<rest>`` — VERSIONED serving, the canonical, immutable
      form: the registry version's serving tree (an app's built ``dist/``,
      a pipe's ``store/``) streamed from the STORE. Entitlement enforced per
      request (SaaS; OSS is open) through a HARD-expiry verdict cache.
    - ``<id>/<rest>`` (no version) — a 302 to the caller's CURRENT version
      of that path, ``Cache-Control: no-cache`` so the browser asks again
      after a repoint. Resolved through the same verdict cache.
    - ``<id>`` (bare) — RESOLUTION INFO: a small JSON document saying what a
      fetch would serve this caller (``_resolution_of``). The deploy smoke
      test's probe.

    Every miss is the one 404: the route is no existence oracle.

    Raises:
        HTTPException: 404 for every miss.
    """
    # "/apps/rocketride.home/v7/remoteEntry.js" -> apps, [rocketride.home, v7, remoteEntry.js].
    # The ASGI path is the DECODED one (a file name's own '#', '?' and
    # space); request.url.path re-escapes '#' and '?' and would read the
    # store under the escaped spelling. route_path strips a proxy prefix
    # (root_path) the way the router does.
    prefix, _, rest = route_path(request.scope).lstrip('/').partition('/')
    kind = _KIND_OF_PREFIX.get(prefix)
    parts = [p for p in rest.split('/') if p]
    if kind is None or not parts or not _APP_ID_SEG.match(parts[0]):
        raise HTTPException(status_code=404, detail='Not found')
    artifact_id = parts[0]

    # Versioned store-backed serving: the canonical form.
    if len(parts) >= 2:
        version_seg = _VERSION_SEG.match(parts[1])
        if version_seg:
            if len(parts) == 2:
                raise HTTPException(status_code=404, detail='Not found')
            return await _serve_versioned(request, kind, artifact_id, int(version_seg.group(1)), parts[2:])

    # Resolution runs under the same identity as serving (the cookie,
    # anonymous without it).
    info = await _resolution_of(kind, request.cookies.get(_APP_COOKIE, ''), artifact_id)
    if info is None:
        raise HTTPException(status_code=404, detail='Not found')
    if len(parts) == 1:
        # Mutable resolution facts — never let a client pin them.
        return JSONResponse(info, headers={'Cache-Control': 'no-cache, must-revalidate'})
    _safe_segments(parts[1:])
    # request.url.path is DECODED: each segment is re-encoded as file-name
    # data so a name holding a space or a literal '%' redirects to itself
    location = f'/{prefix}/{artifact_id}/v{info["registryVersion"]}/' + '/'.join(quote(p, safe='') for p in parts[1:])
    return Response(status_code=302, headers={'Location': location, 'Cache-Control': 'no-cache'})


_warned_unindexed = False


def warn_published_pages_without_app_url(old: public_pages.Aggregate, new: public_pages.Aggregate) -> None:
    """Swap listener: warn once that published pages go unindexed for lack of ``RR_APP_URL``.

    Without it robots.txt disallows all crawling and the sitemap and llms.txt
    answer 404, which is right for OSS, desktop and staging engines and a
    silent deindexing for a production engine that lost the setting.

    Args:
        old: The aggregate swapped out (unused).
        new: The aggregate swapped in; the legacy list and an empty map publish nothing.
    """
    global _warned_unindexed
    if _warned_unindexed or not new.serves_published_pages():
        return
    _warned_unindexed = True
    warning(
        '[shell] RR_APP_URL is not set but public pages are published: robots.txt disallows all '
        'crawling and /sitemap.xml and /llms.txt answer 404, so search engines will not index them; '
        'set RR_APP_URL to the public origin on an engine that serves the public site'
    )


def _md(text: str) -> str:
    """One line of llms.txt markdown: whitespace collapsed, link syntax escaped.

    Titles and descriptions are manifest text: collapsing newlines stops an
    injected heading or bullet, escaping brackets stops an injected link.
    """
    text = re.sub(r'\s+', ' ', text or '').strip()
    return text.replace('\\', '\\\\').replace('[', '\\[').replace(']', '\\]')


def sitemap_entries() -> list:
    """``(path, page)`` for every listed public page, sorted by path.

    Unlisted pages (``listed: false``) are served but never advertised.
    """
    from .public_pages import current

    return [(page.path, page) for page in current().pages() if page.listed]


def _lastmod(page: Page) -> str:
    """``<lastmod>``: the UTC date of the page's ``modified``, else ``published``; '' when it declares neither.

    A deploy is not a content change. Falling back to when the app's version
    went live would move every undated page's date on each deploy, and search
    engines stop trusting ``lastmod`` site-wide when it is not accurate.
    """
    declared = page.modified or page.published
    if not declared:
        return ''
    return f'<lastmod>{page_instant(declared).date().isoformat()}</lastmod>'


async def sitemap_xml(request: Request):
    """
    Serve ``/sitemap.xml`` — one ``<url>`` per listed public page.

    Pages come from the page aggregate (published manifests, or the legacy
    list until one declares pages), sorted by path, each with its
    ``<lastmod>`` when known. Absolute URLs come exclusively from
    ``RR_APP_URL``. Deployments without it (OSS, self-hosted, desktop) have
    no public marketing site to index, so the endpoint 404s.

    Args:
        request: Incoming HTTP request.

    Returns:
        Response with an XML urlset and ``application/xml`` content type.

    Raises:
        HTTPException: 404 when ``RR_APP_URL`` is not configured.
    """
    from .public_pages import maybe_refresh

    maybe_refresh()
    base_url = app_url()
    if not base_url:
        raise HTTPException(status_code=404, detail='Not found')

    # escape() guards against XML metacharacters in the configured URL.
    entries = ''.join(
        f'  <url><loc>{escape(base_url + path)}</loc>{_lastmod(page)}</url>\n' for path, page in sitemap_entries()
    )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f'{entries}'
        '</urlset>\n'
    )
    return Response(
        content=xml,
        media_type='application/xml',
        headers={'Cache-Control': CACHE_CONTROL},
    )


async def robots_txt(request: Request):
    """
    Serve ``/robots.txt`` — policy depends on the deployment mode.

    Hosted SaaS (``RR_APP_URL`` set): allow all crawlers and point at the
    sitemap, with one named group per rostered crawler (the roster that
    also classifies requesters) plus ``*``; every group carries the same
    rule (RFC 9309), so the policy equals ``*`` alone. Any other engine
    (OSS, self-hosted, desktop, staging) is not the public site: all
    crawling is disallowed, published pages or not (plan section 4).

    Args:
        request: Incoming HTTP request.

    Returns:
        PlainTextResponse with the robots policy.
    """
    from .crawlers import robots_groups

    base_url = app_url()

    if base_url:
        content = f'{robots_groups("Allow: /")}Sitemap: {base_url}/sitemap.xml\n'
    else:
        content = 'User-agent: *\nDisallow: /\n'

    return PlainTextResponse(content, headers={'Cache-Control': CACHE_CONTROL})


def _newest_first(page: Page) -> float:
    """Sort key of an llms.txt section: dated pages newest first, then the undated ones."""
    if page.published:
        return -page_instant(page.published).timestamp()
    return math.inf


async def llms_txt(request: Request):
    """
    Serve ``/llms.txt`` — an llmstxt.org index of the public pages.

    The header from the root owner's ``site`` block (the heading falls back
    to the origin's host: llms.txt requires one), one bullet per listed page
    (title and description from the aggregate), and a final link to
    ``site.docsUrl``. A listed page whose parent path (``/blog`` for
    ``/blog/x``) is a listed page goes in that parent's section, headed by
    its title without the trailing `` | <site.title>``; every other page is
    under ``## Pages``, by path. Sections follow by parent path, each with its
    dated pages newest first, then the rest by path. Same gating as the
    sitemap: absolute URLs come exclusively from ``RR_APP_URL``, and the
    endpoint 404s when it is unset.

    Args:
        request: Incoming HTTP request.

    Returns:
        PlainTextResponse with the llms.txt content.

    Raises:
        HTTPException: 404 when ``RR_APP_URL`` is not configured.
    """
    from .public_pages import current, maybe_refresh

    maybe_refresh()
    base_url = app_url()
    if not base_url:
        raise HTTPException(status_code=404, detail='Not found')

    site = current().site or {}
    heading = _md(site.get('title', ''))
    if not heading:
        heading = urlsplit(base_url).netloc
    lines = [f'# {heading}', '']
    if site.get('blurb'):
        lines += [f'> {_md(site["blurb"])}', '']
    listed = dict(sitemap_entries())
    sections: Dict[str, List[Page]] = {'': []}
    for path, page in listed.items():
        parent = path.rpartition('/')[0]
        section = ''
        if parent in listed:
            section = parent
        sections.setdefault(section, []).append(page)
    for parent in sorted(sections):
        pages = sections[parent]
        if parent:
            lines += ['', f'## {_md(own_title(listed[parent].title, site.get("title", "")))}', '']
            # The stable sort keeps path order among pages with the same key.
            pages.sort(key=_newest_first)
        else:
            lines += ['## Pages', '']
        for page in pages:
            bullet = f'- [{_md(page.title)}]({base_url}{page.path})'
            description = _md(page.description)
            if description:
                bullet = f'{bullet}: {description}'
            lines.append(bullet)
    if site.get('docsUrl'):
        lines += ['', '## Documentation', '', f'- [Docs]({_md(site["docsUrl"])})']
    return PlainTextResponse(
        '\n'.join(lines) + '\n',
        media_type='text/plain; charset=utf-8',
        headers={'Cache-Control': CACHE_CONTROL},
    )
