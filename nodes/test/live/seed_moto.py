# =============================================================================
# MIT License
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
Seed an S3-compatible store for the objstore node's live cases.

Usage: seed_moto.py <endpoint>

Makes the bucket the node lists and one it does not, and writes the object
the node reads. Standard library only, so it adds no dependency to anything:
the test binary links the engine and the nodes, not the AWS SDK, and the
seeding has to stay outside it so the suite drives nothing but the node.

The requests are NOT signed. This seeds a local S3-compatible store for a
test, which does not verify signatures; the node's own signing is what the
live cases are there to exercise, and a signer here would only prove this
script works. An object write does need an Authorization header of the right
SHAPE, so one is sent with a signature of nothing - measured: without it the
store answers 403 with no body, and a store that took the write and kept no
bytes would leave the live run reading an empty object and calling it a read.
"""

import http.client
import sys
import urllib.parse

#: The bucket the node lists, and one it does not
LISTED = 'alpha'
UNLISTED = 'beta'

#: What the run reads, and what the node renders from it
OBJECT = 'live/a.txt'
BODY = b'the direct client wrote this'

#: An Authorization header of the right shape, signing nothing. The store
#: under test does not verify it, and the values name no account and no key
SEED_AUTHORIZATION = (
    'AWS4-HMAC-SHA256 Credential=seed/20260101/us-east-1/s3/aws4_request, SignedHeaders=host, Signature=00'
)


def _send(endpoint: str, verb: str, path: str, body: bytes = b'') -> int:
    """
    One request to the store.

    Args:
        endpoint: The store's base URL.
        verb: The HTTP method.
        path: The bucket, or the bucket and key.
        body: What to send, empty for none.

    Returns:
        The status the store answered with.
    """
    parts = urllib.parse.urlsplit(endpoint)
    connection = http.client.HTTPConnection(parts.hostname, parts.port)
    try:
        headers = {'Content-Length': str(len(body)), 'Authorization': SEED_AUTHORIZATION}
        connection.request(verb, '/' + path, body=body, headers=headers)
        answer = connection.getresponse()
        answer.read()
        return answer.status
    finally:
        connection.close()


def main(argv: list[str]) -> int:
    """
    Seed the store, and say what happened to each part of it.

    Args:
        argv: The endpoint.

    Returns:
        0 when the store is ready.
    """
    if len(argv) != 2:
        print(__doc__)
        return 2
    endpoint = argv[1]

    for bucket in (LISTED, UNLISTED):
        status = _send(endpoint, 'PUT', bucket)
        # 200 is made, 409 is already there, which is the state this wants
        if status not in (200, 409):
            print(f'seed: creating {bucket} answered {status}')
            return 1
        print(f'seed: bucket {bucket} {"created" if status == 200 else "already there"}')

    status = _send(endpoint, 'PUT', f'{LISTED}/{OBJECT}', BODY)
    if status != 200:
        print(f'seed: uploading {OBJECT} answered {status}')
        return 1

    # READ IT BACK, because a store that takes a body and keeps none would
    # leave the live run reading an empty object and calling it a read
    parts = urllib.parse.urlsplit(endpoint)
    connection = http.client.HTTPConnection(parts.hostname, parts.port)
    try:
        connection.request('GET', f'/{LISTED}/{OBJECT}', headers={'Authorization': SEED_AUTHORIZATION})
        answer = connection.getresponse()
        kept = answer.read()
    finally:
        connection.close()
    if kept != BODY:
        print(f'seed: the store kept {len(kept)} bytes of {len(BODY)}')
        return 1

    print(f'seed: object {LISTED}/{OBJECT} written and read back, {len(BODY)} bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
