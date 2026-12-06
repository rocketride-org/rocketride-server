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
Tests of the ``aws-sigv4`` signer: every signature checked against botocore's
own for the same request at the same instant, where the engine's SDK puts the
label and its token, what the signer refuses, and an S3 type relayed end to
end with a stand-in provider that checks each request's signature as S3 would.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import botocore.auth
import httpx
import pytest
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials

from ai.egress.http_relay import create_http_app
from ai.egress.identity import SIGNING_CARRIER, EngineRef, Grant, IdentityError
from ai.egress.label import ENGINE_HEADER, Label, parse_label
from ai.egress.signers import SIGNERS, SigningError, register
from ai.egress.signers.aws_sigv4 import SIGNER, AwsSigV4

from .types_fixture import RAW_PATH_HEADER, kind, raw_paths, types_of

#: The instant every request is signed at, by the signer and by botocore.
NOW = datetime(2026, 12, 2, 10, 11, 12, tzinfo=timezone.utc)
STAMP = '20261202T101112Z'

ACCESS = 'AKIAIOSFODNN7EXAMPLE'
SECRET = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY'
SESSION = 'FwoGZXIvYXdzEJr//////////wEaDEXAMPLEsessionTOKEN+abc/def=='
ENGINE_TOKEN = 'engine-token-7f3a'
HEX = '0123456789abcdef0123456789abcdef'
LABEL = str(Label(HEX, 'objstore_1'))

AWS = 'https://s3.us-east-1.amazonaws.com'
MINIO = 'http://127.0.0.1:9000'
EMPTY_SHA256 = hashlib.sha256(b'').hexdigest()
BODY = b'{"hello": "world"}'

#: The headers botocore writes itself; the rest of what the signer signs it is handed.
_BOTOCORE_WRITES = frozenset({'authorization', 'host', 'x-amz-date', 'x-amz-content-sha256', 'x-amz-security-token'})


@pytest.fixture(autouse=True)
def botocore_now(monkeypatch):
    """Pin botocore's clock to the instant the signer signs at."""
    monkeypatch.setattr(botocore.auth, 'get_current_datetime', lambda remove_tzinfo=True: NOW.replace(tzinfo=None))


@pytest.fixture
def signer():
    """The signer, its clock pinned, registered for the test and taken out after (any signer it replaced put back)."""
    previous = SIGNERS.get(AwsSigV4.name)
    pinned = register(AwsSigV4(clock=lambda: NOW))
    try:
        yield pinned
    finally:
        if previous is None:
            SIGNERS.pop(AwsSigV4.name, None)
        else:
            SIGNERS[AwsSigV4.name] = previous


def _values(**extra):
    """The rendered values of an S3 connection."""
    values = {'accessKeyId': ACCESS, 'secretAccessKey': SECRET, 'region': 'us-east-1', 'service': 's3'}
    values.update(extra)
    return values


def _engine_headers(payload='UNSIGNED-PAYLOAD', token=ENGINE_TOKEN, label=LABEL):
    """What the engine's AWS SDK sends: the label as its access key id, its token as its session token."""
    headers = {
        'authorization': (
            f'AWS4-HMAC-SHA256 Credential={label}/20261202/us-east-1/s3/aws4_request, '
            f'SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-amz-security-token, Signature={"0" * 64}'
        ),
        'x-amz-date': '20261202T000000Z',
        'user-agent': 'aws-sdk-cpp/1.11',
        'amz-sdk-invocation-id': '5f1c0b7e-0000-4000-8000-000000000000',
    }
    if token is not None:
        headers['x-amz-security-token'] = token
    if payload is not None:
        headers['x-amz-content-sha256'] = payload
    return headers


def _botocore(method, url, headers, payload, *, token=None, region='us-east-1', params=None, body=None):
    """
    The Authorization botocore writes for a request, at :data:`NOW`.

    botocore signs every header it is handed, so it is handed the ones S3
    needs signed (``x-amz-*``, ``content-md5``, ``content-type``); it writes
    the date, the payload hash and the session token itself.

    Args:
        payload: The payload hash; None lets botocore hash ``body`` itself.
        params: The query as decoded pairs, when its canonical form is not the raw query.
    """

    class Pinned(S3SigV4Auth):
        def payload(self, request):
            return payload if payload is not None else super().payload(request)

    request = AWSRequest(method=method, url=str(url), data=body, params=params)
    for name, value in headers:
        lower = name.lower()
        if lower not in _BOTOCORE_WRITES and (lower.startswith('x-amz-') or lower in ('content-md5', 'content-type')):
            request.headers[name] = value  # appends: a repeated header stays repeated
    Pinned(Credentials(ACCESS, SECRET, token), 's3', region).add_auth(request)
    return request.headers['Authorization']


def _named(headers, name):
    """Every value a header list holds for one name."""
    return [value for key, value in headers if key.lower() == name]


# ==== Signatures, checked against botocore's ===========================================

_MD5 = base64.b64encode(hashlib.md5(BODY).digest()).decode()

#: (id, method, url as the relay builds it, engine headers, botocore's payload, its params, its region)
CASES = [
    (
        'get-object',
        'GET',
        f'{AWS}/my-bucket/docs/report.pdf',
        {'x-amz-content-sha256': EMPTY_SHA256, 'range': 'bytes=0-99', 'accept': '*/*'},
        EMPTY_SHA256,
        None,
        'us-east-1',
    ),
    (
        'put-unsigned-payload',
        'PUT',
        f'{AWS}/my-bucket/docs/new.txt',
        {
            'content-type': 'text/plain',
            'content-length': '5',
            'x-amz-meta-owner': '  rod   and\tco ',
            'x-amz-checksum-crc32': 'AAAAAA==',
        },
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'put-hex-hash',
        'PUT',
        'https://s3.eu-west-1.amazonaws.com/my-bucket/data.json',
        {
            'x-amz-content-sha256': hashlib.sha256(BODY).hexdigest(),
            'content-md5': _MD5,
            'content-type': 'application/json',
            'content-length': str(len(BODY)),
        },
        None,  # botocore hashes the body itself
        None,
        'eu-west-1',
    ),
    (
        'key-escaped-as-an-sdk-escapes-it',
        'GET',
        f'{AWS}/my-bucket/dir/my%20file%2Fpart%2B%E2%82%AC.txt',
        {},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'key-escaped-by-httpx',
        'GET',
        f'{AWS}/my-bucket/dir/raw key+€.txt',
        {},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'query-repeated-empty-and-bare',
        'GET',
        f'{AWS}/my-bucket/obj?versionId=3%2Fx&b=2&a=&a=1&response-content-type=text%2Fplain&uploads',
        {},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'list-objects-v2',
        'GET',
        f'{AWS}/my-bucket?list-type=2&prefix=docs%2F2026%20q4%2F&continuation-token=1%2Bab%2Fcd%3D%3D'
        '&delimiter=%2F&max-keys=1000&encoding-type=url',
        {},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        # lower-case escapes, an escaped unreserved character and a "+", as S3 decodes them
        'query-normalised',
        'GET',
        f'{AWS}/my-bucket?prefix=a+b&marker=%7e%2f',
        {},
        'UNSIGNED-PAYLOAD',
        [('prefix', 'a b'), ('marker', '~/')],
        'us-east-1',
    ),
    (
        'minio-on-its-own-port',
        'PUT',
        f'{MINIO}/my-bucket/a.txt',
        {'content-type': 'text/plain', 'content-length': '5'},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'no-payload-hash-sent',
        'HEAD',
        f'{AWS}/my-bucket/docs/report.pdf',
        {'x-amz-content-sha256': None},
        'UNSIGNED-PAYLOAD',
        None,
        'us-east-1',
    ),
    (
        'unsigned-trailer',
        'PUT',
        f'{AWS}/my-bucket/big.bin',
        {
            'x-amz-content-sha256': 'STREAMING-UNSIGNED-PAYLOAD-TRAILER',
            'content-encoding': 'aws-chunked',
            'x-amz-decoded-content-length': '1048576',
            'x-amz-trailer': 'x-amz-checksum-crc32',
            'content-length': '1048631',
        },
        'STREAMING-UNSIGNED-PAYLOAD-TRAILER',
        None,
        'us-east-1',
    ),
]


def _case_request(engine):
    """The headers the relay hands the signer for a case: the engine's (a None value is not sent), less what the relay drops."""
    sent = _engine_headers(payload='UNSIGNED-PAYLOAD')
    sent.update(engine)
    dropped = {'authorization', 'x-amz-date', 'x-amz-security-token', 'host'}
    return [(name, value) for name, value in sent.items() if value is not None and name not in dropped]


@pytest.mark.parametrize('case', CASES, ids=[case[0] for case in CASES])
@pytest.mark.parametrize('token', [None, SESSION], ids=['key', 'session-token'])
def test_each_signature_is_the_one_botocore_writes(signer, case, token):
    _, method, raw_url, engine, payload, params, region = case
    url = httpx.URL(raw_url)
    headers = _case_request(engine)
    values = _values(region=region, **({'sessionToken': token} if token else {}))

    signed = signer.sign(method, url, headers, values)

    expected = _botocore(
        method, url, headers, payload, token=token, region=region, params=params, body=BODY if payload is None else None
    )
    assert _named(signed, 'authorization') == [expected]
    assert _named(signed, 'x-amz-date') == [STAMP]
    assert _named(signed, 'x-amz-security-token') == ([token] if token else [])
    # the engine's payload hash goes on as it came; none sent is UNSIGNED-PAYLOAD
    sent_hash = dict(headers).get('x-amz-content-sha256', 'UNSIGNED-PAYLOAD')
    assert _named(signed, 'x-amz-content-sha256') == [sent_hash]
    # every header the engine sent and the signer does not write goes on as it came
    for name, value in headers:
        if name not in ('x-amz-content-sha256',):
            assert (name, value) in signed


def test_only_host_the_x_amz_headers_and_the_content_md5_and_type_are_signed(signer):
    headers = [
        ('content-type', 'text/plain'),
        ('content-md5', _MD5),
        ('content-length', '5'),
        ('user-agent', 'aws-sdk-cpp/1.11'),
        ('amz-sdk-request', 'attempt=1'),
        ('x-amz-meta-a', '1'),
        ('X-Amz-Checksum-Crc32', 'AAAAAA=='),
    ]
    (authorization,) = _named(
        signer.sign('PUT', httpx.URL(f'{AWS}/b/k'), headers, _values(sessionToken=SESSION)), 'authorization'
    )
    assert (
        'SignedHeaders=content-md5;content-type;host;x-amz-checksum-crc32;x-amz-content-sha256;'
        'x-amz-date;x-amz-meta-a;x-amz-security-token,'
    ) in authorization


def test_a_naive_clock_is_read_as_utc_and_an_aware_one_is_converted():
    url, headers = httpx.URL(f'{AWS}/b/k'), []
    naive = AwsSigV4(clock=lambda: NOW.replace(tzinfo=None)).sign('GET', url, headers, _values())
    shifted = AwsSigV4(clock=lambda: NOW.astimezone(timezone(timedelta(hours=-5)))).sign('GET', url, headers, _values())
    assert _named(naive, 'x-amz-date') == _named(shifted, 'x-amz-date') == [STAMP]
    assert _named(naive, 'authorization') == _named(shifted, 'authorization')


# ==== What the engine sent never survives ===============================================


def test_the_engines_signature_date_and_token_never_survive_signing(signer):
    # Handed straight to the signer (the relay drops them first), in any case
    headers = [
        ('Authorization', _engine_headers()['authorization']),
        ('X-Amz-Date', '20261202T000000Z'),
        ('x-amz-security-token', ENGINE_TOKEN),
        ('X-Amz-Security-Token', ENGINE_TOKEN),
        ('host', 'proxy.test'),
        ('x-amz-content-sha256', 'UNSIGNED-PAYLOAD'),
    ]
    for values in (_values(), _values(sessionToken=SESSION)):
        signed = signer.sign('GET', httpx.URL(f'{AWS}/b/k'), headers, values)
        names = [name.lower() for name, _ in signed]
        for name in ('authorization', 'x-amz-date', 'x-amz-content-sha256'):
            assert names.count(name) == 1
        assert names.count('x-amz-security-token') == (1 if 'sessionToken' in values else 0)
        assert 'host' not in names  # httpx writes it from the URL
        assert not any(ENGINE_TOKEN in value or LABEL in value for _, value in signed)
        assert _named(signed, 'x-amz-date') == [STAMP]


@pytest.mark.parametrize('case', CASES, ids=[case[0] for case in CASES])
def test_the_secret_never_appears_in_a_header(signer, case):
    _, method, raw_url, engine, payload, _, region = case
    signed = signer.sign(method, httpx.URL(raw_url), _case_request(engine), _values(region=region))
    assert not any(SECRET in value or SECRET in name for name, value in signed)


def test_no_session_token_is_written_for_an_empty_one(signer):
    signed = signer.sign('GET', httpx.URL(f'{AWS}/b/k'), [], _values(sessionToken=''))
    assert _named(signed, 'x-amz-security-token') == []


def test_the_signer_drops_the_engines_signature_date_and_token_and_keeps_its_payload_hash():
    assert SIGNER.drops == {'authorization', 'x-amz-date', 'x-amz-security-token'}
    assert 'x-amz-content-sha256' not in SIGNER.drops
    assert (SIGNER.name, SIGNER.required, SIGNER.optional) == (
        'aws-sigv4',
        {'accessKeyId', 'secretAccessKey', 'region', 'service'},
        {'sessionToken'},
    )


# ==== Where the engine's SDK puts the label and its token ===============================


@pytest.mark.parametrize(
    'authorization',
    [
        _engine_headers()['authorization'],
        f'AWS4-HMAC-SHA256 Credential={LABEL}/20261202/eu-west-1/s3/aws4_request,SignedHeaders=host,Signature=00',
        f'  AWS4-HMAC-SHA256   Credential={LABEL}/20261202/us-east-1/s3/aws4_request',
    ],
)
def test_the_label_is_the_access_key_id_of_the_engines_authorization(authorization):
    found = SIGNER.label_in({'authorization': authorization}.get)
    assert found == LABEL
    assert parse_label(found) == Label(HEX, 'objstore_1')


@pytest.mark.parametrize(
    'authorization',
    [
        None,
        '',
        f'Bearer {LABEL}',
        'AWS4-HMAC-SHA256 Credential=',
        'AWS4-HMAC-SHA256 Credential=/20261202/us-east-1/s3/aws4_request',
        f'AWS4-HMAC-SHA256 Credential={LABEL}',
        f'AWS4-HMAC-SHA256 Credential={LABEL}/20261202/us-east-1/s3',
        f'AWS4-HMAC-SHA256 Credential={LABEL}/2026-12-02/us-east-1/s3/aws4_request',
        f'AWS4-HMAC-SHA256 Credential={LABEL}/20261202/us-east-1/s3/aws4_requestX',
        f'AWS4-HMAC-SHA256 SignedHeaders=host, Credential={LABEL}/20261202/us-east-1/s3/aws4_request',
        f'AWS4-ECDSA-P256-SHA256 Credential={LABEL}/20261202/s3/aws4_request',
        'AWS4-HMAC-SHA256 Credential=lab el/20261202/us-east-1/s3/aws4_request',
        f'AWS AKIA:{LABEL}',
    ],
)
def test_no_label_is_found_in_an_absent_or_malformed_authorization(authorization):
    assert SIGNER.label_in({'authorization': authorization}.get) is None


def test_the_engines_token_is_its_session_token():
    assert SIGNER.engine_token_in({'x-amz-security-token': ENGINE_TOKEN}.get) == ENGINE_TOKEN
    assert SIGNER.engine_token_in({}.get) is None
    assert SIGNER.engine_token_in({'x-amz-security-token': ''}.get) is None


# ==== What the signer refuses ==========================================================


@pytest.mark.parametrize(
    'payload',
    [
        'STREAMING-AWS4-HMAC-SHA256-PAYLOAD',
        'STREAMING-AWS4-HMAC-SHA256-PAYLOAD-TRAILER',
        'STREAMING-AWS4-ECDSA-P256-SHA256-PAYLOAD',
    ],
)
def test_a_body_signed_in_chunks_is_refused_naming_unsigned_payload(signer, payload):
    with pytest.raises(SigningError, match='UNSIGNED-PAYLOAD') as refused:
        signer.sign('PUT', httpx.URL(f'{AWS}/b/k'), [('x-amz-content-sha256', payload)], _values())
    assert payload in str(refused.value)


@pytest.mark.parametrize(
    'headers',
    [
        [('x-amz-content-sha256', 'not-a-hash')],
        [('x-amz-content-sha256', 'ab' * 31)],
        [('x-amz-content-sha256', EMPTY_SHA256), ('x-amz-content-sha256', EMPTY_SHA256)],
    ],
    ids=['unknown', 'short-hex', 'twice'],
)
def test_a_payload_hash_the_signer_does_not_take_is_refused(signer, headers):
    with pytest.raises(SigningError, match='x-amz-content-sha256'):
        signer.sign('PUT', httpx.URL(f'{AWS}/b/k'), headers, _values())


def test_a_service_other_than_s3_is_refused_until_it_is_signed_properly(signer):
    with pytest.raises(SigningError, match='s3 only'):
        signer.sign('POST', httpx.URL('https://sqs.us-east-1.amazonaws.com/'), [], _values(service='sqs'))


@pytest.mark.parametrize(
    'values, named',
    [
        (_values(region=''), 'region'),
        ({k: v for k, v in _values().items() if k != 'accessKeyId'}, 'accessKeyId'),
        (_values(secretAccessKey=''), 'secretAccessKey'),
        (_values(region='us-east-1/evil'), 'region'),
        (_values(accessKeyId='AKIA EXAMPLE'), 'accessKeyId'),
        (_values(accessKeyId='AKIA,EXAMPLE'), 'accessKeyId'),
        (_values(sessionToken='tok\nen'), 'sessionToken'),
    ],
)
def test_a_value_missing_or_one_no_header_can_carry_is_refused_by_name_never_by_value(signer, values, named):
    with pytest.raises(SigningError, match=named) as refused:
        signer.sign('GET', httpx.URL(f'{AWS}/b/k'), [], values)
    assert SECRET not in str(refused.value) and 'evil' not in str(refused.value)


def test_a_header_no_wire_can_carry_is_refused(signer):
    # the relay hands over headers read as latin-1: nothing above it reaches the wire
    with pytest.raises(SigningError, match='no header can carry'):
        signer.sign('PUT', httpx.URL(f'{AWS}/b/k'), [('x-amz-meta-price', '5 €')], _values())


# ==== An S3 type, relayed end to end ===================================================

#: The ``s3`` credential type (``services.credentials.json``), as the engine resolves it: its rules copied exactly.
S3_FIELDS = ('endpoint', 'region', 'accessKeyId', 'secretAccessKey', 'sessionToken')
S3_AUTH = [
    {
        'type': 'sign',
        'sign': 'aws-sigv4',
        'values': {
            'accessKeyId': '$accessKeyId',
            'secretAccessKey': '$secretAccessKey',
            'sessionToken': '$sessionToken',
            'region': '$region',
            'service': 's3',
        },
    }
]
S3_ALLOW = [
    {'url': '^/($scopes)/.'},
    {
        'url': '^/($scopes)/?$',
        'method': ['GET', 'HEAD'],
        'queryNames': '^(list-type|prefix|delimiter|continuation-token|max-keys|encoding-type|fetch-owner|start-after'
        '|marker|location|versions|key-marker|version-id-marker|uploads|upload-id-marker|max-uploads|x-id)$',
    },
    {'url': '^/($scopes)/?$', 'method': 'POST', 'query': {'delete': '^'}, 'queryNames': '^(delete|x-id)$'},
]
S3_DENY = [
    *(
        {'header': {name: '^'}}
        for name in (
            'x-amz-copy-source',
            'x-amz-copy-source-range',
            'x-amz-acl',
            'x-amz-grant-read',
            'x-amz-grant-write',
            'x-amz-grant-read-acp',
            'x-amz-grant-write-acp',
            'x-amz-grant-full-control',
            'x-amz-object-lock-mode',
            'x-amz-object-lock-retain-until-date',
            'x-amz-object-lock-legal-hold',
            'x-amz-bypass-governance-retention',
        )
    ),
    {'method': 'POST', 'queryNames': '^restore$'},
    {'url': '^/[^/]+/.', 'method': ['PUT', 'POST', 'DELETE'], 'queryNames': '^(acl|retention|legal-hold)$'},
    {'queryNames': '^x-amz-'},
]


def _s3_types():
    """The table holding the ``s3`` type; built once the signer is registered."""
    return types_of(
        s3=kind(
            S3_AUTH,
            '$endpoint',
            S3_FIELDS,
            scoped=True,
            allow=S3_ALLOW,
            deny=S3_DENY,
            objectPaths=['/{scope}/{object*}'],
        )
    )


async def _relay(
    method,
    path,
    *,
    headers,
    content=None,
    origin=AWS,
    session=None,
    targets=('my-bucket',),
    whole_list=False,
    carriers=None,
    engines=None,
):
    """
    One request from the engine through the relay, to a stand-in S3 that checks its signature.

    The stand-in answers 200 when the request's Authorization is the one
    botocore writes for the request as it arrived (with the connection's key,
    region and session token), else 403 ``SignatureDoesNotMatch``. It reads
    the query as S3 does, each parameter decoded (a ``+`` a space) for
    botocore to encode again, so a query sent in any spelling (``prefix=a/``)
    is judged by what S3 computes, not by the spelling.

    Returns:
        (the engine's response, what the stand-in saw: one dict per request it took)
    """
    seen = []
    region = 'us-east-1'

    class StandInS3(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            # The request line as it goes on the wire (R261): S3 signs the path it receives
            body = await request.aread()
            pairs = list(request.headers.multi_items())
            target = request.extensions.get('target', request.url.raw_path).decode('ascii')
            url = f'{request.url.scheme}://{request.url.netloc.decode("ascii")}{target}'
            params = parse_qsl(target.partition('?')[2], keep_blank_values=True) or None
            expected = _botocore(
                request.method,
                url,
                pairs,
                request.headers.get('x-amz-content-sha256'),
                token=session,
                params=params,
            )
            matched = request.headers.get('authorization') == expected
            seen.append({'url': url, 'headers': pairs, 'body': body, 'matched': matched})
            # A stream, as a real transport's response is: the relay reads it raw
            if not matched:
                return httpx.Response(
                    403, stream=httpx.ByteStream(b'<Error><Code>SignatureDoesNotMatch</Code></Error>')
                )
            return httpx.Response(200, stream=httpx.ByteStream(b'<ok/>'))

    class Identity:
        async def engine_for(self, token, peer):
            if token != ENGINE_TOKEN:
                raise IdentityError(401, 'unknown_engine', 'The request names no engine the proxy knows')
            return EngineRef('e9')

        async def grant(self, engine, label, name):
            if carriers is not None:
                carriers.append(engine.carrier)
            if engines is not None:
                engines.append(engine)
            secrets = {'secretAccessKey': SECRET, **({'sessionToken': session} if session else {})}
            fields = {'endpoint': origin, 'region': region, 'accessKeyId': ACCESS}
            return Grant(
                label.control_id,
                label.account,
                name,
                origin,
                secrets,
                fields=fields,
                targets=targets,
                whole_list=whole_list,
            )

    client = httpx.AsyncClient(transport=StandInS3())
    app = raw_paths(create_http_app(identity=Identity(), types=_s3_types(), client=client))
    raw = {RAW_PATH_HEADER: path.split('?', 1)[0]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
        response = await engine.request(method, path, headers={**headers, **raw}, content=content)
    await client.aclose()
    return response, seen


#: Keys S3 takes that the proxy refused before R261, each sent as the SDK escapes it and
#: reaching S3 byte for byte, signed over exactly that path.
ODD_KEYS = [
    'a%2Fb.txt',
    'a%25b',
    'a%5Cb',
    'a\\b',
    'a/./b',
    'a/../b',
    './x',
    'a//b',
    '/leading',
    'a%20b+c',
    'caf%C3%A9',
    'a%7Eb',
    'a%2F..%2Fb',
    'trailing/.',
]


@pytest.mark.parametrize('key', ODD_KEYS)
def test_an_odd_key_reaches_s3_byte_for_byte_and_signed_over_that_path(signer, key):
    response, seen = asyncio.run(_relay('GET', f'/h/s3/my-bucket/{key}', headers=_engine_headers()))
    assert response.status_code == 200, response.text
    (sent,) = seen
    assert sent['matched'] and sent['url'] == f'{AWS}/my-bucket/{key}'


@pytest.mark.parametrize(
    'query', ['list-type=2&prefix=a%20b%2Bc+d', 'list-type=2&prefix=docs/&delimiter=%2F', 'list-type=2&prefix=%7E']
)
def test_a_listings_query_reaches_s3_byte_for_byte_and_signed_over_it(signer, query):
    # S3's canonical query decodes each parameter and encodes it again, from the bytes sent
    response, seen = asyncio.run(_relay('GET', f'/h/s3/my-bucket?{query}', headers=_engine_headers()))
    assert response.status_code == 200, response.text
    (sent,) = seen
    assert sent['matched'] and sent['url'] == f'{AWS}/my-bucket?{query}'


@pytest.mark.parametrize(
    'key, refusal',
    [
        ('../other/x', "climbs above its bucket with '..'"),
        ('a/../../other/x', "climbs above its bucket with '..'"),
        ('%2E%2E%2Fother', "climbs above its bucket with '..'"),
        ('..%5Cother', "climbs above its bucket with '..'"),
        ('%252E%252E/other', "climbs above its bucket with '..'"),
        ('a%00b', 'an escaped NUL (%00)'),
        ('a%2500b', 'an escaped NUL (%00)'),
        ('a%zzb', 'a "%" that starts no escape'),
    ],
)
def test_a_key_that_cannot_be_sent_safely_is_refused_naming_why(signer, key, refusal):
    response, seen = asyncio.run(_relay('GET', f'/h/s3/my-bucket/{key}', headers=_engine_headers()))
    assert (response.status_code, response.json()['error']) == (403, 'object_name_refused')
    assert refusal in response.json()['message'] and response.headers['x-rr-proxy'] == 'refused'
    assert seen == []


def test_a_refused_head_names_its_reason_in_a_header_since_its_answer_has_no_body(signer):
    # An SDK's stat is a HEAD: no body to read the proxy's JSON from, so the reason rides in a header too
    response, seen = asyncio.run(_relay('HEAD', '/h/s3/my-bucket/../other/x', headers=_engine_headers()))
    assert response.status_code == 403 and response.headers['x-rr-proxy'] == 'refused'
    assert response.headers['x-rr-proxy-error'].startswith(
        "object_name_refused: The object name climbs above its bucket with '..'"
    )
    assert seen == []


def _assert_clean(sent):
    """Nothing the engine signed with, and no secret, reached the provider."""
    for name, value in sent['headers']:
        assert ENGINE_TOKEN not in value and LABEL not in value and SECRET not in value, name


def test_the_s3_type_signs_with_the_connections_values(signer):
    signing = _s3_types().get('s3').signing
    assert signing.signer is signer
    assert [name for name, _ in signing.values] == sorted(S3_AUTH[0]['values'])


def test_a_get_is_signed_as_botocore_signs_it_and_the_engines_token_stays_behind(signer):
    response, seen = asyncio.run(_relay('GET', '/h/s3/my-bucket/docs/report.pdf', headers=_engine_headers()))
    assert response.status_code == 200
    (sent,) = seen
    assert sent['matched'] and sent['url'] == f'{AWS}/my-bucket/docs/report.pdf'
    _assert_clean(sent)
    assert _named(sent['headers'], 'x-amz-security-token') == []  # no session token: none at all
    assert _named(sent['headers'], 'x-amz-date') == [STAMP]


def test_the_session_token_lane_is_its_own_carrier_and_the_engine_header_lane_is_the_types(signer):
    # R396: a signing SDK (a node's own boto3) carries the engine's token as its session token and cannot name a
    # binding, so its carrier is the lane, served on its hold where it names none; the C++ signer sends x-rr-engine
    # and is carried by its type, which names its binding and is held to it
    carriers = []
    response, _ = asyncio.run(_relay('GET', '/h/s3/my-bucket/k', headers=_engine_headers(), carriers=carriers))
    assert response.status_code == 200
    headers = {**_engine_headers(token=None), ENGINE_HEADER: ENGINE_TOKEN}
    response, _ = asyncio.run(_relay('GET', '/h/s3/my-bucket/k', headers=headers, carriers=carriers))
    assert response.status_code == 200
    assert carriers == [SIGNING_CARRIER, 's3']


@pytest.mark.parametrize(
    ('sent', 'binding', 'hooked'),
    [
        pytest.param({'x-rr-binding': 'a' * 32}, 'a' * 32, True, id='bound'),
        pytest.param({'x-rr-binding': '-'}, '', True, id='explicit-none'),
        pytest.param({}, '', False, id='no-part'),
    ],
)
def test_the_session_token_lane_reads_the_binding_part_botocore_names_and_never_signs_or_forwards_it(
    signer, sent, binding, hooked
):
    # R401: botocore's before-send hook names the binding part after signing; the proxy reads it as any lane does,
    # drops it with the engine's signature (CREDENTIAL_SHAPED), and signs only host, x-amz-*, content-md5/-type
    engines = []
    response, seen = asyncio.run(
        _relay('GET', '/h/s3/my-bucket/k', headers={**_engine_headers(), **sent}, engines=engines)
    )
    assert response.status_code == 200
    ((engine,), (upstream,)) = (engines, seen)
    assert (engine.carrier, engine.binding, engine.hooked) == (SIGNING_CARRIER, binding, hooked)
    assert upstream['matched'] and _named(upstream['headers'], 'x-rr-binding') == []
    signed = _named(upstream['headers'], 'authorization')[0].split('SignedHeaders=')[1].split(',')[0]
    assert 'x-rr-binding' not in signed.split(';')


def test_a_put_streams_its_unhashed_body_with_its_length(signer):
    response, seen = asyncio.run(
        _relay(
            'PUT',
            '/h/s3/my-bucket/docs/a%20b%2B%E2%82%AC.json',
            headers={**_engine_headers(), 'content-type': 'application/json', 'x-amz-meta-owner': 'rod'},
            content=BODY,
        )
    )
    assert response.status_code == 200
    (sent,) = seen
    assert sent['matched'] and sent['body'] == BODY
    assert _named(sent['headers'], 'content-length') == [str(len(BODY))]
    assert _named(sent['headers'], 'transfer-encoding') == []
    _assert_clean(sent)


def test_a_listing_with_its_query_reaches_an_s3_compatible_store_on_its_own_port(signer):
    response, seen = asyncio.run(
        _relay(
            'GET',
            '/h/s3/my-bucket?list-type=2&prefix=docs%2F&continuation-token=1%2Bab%3D%3D',
            headers=_engine_headers(),
            origin=MINIO,
        )
    )
    assert response.status_code == 200
    (sent,) = seen
    assert (
        sent['matched']
        and sent['url'] == f'{MINIO}/my-bucket?list-type=2&prefix=docs%2F&continuation-token=1%2Bab%3D%3D'
    )
    assert _named(sent['headers'], 'host') == ['127.0.0.1:9000']
    _assert_clean(sent)


def test_a_connections_session_token_goes_upstream_in_place_of_the_engines(signer):
    response, seen = asyncio.run(
        _relay('GET', '/h/s3/my-bucket/k', headers=_engine_headers(payload=EMPTY_SHA256), session=SESSION)
    )
    assert response.status_code == 200
    (sent,) = seen
    assert sent['matched']
    assert _named(sent['headers'], 'x-amz-security-token') == [SESSION]
    _assert_clean(sent)


@pytest.mark.parametrize(
    'method, path',
    [
        # another bucket, and one whose name starts with the granted one's
        ('GET', '/h/s3/other-bucket/k'),
        ('GET', '/h/s3/my-bucket-2/k'),
        ('GET', '/h/s3/other-bucket?list-type=2'),
        # the account's bucket listing (ListBuckets) is no bucket's
        ('GET', '/h/s3/'),
        ('HEAD', '/h/s3/'),
        # a bucket's own settings, read or written, however the query spells them
        ('GET', '/h/s3/my-bucket?policy'),
        ('GET', '/h/s3/my-bucket?acl'),
        ('GET', '/h/s3/my-bucket?lifecycle'),
        ('GET', '/h/s3/my-bucket?Policy'),
        ('GET', '/h/s3/my-bucket?%70olicy'),
        ('GET', '/h/s3/my-bucket?list-type=2&policy'),
        ('GET', '/h/s3/my-bucket/?cors'),
        ('PUT', '/h/s3/my-bucket'),  # CreateBucket
        ('PUT', '/h/s3/my-bucket/'),
        ('PUT', '/h/s3/my-bucket?policy'),
        ('DELETE', '/h/s3/my-bucket'),  # DeleteBucket
        ('POST', '/h/s3/my-bucket'),  # a POST that deletes nothing
        ('POST', '/h/s3/my-bucket?delete&policy'),
        # an object's ACL (which can make it public), retention and legal hold, written
        ('PUT', '/h/s3/my-bucket/k?acl'),
        ('PUT', '/h/s3/my-bucket/k?ACL'),
        ('PUT', '/h/s3/my-bucket/dir/k?x-id=PutObjectRetention&retention'),
        ('PUT', '/h/s3/my-bucket/k?legal-hold'),
        # an escaped "/" in the bucket's own segment (in a key it is data, R261)
        ('GET', '/h/s3/my-bucket%2Fother/a'),
    ],
)
def test_a_request_outside_the_grant_is_refused_and_never_reaches_the_provider(signer, method, path):
    response, seen = asyncio.run(
        _relay(method, path, headers=_engine_headers(), content=b'<x/>' if method in ('PUT', 'POST') else None)
    )
    assert response.status_code == 403 and response.headers['x-rr-proxy'] == 'refused'
    if method != 'HEAD':  # a HEAD answer has no body
        assert response.json()['error'] in ('request_not_allowed', 'object_name_refused')
    assert seen == []


@pytest.mark.parametrize(
    'method, path, header, value',
    [
        # a copy from a bucket the grant does not hold, into one it does, whole or a part at a time
        ('PUT', '/h/s3/my-bucket/loot', 'x-amz-copy-source', '/other-bucket/payroll.csv'),
        ('PUT', '/h/s3/my-bucket/loot?partNumber=1&uploadId=x', 'x-amz-copy-source', '/other-bucket/payroll.csv'),
        ('PUT', '/h/s3/my-bucket/loot?partNumber=1&uploadId=x', 'x-amz-copy-source-range', 'bytes=0-9'),
        # an object written open to anyone, or locked
        ('PUT', '/h/s3/my-bucket/k', 'x-amz-acl', 'public-read'),
        ('PUT', '/h/s3/my-bucket/k', 'x-amz-grant-read', 'uri="http://acs.amazonaws.com/groups/global/AllUsers"'),
        ('PUT', '/h/s3/my-bucket/k', 'x-amz-object-lock-mode', 'COMPLIANCE'),
    ],
)
def test_a_copy_an_open_object_or_a_lock_is_refused_and_never_reaches_the_provider(signer, method, path, header, value):
    response, seen = asyncio.run(_relay(method, path, headers={**_engine_headers(), header: value}, content=b'<x/>'))
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert seen == []


def test_a_restore_is_refused_and_never_reaches_the_provider(signer):
    response, seen = asyncio.run(
        _relay('POST', '/h/s3/my-bucket/k?restore', headers=_engine_headers(), content=b'<x/>')
    )
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert seen == []


@pytest.mark.parametrize(
    'whole_list, sentence',
    [
        # a per-call node's grant is the connection's whole list: the connection is the one to add it
        (True, 'The s3 connection does not list "other"'),
        # a configured node's grant is its own targets: its connection may well list "other"
        (False, 'This node is not set to reach "other"'),
    ],
)
def test_a_bucket_outside_the_grant_is_worded_by_the_list_it_is_missing_from(signer, whole_list, sentence):
    response, seen = asyncio.run(
        _relay('GET', '/h/s3/other/k', headers=_engine_headers(), targets=('my-bucket',), whole_list=whole_list)
    )
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert sentence in response.json()['message'] and 'my-bucket' not in response.json()['message']
    assert seen == []


@pytest.mark.parametrize(
    'method, path',
    [
        # the bucket: listed (v2 and v1), located and checked
        ('GET', '/h/s3/my-bucket?list-type=2&prefix=a/&continuation-token=x'),
        ('GET', '/h/s3/my-bucket?list-type=2&prefix=a%2F&delimiter=%2F&fetch-owner=true&max-keys=1000'),
        ('GET', '/h/s3/my-bucket'),
        ('GET', '/h/s3/my-bucket/?prefix=a+b&marker=k'),
        ('GET', '/h/s3/my-bucket?location'),
        ('HEAD', '/h/s3/my-bucket'),
        # its objects deleted in a batch
        ('POST', '/h/s3/my-bucket?delete'),
        ('POST', '/h/s3/my-bucket?delete&x-id=DeleteObjects'),
        # an object, by any method: read, written, tagged, and uploaded in parts
        ('GET', '/h/s3/my-bucket/docs/k?x-id=GetObject'),
        ('HEAD', '/h/s3/my-bucket/docs/k'),
        ('PUT', '/h/s3/my-bucket/docs/k?x-id=PutObject'),
        ('GET', '/h/s3/my-bucket/docs/k?tagging'),
        ('DELETE', '/h/s3/my-bucket/docs/k?x-id=DeleteObject'),
        ('POST', '/h/s3/my-bucket/docs/k?uploads'),
        ('PUT', '/h/s3/my-bucket/docs/k?partNumber=1&uploadId=x'),
        ('POST', '/h/s3/my-bucket/docs/k?uploadId=x'),
        ('DELETE', '/h/s3/my-bucket/docs/k?uploadId=x'),
    ],
)
def test_the_buckets_listing_and_its_objects_are_reached_and_signed(signer, method, path):
    response, seen = asyncio.run(
        _relay(method, path, headers=_engine_headers(), content=b'<x/>' if method in ('PUT', 'POST') else None)
    )
    assert response.status_code == 200
    (sent,) = seen
    assert sent['matched']
    # the query went on as the engine sent it
    assert sent['url'] == AWS + path[len('/h/s3') :]
    _assert_clean(sent)


def test_the_tests_s3_type_is_the_shared_files(signer):
    # the shared types' file is JSON with whole-line comments ("//" also sits inside its URLs)
    shared = Path(__file__).resolve().parents[5] / 'nodes' / 'src' / 'nodes' / 'core' / 'services.credentials.json'
    if not shared.exists():
        pytest.skip('the shared credential types file is not beside these tests')
    lines = [line for line in shared.read_text(encoding='utf-8').splitlines() if not line.lstrip().startswith('//')]
    declared = json.loads('\n'.join(lines))['credentials']['s3']
    assert (declared['origin'], declared['auth'], declared['allow'], declared['deny']) == (
        '$endpoint',
        S3_AUTH,
        S3_ALLOW,
        S3_DENY,
    )
    # with the store's own TLS (O7): a CA, and the check's switch
    assert [name.split('.', 1)[1] for name in declared['properties']] == [
        *S3_FIELDS,
        'caCertificate',
        'verifyCertificate',
        'scopes',
    ]
    assert declared['tls'] == {'ca': '$caCertificate', 'verify': '$verifyCertificate'}


@pytest.mark.parametrize('token', [None, 'someone-else'])
def test_a_request_without_the_engines_token_is_refused(signer, token):
    response, seen = asyncio.run(_relay('GET', '/h/s3/my-bucket/k', headers=_engine_headers(token=token)))
    assert response.status_code == 401 and response.json()['error'] == 'unknown_engine'
    assert seen == []


def test_a_request_without_a_sigv4_authorization_carries_no_label(signer):
    headers = {k: v for k, v in _engine_headers().items() if k != 'authorization'}
    response, seen = asyncio.run(_relay('GET', '/h/s3/my-bucket/k', headers=headers))
    assert response.status_code == 401 and response.json()['error'] == 'no_credential'
    assert seen == []


def test_a_body_signed_in_chunks_is_refused_before_it_is_sent(signer):
    response, seen = asyncio.run(
        _relay(
            'PUT',
            '/h/s3/my-bucket/k',
            headers=_engine_headers(payload='STREAMING-AWS4-HMAC-SHA256-PAYLOAD'),
            content=b'5;chunk-signature=00\r\nhello\r\n0;chunk-signature=00\r\n\r\n',
        )
    )
    assert response.status_code == 400
    assert response.json()['error'] == 'unsigned_request'
    assert 'UNSIGNED-PAYLOAD' in response.json()['message']
    assert seen == []


# ==== The connection's endpoint ======================================================


@pytest.mark.parametrize(
    'origin',
    [
        'https://s3.us-east-1.amazonaws.com',
        'https://s3.amazonaws.com/',
        'https://s3-us-west-2.amazonaws.com',
        'https://s3.dualstack.eu-west-1.amazonaws.com',
        'https://s3-fips.us-east-1.amazonaws.com',
        'https://s3.cn-north-1.amazonaws.com.cn',
        # a fully qualified name's trailing dot names the same host
        'https://s3.us-east-1.amazonaws.com.',
        MINIO,
        # an interface endpoint (AWS PrivateLink): its "bucket." is a literal label, not a bucket
        'https://bucket.vpce-0123456789abcdef-abcd1234.s3.us-east-1.vpce.amazonaws.com',
        'https://bucket.vpce-01ab-cd23.s3.eu-west-2.vpce.amazonaws.com',
        'https://bucket.vpce-01ab-cd23.s3.cn-north-1.vpce.amazonaws.com.cn',
        # another store behind a reverse proxy at a path (O5): plain segments
        MINIO + '/s3',
        MINIO + '/s3/',
        MINIO + '/a.b/c_d~e-f',
    ],
)
def test_a_service_endpoint_is_an_origin_the_signer_takes(origin):
    AwsSigV4().check_origin(origin, {})


@pytest.mark.parametrize(
    'origin',
    [
        # a bucket's own host: AWS reads the bucket from it, the rules from the path
        'https://bucket-b.s3.us-east-1.amazonaws.com',
        'https://bucket-b.s3.amazonaws.com',
        'https://s3-data.s3.us-east-1.amazonaws.com',
        'https://b.s3-us-west-2.amazonaws.com',
        'https://b.s3.dualstack.us-east-1.amazonaws.com',
        # the same with a trailing dot, which must not pass as another store's host
        'https://bucket-b.s3.us-east-1.amazonaws.com.',
        # an access point's or S3 Control's interface endpoint, and a real bucket on one
        'https://accesspoint.vpce-01ab-cd23.s3.us-east-1.vpce.amazonaws.com',
        'https://control.vpce-01ab-cd23.s3.us-east-1.vpce.amazonaws.com',
        'https://my-bucket.bucket.vpce-01ab-cd23.s3.us-east-1.vpce.amazonaws.com',
        # an interface endpoint with a path
        'https://bucket.vpce-01ab-cd23.s3.us-east-1.vpce.amazonaws.com/other',
        # a path in front of every request's bucket, on AWS's own domains
        'https://s3.us-east-1.amazonaws.com/other-bucket',
        'https://s3.amazonaws.com/s3',
        # another store's path that is not plain segments
        MINIO + '/s3/../other',
        MINIO + '/./s3',
        MINIO + '/s3%2Fother',
        MINIO + '/s3//x',
        MINIO + '/a b',
    ],
)
def test_a_bucket_host_or_an_endpoint_with_a_path_is_refused(origin):
    with pytest.raises(SigningError):
        AwsSigV4().check_origin(origin, {})


def test_an_interface_endpoint_is_signed_for_the_region_its_host_names(signer):
    # AWS checks the scope against the endpoint's region: a connection saying us-east-1 signs for eu-west-2 here
    vpce = 'https://bucket.vpce-01ab-cd23.s3.eu-west-2.vpce.amazonaws.com'
    seen = []

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            # The Authorization sent, and the one botocore writes for eu-west-2 at the same instant:
            # the scope alone would pass with a signing key derived for us-east-1
            target = request.extensions.get('target', request.url.raw_path).decode('ascii')
            url = f'{request.url.scheme}://{request.url.netloc.decode("ascii")}{target}'
            expected = _botocore(
                request.method,
                url,
                list(request.headers.multi_items()),
                request.headers.get('x-amz-content-sha256'),
                region='eu-west-2',
            )
            seen.append((request.headers['authorization'], expected))
            return httpx.Response(200, stream=httpx.ByteStream(b'<ok/>'))

    async def go():
        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e9')

            async def grant(self, engine, label, name):
                fields = {'endpoint': vpce, 'region': 'us-east-1', 'accessKeyId': ACCESS}
                return Grant(
                    label.control_id,
                    label.account,
                    name,
                    vpce,
                    {'secretAccessKey': SECRET},
                    fields=fields,
                    targets=('my-bucket',),
                )

        async with httpx.AsyncClient(transport=Recording()) as client:
            app = create_http_app(identity=Identity(), types=_s3_types(), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.get('/h/s3/my-bucket/k', headers=_engine_headers())

    response = asyncio.run(go())
    assert response.status_code == 200
    ((authorization, expected),) = seen
    assert '/eu-west-2/s3/aws4_request' in authorization and 'us-east-1' not in authorization
    assert authorization == expected


def test_a_store_behind_a_reverse_proxy_gets_its_prefix_signed_before_the_bucket(signer):
    # O5: MinIO or Ceph at https://host/s3: the prefix is the connection's, the bucket after it the rules'
    response, seen = asyncio.run(
        _relay('GET', '/h/s3/my-bucket/docs/a%2Fb.csv', headers=_engine_headers(), origin=MINIO + '/s3')
    )
    assert response.status_code == 200, response.text
    (sent,) = seen
    assert sent['matched'] and sent['url'] == f'{MINIO}/s3/my-bucket/docs/a%2Fb.csv'


@pytest.mark.parametrize('origin', ['https://bucket-b.s3.us-east-1.amazonaws.com', AWS + '/other-bucket'])
def test_a_connection_whose_endpoint_is_no_service_root_never_reaches_the_provider(signer, origin):
    # Granted my-bucket: the request names it, the endpoint would send it to bucket-b
    response, seen = asyncio.run(_relay('GET', '/h/s3/my-bucket/report.csv', headers=_engine_headers(), origin=origin))
    assert response.status_code == 403 and response.json()['error'] == 'unsupported_credential'
    assert seen == []
