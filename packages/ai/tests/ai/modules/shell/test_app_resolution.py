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

"""The artifact serving route: ``/apps/*`` and ``/pipelines/*`` through ONE handler.

Tests mount ``artifact_static`` on both prefixes and ``artifacts_session`` on
``/artifacts/session`` (the task_http suite's minimal-FastAPI pattern) with
the resolvers faked, and pin the three shapes per kind:

  - ``<id>/v<N>/<rest>`` streams the version's serving dir from the store,
    immutable; the kind-specific dir comes from the resolver, nothing else
    differs between an app and a pipe;
  - ``<id>/<rest>`` answers 302 to the caller's current version, no-cache;
  - ``<id>`` answers the resolution document (the deploy smoke-test probe),
    EXACTLY the safe subset: a new field must consciously edit this test.

Every miss is one 404 (no existence oracle), the on-disk static tree is gone,
``/apps/session`` is gone, and the cookie ``/artifacts/session`` mints rides
path '/'.
"""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.gzip import GZipMiddleware

import ai.account.pipe_deploy as pipe_deploy_mod
import ai.modules.shell.shell as shell_mod
from ai.account import account as account_singleton
from ai.account.store import Store
from tests.ai.account.test_app_build import _TextBlobStore


# =============================================================================
# HELPERS
# =============================================================================

# A manifest entry as the account resolvers mint it: the safe fields PLUS
# internal facts that must never leak through the probe.
HOME = {
    'id': 'rocketride.home',
    'name': 'Home',
    'version': '3.1.0',
    'registryVersion': 7,
    'orgId': 'platform-org',
    'mode': 'free',
    'authenticated': False,
}

# The pipe pin the published-rung resolver answers with.
PIN = SimpleNamespace(version=4, deployment=SimpleNamespace(org_id='org-1', team_id='@public', project_id='acme.doc'))


def _client(
    monkeypatch,
    apps=(HOME,),
    servable=(7,),
    pin=PIN,
    pipe_servable=(4,),
    files=None,
    capture=None,
    store=None,
    previews=None,
):
    """A TestClient over the shell module's artifact routes with the resolvers faked.

    Args:
        monkeypatch:   pytest fixture.
        apps:          Manifest entries _apps_for_token should resolve.
        servable:      App registry versions the caller may fetch (what
                       _verdict_for reports for kind 'app').
        pin:           The pin resolve_pipe_version answers (None = nothing serves).
        pipe_servable: Pipe registry versions the caller may fetch.
        files:         {store path: bytes} the fake store serves.
        capture:       Optional list collecting the tokens resolution saw.
        store:         A store backend to serve from in place of ``files``.
        previews:      {app version: files shown to people the app is withheld from}.
    """

    async def fake_apps_for_token(token: str) -> list:
        if capture is not None:
            capture.append(token)
        return list(apps)

    async def fake_verdict_for(
        token: str, kind: str, artifact_id: str, want: int | None = None, path: str | None = None
    ) -> tuple:
        versions = servable if kind == 'app' else pipe_servable
        return {version: f'{kind}/{artifact_id}/v{version}/dir' for version in versions}, previews or {}

    async def fake_resolve_pipe_version(info, pipe_id):
        return pin

    async def fake_versions(org_id, project_id):
        return [{'version': 4, 'metadata': {'manifest': {'name': 'Doc Brain', 'mode': 'free'}}}]

    async def read_bytes(path: str) -> bytes:
        if files is None or path not in files:
            raise FileNotFoundError(path)
        return files[path]

    # The handle API over the same files: bytes as given, so both readings agree
    async def open_read(path: str) -> dict:
        data = await read_bytes(path)
        return {'context': io.BytesIO(data), 'size': len(data)}

    async def read_chunk(path: str, context: io.BytesIO, offset: int, length: int = 4_194_304) -> bytes:
        context.seek(offset)
        return context.read(length)

    async def close_read(path: str, context: io.BytesIO) -> None:
        context.close()

    backend = (
        store
        if store is not None
        else SimpleNamespace(read_bytes=read_bytes, open_read=open_read, read_chunk=read_chunk, close_read=close_read)
    )

    monkeypatch.setattr(shell_mod, '_apps_for_token', fake_apps_for_token)
    monkeypatch.setattr(shell_mod, '_verdict_for', fake_verdict_for)
    monkeypatch.setattr(pipe_deploy_mod, 'resolve_pipe_version', fake_resolve_pipe_version)
    monkeypatch.setattr(account_singleton, 'deployments_versions', fake_versions, raising=False)
    monkeypatch.setattr(Store, 'instance', staticmethod(lambda: SimpleNamespace(_store=backend)))

    app = FastAPI()
    app.add_api_route('/artifacts/session', shell_mod.artifacts_session, methods=['POST'])
    for prefix in ('apps', 'pipelines'):
        app.add_api_route(f'/{prefix}/{{file_path:path}}', shell_mod.artifact_static, methods=['GET', 'HEAD'])
    return TestClient(app)


# =============================================================================
# RESOLUTION — the bare id
# =============================================================================


def test_bare_app_id_answers_the_resolution_document(monkeypatch):
    """The probe: what a bundle fetch would serve, and nothing more."""
    seen: list = []
    client = _client(monkeypatch, capture=seen)

    # Cookies belong on the client instance (per-request cookies are
    # deprecated in starlette's TestClient).
    client.cookies.set(shell_mod._APP_COOKIE, 'tok-1')
    resp = client.get('/apps/rocketride.home')

    assert resp.status_code == 200
    # EXACT payload — the safe subset is a contract, not a starting point.
    assert resp.json() == {
        'appId': 'rocketride.home',
        'name': 'Home',
        'version': '3.1.0',
        'registryVersion': 7,
        'entry': '/apps/rocketride.home/v7/remoteEntry.js',
    }
    # Mutable resolution facts must never be pinned by a client cache.
    assert resp.headers['cache-control'] == 'no-cache, must-revalidate'
    # Resolution ran under the SAME identity a bundle fetch would use.
    assert seen == ['tok-1']


def test_bare_pipe_id_answers_the_same_shape(monkeypatch):
    """The pipe probe: the published-rung resolver's version, the version's serving root as entry."""
    client = _client(monkeypatch)
    resp = client.get('/pipelines/acme.doc')

    assert resp.status_code == 200
    assert resp.json() == {
        'pipeId': 'acme.doc',
        'name': 'Doc Brain',
        'version': '',
        'registryVersion': 4,
        'entry': '/pipelines/acme.doc/v4/',
    }
    assert resp.headers['cache-control'] == 'no-cache, must-revalidate'


def test_anonymous_resolution_uses_the_empty_identity(monkeypatch):
    """No cookie resolves as anonymous — the public set."""
    seen: list = []
    client = _client(monkeypatch, capture=seen)

    assert client.get('/apps/rocketride.home').status_code == 200
    assert seen == ['']


@pytest.mark.parametrize('url', ['/apps/ghost.app', '/pipelines/ghost.pipe', '/apps/rocketride.home/v7'])
def test_invisible_or_versionless_ids_are_the_one_404(monkeypatch, url):
    """An artifact the caller cannot see, or a version with no file, is the same 404 as any miss."""
    client = _client(monkeypatch, apps=[], pin=None)
    assert client.get(url).status_code == 404


def test_entry_only_row_is_not_resolvable(monkeypatch):
    """A visible entry WITHOUT a registryVersion (dev-overlay-only) has nothing versioned to serve."""
    overlay = {'id': 'me.dev', 'name': 'Dev', 'entry': 'http://localhost:3100/remoteEntry.js'}
    client = _client(monkeypatch, apps=[overlay])
    assert client.get('/apps/me.dev').status_code == 404


def test_unservable_version_is_not_resolvable(monkeypatch):
    """A version the caller cannot actually fetch is never advertised, for either kind."""
    client = _client(monkeypatch, servable=(), pipe_servable=())
    assert client.get('/apps/rocketride.home').status_code == 404
    assert client.get('/pipelines/acme.doc').status_code == 404


# =============================================================================
# VERSIONED — canonical, immutable, both kinds through one handler
# =============================================================================


def test_versioned_app_file_streams_from_the_versions_dir(monkeypatch):
    client = _client(monkeypatch, files={'app/rocketride.home/v7/dir/remoteEntry.js': b'export {}'})
    resp = client.get('/apps/rocketride.home/v7/remoteEntry.js')

    assert resp.status_code == 200 and resp.content == b'export {}'
    assert resp.headers['cache-control'] == 'private, max-age=3600, immutable'
    assert resp.headers['content-type'].startswith('text/javascript') or 'javascript' in resp.headers['content-type']
    assert 'content-security-policy' not in resp.headers
    assert 'content-disposition' not in resp.headers


def test_versioned_pipe_file_streams_from_the_pipes_dir(monkeypatch):
    """The kind-specific dir is the resolver's; the handler is the same."""
    client = _client(monkeypatch, files={'pipe/acme.doc/v4/dir/docs/README.md': b'# Doc Brain'})
    resp = client.get('/pipelines/acme.doc/v4/docs/README.md')

    assert resp.status_code == 200 and resp.content == b'# Doc Brain'
    assert resp.headers['cache-control'] == 'private, max-age=3600, immutable'


@pytest.mark.parametrize(
    'name',
    ['page.html', 'a.HTM', 'b.xhtml', 'icon.svg', 'c.svgz', 'e.js', 'f.mjs', 'x.xml', 'shot.png.gz', 'README.md'],
)
def test_versioned_pipe_active_and_non_raster_files_are_sandboxed_attachments(monkeypatch, name):
    """Pipe listing files share the shell origin, so active/non-raster types get CSP sandbox and attachment."""
    client = _client(monkeypatch, files={f'pipe/acme.doc/v4/dir/{name}': b'<script>alert(1)</script>'})
    resp = client.get(f'/pipelines/acme.doc/v4/{name}')

    assert resp.status_code == 200
    assert resp.headers['content-security-policy'] == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    assert resp.headers['x-content-type-options'] == 'nosniff'
    assert resp.headers['content-disposition'] == 'attachment'


@pytest.mark.parametrize('name', ['icon.png', 'photo.jpg', 'anim.gif', 'shot.webp', 'hero.avif'])
def test_versioned_pipe_raster_images_stay_inline_and_sandboxed(monkeypatch, name):
    """Passive raster images stay viewable inline while still carrying sandbox CSP and nosniff."""
    client = _client(monkeypatch, files={f'pipe/acme.doc/v4/dir/{name}': b'\x89PNG'})
    resp = client.get(f'/pipelines/acme.doc/v4/{name}')

    assert resp.status_code == 200
    assert resp.headers['content-security-policy'] == "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    assert resp.headers['x-content-type-options'] == 'nosniff'
    assert 'content-disposition' not in resp.headers


def test_versioned_miss_is_the_one_404(monkeypatch):
    """Unentitled version, absent file and traversal alike."""
    client = _client(monkeypatch, files={'app/rocketride.home/v7/dir/remoteEntry.js': b'x'})
    assert client.get('/apps/rocketride.home/v9/remoteEntry.js').status_code == 404
    assert client.get('/apps/rocketride.home/v7/missing.js').status_code == 404
    assert client.get('/apps/rocketride.home/v7/..%5Cremote.js').status_code == 404
    assert client.get('/pipelines/acme.doc/v4/docs/README.md').status_code == 404


#: A pipe's binary store file: a PNG header, then every byte value
PNG_BYTES = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + bytes(range(256))


@pytest.mark.parametrize(
    'payload',
    [
        PNG_BYTES,
        '# Café über straße\n'.encode('utf-8'),
        '# Doc Brain — 文档\n'.encode('utf-8'),
    ],
    ids=['binary', 'latin-1 range text', 'text above U+00FF'],
)
def test_a_pipes_store_file_is_served_as_its_writer_stored_it_on_a_text_backend(monkeypatch, payload):
    """A pipe's store/ files have one writer, the file store's raw write: on a backend whose
    read_file decodes UTF-8 and whose read_bytes is the Latin-1 pair (Azure's), the route reads
    them raw and serves them byte-identical, where read_bytes would 404 or alter them.
    """
    backend = _TextBlobStore()
    asyncio.run(backend.write_object('pipe/acme.doc/v4/dir/store/icon.png', payload))
    client = _client(monkeypatch, store=backend)

    resp = client.get('/pipelines/acme.doc/v4/store/icon.png')

    assert resp.status_code == 200
    assert resp.content == payload


def test_an_apps_dist_file_is_still_read_through_read_bytes_on_a_text_backend(monkeypatch):
    """An app's dist/ tree has one writer, write_bytes: the route keeps reading it through read_bytes,
    so the non-ASCII bytes the build wrote come back whole, not the UTF-8 pairs the backend holds.
    """
    payload = 'export const title = "Café — Doc Brain";\n'.encode('utf-8')
    backend = _TextBlobStore()
    asyncio.run(backend.write_bytes('app/rocketride.home/v7/dir/remoteEntry.js', payload))
    # What the backend holds is the Latin-1 pair encoding, so a raw read would not be the file
    assert backend.blobs['app/rocketride.home/v7/dir/remoteEntry.js'] != payload
    client = _client(monkeypatch, store=backend)

    resp = client.get('/apps/rocketride.home/v7/remoteEntry.js')

    assert resp.status_code == 200
    assert resp.content == payload


# =============================================================================
# BYTE RANGES: what a video player asks for
# =============================================================================


@pytest.mark.parametrize(
    'headers, status, body, content_range',
    [
        ({'Range': 'bytes=0-1'}, 206, slice(0, 2), 'bytes 0-1/5000'),
        ({'Range': 'bytes=100-'}, 206, slice(100, None), 'bytes 100-4999/5000'),
        ({'Range': 'bytes=-10'}, 206, slice(-10, None), 'bytes 4990-4999/5000'),
        ({'Range': 'bytes=4990-9999'}, 206, slice(4990, None), 'bytes 4990-4999/5000'),
        ({'Range': 'bytes=5000-'}, 416, None, 'bytes */5000'),
        ({'Range': 'bytes=-0'}, 416, None, 'bytes */5000'),
        ({'Range': 'bytes=0-1,5-6'}, 200, slice(None), None),
        ({'Range': 'bytes=9-1'}, 200, slice(None), None),
        ({'Range': 'bytes=0-1', 'If-Range': '"x"'}, 200, slice(None), None),
        ({}, 200, slice(None), None),
    ],
)
def test_a_versioned_file_answers_one_byte_range(monkeypatch, headers, status, body, content_range):
    """One range is a 206 of exactly those bytes, never gzipped; what cannot be honoured is a 416 or the whole file."""
    # .js, so the gzip layer would compress it if a 206 reached the compressor
    data = bytes(i % 251 for i in range(5000))
    client = _client(monkeypatch, files={'app/rocketride.home/v7/dir/a.js': data})
    client.app.add_middleware(GZipMiddleware, minimum_size=1024)

    resp = client.get('/apps/rocketride.home/v7/a.js', headers=headers)

    assert resp.status_code == status
    assert resp.content == (data[body] if body else b'')
    assert resp.headers.get('content-range') == content_range
    if status == 206:
        assert 'content-encoding' not in resp.headers
        assert resp.headers['content-length'] == str(len(resp.content))
    if status != 416:
        assert resp.headers['accept-ranges'] == 'bytes'


@pytest.mark.parametrize(
    'method, headers, status, content_range',
    [('GET', {'Range': 'bytes=0-3'}, 206, 'bytes 0-3/15'), ('HEAD', {}, 200, None)],
    ids=['range', 'head'],
)
@pytest.mark.parametrize(
    'url, key',
    [
        ('/apps/rocketride.home/v7/page.html', 'app/rocketride.home/v7/dir/page.html'),
        ('/pipelines/acme.doc/v4/page.html', 'pipe/acme.doc/v4/dir/page.html'),
    ],
    ids=['app', 'pipe'],
)
def test_a_range_or_head_of_an_html_file_is_still_a_sandboxed_download(
    monkeypatch, url, key, method, headers, status, content_range
):
    """The 206 and the HEAD answer carry the same protective headers as the whole file."""
    client = _client(monkeypatch, files={key: b'<h1>hello</h1>\n'}, previews={7: {'page.html'}})

    resp = client.request(method, url, headers=headers)

    assert resp.status_code == status
    assert resp.headers.get('content-range') == content_range
    assert resp.headers['content-disposition'] == 'attachment'
    assert 'sandbox' in resp.headers['content-security-policy']


def test_a_video_carries_a_validator_and_resumes_under_it(monkeypatch):
    """Without one a browser keeps no partial answer, and downloads the video again on every visit."""
    client = _client(monkeypatch, files={'app/rocketride.home/v7/dir/a.mp4': b'0123456789'})
    url = '/apps/rocketride.home/v7/a.mp4'

    etag = client.get(url).headers['etag']

    resumed = client.get(url, headers={'Range': 'bytes=8-', 'If-Range': etag})
    assert (resumed.status_code, resumed.content, resumed.headers['etag']) == (206, b'89', etag)
    assert client.get(url, headers={'Range': 'bytes=8-', 'If-Range': '"app-v6"'}).status_code == 200


def test_an_open_range_is_read_as_it_is_sent_and_head_reads_nothing(monkeypatch):
    """A public route must not hold a whole video in memory, nor keep its handle when the player goes away."""
    size = 3 * 4_194_304
    reads: list = []
    closed: list = []

    async def open_read(path: str) -> dict:
        return {'context': {}, 'size': size}

    async def read_chunk(path: str, context: dict, offset: int, length: int = 4_194_304) -> bytes:
        reads.append((offset, length))
        return bytes(length)

    async def close_read(path: str, context: dict) -> None:
        closed.append(path)

    store = SimpleNamespace(open_read=open_read, read_chunk=read_chunk, close_read=close_read)
    client = _client(monkeypatch, store=store)
    url = '/apps/rocketride.home/v7/a.mp4'

    head = client.head(url)
    assert (head.status_code, head.headers['content-length'], reads, len(closed)) == (200, str(size), [], 1)

    whole = client.get(url, headers={'Range': 'bytes=0-'})
    assert (whole.status_code, len(whole.content), len(reads), len(closed)) == (206, size, 3, 2)

    # The client leaves while the first chunk is being sent
    reads.clear()
    gone = asyncio.Event()
    asked = iter([{'type': 'http.request', 'body': b'', 'more_body': False}])

    async def receive() -> dict:
        message = next(asked, None)
        if message is None:
            await gone.wait()
            return {'type': 'http.disconnect'}
        return message

    async def send(message: dict) -> None:
        if message['type'] == 'http.response.body':
            gone.set()
            await asyncio.sleep(60)

    scope = {
        'type': 'http',
        'method': 'GET',
        'path': url,
        'raw_path': url.encode(),
        'root_path': '',
        'scheme': 'http',
        'query_string': b'',
        'headers': [(b'range', b'bytes=0-')],
    }
    asyncio.run(asyncio.wait_for(client.app(scope, receive, send), 10))
    assert (len(reads), len(closed)) == (1, 3)


def test_a_range_on_a_version_the_caller_may_not_load_is_the_same_404(monkeypatch):
    """The access check runs first: neither the bytes nor the file's size leak through a range."""
    client = _client(monkeypatch, files={'app/rocketride.home/v9/dir/a.js': b'secret'})

    for value in ('bytes=0-1', 'bytes=99-'):
        resp = client.get('/apps/rocketride.home/v9/a.js', headers={'Range': value})
        assert resp.status_code == 404
        assert 'content-range' not in resp.headers


# =============================================================================
# UNVERSIONED — 302 to the caller's current version
# =============================================================================


def test_unversioned_app_path_redirects_to_the_current_version(monkeypatch):
    client = _client(monkeypatch)
    resp = client.get('/apps/rocketride.home/icon.svg', follow_redirects=False)

    assert resp.status_code == 302
    assert resp.headers['location'] == '/apps/rocketride.home/v7/icon.svg'
    assert resp.headers['cache-control'] == 'no-cache'


def test_unversioned_pipe_path_redirects_to_the_current_version(monkeypatch):
    client = _client(monkeypatch)
    resp = client.get('/pipelines/acme.doc/images/flow.png', follow_redirects=False)

    assert resp.status_code == 302
    assert resp.headers['location'] == '/pipelines/acme.doc/v4/images/flow.png'
    assert resp.headers['cache-control'] == 'no-cache'


def test_unversioned_redirect_re_encodes_the_decoded_segments(monkeypatch):
    """The request path arrives decoded; the Location names the same file, encoded again (a space, a '#')."""
    client = _client(monkeypatch)
    resp = client.get('/pipelines/acme.doc/images/flow%20a%23b.png', follow_redirects=False)

    assert resp.status_code == 302
    assert resp.headers['location'] == '/pipelines/acme.doc/v4/images/flow%20a%23b.png'


def test_unversioned_path_of_an_unresolvable_artifact_is_404_not_a_disk_read(monkeypatch):
    """The on-disk static tree is gone: nothing serves unversioned, and there is no root to probe."""
    client = _client(monkeypatch, apps=[], pin=None)
    assert client.get('/apps/rocketride.home/icon.svg', follow_redirects=False).status_code == 404
    assert not hasattr(shell_mod, '_apps_root')


# =============================================================================
# THE COOKIE — /artifacts/session, path '/'
# =============================================================================


def test_artifacts_session_mints_the_cookie_on_the_root_path(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(shell_mod, '_authenticated', AsyncMock(return_value=SimpleNamespace(userId='u1')))

    resp = client.post('/artifacts/session', headers={'Authorization': 'Bearer tok-1'})

    assert resp.status_code == 200 and resp.json() == {'ok': True}
    cookie = resp.headers['set-cookie']
    assert cookie.startswith(f'{shell_mod._APP_COOKIE}=tok-1;') and 'Path=/;' in cookie and 'HttpOnly' in cookie


def test_artifacts_session_refuses_an_invalid_token(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(shell_mod, '_authenticated', AsyncMock(return_value=None))

    assert client.post('/artifacts/session', headers={'Authorization': 'Bearer bad'}).status_code == 401
    assert client.post('/artifacts/session').json() == {'ok': False}


# A page inside a code editor's webview, as VS Code names it
_WEBVIEW_ORIGIN = 'vscode-webview://1icn81kir51gm7t9mab2sps0q2uli4i4nnhheoi9il060evc706u'


@pytest.mark.parametrize(
    'origin',
    [
        None,  # a same-origin request the browser sent without the header
        'http://testserver',  # the server's own origin
        'https://app.example.com',  # another website
        'vscode-webview://',  # the scheme with no webview id
        'https://vscode-webview.example.com',  # a website that only looks like one
        'vscode-webview://abc/path',  # an origin never carries a path
    ],
)
def test_artifacts_session_keeps_the_cookie_lax_for_every_origin_but_an_editor_webview(monkeypatch, origin):
    client = _client(monkeypatch)
    monkeypatch.setattr(shell_mod, '_authenticated', AsyncMock(return_value=SimpleNamespace(userId='u1')))
    headers = {'Authorization': 'Bearer tok-1', **({'Origin': origin} if origin is not None else {})}

    cookie = client.post('/artifacts/session', headers=headers).headers['set-cookie']

    # Exactly the cookie a browser session had before the webview case existed
    assert cookie == f'{shell_mod._APP_COOKIE}=tok-1; HttpOnly; Path=/; SameSite=lax'


def test_artifacts_session_mints_a_cross_site_cookie_for_an_editor_webview(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(shell_mod, '_authenticated', AsyncMock(return_value=SimpleNamespace(userId='u1')))

    resp = client.post('/artifacts/session', headers={'Authorization': 'Bearer tok-1', 'Origin': _WEBVIEW_ORIGIN})

    # SameSite=None so the webview's cross-site bundle fetches carry it, and Secure, without which a browser drops it
    assert resp.status_code == 200 and resp.json() == {'ok': True}
    assert resp.headers['set-cookie'] == f'{shell_mod._APP_COOKIE}=tok-1; HttpOnly; Path=/; SameSite=none; Secure'


def test_artifacts_session_still_refuses_an_invalid_token_from_an_editor_webview(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(shell_mod, '_authenticated', AsyncMock(return_value=None))

    resp = client.post('/artifacts/session', headers={'Authorization': 'Bearer bad', 'Origin': _WEBVIEW_ORIGIN})

    assert resp.status_code == 401 and 'set-cookie' not in resp.headers


def test_apps_session_is_gone(monkeypatch):
    """The old mint point no longer exists: a POST finds no handler (the GET
    catch-all owns the path, so the router answers 405) and a GET resolves
    'session' as an id nobody can see.
    """
    client = _client(monkeypatch, apps=[])
    assert client.post('/apps/session', headers={'Authorization': 'Bearer tok'}).status_code == 405
    assert client.get('/apps/session').status_code == 404
    assert not hasattr(shell_mod, 'apps_session') and not hasattr(shell_mod, 'apps_static')


# =============================================================================
# R303 — an app's pipes folder, beside its bundle on disk, is never served
# =============================================================================

#: A platform app's pipe: on disk in seed/apps/<id>.source/, and in a seeded version's source/ tree
SOURCE_PIPE = b'{"pipeline": {"schema": 2, "project_id": "home-pipe", "components": []}}'

#: What the fake shell build's SPA document holds
SHELL_INDEX = b'<html>shell</html>'


def _source_folder_client(tmp_path, monkeypatch):
    """The artifact routes plus the shell route over an engine whose seed tree holds the app's .source folder.

    On disk the engine has ``static/shell`` (served) and, beside ``static``,
    ``seed/apps`` (read by the seed only). The store holds the seeded
    version's dist/ and, beside it, the source/ tree the seed writes the pipe
    into; only ``rocketride.home`` has a registry version, as on a real
    engine (no row is named ``*.source``).
    """
    static = tmp_path / 'static'
    seed = tmp_path / 'seed'
    (static / 'shell').mkdir(parents=True)
    (static / 'shell' / 'index.html').write_bytes(SHELL_INDEX)
    (seed / 'apps' / 'rocketride.home').mkdir(parents=True)
    (seed / 'apps' / 'rocketride.home' / 'remoteEntry.js').write_bytes(b'export {}')
    (seed / 'apps' / 'rocketride.home.source').mkdir(parents=True)
    (seed / 'apps' / 'rocketride.home.source' / 'SQL.pipe').write_bytes(SOURCE_PIPE)
    monkeypatch.setattr(shell_mod, '_root_dir', str(tmp_path))
    monkeypatch.setattr(shell_mod, '_shell_root', str(static / 'shell'))

    client = _client(
        monkeypatch,
        files={
            'app/rocketride.home/v7/dir/remoteEntry.js': b'export {}',
            'app/rocketride.home/v7/source/SQL.pipe': SOURCE_PIPE,
        },
    )

    async def registered_only(token, kind, artifact_id, want=None, path=None):
        served = {7: f'app/{artifact_id}/v7/dir'} if (kind, artifact_id) == ('app', 'rocketride.home') else {}
        return served, {}

    monkeypatch.setattr(shell_mod, '_verdict_for', registered_only)
    client.app.add_api_route('/shell/{file_path:path}', shell_mod.shell_static, methods=['GET'])
    return client


@pytest.mark.parametrize(
    'url',
    [
        # The folder named as if it were an app, versioned, unversioned and bare
        '/apps/rocketride.home.source/SQL.pipe',
        '/apps/rocketride.home.source/v7/SQL.pipe',
        '/apps/rocketride.home.source',
        # Walking out of the version's dist/ into its source/ tree, or to the folder on disk
        '/apps/rocketride.home/v7/%2e%2e/source/SQL.pipe',
        '/apps/rocketride.home/v7/..%2Fsource%2FSQL.pipe',
        '/apps/rocketride.home/v7/%2e%2e/%2e%2e/rocketride.home.source/SQL.pipe',
        '/apps/rocketride.home/%2e%2e/rocketride.home.source/SQL.pipe',
        '/apps/%2e%2e/rocketride.home.source/SQL.pipe',
    ],
)
def test_the_apps_route_never_serves_an_apps_pipes(tmp_path, monkeypatch, url):
    """The pipes folder beside the bundle (and a version's source/ tree) is the one 404, whatever the spelling."""
    client = _source_folder_client(tmp_path, monkeypatch)

    resp = client.get(url, follow_redirects=False)

    assert resp.status_code == 404
    assert SOURCE_PIPE not in resp.content


@pytest.mark.parametrize(
    'url',
    [
        '/shell/%2e%2e/apps/rocketride.home.source/SQL.pipe',
        '/shell/..%2Fapps%2Frocketride.home.source%2FSQL.pipe',
        # Out of static/ altogether, into the seed tree beside it
        '/shell/%2e%2e/%2e%2e/seed/apps/rocketride.home.source/SQL.pipe',
        '/shell/..%2F..%2Fseed%2Fapps%2Frocketride.home.source%2FSQL.pipe',
        '/shell/%2e%2e/%2e%2e/seed/apps/rocketride.home/remoteEntry.js',
    ],
)
def test_the_shell_route_never_walks_out_to_an_apps_pipes(tmp_path, monkeypatch, url):
    """The one route that reads the static tree on disk keeps a walk out of shell/, to the seed tree too, to the SPA document."""
    client = _source_folder_client(tmp_path, monkeypatch)

    resp = client.get(url, follow_redirects=False)

    assert resp.content == SHELL_INDEX
    assert SOURCE_PIPE not in resp.content
