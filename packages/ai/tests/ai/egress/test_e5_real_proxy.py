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
The C++ storage nodes through the REAL egress proxy (R329): azure (E5 T3) and objstore (E5 T2).

Their nodetest cases prove each node against a C++ stand-in that plays the
proxy. Here the proxy is the real one: this module starts ``EgressService``
with the engine's credential types (``azure_blob``, ``s3``), its account
store granting one container or bucket, and behind it a stand-in Blob service
or S3 that checks every request's signature the way Azure's or AWS's own SDK
computes it (azure-storage-blob's ``SharedKeyCredentialPolicy``, botocore's
``S3SigV4Auth``) and answers 403 to any other. It then runs the node's hidden
nodetest case (``[.azure-real-proxy]``, ``[.objstore-real-proxy]``) with
the task file's egress section and the node's resolved credential as the
server computes it (``credential_value``), in a rig file that
``RR_TEST_EGRESS_RIG`` names. The case writes an object through the node as a
target, lists it, reads it, removes it, and sees it deleted by the store's
own 404 passed on by the proxy; on Linux the Blob client's request target is
absolute-form (D-1), which the real proxy's listener takes (R310).

A grant whose key the store does not take is run too: the node must fail,
which a pass of the first run could not show on its own. Each stand-in's
refusal of a wrong signature is tested directly as well, so a pass means the
proxy really signed.

The cases need the nodetest beside the engine (``server:compile-tests`` and
``server:copy-test-data``) holding them; without it the tests skip and say why,
even where RR_TEST_STRICT=1, since ai:test does not stage it. A nodetest staged
but older than its case is a failure there.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from email.utils import formatdate, parsedate_to_datetime
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, parse_qsl, unquote

import httpx
import pytest
from fastapi import FastAPI, Request, Response

pytest.importorskip('azure.storage.blob', reason='azure-storage-blob checks the Blob stand-in signatures')
pytest.importorskip('botocore', reason='botocore checks the S3 stand-in signatures')

import botocore.auth  # noqa: E402
from azure.core.pipeline import PipelineContext, PipelineRequest  # noqa: E402
from azure.core.pipeline.transport import HttpRequest as SdkRequest  # noqa: E402
from azure.storage.blob._shared.authentication import SharedKeyCredentialPolicy  # noqa: E402
from botocore.auth import S3SigV4Auth  # noqa: E402
from botocore.awsrequest import AWSRequest  # noqa: E402
from botocore.credentials import Credentials  # noqa: E402

from ai.egress.core import ProxyCore  # noqa: E402
from ai.egress.identity import Grant  # noqa: E402
from ai.egress.service import EgressService  # noqa: E402

from .prerequisite import missing  # noqa: E402
from .types_fixture import fixture_types  # noqa: E402

#: The control the nodes run under, and the engine that holds it.
CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
ENGINE_ID = 'e-r329'

#: Azurite's well-known development account and key, which Microsoft publishes.
ACCOUNT = 'devstoreaccount1'
ACCOUNT_KEY = 'Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=='  # gitleaks:allow (Azurite's published development key)
#: A key the account does not take: the same length, other bytes.
WRONG_ACCOUNT_KEY = base64.b64encode(bytes(range(64))).decode('ascii')
CONTAINER = 'alpha'

#: AWS's documented example keys, which no account holds.
ACCESS_KEY = 'AKIAIOSFODNN7EXAMPLE'
SECRET_KEY = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'  # gitleaks:allow (AWS's documented example key)
#: A secret the store does not take: the example key with its last eight characters changed.
WRONG_SECRET_KEY = SECRET_KEY[:-8] + 'NOTTHEKY'
REGION = 'us-east-1'
BUCKET = 'photos'

#: The headers every Blob answer carries, as the service sends them.
_BLOB_HEADERS = {
    'ETag': '"0x8DD00000000001"',
    'Last-Modified': 'Wed, 02 Dec 2026 10:00:00 GMT',
    'x-ms-creation-time': 'Wed, 02 Dec 2026 09:00:00 GMT',
    'x-ms-blob-type': 'BlockBlob',
    'x-ms-access-tier': 'Hot',
    'x-ms-server-encrypted': 'true',
    'x-ms-request-server-encrypted': 'true',
    'x-ms-lease-state': 'available',
    'x-ms-lease-status': 'unlocked',
    'x-ms-has-immutability-policy': 'false',
    'x-ms-has-legal-hold': 'false',
    'x-ms-request-id': '00000000-0000-0000-0000-000000000001',
    'x-ms-version': '2026-06-06',
}

#: botocore writes these itself; of the rest it signs what S3 signs.
_BOTOCORE_WRITES = frozenset({'authorization', 'host', 'x-amz-date', 'x-amz-content-sha256', 'x-amz-security-token'})

#: botocore's clock is a module function: one signature check at a time.
_BOTOCORE_CLOCK = threading.Lock()


# ==== The signatures, as each provider's own SDK computes them ==========================


def _headers_of(request: Request) -> List[Tuple[str, str]]:
    """A request's headers as they arrived, each one in order."""
    return [(k.decode('latin-1'), v.decode('latin-1')) for k, v in request.scope['headers']]


def blob_signature(method: str, url: str, headers: List[Tuple[str, str]], key: str = ACCOUNT_KEY) -> str:
    """
    The Authorization azure-storage-blob writes for a request.

    Args:
        method: The request's method.
        url: The URL as the request reached the service.
        headers: Its headers; an Authorization among them is left out.
        key: The account key.

    Returns:
        ``SharedKey <account>:<signature>``.
    """
    kept = {k: v for k, v in headers if k.lower() != 'authorization'}
    request = PipelineRequest(SdkRequest(method, url, headers=kept), PipelineContext(None))
    SharedKeyCredentialPolicy(ACCOUNT, key).on_request(request)
    return request.http_request.headers['Authorization']


def s3_signature(method: str, url: str, query: str, headers: List[Tuple[str, str]], secret: str = SECRET_KEY) -> str:
    """
    The Authorization botocore writes for a request, at the request's own x-amz-date.

    The query is read as S3 reads it, each parameter decoded, for botocore
    to encode again; botocore is handed the headers S3 signs.

    Args:
        method: The request's method.
        url: The URL as the request reached the store.
        query: Its query string.
        headers: Its headers.
        secret: The secret access key.

    Returns:
        ``AWS4-HMAC-SHA256 Credential=...``.
    """
    named = {k.lower(): v for k, v in headers}
    payload = named.get('x-amz-content-sha256')
    stamp = time.strptime(named.get('x-amz-date', '19700101T000000Z'), '%Y%m%dT%H%M%SZ')

    class AtTheRequestsDate(S3SigV4Auth):
        def payload(self, request):
            return payload if payload is not None else super().payload(request)

    request = AWSRequest(method=method, url=url, params=parse_qsl(query, keep_blank_values=True) or None)
    for name, value in headers:
        lower = name.lower()
        if lower not in _BOTOCORE_WRITES and (lower.startswith('x-amz-') or lower in ('content-md5', 'content-type')):
            request.headers[name] = value

    at = datetime(*stamp[:6])
    with _BOTOCORE_CLOCK:
        clock = botocore.auth.get_current_datetime
        botocore.auth.get_current_datetime = lambda remove_tzinfo=True: at
        try:
            AtTheRequestsDate(Credentials(ACCESS_KEY, secret, None), 's3', REGION).add_auth(request)
        finally:
            botocore.auth.get_current_datetime = clock
    return request.headers['Authorization']


# ==== The stand-in Blob service ========================================================


class BlobStore:
    """
    A Blob service for one account: what the azure node calls, signatures checked as the SDK computes them.

    Served Azurite-style, the account before every container
    (``/<account>/<container>/<blob>``), as the azure_blob type's signer
    takes an emulator's endpoint.
    """

    def __init__(self) -> None:
        """No blob yet; the root is set once the listener has its port."""
        self.root = ''
        self.blobs: Dict[str, bytes] = {}
        self.staged: Dict[str, Dict[str, bytes]] = {}
        self.seen: List[Dict[str, Any]] = []
        self.written: Dict[str, bytes] = {}

    def app(self) -> FastAPI:
        """The service as an ASGI app."""
        app = FastAPI()

        @app.api_route('/{rest:path}', methods=['GET', 'HEAD', 'PUT', 'DELETE'])
        async def serve(request: Request, rest: str) -> Response:
            body = await request.body()
            raw = request.scope['raw_path'].decode('latin-1')
            query = request.scope['query_string'].decode('latin-1')
            url = f'{self.root}{raw}' + (f'?{query}' if query else '')
            headers = _headers_of(request)
            named = {k.lower(): v for k, v in headers}
            fresh = (
                abs(
                    parsedate_to_datetime(named.get('x-ms-date', 'Thu, 01 Jan 1970 00:00:00 GMT')).timestamp()
                    - time.time()
                )
                < 300
            )
            signed = fresh and named.get('authorization') == blob_signature(request.method, url, headers)
            self.seen.append(
                {'method': request.method, 'path': raw, 'query': query, 'headers': named, 'signed': signed}
            )
            if not signed:
                return Response(
                    b'<?xml version="1.0" encoding="utf-8"?><Error><Code>AuthenticationFailed</Code></Error>',
                    status_code=403,
                    headers={
                        **_BLOB_HEADERS,
                        'x-ms-error-code': 'AuthenticationFailed',
                        'Content-Type': 'application/xml',
                    },
                )
            return self.answer(request.method, raw, parse_qs(query, keep_blank_values=True), named, body)

        return app

    def answer(
        self, method: str, raw: str, params: Dict[str, List[str]], headers: Dict[str, str], body: bytes
    ) -> Response:
        """The Blob service's answer to one signed request."""
        parts = raw.split('/')
        if len(parts) < 3 or parts[1] != ACCOUNT:
            return self.error(400, 'InvalidUri')
        container = unquote(parts[2])
        name = unquote('/'.join(parts[3:]))
        comp = (params.get('comp') or [''])[0]
        if container != CONTAINER:
            return self.error(404, 'ContainerNotFound')

        # The container: its blobs listed, its access policy, its properties
        if not name:
            if method == 'GET' and comp == 'list':
                return self.listing(params)
            if method == 'GET' and comp == 'acl':
                return self.xml(
                    '<SignedIdentifiers><SignedIdentifier><Id>owner</Id><AccessPolicy>'
                    '<Permission>racwdl</Permission></AccessPolicy></SignedIdentifier></SignedIdentifiers>'
                )
            if method in ('GET', 'HEAD') and not comp:
                return Response(status_code=200, headers=_BLOB_HEADERS)
            return self.error(400, 'UnsupportedHttpVerb')

        key = f'{container}/{name}'
        if method == 'PUT' and comp == 'block':
            self.staged.setdefault(key, {})[params['blockid'][0]] = body
            return Response(status_code=201, headers=_BLOB_HEADERS)
        if method == 'PUT' and comp == 'blocklist':
            ids = re.findall(r'<(?:Latest|Uncommitted|Committed)>([^<]*)</', body.decode('utf-8'))
            staged = self.staged.pop(key, {})
            self.blobs[key] = b''.join(staged[i] for i in ids)
            self.written[key] = self.blobs[key]
            return Response(status_code=201, headers=_BLOB_HEADERS)
        if method == 'PUT' and comp == 'metadata':
            return (
                Response(status_code=200, headers=_BLOB_HEADERS)
                if key in self.blobs
                else self.error(404, 'BlobNotFound')
            )
        if method == 'PUT' and not comp:
            self.blobs[key] = body
            self.written[key] = body
            return Response(status_code=201, headers=_BLOB_HEADERS)
        if key not in self.blobs:
            return self.error(404, 'BlobNotFound')
        data = self.blobs[key]
        if method == 'HEAD':
            return Response(
                status_code=200,
                headers={**_BLOB_HEADERS, 'Content-Length': str(len(data)), 'Content-Type': 'text/plain'},
            )
        if method == 'GET':
            wanted = re.fullmatch(r'bytes=(\d+)-(\d*)', headers.get('x-ms-range') or headers.get('range') or '')
            if not wanted:
                return Response(data, status_code=200, headers={**_BLOB_HEADERS, 'Content-Type': 'text/plain'})
            first = int(wanted.group(1))
            last = min(int(wanted.group(2) or len(data) - 1), len(data) - 1)
            return Response(
                data[first : last + 1],
                status_code=206,
                headers={
                    **_BLOB_HEADERS,
                    'Content-Type': 'text/plain',
                    'Content-Range': f'bytes {first}-{last}/{len(data)}',
                },
            )
        if method == 'DELETE':
            del self.blobs[key]
            return Response(status_code=202, headers=_BLOB_HEADERS)
        return self.error(400, 'UnsupportedHttpVerb')

    def listing(self, params: Dict[str, List[str]]) -> Response:
        """A container's blobs under a prefix, folded at the delimiter."""
        prefix = (params.get('prefix') or [''])[0]
        delimiter = (params.get('delimiter') or [''])[0]
        blobs, folders = [], set()
        for key, data in sorted(self.blobs.items()):
            name = key.split('/', 1)[1]
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix) :]
            if delimiter and delimiter in rest:
                folders.add(prefix + rest.split(delimiter, 1)[0] + delimiter)
                continue
            blobs.append(
                f'<Blob><Name>{escape(name)}</Name><Properties>'
                '<Creation-Time>Wed, 02 Dec 2026 09:00:00 GMT</Creation-Time>'
                '<Last-Modified>Wed, 02 Dec 2026 10:00:00 GMT</Last-Modified>'
                f'<Etag>0x8DD00000000001</Etag><Content-Length>{len(data)}</Content-Length>'
                '<BlobType>BlockBlob</BlobType><AccessTier>Hot</AccessTier></Properties></Blob>'
            )
        prefixes = ''.join(f'<BlobPrefix><Name>{escape(f)}</Name></BlobPrefix>' for f in sorted(folders))
        return self.xml(
            f'<EnumerationResults ServiceEndpoint="{escape(self.root)}/{ACCOUNT}/" ContainerName="{CONTAINER}">'
            f'<Prefix>{escape(prefix)}</Prefix><Delimiter>{escape(delimiter)}</Delimiter>'
            f'<Blobs>{"".join(blobs)}{prefixes}</Blobs><NextMarker /></EnumerationResults>'
        )

    @staticmethod
    def xml(text: str) -> Response:
        """A 200 with an XML body."""
        return Response(
            f'<?xml version="1.0" encoding="utf-8"?>{text}'.encode(),
            status_code=200,
            headers={**_BLOB_HEADERS, 'Content-Type': 'application/xml'},
        )

    @staticmethod
    def error(status: int, code: str) -> Response:
        """The service's error, its code in x-ms-error-code (a HEAD's answer has no body)."""
        return Response(status_code=status, headers={**_BLOB_HEADERS, 'x-ms-error-code': code})


# ==== The stand-in S3 ==================================================================


class S3Store:
    """An S3 store with one bucket, path style: what the objstore node calls, signatures checked as botocore computes them."""

    def __init__(self) -> None:
        """No object yet; the root is set once the listener has its port."""
        self.root = ''
        self.objects: Dict[str, bytes] = {}
        self.seen: List[Dict[str, Any]] = []
        self.written: Dict[str, bytes] = {}

    def app(self) -> FastAPI:
        """The store as an ASGI app."""
        app = FastAPI()

        @app.api_route('/{rest:path}', methods=['GET', 'HEAD', 'PUT', 'POST', 'DELETE'])
        async def serve(request: Request, rest: str) -> Response:
            body = await request.body()
            raw = request.scope['raw_path'].decode('latin-1')
            query = request.scope['query_string'].decode('latin-1')
            url = f'{self.root}{raw}' + (f'?{query}' if query else '')
            headers = _headers_of(request)
            named = {k.lower(): v for k, v in headers}
            signed = named.get('authorization') == s3_signature(request.method, url, query, headers)
            self.seen.append(
                {'method': request.method, 'path': raw, 'query': query, 'headers': named, 'signed': signed}
            )
            if not signed:
                return self.error(403, 'SignatureDoesNotMatch', request.method)
            return self.answer(request.method, raw, parse_qs(query, keep_blank_values=True), named, body)

        return app

    def answer(
        self, method: str, raw: str, params: Dict[str, List[str]], headers: Dict[str, str], body: bytes
    ) -> Response:
        """The store's answer to one signed request."""
        parts = [unquote(p) for p in raw.split('/')[1:]]
        bucket, key = parts[0], '/'.join(parts[1:])
        if bucket != BUCKET:
            return self.error(404, 'NoSuchBucket', method)

        # The bucket: HeadBucket and ListObjectsV2
        if not key:
            if method == 'HEAD':
                return Response(status_code=200, headers={'x-amz-bucket-region': REGION})
            if method == 'GET' and params.get('list-type') == ['2']:
                return self.listing(params)
            return self.error(400, 'InvalidRequest', method)

        if 'tagging' in params:
            if method == 'GET':
                return self.xml('<Tagging xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><TagSet></TagSet></Tagging>')
            if method == 'PUT':
                return Response(status_code=200)
        if method == 'PUT':
            self.objects[key] = body
            self.written[key] = body
            return Response(status_code=200, headers={'ETag': '"put"'})
        if method in ('POST',):
            return self.error(501, 'NotImplemented', method)
        if key not in self.objects:
            return self.error(404, 'NoSuchKey', method)
        data = self.objects[key]
        described = {
            'ETag': '"e1"',
            'Last-Modified': 'Wed, 02 Dec 2026 10:00:00 GMT',
            'Content-Type': 'text/plain',
        }
        if method == 'HEAD':
            return Response(status_code=200, headers={**described, 'Content-Length': str(len(data))})
        if method == 'GET':
            wanted = re.fullmatch(r'bytes=(\d+)-(\d*)', headers.get('range') or '')
            if not wanted:
                return Response(data, status_code=200, headers=described)
            first = int(wanted.group(1))
            last = min(int(wanted.group(2) or len(data) - 1), len(data) - 1)
            return Response(
                data[first : last + 1],
                status_code=206,
                headers={**described, 'Content-Range': f'bytes {first}-{last}/{len(data)}'},
            )
        if method == 'DELETE':
            del self.objects[key]
            return Response(status_code=204)
        return self.error(400, 'InvalidRequest', method)

    def listing(self, params: Dict[str, List[str]]) -> Response:
        """ListObjectsV2 under a prefix, folded at the delimiter."""
        prefix = (params.get('prefix') or [''])[0]
        delimiter = (params.get('delimiter') or [''])[0]
        contents, folders = [], set()
        for key, data in sorted(self.objects.items()):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if delimiter and delimiter in rest:
                folders.add(prefix + rest.split(delimiter, 1)[0] + delimiter)
                continue
            contents.append(
                f'<Contents><Key>{escape(key)}</Key><LastModified>2026-12-02T10:00:00.000Z</LastModified>'
                f'<ETag>"e1"</ETag><Size>{len(data)}</Size><StorageClass>STANDARD</StorageClass></Contents>'
            )
        prefixes = ''.join(f'<CommonPrefixes><Prefix>{escape(f)}</Prefix></CommonPrefixes>' for f in sorted(folders))
        return self.xml(
            f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>{BUCKET}</Name>'
            f'<Prefix>{escape(prefix)}</Prefix><KeyCount>{len(contents) + len(folders)}</KeyCount>'
            f'<MaxKeys>1000</MaxKeys><Delimiter>{escape(delimiter)}</Delimiter><IsTruncated>false</IsTruncated>'
            f'{"".join(contents)}{prefixes}</ListBucketResult>'
        )

    @staticmethod
    def xml(text: str) -> Response:
        """A 200 with an XML body."""
        return Response(
            f'<?xml version="1.0" encoding="UTF-8"?>{text}'.encode(),
            status_code=200,
            headers={'Content-Type': 'application/xml'},
        )

    @staticmethod
    def error(status: int, code: str, method: str) -> Response:
        """S3's error: its XML body, except on a HEAD, whose answer has none."""
        if method == 'HEAD':
            return Response(status_code=status)
        return Response(
            f'<?xml version="1.0" encoding="UTF-8"?><Error><Code>{code}</Code></Error>'.encode(),
            status_code=status,
            headers={'Content-Type': 'application/xml'},
        )


# ==== The proxy, its account store, and the nodetest ===================================


#: The node whose grant holds a key the store does not take. A node of its own, so its own label:
#: the proxy keeps a grant per label for a while, and a grant changed under a label would not be seen.
WRONG_NODES = frozenset({'azure_wrong', 'objstore_wrong'})


class Accounts:
    """The account store: one grant per credential type, its key the right one except for a node of WRONG_NODES."""

    def __init__(self, blob: BlobStore, s3: S3Store) -> None:
        """Nothing asked yet."""
        self.blob, self.s3 = blob, s3
        self.asked: List[Tuple[str, str, str]] = []

    async def lookup(self, control_id: str, account: str, provider: str, scopes=()) -> Optional[Grant]:
        """The grant for the control's node, as the keyring would resolve it."""
        self.asked.append((control_id, account, provider))
        if control_id != CONTROL_ID:
            return None
        wrong = account in WRONG_NODES
        if provider == 'azure_blob':
            origin = f'{self.blob.root}/{ACCOUNT}'
            key = WRONG_ACCOUNT_KEY if wrong else ACCOUNT_KEY
            return Grant(
                control_id,
                account,
                provider,
                origin,
                {'accountKey': key},
                fields={'endpoint': origin, 'account': ACCOUNT},
                targets=(CONTAINER,),
            )
        if provider == 's3':
            origin = self.s3.root
            secret = WRONG_SECRET_KEY if wrong else SECRET_KEY
            return Grant(
                control_id,
                account,
                provider,
                origin,
                {'secretAccessKey': secret},
                fields={'endpoint': origin, 'region': REGION, 'accessKeyId': ACCESS_KEY},
                targets=(BUCKET,),
            )
        return None


def _nodetest() -> Path:
    """The nodetest beside the engine this suite runs on."""
    return Path(sys.executable).resolve().parent / ('nodetest.exe' if os.name == 'nt' else 'nodetest')


def _require_case(tag: str) -> Path:
    """
    The nodetest, once it is known to hold the case; else the test skips, saying why.

    Args:
        tag: The case's tag, without its hiding dot.

    Returns:
        The nodetest's path.
    """
    nodetest = _nodetest()
    if not nodetest.is_file():
        # Not staged at all is a skip even where RR_TEST_STRICT=1: ai:test runs strict but
        # never builds or stages the nodetest (an engine that was downloaded cannot), so it
        # is a prerequisite that run does not own. A gate that stages it runs these cases;
        # a nodetest staged but older than its case is still a failure (below)
        pytest.skip(
            f'no nodetest beside the engine at {nodetest}: server:compile-tests and server:copy-test-data put it there'
        )
    listed = subprocess.run(
        [str(nodetest), '--list-tests', f'[{tag}]', '--verbosity', 'quiet'],
        cwd=nodetest.parent,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if not listed.stdout.strip():
        missing(f'the nodetest at {nodetest} predates its [{tag}] case: rebuild it with server:compile-tests')
    return nodetest


def _run_case(nodetest: Path, tag: str, rig: Dict[str, Any], log: Path) -> str:
    """
    Run one hidden nodetest case against the rig; its whole output is written to the log.

    Returns:
        The output, once the case ran and passed: exactly one case, every assertion held.
    """
    log.parent.mkdir(parents=True, exist_ok=True)
    # The rig holds the engine's token: it is gone once the case has read it, never kept beside the log
    rig_file = log.with_suffix('.rig.json')
    rig_file.write_text(json.dumps(rig), encoding='utf-8')
    env = dict(os.environ, RR_TEST_EGRESS_RIG=str(rig_file))
    try:
        done = subprocess.run(
            [str(nodetest), f'[{tag}]'],
            cwd=nodetest.parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
        )
    finally:
        rig_file.unlink(missing_ok=True)
    output = done.stdout + done.stderr
    log.write_text(output, encoding='utf-8')
    assert done.returncode == 0, f'nodetest [{tag}] exited {done.returncode}; its output is in {log}:\n{output[-6000:]}'
    assert re.search(r'All tests passed \(\d+ assertions? in 1 test case\)', output), (
        f'[{tag}] did not run as one case:\n{output[-3000:]}'
    )
    return output


@pytest.fixture(scope='module')
def proxy():
    """The real egress service, both stand-in stores behind it on their own listeners, and the engine registered."""
    blob, s3 = BlobStore(), S3Store()
    stores = ProxyCore(workers=1, name='egress-r329-stores')
    stores.start()
    accounts = Accounts(blob, s3)
    service = EgressService(
        holds=lambda engine, control: (engine, control) == (ENGINE_ID, CONTROL_ID),
        accounts=accounts,
        types=fixture_types(),
        allow_private=True,
        workers=2,
    )
    try:
        blob.root = f'http://127.0.0.1:{stores.add_http_app("blob", blob.app(), "127.0.0.1").port}'
        s3.root = f'http://127.0.0.1:{stores.add_http_app("s3", s3.app(), "127.0.0.1").port}'
        service.start()
        token = service.register_engine(ENGINE_ID)
        yield {'service': service, 'token': token, 'accounts': accounts, 'blob': blob, 's3': s3}
    finally:
        service.stop()
        stores.stop()


@pytest.fixture
def stores(proxy):
    """The proxy, each test starting with empty stores and nothing seen."""
    for store in (proxy['blob'], proxy['s3']):
        store.seen.clear()
        store.written.clear()
    return proxy


def _rig(proxy, provider: str, node: str, expect: str, **target: str) -> Dict[str, Any]:
    """The rig file's content: the task file's egress section, and the node's credential as the server resolves it."""
    service = proxy['service']
    return {
        'egress': service.task_file_block(proxy['token']),
        'credential': service.credential_value(CONTROL_ID, node, provider, ()),
        'expect': expect,
        **target,
    }


def _log(tmp_path: Path, name: str) -> Path:
    """Where a run's nodetest output is kept: the test's own folder (kept when pytest is given --basetemp)."""
    return tmp_path / f'{name}-{sys.platform}.log'


# ==== A nodetest that is not staged ===================================================


def test_no_nodetest_staged_skips_even_where_every_built_prerequisite_must_be_there(monkeypatch, tmp_path):
    # ai:test runs with RR_TEST_STRICT=1 but never stages the nodetest, so its absence is a skip
    monkeypatch.setenv('RR_TEST_STRICT', '1')
    monkeypatch.setattr(sys.modules[__name__], '_nodetest', lambda: tmp_path / 'nodetest')
    with pytest.raises(pytest.skip.Exception, match='no nodetest beside the engine'):
        _require_case('azure-real-proxy')


# ==== Each stand-in refuses a signature that is not the provider's =====================


def test_the_blob_stand_in_refuses_a_wrong_signature_and_takes_the_sdks(stores):
    url = f'{stores["blob"].root}/{ACCOUNT}/{CONTAINER}?restype=container&comp=acl'
    headers = [('x-ms-date', formatdate(usegmt=True)), ('x-ms-version', '2026-06-06')]
    wrong = blob_signature('GET', url, headers, key=WRONG_ACCOUNT_KEY)
    right = blob_signature('GET', url, headers)
    with httpx.Client() as client:
        refused = client.get(url, headers=dict(headers + [('authorization', wrong)]))
        unsigned = client.get(url, headers=dict(headers))
        taken = client.get(url, headers=dict(headers + [('authorization', right)]))
    assert (refused.status_code, refused.headers['x-ms-error-code']) == (403, 'AuthenticationFailed')
    assert unsigned.status_code == 403
    assert taken.status_code == 200 and b'<SignedIdentifiers>' in taken.content
    assert [s['signed'] for s in stores['blob'].seen] == [False, False, True]


def test_the_s3_stand_in_refuses_a_wrong_signature_and_takes_botocores(stores):
    url = f'{stores["s3"].root}/{BUCKET}'
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    headers = [('x-amz-date', stamp), ('x-amz-content-sha256', 'UNSIGNED-PAYLOAD')]
    wrong = s3_signature('HEAD', url, '', headers, secret=WRONG_SECRET_KEY)
    right = s3_signature('HEAD', url, '', headers)
    with httpx.Client() as client:
        refused = client.head(url, headers=dict(headers + [('authorization', wrong)]))
        unsigned = client.head(url, headers=dict(headers))
        taken = client.head(url, headers=dict(headers + [('authorization', right)]))
    assert refused.status_code == 403
    assert unsigned.status_code == 403
    assert taken.status_code == 200
    assert [s['signed'] for s in stores['s3'].seen] == [False, False, True]


# ==== azure through the real proxy =====================================================


def test_azure_writes_lists_reads_and_removes_a_blob_through_the_real_proxy(stores, tmp_path):
    nodetest = _require_case('azure-real-proxy')
    rig = _rig(stores, 'azure_blob', 'azure_1', 'served', account=ACCOUNT, container=CONTAINER)
    _run_case(nodetest, 'azure-real-proxy', rig, _log(tmp_path, 'azure-served'))

    blob = stores['blob']
    # The node wrote the two blocks' bytes, and every request reached the service signed
    assert blob.written == {f'{CONTAINER}/src/a.txt': b'hello world'}
    assert blob.seen and all(s['signed'] for s in blob.seen)
    calls = [(s['method'], parse_qs(s['query']).get('comp', [''])[0]) for s in blob.seen]
    for call in [
        ('PUT', 'block'),
        ('PUT', 'blocklist'),
        ('PUT', 'metadata'),
        ('GET', 'list'),
        ('HEAD', ''),
        ('GET', ''),
        ('GET', 'acl'),
        ('DELETE', ''),
    ]:
        assert call in calls, f'{call} never reached the service: {calls}'
    # Every request under the account and the granted container; nothing of the engine's identity reached it
    for s in blob.seen:
        assert s['path'].startswith(f'/{ACCOUNT}/{CONTAINER}'), s['path']
        assert not {'x-rr-credential', 'x-rr-engine'} & set(s['headers'])
        assert ACCOUNT_KEY not in ''.join(s['headers'].values())
    # The blob is gone: the last call was the stat that saw it deleted
    assert blob.seen[-1]['method'] == 'HEAD' and f'{CONTAINER}/src/a.txt' not in blob.blobs


#: A name holding a "%" and a literal "%2F" (three characters, never a slash): names
#: that worked before E5 (R344 O12a/c, A8a/c), which R261 lets through byte for byte.
ODD_NAME = '100%-done%2Fhalf.txt'


def test_azure_writes_reads_and_removes_a_blob_whose_name_holds_percent_signs(stores, tmp_path):
    nodetest = _require_case('azure-real-proxy')
    rig = _rig(stores, 'azure_blob', 'azure_1', 'served', account=ACCOUNT, container=CONTAINER, name=ODD_NAME)
    _run_case(nodetest, 'azure-real-proxy', rig, _log(tmp_path, 'azure-odd-name'))

    blob = stores['blob']
    # Stored under the very name, its "%2F" three characters and no folder
    assert blob.written.get(f'{CONTAINER}/src/{ODD_NAME}') == b'hello world', blob.written
    assert blob.seen and all(s['signed'] for s in blob.seen)
    assert f'{CONTAINER}/src/{ODD_NAME}' not in blob.blobs


def test_azure_with_a_key_the_account_does_not_take_fails_and_is_never_a_deleted_blob(stores, tmp_path):
    nodetest = _require_case('azure-real-proxy')
    rig = _rig(stores, 'azure_blob', 'azure_wrong', 'refused', account=ACCOUNT, container=CONTAINER)
    _run_case(nodetest, 'azure-real-proxy', rig, _log(tmp_path, 'azure-refused'))
    blob = stores['blob']
    assert blob.seen and not any(s['signed'] for s in blob.seen)


# ==== objstore through the real proxy ==================================================


def test_objstore_writes_lists_reads_and_removes_an_object_through_the_real_proxy(stores, tmp_path):
    nodetest = _require_case('objstore-real-proxy')
    rig = _rig(stores, 's3', 'objstore_1', 'served', bucket=BUCKET)
    _run_case(nodetest, 'objstore-real-proxy', rig, _log(tmp_path, 'objstore-served'))

    s3 = stores['s3']
    (key,) = s3.written
    assert key.endswith('a.txt') and s3.written[key] == b'hello, s3'
    assert s3.seen and all(s['signed'] for s in s3.seen)
    calls = [(s['method'], s['path']) for s in s3.seen]
    for method, path in [
        ('PUT', f'/{BUCKET}/{key}'),
        ('HEAD', f'/{BUCKET}/{key}'),
        ('GET', f'/{BUCKET}/{key}'),
        ('DELETE', f'/{BUCKET}/{key}'),
    ]:
        assert any(m == method and unquote(p) == path for m, p in calls), (
            f'{method} {path} never reached the store: {calls}'
        )
    assert any(s['method'] == 'GET' and 'list-type=2' in s['query'] for s in s3.seen)
    for s in s3.seen:
        assert s['path'].startswith(f'/{BUCKET}'), s['path']
        assert not {'x-rr-credential', 'x-rr-engine', 'x-amz-security-token'} & set(s['headers'])
        assert SECRET_KEY not in ''.join(s['headers'].values())
    # Seen deleted: its HeadObject's 404, then a GET of its first byte that the
    # store answered NoSuchKey (R335: the key itself is named missing)
    assert [s['method'] for s in s3.seen[-2:]] == ['HEAD', 'GET'] and key not in s3.objects
    assert s3.seen[-1]['headers'].get('range') == 'bytes=0-0'


def test_objstore_writes_reads_and_removes_an_object_whose_name_holds_percent_signs(stores, tmp_path):
    nodetest = _require_case('objstore-real-proxy')
    rig = _rig(stores, 's3', 'objstore_1', 'served', bucket=BUCKET, name=ODD_NAME)
    _run_case(nodetest, 'objstore-real-proxy', rig, _log(tmp_path, 'objstore-odd-name'))

    s3 = stores['s3']
    (key,) = s3.written
    # Stored under the very name, its "%2F" three characters and no folder
    assert key.endswith(f'/{ODD_NAME}') and s3.written[key] == b'hello, s3', key
    assert s3.seen and all(s['signed'] for s in s3.seen)
    assert key not in s3.objects


def test_objstore_with_a_secret_the_store_does_not_take_fails_and_is_never_a_deleted_object(stores, tmp_path):
    nodetest = _require_case('objstore-real-proxy')
    rig = _rig(stores, 's3', 'objstore_wrong', 'refused', bucket=BUCKET)
    _run_case(nodetest, 'objstore-real-proxy', rig, _log(tmp_path, 'objstore-refused'))
    s3 = stores['s3']
    assert s3.seen and not any(s['signed'] for s in s3.seen)
