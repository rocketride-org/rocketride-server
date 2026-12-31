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

"""What a stored or built file is served as: the one type table of the routes that serve them.

``/apps`` and ``/pipelines`` (``ai.modules.shell.shell``) serve a version's files and ``/task/fetch``
(``ai.modules.task.fetch``) a stored one, all on the origin that also serves the shell. Each route keeps
its own list of the types it serves inline, because those differ on purpose: a bundle's script runs, a
fetched one is downloaded.
"""

#: A file a browser must not open as a page of this origin: a download, and in an opaque origin if opened anyway.
SANDBOXED_DOWNLOAD_HEADERS = {'Content-Security-Policy': 'sandbox', 'Content-Disposition': 'attachment'}

# Fixed here rather than read from the host's mimetypes table: on Windows that table comes from the
# registry, so the same file could get different headers on different hosts.
_TYPES_BY_EXTENSION = {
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
    '.jpe': 'image/jpeg',
    '.gif': 'image/gif',
    '.webp': 'image/webp',
    '.avif': 'image/avif',
    '.heic': 'image/heic',
    '.heif': 'image/heif',
    '.bmp': 'image/bmp',
    '.tif': 'image/tiff',
    '.tiff': 'image/tiff',
    '.ico': 'image/vnd.microsoft.icon',
    '.svg': 'image/svg+xml',
    '.html': 'text/html',
    '.htm': 'text/html',
    '.txt': 'text/plain',
    '.srt': 'text/plain',
    '.mp4': 'video/mp4',
    '.webm': 'video/webm',
    '.mov': 'video/quicktime',
    '.mpg': 'video/mpeg',
    '.mpeg': 'video/mpeg',
    '.avi': 'video/x-msvideo',
    '.mp3': 'audio/mpeg',
    '.wav': 'audio/wav',
    '.ogg': 'audio/ogg',
    '.aac': 'audio/aac',
    '.opus': 'audio/opus',
    '.aif': 'audio/x-aiff',
    '.aiff': 'audio/x-aiff',
    '.xml': 'application/xml',
    '.xhtml': 'application/xhtml+xml',
    '.pdf': 'application/pdf',
    # Downloads on every route: no route lists these as inline
    '.csv': 'text/csv',
    '.tsv': 'text/tab-separated-values',
    '.md': 'text/markdown',
    '.vtt': 'text/vtt',
    '.doc': 'application/msword',
    '.xls': 'application/vnd.ms-excel',
    '.ppt': 'application/vnd.ms-powerpoint',
    '.zip': 'application/zip',
    '.tar': 'application/x-tar',
}


def served_type(name: str) -> str:
    """The type a file is served as, from its extension alone; ``application/octet-stream`` for one not listed."""
    dot = name.rfind('.')
    known = _TYPES_BY_EXTENSION.get(name[dot:].lower()) if dot > 0 else None
    return known or 'application/octet-stream'
