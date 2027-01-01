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

"""What ``/task/fetch`` serves inline, on the engine's own origin, and what only as a download.

A fetched file is the caller's content, served on the origin that also serves the shell. A type a
browser runs script in (an HTML page, an SVG, any XML document, a script) opened from there would run
with that origin's reach, so only the types the UI views in place are served inline: PDF, images other
than SVG, audio, video and plain text. Every other type is an attachment under the stored name, and
every answer says ``nosniff``, so a browser never reads it as another type. A download is sandboxed too,
and no stored script is ever registered as a service worker.
"""

import asyncio
import shutil
import tempfile
import time
from types import SimpleNamespace

import jwt
import pytest

from ai.account.file_store import FETCH_CLAIM_VERSION
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.modules.task.fetch import _viewed_inline, handle_fetch

#: The key the test signs its links with, and the handler checks them with
_SIGNING_KEY = 'test-signing-key-of-32-bytes-min!'

#: The folder of the stored files, as a resolved claim names it
_FOLDER = 'users/user-1/files/.tmp'

#: Script-capable files: each is served only as a download
_ACTIVE = ('a.svg', 'a.svgz', 'a.html', 'a.htm', 'a.xhtml', 'a.xht', 'a.xml', 'a.xsl', 'a.js', 'a.mjs', 'a.bin')

#: Files the UI views in place, each with the type it is served as (wav's name differs between platforms)
_INLINE = (
    ('a.pdf', 'application/pdf'),
    ('a.png', 'image/png'),
    ('a.jpg', 'image/jpeg'),
    ('a.mp3', 'audio/mpeg'),
    ('a.wav', 'audio/'),
    ('a.mp4', 'video/mp4'),
    ('a.txt', 'text/plain'),
    # Python's own table has no type for these two
    ('a.webp', 'image/webp'),
    ('a.ogg', 'audio/ogg'),
    ('a.bmp', 'image/bmp'),
    ('a.mov', 'video/quicktime'),
)


@pytest.fixture
def store(monkeypatch):
    """A filesystem store the handler serves from, and the signing key it checks links with."""
    root = tempfile.mkdtemp()
    served = Store(FilesystemStore(f'filesystem://{root}'))
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: served))
    monkeypatch.setenv('RR_SIGNING_KEY', _SIGNING_KEY)
    yield served
    shutil.rmtree(root, ignore_errors=True)


def _fetch(store, name: str, headers=None, **claims):
    """Store a file under ``name`` and fetch it through a link signed for it; returns the handler's response."""
    path = f'{_FOLDER}/{name}'
    target = store._store._get_full_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(document.domain)</script></svg>')
    claim = {'sub': 'user-1', 'path': path, 'v': FETCH_CLAIM_VERSION, 'exp': int(time.time()) + 600, **claims}
    token = jwt.encode(claim, _SIGNING_KEY, algorithm='HS256')
    # handle_fetch reads only these two
    return asyncio.run(handle_fetch(SimpleNamespace(query_params={'token': token}, headers=headers or {})))


@pytest.mark.parametrize('name', _ACTIVE)
def test_a_script_capable_file_is_served_only_as_a_download_of_its_stored_name(store, name):
    response = _fetch(store, name)

    assert response.status_code == 200
    assert response.headers.get('content-disposition') == f'attachment; filename="{name}"', name
    assert response.headers.get('content-security-policy') == 'sandbox'
    assert response.headers.get('x-content-type-options') == 'nosniff'


@pytest.mark.parametrize('name, served', _INLINE)
def test_a_file_the_ui_views_in_place_stays_inline_with_its_own_type(store, name, served):
    response = _fetch(store, name)

    assert response.status_code == 200
    assert response.headers['content-type'].startswith(served), name
    assert 'content-disposition' not in response.headers, name
    assert 'content-security-policy' not in response.headers, name
    assert response.headers.get('x-content-type-options') == 'nosniff'


@pytest.mark.parametrize(
    'name, served',
    [
        ('a.zip', 'application/zip'),
        ('a.tar', 'application/x-tar'),
        ('a.csv', 'text/csv'),
        ('a.tsv', 'text/tab-separated-values'),
        ('a.md', 'text/markdown'),
        ('a.vtt', 'text/vtt'),
        ('a.doc', 'application/msword'),
        ('a.xls', 'application/vnd.ms-excel'),
        ('a.ppt', 'application/vnd.ms-powerpoint'),
    ],
)
def test_a_common_download_keeps_its_own_type(store, name, served):
    """The type tells the caller what it got, and keeps the gzip middleware off an archive."""
    response = _fetch(store, name)

    assert response.headers.get('content-disposition') == f'attachment; filename="{name}"'
    assert response.headers.get('content-security-policy') == 'sandbox'
    assert response.headers['content-type'].split(';')[0] == served


def test_a_link_minted_with_a_download_name_is_that_download_whatever_the_type(store):
    response = _fetch(store, 'a.png', download_name='holiday.png')

    assert response.headers.get('content-disposition') == 'attachment; filename="holiday.png"'
    assert response.headers['content-type'] == 'image/png'
    assert response.headers.get('content-security-policy') == 'sandbox'
    assert response.headers.get('x-content-type-options') == 'nosniff'


@pytest.mark.parametrize('name', ['sw.js', 'sw.mjs', 'a.png'])
def test_a_service_worker_fetch_is_answered_as_a_missing_file(store, name):
    """A browser marks the fetch of a script it registers as a service worker; that script would then answer for this origin."""
    response = _fetch(store, name, headers={'service-worker': 'script'})

    assert response.status_code == 404
    assert response.headers['vary'] == 'Service-Worker'
    assert _fetch(store, name).headers['vary'] == 'Service-Worker'


def test_only_a_single_file_is_served(monkeypatch):
    """The one /task/fetch route takes its token in the query: no link opens a whole directory."""
    import ai.account.app_build as app_build
    import ai.modules.task as task_module

    class Stub:
        def __init__(self, *args, **kwargs):
            pass

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    for name in ('TaskServer', 'TaskScheduler'):
        monkeypatch.setattr(task_module, name, Stub)
    monkeypatch.setattr(task_module, 'start_task_home_sweep', lambda: None)
    monkeypatch.setattr(app_build, 'init_worker', lambda server: Stub())
    routes = []
    server = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace()),
        add_socket=lambda *args, **kwargs: None,
        add_route=lambda path, *args, **kwargs: routes.append(path),
        on_stopping=lambda callback: None,
    )
    task_module.initModule(server, {})

    assert [path for path in routes if path.startswith('/task/fetch')] == ['/task/fetch']


@pytest.mark.parametrize(
    'media_type, inline',
    [('image/svg+XML', False), ('IMAGE/SVG+XML; charset=utf-8', False), ('Image/PNG', True), ('Application/PDF', True)],
)
def test_a_type_written_in_upper_case_or_with_a_parameter_is_judged_by_the_type_alone(media_type, inline):
    """A system type map can hold upper case; `image/svg+XML` is still a document a browser runs script in."""
    assert _viewed_inline(media_type) is inline


def test_a_type_the_host_maps_an_extension_to_does_not_make_a_script_inline(store, monkeypatch):
    """A host's own type table (the Windows registry, a mime.types file) is not asked: `.mjs` stays a download."""
    import mimetypes

    mimetypes.init()
    for table in mimetypes._db.types_map:
        monkeypatch.setitem(table, '.mjs', 'text/plain')
    monkeypatch.setitem(mimetypes.types_map, '.mjs', 'text/plain')

    response = _fetch(store, 'a.mjs')

    assert response.headers.get('content-disposition') == 'attachment; filename="a.mjs"'
    assert response.media_type == 'text/javascript'
