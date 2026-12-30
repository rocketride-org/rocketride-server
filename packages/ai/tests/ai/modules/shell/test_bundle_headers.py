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

"""Response headers on versioned artifact files.

``/apps/<id>/v<N>/<file>`` and ``/pipelines/<id>/v<N>/<file>`` stream a
third-party serving tree (an app's built ``dist/``, a pipe's ``store/``) on
the MAIN origin. A page-type file there (HTML, SVG, XML, PDF) is one a
browser renders as a page when someone opens its URL directly, and an HTML,
SVG or XML page can run the developer's script with the shell's origin. An
app's script runs there anyway once the app is opened, so an app's page-type
files stay pages. The route serves a pipe's page-type files, an app's that are
shown to people the app is withheld from (the icon and readme of a
subscription app), and any file whose extension its table does not list as a
download inside an opaque-origin sandbox.

The tests mount ``artifact_static`` on a bare FastAPI app (no security-headers
middleware), so every header asserted here is set by the route itself.
"""

from __future__ import annotations

import hashlib
import mimetypes
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ai.modules.shell.shell as shell_mod
from ai.account.store import Store

# =============================================================================
# HELPERS
# =============================================================================

_ID = 'acme.brandy'
_SERVING = f'{_ID}/v3/dist'


def _client(monkeypatch, files, previews=()):
    """A TestClient over artifact_static with one servable version (v3) of either kind.

    Args:
        monkeypatch: pytest fixture.
        files:       serving-tree-relative path -> bytes the store holds.
        previews:    the app's files that are served without the app itself.

    Returns:
        TestClient with GET /apps/{path} and /pipelines/{path} wired to the real handler.
    """

    async def fake_version_dirs_for(token, kind, artifact_id, want=None, path=None):
        """The caller may fetch v3 of acme.brandy, app or pipe, and nothing else."""
        return {3: _SERVING} if artifact_id == _ID else {}

    async def read_bytes(path):
        """The store's raw read: only the seeded files exist."""
        prefix = f'{_SERVING}/'
        if not path.startswith(prefix) or path[len(prefix) :] not in files:
            raise FileNotFoundError(path)
        return files[path[len(prefix) :]]

    monkeypatch.setattr(shell_mod, '_version_dirs_for', fake_version_dirs_for)
    verdict = hashlib.sha256(f'.app.{_ID}'.encode()).hexdigest()  # no cookie: the anonymous caller's
    monkeypatch.setattr(shell_mod, '_version_dir_cache', {verdict: {'previews': {3: frozenset(previews)}}})
    monkeypatch.setattr(shell_mod, 'read_store_object', read_bytes)
    monkeypatch.setattr(
        Store, 'instance', classmethod(lambda cls: SimpleNamespace(_store=SimpleNamespace(read_bytes=read_bytes)))
    )

    app = FastAPI()
    app.add_api_route('/apps/{file_path:path}', shell_mod.artifact_static, methods=['GET'])
    app.add_api_route('/pipelines/{file_path:path}', shell_mod.artifact_static, methods=['GET'])
    return TestClient(app)


def _get(monkeypatch, name, body=b'x', prefix='apps', previews=()):
    """Serve one file by name and return the response."""
    return _client(monkeypatch, {name: body}, previews).get(f'/{prefix}/{_ID}/v3/{name}')


def _is_sandboxed_download(resp) -> bool:
    """The file is a download, and opens in an opaque-origin sandbox if rendered."""
    csp = resp.headers.get('content-security-policy', '')
    directives = [d.strip().split(' ')[0] for d in csp.split(';') if d.strip()]
    disposition = resp.headers.get('content-disposition', '')
    return 'sandbox' in directives and disposition.split(';')[0].strip().lower() == 'attachment'


# =============================================================================
# PAGE-TYPE FILES: pages of an app, otherwise download + sandbox. UNLISTED: always
# =============================================================================


_PAGES = ['index.html', 'docs/help.htm', 'icon.svg', 'feed.xml', 'page.xhtml', 'manual.pdf']


@pytest.mark.parametrize('name', _PAGES)
def test_an_apps_page_type_files_open_as_pages(monkeypatch, name):
    """The home page shows some of its own HTML files in frames and reads them; an app's script runs on the origin anyway."""
    resp = _get(monkeypatch, name)

    assert resp.status_code == 200
    assert 'content-disposition' not in resp.headers
    assert 'content-security-policy' not in resp.headers


@pytest.mark.parametrize('name', _PAGES)
def test_a_file_shown_without_the_app_is_a_sandboxed_download(monkeypatch, name):
    """The icon and readme of a subscription app reach people who cannot open the app: no page of its developer for them."""
    client = _client(monkeypatch, {name: b'x', 'other.html': b'x'}, previews=[name])

    assert _is_sandboxed_download(client.get(f'/apps/{_ID}/v3/{name}'))
    assert not _is_sandboxed_download(client.get(f'/apps/{_ID}/v3/other.html'))


def test_without_a_cached_verdict_a_page_is_a_sandboxed_download(monkeypatch):
    """The caller's token could not be checked: which files the app withholds is not known."""
    client = _client(monkeypatch, {'index.html': b'x'})
    monkeypatch.setattr(shell_mod, '_version_dir_cache', {})

    assert _is_sandboxed_download(client.get(f'/apps/{_ID}/v3/index.html'))


@pytest.mark.parametrize(
    ('prefix', 'name'),
    [
        ('apps', 'payload.unknownext'),
        ('apps', 'noextension'),
        ('pipelines', 'evil.svg'),
        ('pipelines', 'README.md'),
        ('pipelines', 'index.html'),
    ],
)
def test_unlisted_files_and_a_pipes_pages_are_sandboxed_downloads(monkeypatch, prefix, name):
    """A file whose extension the table does not list, from either kind, and a
    pipe's page-type file are a download (``Content-Disposition: attachment``)
    in an opaque-origin sandbox (``Content-Security-Policy: sandbox``).
    """
    resp = _get(monkeypatch, name, b'<svg xmlns="http://www.w3.org/2000/svg"/>', prefix=prefix)

    assert resp.status_code == 200
    assert _is_sandboxed_download(resp), dict(resp.headers)


def test_svg_icon_keeps_its_type_for_img_tags(monkeypatch):
    """The store tile shows a deployed icon through ``<img>``, which ignores
    Content-Disposition and never runs script: the SVG keeps its real type
    so the tile still renders it.
    """
    resp = _get(monkeypatch, 'icon.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>')

    assert resp.headers['content-type'].startswith('image/svg+xml')
    assert resp.content == b'<svg xmlns="http://www.w3.org/2000/svg"/>'


# =============================================================================
# SUBRESOURCE TYPES: served inline, cached as before
# =============================================================================


@pytest.mark.parametrize(
    'name',
    [
        'remoteEntry.js',
        'static/js/index.3f2a.js',
        'static/js/async/123.mjs',
        'static/css/index.css',
        'mf-manifest.json',
        'static/font/inter.woff2',
        'static/image/logo.png',
        'static/image/photo.jpg',
        'favicon.ico',
        'static/wasm/mod.wasm',
    ],
)
def test_subresource_files_are_served_inline(monkeypatch, name):
    """The files Module Federation and the app's own CSS load are served
    inline, without the sandbox or attachment headers: the shell's loader
    fetches them as subresources, and a worker script must not inherit a
    sandbox policy. They keep the immutable bundle cache.
    """
    resp = _get(monkeypatch, name, b'payload')

    assert resp.status_code == 200
    assert resp.content == b'payload'
    assert 'content-disposition' not in resp.headers
    assert 'sandbox' not in resp.headers.get('content-security-policy', '')
    assert resp.headers.get('cache-control') == 'private, max-age=3600, immutable'


def test_unservable_version_is_still_a_plain_404(monkeypatch):
    """The header policy does not change the oracle-free 404."""
    client = _client(monkeypatch, {'index.html': b'x'})

    assert client.get(f'/apps/{_ID}/v9/index.html').status_code == 404
    assert client.get(f'/apps/{_ID}/v3/missing.html').status_code == 404


# =============================================================================
# SERVICE WORKERS: never registered from a served file
# =============================================================================


@pytest.mark.parametrize('prefix', ['apps', 'pipelines'])
@pytest.mark.parametrize('name', ['sw.js', 'sw.mjs'])
def test_service_worker_script_fetch_is_refused(monkeypatch, prefix, name):
    """Browsers send ``Service-Worker: script`` when fetching a script to
    register as a service worker. A served script registered that way would
    sit on the main origin and intercept later requests even after the
    version is revoked, so the route answers that fetch with its plain 404.
    """
    client = _client(monkeypatch, {name: b'payload'})

    resp = client.get(f'/{prefix}/{_ID}/v3/{name}', headers={'Service-Worker': 'script'})

    assert resp.status_code == 404
    assert resp.content != b'payload'
    assert 'service-worker' in [v.strip().lower() for v in resp.headers.get('vary', '').split(',')]


@pytest.mark.parametrize('name', ['remoteEntry.js', 'index.html', 'static/image/logo.png', 'static/css/index.css'])
def test_every_bundle_response_varies_on_service_worker(monkeypatch, name):
    """Every response names Service-Worker in Vary, so a cache keys a
    service-worker fetch apart from an ordinary one.
    """
    resp = _get(monkeypatch, name)

    vary = [v.strip().lower() for v in resp.headers.get('vary', '').split(',')]
    assert 'service-worker' in vary, dict(resp.headers)


# =============================================================================
# THE TYPE COMES FROM THE EXTENSION ALONE
# =============================================================================


@pytest.mark.parametrize(
    ('name', 'media_type', 'inline'),
    [
        ('static/js/APP.JS', 'text/javascript', True),
        ('static/js/async/123.mjs', 'text/javascript', True),
        ('static/font/inter.woff2', 'font/woff2', True),
        ('docs/X.HTML', 'text/html', True),
        ('icon.svg', 'image/svg+xml', True),
        ('.js', 'application/octet-stream', False),
        ('trailing.js.', 'application/octet-stream', False),
        ('clip.ts', 'application/octet-stream', False),
    ],
)
def test_bundle_type_is_read_from_the_extension_alone(monkeypatch, name, media_type, inline):
    """Case does not matter, a name that is only an extension or ends in a dot
    has none, and an extension outside the table is a sandboxed download on
    every host: the host's mimetypes table (registry-backed on Windows) is
    never consulted.
    """
    monkeypatch.setattr(mimetypes, 'guess_type', lambda *_a, **_k: ('text/javascript', None))

    resp = _get(monkeypatch, name, b'payload')

    assert resp.status_code == 200
    assert resp.headers['content-type'].split(';')[0] == media_type
    assert ('content-disposition' not in resp.headers) is inline
