# =============================================================================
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
Put the live azure cases' store in a known state, with the standard library alone.

The C++ cases drive the NODE and nothing else: engine_tests links the engine and
the node modules, not the Azure SDK, so the store cannot be seeded from
inside the test binary - and should not be, because a test that sets up
through the same SDK it is testing proves less.

So this seeds it over HTTP with SharedKey auth, which needs no package:

    <engine> seed_azurite.py https://127.0.0.1:11000/devstoreaccount1 <ca.pem> <key>

It creates the container the node LISTS and one it does NOT (so the refusal
case has a container that genuinely exists), and uploads one object for the
node to read. Idempotent: an existing container or object is left alone.

Azurite's account and key are published by Microsoft and identical on every
install, so neither is a secret - but the key is SHAPED like one, and this
repository should not hold a string a secret scanner cannot tell from the
real thing. So it is passed in, and README.md says where to get it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ssl
import sys
import urllib.parse
from datetime import datetime, timezone

#: Azurite's development account. Its KEY is passed in rather than written
#: here: it is published by Microsoft and identical on every install, so it
#: is not a secret - but it is shaped exactly like one, and a repository
#: should not hold a string a secret scanner cannot tell from the real
#: thing. nodes/test/live/README.md says where to get it.
ACCOUNT = 'devstoreaccount1'

#: The container the node lists, and one it does not.
LISTED = 'alpha'
UNLISTED = 'beta'

#: The object the node reads, and what is in it.
OBJECT = 'live/a.txt'
BODY = b'the direct client wrote this'

#: The REST version the signature is built for.
VERSION = '2021-08-06'


def _signature(key: str, verb: str, path: str, query: dict, headers: dict, length: int) -> str:
    """
    The SharedKey signature for one request, as Azure defines it.

    Exact in the parts that matter and nothing more: the canonical headers are
    the ``x-ms-`` ones sorted, the canonical resource is the account and path
    with each query parameter on its own line, and an empty body contributes
    an empty length rather than a zero.

    Args:
        key: The account key, base64 as the account page gives it.
        verb: GET, PUT, HEAD.
        path: The resource path, beginning with the container.
        query: The query parameters.
        headers: The request headers already set.
        length: The body's length; 0 for none.

    Returns:
        The Authorization header's value.
    """
    canonical_headers = ''.join(
        f'{name.lower()}:{value}\n' for name, value in sorted(headers.items()) if name.lower().startswith('x-ms-')
    )
    canonical_resource = f'/{ACCOUNT}/{ACCOUNT}/{path}'
    for name in sorted(query):
        canonical_resource += f'\n{name.lower()}:{query[name]}'

    # The order is Azure's and cannot be rearranged: verb, then the six
    # content headers, then date, the four conditional headers, and the
    # canonical blocks
    to_sign = '\n'.join(
        [
            verb,
            '',  # Content-Encoding
            '',  # Content-Language
            str(length) if length else '',
            '',  # Content-MD5
            headers.get('Content-Type', ''),
            '',  # Date (x-ms-date is used instead)
            '',  # If-Modified-Since
            '',  # If-Match
            '',  # If-None-Match
            '',  # If-Unmodified-Since
            '',  # Range
        ]
    )
    to_sign += '\n' + canonical_headers + canonical_resource
    signed = hmac.new(base64.b64decode(key), to_sign.encode('utf-8'), hashlib.sha256).digest()
    return f'SharedKey {ACCOUNT}:{base64.b64encode(signed).decode()}'


def _send(endpoint: str, ca: str, key: str, verb: str, path: str, query: dict, body: bytes = b'') -> int:
    """
    One signed request, over TLS trusting the given CA.

    Args:
        endpoint: The account's base URL.
        ca: The PEM file the endpoint's certificate was issued by.
        key: The account key.
        verb: The HTTP verb.
        path: The resource path after the account.
        query: The query parameters.
        body: The body, empty for none.

    Returns:
        The HTTP status.
    """
    parsed = urllib.parse.urlparse(endpoint)
    headers = {
        'x-ms-date': datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT'),
        'x-ms-version': VERSION,
    }
    if body:
        headers['Content-Type'] = 'application/octet-stream'
        headers['x-ms-blob-type'] = 'BlockBlob'
    headers['Authorization'] = _signature(key, verb, path, query, headers, len(body))
    if body:
        headers['Content-Length'] = str(len(body))

    context = ssl.create_default_context(cafile=ca)
    connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, context=context, timeout=30)
    try:
        target = f'{parsed.path}/{path}'
        if query:
            target += '?' + urllib.parse.urlencode(query)
        connection.request(verb, target, body=body or None, headers=headers)
        answer = connection.getresponse()
        answer.read()
        return answer.status
    finally:
        connection.close()


def main(argv: list[str]) -> int:
    """
    Seed the store, and say what happened to each part of it.

    Args:
        argv: The endpoint, the CA file and the account key.

    Returns:
        0 when the store is ready.
    """
    if len(argv) != 4:
        print(__doc__)
        return 2
    endpoint, ca, key = argv[1], argv[2], argv[3]

    for container in (LISTED, UNLISTED):
        status = _send(endpoint, ca, key, 'PUT', container, {'restype': 'container'})
        # 409 is "already there", which is the state this wants
        if status not in (201, 409):
            print(f'seed: creating {container} answered {status}')
            return 1
        print(f'seed: container {container} {"created" if status == 201 else "already there"}')

    status = _send(endpoint, ca, key, 'PUT', f'{LISTED}/{OBJECT}', {}, BODY)
    if status not in (201,):
        print(f'seed: uploading {OBJECT} answered {status}')
        return 1
    print(f'seed: object {LISTED}/{OBJECT} written, {len(BODY)} bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
