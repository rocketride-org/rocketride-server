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
Tests for ai.egress.signers.azure_shared_key: the Azure Storage Shared Key signer.

Each signature is checked against the Azure SDK's own: azure-storage-blob's
``SharedKeyCredentialPolicy`` runs on the same request, with the same
``x-ms-date``, and must write the same Authorization. Where the SDK departs
from the service's scheme (it reads no standard Range header, and keeps one
value of a repeated query parameter), the test says how it is still made to
check the signer. Then the signer runs inside the relay: an Azure Blob type,
a stand-in Blob service that checks every request's signature the SDK's way,
and the requests the type refuses, which never reach it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import time
from contextlib import contextmanager
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path

import httpx
import pytest
from azure.core.pipeline import PipelineContext, PipelineRequest
from azure.core.pipeline.transport import HttpRequest as SdkRequest
from azure.storage.blob._shared.authentication import SharedKeyCredentialPolicy, _storage_header_sort

from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label
from ai.egress.signers import SIGNERS, SigningError, register
from ai.egress.signers.azure_shared_key import AzureSharedKey, header_order, string_to_sign

from .types_fixture import RAW_PATH_HEADER, kind, raw_paths, types_of

ACCOUNT = 'rrtestaccount'
#: A 64-byte key, base64, as Azure issues one.
KEY = base64.b64encode(bytes(range(7, 71))).decode('ascii')
#: Azurite's well-known development account and key, which Microsoft publishes.
AZURITE_ACCOUNT = 'devstoreaccount1'
AZURITE_KEY = 'Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=='  # gitleaks:allow (Azurite's published development key)
#: The signer's clock in these tests, and the x-ms-date it writes.
NOW = 1_800_000_000.0
DATE = 'Fri, 15 Jan 2027 08:00:00 GMT'
#: The service version the engine's C++ SDK (azure-storage-blobs 12.18) sends.
VERSION = '2026-06-06'
BLOB = f'https://{ACCOUNT}.blob.core.windows.net'


@contextmanager
def _registered(signer):
    """The signer registered for one test, then taken out (or the one registered before put back)."""
    before = SIGNERS.get(signer.name)
    register(signer)
    try:
        yield signer
    finally:
        if before is None:
            SIGNERS.pop(signer.name, None)
        else:
            SIGNERS[signer.name] = before


@pytest.fixture
def signer():
    """The signer on a fixed clock, registered."""
    with _registered(AzureSharedKey(clock=lambda: NOW)) as fixed:
        yield fixed


@pytest.fixture
def live_signer():
    """The signer on the real clock, as the proxy runs it, registered: the relay's tests check the date is now."""
    with _registered(AzureSharedKey()) as live:
        yield live


def _sign(signer, method, url, headers, account=ACCOUNT, key=KEY):
    """The headers the signer sends for a request."""
    return signer.sign(method, httpx.URL(url), list(headers), {'account': account, 'accountKey': key})


def _authorization(headers):
    """The one Authorization a header list holds."""
    (value,) = [v for k, v in headers if k.lower() == 'authorization']
    return value


def _sdk_request(method, url, headers):
    """The same request as the Azure SDK's pipeline holds it: its Authorization left out."""
    kept = {k: v for k, v in headers if k.lower() != 'authorization'}
    return PipelineRequest(SdkRequest(method, str(url), headers=kept), PipelineContext(None))


def _sdk(method, url, headers, account=ACCOUNT, key=KEY):
    """The Authorization the Azure SDK's Shared Key policy writes for the same request."""
    request = _sdk_request(method, url, headers)
    SharedKeyCredentialPolicy(account, key).on_request(request)
    return request.http_request.headers['Authorization']


# ==== Against the Azure SDK ===========================================================


def test_the_string_to_sign_holds_each_part_on_its_own_line():
    url = httpx.URL(f'{BLOB}/photos/a%20b.txt?comp=metadata&Timeout=30')
    headers = [
        ('content-length', '0'),
        ('content-type', 'text/plain'),
        ('x-ms-version', VERSION),
        ('x-ms-date', DATE),
        ('X-MS-Meta-Owner', ' rod '),
        ('user-agent', 'not signed'),
    ]
    lines = [
        'PUT',
        '',  # Content-Encoding
        '',  # Content-Language
        '',  # Content-Length, 0
        '',  # Content-MD5
        'text/plain',
        '',  # Date: x-ms-date stands for it
        '',  # If-Modified-Since
        '',  # If-Match
        '',  # If-None-Match
        '',  # If-Unmodified-Since
        '',  # Range
        f'x-ms-date:{DATE}',
        'x-ms-meta-owner:rod',
        f'x-ms-version:{VERSION}',
        f'/{ACCOUNT}/photos/a%20b.txt',
        'comp:metadata',
        'timeout:30',
    ]
    assert string_to_sign('put', url, headers, ACCOUNT) == '\n'.join(lines).encode()


def test_a_get_blob_is_signed_as_the_sdk_signs_it(signer):
    url = f'{BLOB}/photos/cat.jpg'
    signed = _sign(
        signer,
        'GET',
        url,
        [
            ('x-ms-version', VERSION),
            ('x-ms-client-request-id', '4a5f3c7e-0000-4000-8000-000000000001'),
            ('user-agent', 'azsdk-cpp-storage-blobs/12.18.0'),
            ('accept', '*/*'),
        ],
    )
    assert _authorization(signed) == _sdk('GET', url, signed)
    assert _authorization(signed).startswith(f'SharedKey {ACCOUNT}:')
    assert dict(signed)['x-ms-date'] == DATE == formatdate(NOW, usegmt=True)


def test_a_put_blob_with_its_body_headers_is_signed_as_the_sdk_signs_it(signer):
    url = f'{BLOB}/photos/notes.txt?timeout=30'
    signed = _sign(
        signer,
        'PUT',
        url,
        [
            ('content-length', '11'),
            ('content-type', 'text/plain; charset=utf-8'),
            ('content-md5', 'XrY7u+Ae7tCTyyK7j1rNww=='),
            ('if-none-match', '*'),
            ('x-ms-blob-type', 'BlockBlob'),
            ('x-ms-blob-content-type', 'text/plain'),
            ('x-ms-meta-_OriginalMetadata', '2026-12-02T10:00:00Z'),
            ('x-ms-version', VERSION),
        ],
    )
    assert _authorization(signed) == _sdk('PUT', url, signed)


def test_a_list_blobs_query_is_decoded_and_signed_as_the_sdk_signs_it(signer):
    url = (
        f'{BLOB}/photos?restype=container&comp=list&prefix=2026%2Fdec%20%C3%A9t%C3%A9'
        '&marker=2%2112%21MDAwMDQ3%21&delimiter=%2F&include=metadata%2Csnapshots&maxresults=5000'
    )
    signed = _sign(signer, 'GET', url, [('x-ms-version', VERSION)])
    assert _authorization(signed) == _sdk('GET', url, signed)
    assert string_to_sign('GET', httpx.URL(url), signed, ACCOUNT).endswith(
        (
            f'/{ACCOUNT}/photos\ncomp:list\ndelimiter:/\ninclude:metadata,snapshots\n'
            'marker:2!12!MDAwMDQ3!\nmaxresults:5000\nprefix:2026/dec été\nrestype:container'
        ).encode()
    )


def test_a_zero_length_put_signs_an_empty_content_length(signer):
    url = f'{BLOB}/photos/empty.txt'
    headers = [('content-length', '0'), ('x-ms-blob-type', 'BlockBlob'), ('x-ms-version', VERSION)]
    signed = _sign(signer, 'PUT', url, headers)
    assert _authorization(signed) == _sdk('PUT', url, signed)
    # The same string as a request with no Content-Length at all
    without = _sign(signer, 'PUT', url, headers[1:])
    assert _authorization(signed) == _authorization(without)


def test_a_blob_name_with_spaces_unicode_and_an_escaped_slash_is_signed_as_encoded(signer):
    url = f'{BLOB}/photos/summer%20trip/%C3%A9t%C3%A9%2F2026%20%281%29.jpg'
    signed = _sign(signer, 'GET', url, [('x-ms-version', VERSION)])
    assert _authorization(signed) == _sdk('GET', url, signed)
    # The path is signed as sent, its escapes kept
    assert f'\n/{ACCOUNT}/photos/summer%20trip/%C3%A9t%C3%A9%2F2026%20%281%29.jpg'.encode() in string_to_sign(
        'GET', httpx.URL(url), signed, ACCOUNT
    )


def test_a_repeated_query_parameter_signs_its_values_sorted_and_joined(signer):
    # The service signs a parameter given more than once as its values,
    # sorted, joined by commas, under its lower-case name. The SDK never sends
    # one and keeps only the last value of each name, so it checks the
    # signer on the one request the service reads the same: each name once,
    # its values joined
    repeated = f'{BLOB}/photos?restype=container&comp=list&include=snapshots&include=metadata&Include=deleted'
    joined = f'{BLOB}/photos?restype=container&comp=list&include=deleted,metadata,snapshots'
    signed = _sign(signer, 'GET', repeated, [('x-ms-version', VERSION)])
    assert _authorization(signed) == _sdk('GET', joined, signed)
    assert _authorization(signed) != _sdk('GET', repeated, signed)


def test_an_x_ms_range_is_signed_as_the_sdk_signs_it(signer):
    url = f'{BLOB}/photos/cat.jpg'
    signed = _sign(signer, 'GET', url, [('x-ms-range', 'bytes=0-1023'), ('x-ms-version', VERSION)])
    assert _authorization(signed) == _sdk('GET', url, signed)


def test_a_range_header_is_signed_on_the_range_line(signer):
    # The SDK sends a range as x-ms-range and reads its own "byte_range"
    # header on the Range line, never a Range header. Given the same value
    # under that name, it signs the value where the service reads Range
    url = f'{BLOB}/photos/cat.jpg'
    signed = _sign(signer, 'GET', url, [('range', 'bytes=1024-2047'), ('x-ms-version', VERSION)])
    as_the_sdk_reads_it = [('byte_range' if k == 'range' else k, v) for k, v in signed]
    assert _authorization(signed) == _sdk('GET', url, as_the_sdk_reads_it)
    assert _authorization(signed) != _sdk('GET', url, signed)


def test_azurite_on_its_own_port_signs_the_account_in_the_path_too(signer):
    url = f'http://127.0.0.1:10000/{AZURITE_ACCOUNT}/photos/cat.jpg?comp=metadata'
    signed = _sign(signer, 'GET', url, [('x-ms-version', VERSION)], account=AZURITE_ACCOUNT, key=AZURITE_KEY)
    assert _authorization(signed) == _sdk('GET', url, signed, account=AZURITE_ACCOUNT, key=AZURITE_KEY)

    # The resource is the SDK's: the account, then the path with the account in it
    request = _sdk_request('GET', url, signed)
    policy = SharedKeyCredentialPolicy(AZURITE_ACCOUNT, AZURITE_KEY)
    resource = policy._get_canonicalized_resource(request) + policy._get_canonicalized_resource_query(request)
    assert resource == f'/{AZURITE_ACCOUNT}/{AZURITE_ACCOUNT}/photos/cat.jpg\ncomp:metadata'
    assert string_to_sign('GET', httpx.URL(url), signed, AZURITE_ACCOUNT).endswith(resource.encode())


def test_metadata_headers_are_signed_in_the_services_order_not_code_point_order(signer):
    names = ['x-ms-meta-a1', 'x-ms-meta-a_b', 'x-ms-meta-ab', 'x-ms-meta-a-c', "x-ms-meta-a'c", 'x-ms-meta-a']
    assert sorted(names) != sorted(names, key=header_order)
    url = f'{BLOB}/photos/cat.jpg?comp=metadata'
    signed = _sign(signer, 'PUT', url, [(name, 'v') for name in names] + [('x-ms-version', VERSION)])
    assert _authorization(signed) == _sdk('PUT', url, signed)


def test_the_header_order_is_the_sdks_for_every_header_name_character():
    # Every name of one or two characters a header name holds, and names
    # thick with "-" and "'" (which only the second pass tells apart)
    alphabet = "!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyz"
    names = {f'x-ms-{a}' for a in alphabet} | {f'x-ms-{a}{b}' for a in alphabet for b in alphabet}
    rng = random.Random(20261202)
    names |= {'x-ms-' + ''.join(rng.choice("ab1_-'") for _ in range(rng.randint(1, 7))) for _ in range(3000)}
    by_sdk = [name for name, _ in _storage_header_sort([(name, '') for name in sorted(names)])]
    assert sorted(names, key=header_order) == by_sdk


# ==== What the signer refuses, and what it never sends ================================


@pytest.mark.parametrize('version', [None, '', '2014-02-14', 'latest', '2015-2-21'])
def test_a_request_with_no_usable_x_ms_version_is_refused(signer, version):
    headers = [] if version is None else [('x-ms-version', version)]
    with pytest.raises(SigningError, match='x-ms-version'):
        _sign(signer, 'GET', f'{BLOB}/photos/cat.jpg', headers)


def test_a_signed_header_sent_twice_is_refused(signer):
    headers = [('x-ms-meta-a', '1'), ('X-MS-META-A', '2'), ('x-ms-version', VERSION)]
    with pytest.raises(SigningError, match='more than once'):
        _sign(signer, 'PUT', f'{BLOB}/photos/cat.jpg?comp=metadata', headers)


@pytest.mark.parametrize('account', ['', 'ab', 'RRTestAccount', 'rr-test', 'rrtest\r\nx-evil: 1', 'a' * 25])
def test_an_account_that_is_no_storage_account_name_is_refused(signer, account):
    with pytest.raises(SigningError, match='account'):
        _sign(signer, 'GET', f'{BLOB}/photos/cat.jpg', [('x-ms-version', VERSION)], account=account)


@pytest.mark.parametrize('key', ['', 'not base64!', KEY[:-3], 'é' * 8])
def test_a_key_that_is_not_base64_is_refused_without_naming_it(signer, key):
    with pytest.raises(SigningError, match='accountKey') as refused:
        _sign(signer, 'GET', f'{BLOB}/photos/cat.jpg', [('x-ms-version', VERSION)], key=key)
    assert not key or key not in str(refused.value)


def test_the_engines_authorization_and_dates_never_survive(signer):
    signed = _sign(
        signer,
        'GET',
        f'{BLOB}/photos/cat.jpg',
        [
            ('Authorization', 'SharedKey rrtestaccount:engine-made'),
            ('X-MS-Date', 'Mon, 01 Jan 2001 00:00:00 GMT'),
            ('date', 'Mon, 01 Jan 2001 00:00:00 GMT'),
            ('x-ms-version', VERSION),
        ],
    )
    names = [k.lower() for k, _ in signed]
    assert names.count('authorization') == 1 and names.count('x-ms-date') == 1 and 'date' not in names
    assert dict(signed)['x-ms-date'] == DATE
    assert 'engine-made' not in _authorization(signed)


def test_the_key_never_appears_in_any_header(signer):
    signed = _sign(signer, 'PUT', f'{BLOB}/photos/cat.jpg', [('content-length', '3'), ('x-ms-version', VERSION)])
    raw = base64.b64decode(KEY)
    for name, value in signed:
        assert KEY not in value and KEY[:16] not in value
        assert raw.decode('latin-1') not in value
        assert base64.urlsafe_b64encode(raw).decode() not in value


def test_the_date_is_the_clocks_now_by_default():
    signed = AzureSharedKey().sign(
        'GET', httpx.URL(f'{BLOB}/c/b'), [('x-ms-version', VERSION)], {'account': ACCOUNT, 'accountKey': KEY}
    )
    assert abs(parsedate_to_datetime(dict(signed)['x-ms-date']).timestamp() - time.time()) < 5


# ==== Through the relay ===============================================================

HEX = '0123456789abcdef0123456789abcdef'
ENGINE = 'engine-token-azure'
GRANTED = ('photos',)

#: The azure_blob type's auth and rules, as nodes/src/nodes/core/services.credentials.json holds them.
AUTH = [{'type': 'sign', 'sign': 'azure-shared-key', 'values': {'account': '$account', 'accountKey': '$accountKey'}}]
ALLOW = [
    {'url': '^/($scopes)/.'},
    {'url': '^/($scopes)/?$', 'method': ['GET', 'HEAD'], 'query': {'restype': '^container$'}},
]
DENY = [
    {'url': '^/$'},
    {'header': {'x-ms-copy-source': '^'}},
    {'header': {'x-ms-rename-source': '^'}},
    {
        'query': {
            'comp': '^([iI][mM][mM][uU][tT][aA][bB][iI][lL][iI][tT][yY][pP][oO][lL][iI][cC][iI][eE][sS]'
            '|[lL][eE][gG][aA][lL][hH][oO][lL][dD])$'
        }
    },
    {'header': {'x-ms-immutability-policy-until-date': '^'}},
    {'header': {'x-ms-immutability-policy-mode': '^'}},
    {'header': {'x-ms-legal-hold': '^'}},
]


def test_the_tests_azure_blob_type_is_the_shared_files():
    # the shared types' file is JSON with whole-line comments ("//" also sits inside its URLs)
    shared = Path(__file__).resolve().parents[5] / 'nodes' / 'src' / 'nodes' / 'core' / 'services.credentials.json'
    if not shared.exists():
        pytest.skip('the shared credential types file is not beside these tests')
    lines = [line for line in shared.read_text(encoding='utf-8').splitlines() if not line.lstrip().startswith('//')]
    declared = json.loads('\n'.join(lines))['credentials']['azure_blob']
    assert (declared['origin'], declared['auth'], declared['allow'], declared['deny']) == (
        '$endpoint',
        AUTH,
        ALLOW,
        DENY,
    )
    assert [name.split('.', 1)[1] for name in declared['properties']] == [
        'endpoint',
        'account',
        'accountKey',
        'caCertificate',
        'verifyCertificate',
        'scopes',
    ]
    assert declared['tls'] == {'ca': '$caCertificate', 'verify': '$verifyCertificate'}


def _azure_blob():
    """The azure_blob type, resolved as the engine hands it over: its key a secret field."""
    schema = kind(
        AUTH,
        origin='$endpoint',
        names=('endpoint', 'account', 'accountKey'),
        scoped=True,
        allow=ALLOW,
        deny=DENY,
        objectPaths=['/{scope}/{object*}'],
    )
    for prop in schema['properties']:
        if prop['name'] == 'accountKey':
            prop['secret'] = True
    return schema


class BlobService(httpx.AsyncBaseTransport):
    """A stand-in Blob service: it answers 200 to a request whose signature is the SDK's, else 403."""

    def __init__(self):
        """Nothing seen yet."""
        self.seen = []

    async def handle_async_request(self, request):
        """Check the signature the SDK's way, on the request exactly as it goes on the wire (its target, R261)."""
        body = await request.aread()
        headers = [(k.decode('latin-1'), v.decode('latin-1')) for k, v in request.headers.raw]
        target = request.extensions.get('target')
        url = f'{BLOB}{target.decode("ascii")}' if target is not None else str(request.url)
        self.seen.append((request.method, url, dict(headers), body))
        fresh = abs(parsedate_to_datetime(request.headers['x-ms-date']).timestamp() - time.time()) < 60
        # A stream, as a real transport answers: the relay streams the body back raw
        if not fresh or request.headers.get('authorization') != _sdk(request.method, url, headers):
            return httpx.Response(403, stream=httpx.ByteStream(b'AuthenticationFailed'))
        return httpx.Response(200, stream=httpx.ByteStream(b'blob'))


async def _relay(requests, targets=GRANTED):
    """
    Each ``(method, path, headers, body)`` through the relay's app, the Blob service a stand-in.

    Args:
        requests: The engine's requests, in order.
        targets: The containers the grant names.

    Returns:
        (the engine's responses, the stand-in, which recorded what reached it)
    """

    class Identity:
        async def engine_for(self, token, peer):
            assert token == ENGINE
            return EngineRef('e-azure')

        async def grant(self, engine, label, name):
            return Grant(
                label.control_id,
                label.account,
                name,
                BLOB,
                {'accountKey': KEY},
                fields={'endpoint': BLOB, 'account': ACCOUNT},
                targets=targets,
            )

    service = BlobService()
    responses = []
    async with httpx.AsyncClient(transport=service) as client:
        app = raw_paths(create_http_app(identity=Identity(), types=types_of(azure_blob=_azure_blob()), client=client))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            for method, path, headers, body in requests:
                hooks = {
                    'x-rr-credential': str(Label(HEX, 'azure')),
                    'x-rr-engine': ENGINE,
                    # What an SDK with a retry policy sends, and the relay drops
                    'x-ms-date': 'Mon, 01 Jan 2001 00:00:00 GMT',
                    RAW_PATH_HEADER: path.split('?', 1)[0],
                    **headers,
                }
                responses.append(await engine.request(method, path, headers=hooks, content=body))
    return responses, service


VERSIONED = {'x-ms-version': VERSION, 'x-ms-client-request-id': '4a5f3c7e-0000-4000-8000-000000000002'}


def test_blob_requests_in_a_granted_container_reach_the_service_signed(live_signer):
    requests = [
        ('GET', '/h/azure_blob/photos/cat.jpg', {**VERSIONED, 'x-ms-range': 'bytes=0-3'}, None),
        ('HEAD', '/h/azure_blob/photos/cat.jpg', VERSIONED, None),
        (
            'PUT',
            '/h/azure_blob/photos/summer%20trip/%C3%A9t%C3%A9.txt',
            {**VERSIONED, 'x-ms-blob-type': 'BlockBlob', 'content-type': 'text/plain'},
            b'hello',
        ),
        ('PUT', '/h/azure_blob/photos/cat.jpg?comp=block&blockid=QUFB', VERSIONED, b''),
        (
            'GET',
            '/h/azure_blob/photos?restype=container&comp=list&prefix=summer%20trip%2F&delimiter=%2F',
            VERSIONED,
            None,
        ),
        ('GET', '/h/azure_blob/photos?restype=container&comp=acl', VERSIONED, None),
        ('DELETE', '/h/azure_blob/photos/cat.jpg', VERSIONED, None),
    ]
    responses, service = asyncio.run(_relay(requests))
    assert [r.status_code for r in responses] == [200] * len(requests)
    assert [url for _, url, _, _ in service.seen] == [
        f'{BLOB}/photos/cat.jpg',
        f'{BLOB}/photos/cat.jpg',
        f'{BLOB}/photos/summer%20trip/%C3%A9t%C3%A9.txt',
        f'{BLOB}/photos/cat.jpg?comp=block&blockid=QUFB',
        f'{BLOB}/photos?restype=container&comp=list&prefix=summer%20trip%2F&delimiter=%2F',
        f'{BLOB}/photos?restype=container&comp=acl',
        f'{BLOB}/photos/cat.jpg',
    ]
    for _, _, headers, _ in service.seen:
        assert not {'x-rr-credential', 'x-rr-engine'} & set(headers)
        assert headers['x-ms-date'] != 'Mon, 01 Jan 2001 00:00:00 GMT'
        assert KEY not in ''.join(headers.values())
    assert service.seen[2][3] == b'hello'


@pytest.mark.parametrize(
    'method, path',
    [
        # The granted container, named as one (restype=container): its blobs
        # listed, its properties and its metadata read
        ('GET', '/h/azure_blob/photos?restype=container&comp=list&prefix=a'),
        ('HEAD', '/h/azure_blob/photos?restype=container'),
        ('GET', '/h/azure_blob/photos?restype=container&comp=metadata'),
        # A blob in it
        ('GET', '/h/azure_blob/photos/a.jpg'),
    ],
)
def test_the_granted_container_named_as_one_and_its_blobs_reach_the_service(live_signer, method, path):
    (response,), service = asyncio.run(_relay([(method, path, VERSIONED, None)]))
    assert response.status_code == 200
    ((sent_method, url, headers, _),) = service.seen
    assert (sent_method, url) == (method, BLOB + path[len('/h/azure_blob') :])
    assert headers['authorization'].startswith(f'SharedKey {ACCOUNT}:')


@pytest.mark.parametrize(
    'method, path, headers',
    [
        # A container outside the grant
        ('GET', '/h/azure_blob/invoices/2026.pdf', VERSIONED),
        ('GET', '/h/azure_blob/invoices?restype=container&comp=list', VERSIONED),
        # The account: its containers' list, its properties, the service's
        ('GET', '/h/azure_blob/?comp=list', VERSIONED),
        ('GET', '/h/azure_blob/?restype=account&comp=properties', VERSIONED),
        ('GET', '/h/azure_blob/?restype=service&comp=properties', VERSIONED),
        # A one-segment path not named a container is the $root blob of that
        # name, which no grant of the container reaches: with no restype, with
        # another value (fail closed: the service reads only "container"), or
        # with a second one beside it
        ('GET', '/h/azure_blob/photos', VERSIONED),
        ('GET', '/h/azure_blob/photos/', VERSIONED),
        ('GET', '/h/azure_blob/photos?comp=list', VERSIONED),
        ('GET', '/h/azure_blob/photos?restype=Container', VERSIONED),
        ('GET', '/h/azure_blob/photos?restype=container&restype=account', VERSIONED),
        # The granted container itself is only read: not created, deleted, nor its access set
        ('PUT', '/h/azure_blob/photos?restype=container', VERSIONED),
        ('DELETE', '/h/azure_blob/photos?restype=container', VERSIONED),
        ('PUT', '/h/azure_blob/photos?restype=container&comp=acl', {**VERSIONED, 'x-ms-blob-public-access': 'blob'}),
        # A copy whose source the same key would read from another container
        (
            'PUT',
            '/h/azure_blob/photos/stolen.pdf',
            {**VERSIONED, 'x-ms-copy-source': f'{BLOB}/invoices/2026.pdf'},
        ),
        # An escaped "/" in the container's own segment (in a blob name it is data, R261)
        ('GET', '/h/azure_blob/photos%2F..%2Finvoices/2026.pdf', VERSIONED),
    ],
)
def test_a_request_the_type_refuses_never_reaches_the_service(live_signer, method, path, headers):
    (response,), service = asyncio.run(_relay([(method, path, headers, None)]))
    assert response.status_code == 403
    assert response.json()['error'] in ('request_not_allowed', 'object_name_refused')
    assert service.seen == []


def test_a_grant_of_root_reaches_its_blobs_as_dollar_root_and_as_the_python_sdk_escapes_it(live_signer):
    # "$root" is a usable target (it holds no "/", "\\" or "%"), matched as it
    # is, as a path segment escapes it (which leaves "$" alone, as the C++ SDK
    # does) and escaped whole, as the Python SDK writes it (%24root, R261).
    # A blob at the account's root is no container's
    requests = [
        ('GET', '/h/azure_blob/$root/blob.txt', VERSIONED, None),
        ('GET', '/h/azure_blob/$root?restype=container&comp=list', VERSIONED, None),
        ('GET', '/h/azure_blob/%24root/blob.txt', VERSIONED, None),
        ('GET', '/h/azure_blob/blob.txt', VERSIONED, None),
    ]
    responses, service = asyncio.run(_relay(requests, targets=('$root',)))
    assert [r.status_code for r in responses] == [200, 200, 200, 403]
    assert [url for _, url, _, _ in service.seen] == [
        f'{BLOB}/$root/blob.txt',
        f'{BLOB}/$root?restype=container&comp=list',
        f'{BLOB}/%24root/blob.txt',
    ]


@pytest.mark.parametrize(
    'name',
    ['a%2Fb.txt', 'a%25b', 'a%5Cb', 'a/./b', 'a/../b', 'a//b', 'a%20b+c', 'caf%C3%A9', 'a%2F..%2Fb', '~x'],
)
def test_an_odd_blob_name_reaches_azure_byte_for_byte_and_signed_over_that_path(live_signer, name):
    # R261: the Blob service signs the path it receives; the relay sends it as the engine did
    responses, service = asyncio.run(_relay([('GET', f'/h/azure_blob/photos/{name}', VERSIONED, None)]))
    assert [r.status_code for r in responses] == [200]
    assert [url for _, url, _, _ in service.seen] == [f'{BLOB}/photos/{name}']


@pytest.mark.parametrize(
    'query', ['restype=container&comp=list&prefix=a%20b+c', 'restype=container&comp=list&prefix=%7E']
)
def test_a_listings_query_reaches_azure_byte_for_byte_and_signed_over_it(live_signer, query):
    responses, service = asyncio.run(_relay([('GET', f'/h/azure_blob/photos?{query}', VERSIONED, None)]))
    assert [r.status_code for r in responses] == [200]
    assert [url for _, url, _, _ in service.seen] == [f'{BLOB}/photos?{query}']


@pytest.mark.parametrize('container', ['$root', '$web', '$logs'])
def test_a_dollar_container_reaches_its_blobs_as_either_sdk_sends_it(live_signer, container):
    # A7: the C++ SDK sends "$web" as it is, the Python SDK as %24web
    escaped = container.replace('$', '%24')
    requests = [
        ('GET', f'/h/azure_blob/{container}/index.html', VERSIONED, None),
        ('GET', f'/h/azure_blob/{escaped}/index.html', VERSIONED, None),
        ('GET', f'/h/azure_blob/{escaped}?restype=container&comp=list', VERSIONED, None),
    ]
    responses, service = asyncio.run(_relay(requests, targets=(container,)))
    assert [r.status_code for r in responses] == [200, 200, 200]
    assert [url for _, url, _, _ in service.seen] == [
        f'{BLOB}/{container}/index.html',
        f'{BLOB}/{escaped}/index.html',
        f'{BLOB}/{escaped}?restype=container&comp=list',
    ]


def test_a_legal_hold_is_refused_by_the_deny_rule_and_a_trailing_newline_does_not_slip_past_it(live_signer):
    # deny[3] refuses comp=legalhold; decoded, "legalhold\n" would miss its "$"
    # on RE2, so a control character in the query is refused before any rule
    requests = [
        ('PUT', '/h/azure_blob/photos/cat.jpg?comp=legalhold', VERSIONED, b''),
        ('PUT', '/h/azure_blob/photos/cat.jpg?comp=legalhold%0A', VERSIONED, b''),
        ('PUT', '/h/azure_blob/photos/cat.jpg?comp=LegalHold%0D%0A', VERSIONED, b''),
    ]
    (held, newline, crlf), service = asyncio.run(_relay(requests))
    assert (held.status_code, held.json()['error']) == (403, 'request_not_allowed')
    for response in (newline, crlf):
        assert response.status_code == 400
        assert response.headers['x-rr-proxy'] == 'refused'
        assert response.json() == {
            'error': 'bad_query',
            'message': 'A query parameter holds a control character once decoded: '
            'the azure_blob credential is not used for it',
        }
    assert service.seen == []


@pytest.mark.parametrize(
    'path',
    [
        # the container's own read, its restype with a newline after it
        '/h/azure_blob/photos?restype=container%0A',
        # a CR, a NUL and a DEL in a parameter's name and in its value
        '/h/azure_blob/photos/cat.jpg?comp%0D=metadata',
        '/h/azure_blob/photos/cat.jpg?comp=metadata%0D',
        '/h/azure_blob/photos/cat.jpg?x%00=1',
        '/h/azure_blob/photos/cat.jpg?x=%00',
        '/h/azure_blob/photos/cat.jpg?x=%7F',
        '/h/azure_blob/photos/cat.jpg?x%7F=1',
    ],
)
def test_a_query_holding_a_control_character_never_reaches_the_service(live_signer, path):
    (response,), service = asyncio.run(_relay([('GET', path, VERSIONED, None)]))
    assert response.status_code == 400
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == 'bad_query'
    assert service.seen == []


def test_a_clean_query_goes_on_unchanged(live_signer):
    path = '/h/azure_blob/photos?restype=container&comp=list&prefix=summer%20trip%2F'
    (response,), service = asyncio.run(_relay([('GET', path, VERSIONED, None)]))
    assert response.status_code == 200
    assert [url for _, url, _, _ in service.seen] == [BLOB + path[len('/h/azure_blob') :]]


def test_a_request_with_no_x_ms_version_is_refused_unsigned(live_signer):
    (response,), service = asyncio.run(_relay([('GET', '/h/azure_blob/photos/cat.jpg', {}, None)]))
    assert response.status_code == 400
    assert response.json()['error'] == 'unsigned_request'
    assert service.seen == []


# ==== The connection's endpoint, and what the string to sign holds ===================


@pytest.mark.parametrize(
    'origin',
    [
        'https://acct.blob.core.windows.net',
        'https://acct.blob.core.windows.net/',
        # an emulator puts the account before every container, as Azurite does
        'http://127.0.0.1:10000/acct',
        'http://127.0.0.1:10000/acct/',
        'http://azurite:10000/acct',
        'http://localhost/acct',
        'http://[::1]:10000/acct',
    ],
)
def test_the_service_root_or_the_accounts_own_path_is_an_origin_the_signer_takes(origin):
    AzureSharedKey().check_origin(origin, {'account': 'acct', 'accountKey': 'a2V5'})


@pytest.mark.parametrize(
    'origin',
    [
        # a container in front of every request's container
        'https://acct.blob.core.windows.net/other-container',
        'http://127.0.0.1:10000/acct/other-container',
        # another account's name in the path
        'http://127.0.0.1:10000/other',
        # off an emulator's host the account is in the host: /<account> is a container of that name
        'https://acct.blob.core.windows.net/acct',
        'https://acct.blob.core.windows.net/acct/',
        'https://ACCT.BLOB.CORE.WINDOWS.NET./acct',
        'https://acct.blob.core.chinacloudapi.cn/acct',
        # a custom domain mapped to the account: no list could name it
        'https://files.contoso.com/acct',
    ],
)
def test_an_endpoint_with_any_other_path_is_refused(origin):
    with pytest.raises(SigningError):
        AzureSharedKey().check_origin(origin, {'account': 'acct', 'accountKey': 'a2V5'})


def test_an_empty_ms_header_is_signed_from_2016_05_31_and_left_out_before():
    url = httpx.URL('https://acct.blob.core.windows.net/c/b')
    headers = [('x-ms-date', 'Wed, 02 Dec 2026 12:00:00 GMT'), ('x-ms-meta-note', '')]
    before = string_to_sign('PUT', url, [*headers, ('x-ms-version', '2015-12-11')], 'acct', '2015-12-11')
    since = string_to_sign('PUT', url, [*headers, ('x-ms-version', '2016-05-31')], 'acct', '2016-05-31')
    assert b'x-ms-meta-note:' not in before
    assert b'\nx-ms-meta-note:\n' in since


def test_a_ms_headers_whitespace_runs_are_signed_as_one_space_outside_its_quoted_strings():
    url = httpx.URL('https://acct.blob.core.windows.net/c/b')
    headers = [
        ('x-ms-date', 'Wed, 02 Dec 2026 12:00:00 GMT'),
        ('x-ms-version', '2026-06-06'),
        ('x-ms-meta-title', 'Quarterly  report\t"kept  as  is"   end'),
    ]
    text = string_to_sign('PUT', url, headers, 'acct', '2026-06-06')
    assert b'\nx-ms-meta-title:Quarterly report "kept  as  is" end\n' in text


@pytest.mark.parametrize(
    ('value', 'signed'),
    [
        # an escaped quote does not end the quoted string: the spaces after it are inside
        (r'"a\"  b"   c', r'"a\"  b" c'),
        # an escaped backslash does not escape the closing quote
        (r'"a\\"   b', r'"a\\" b'),
        # an unterminated quote is no quoted string: its runs are collapsed
        ('"a   b', '"a b'),
    ],
    ids=['escaped-quote', 'escaped-backslash', 'unterminated'],
)
def test_a_quoted_strings_escapes_are_read_as_quoted_pairs(value, signed):
    url = httpx.URL('https://acct.blob.core.windows.net/c/b')
    headers = [
        ('x-ms-date', 'Wed, 02 Dec 2026 12:00:00 GMT'),
        ('x-ms-version', '2026-06-06'),
        ('x-ms-meta-title', value),
    ]
    text = string_to_sign('PUT', url, headers, 'acct', '2026-06-06')
    assert f'\nx-ms-meta-title:{signed}\n'.encode() in text
