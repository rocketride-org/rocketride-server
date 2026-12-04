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
An account's listing of its buckets or containers, filtered to a connection's patterns (O8, O10).

The old storage nodes listed every bucket of an account and scanned from its
root. A connection holding a pattern (``*`` for every bucket) lets S3's
ListBuckets and Azure's ListContainers through, each answer filtered to the
names its patterns name; one naming each bucket keeps them refused.
"""

import asyncio
import threading
import xml.etree.ElementTree as ElementTree

import httpx
import pytest

from ai.egress import http_relay as http_relay_module
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label
from ai.egress.listing import LISTINGS, MAX_DEPTH, MAX_LISTING, ListingError, filter_listing
from ai.egress.rules import query_pairs, scopes_admit

from .types_fixture import fixture_schemas, types_of

S3_NS = 'http://s3.amazonaws.com/doc/2006-03-01/'
S3 = LISTINGS['s3-list-buckets']
AZURE = LISTINGS['azure-list-containers']

#: ListBuckets as S3 answers it: three buckets and a continuation token.
S3_ANSWER = f"""<?xml version="1.0" encoding="UTF-8"?>
<ListAllMyBucketsResult xmlns="{S3_NS}">
<Owner><ID>owner-1</ID><DisplayName>me</DisplayName></Owner>
<Buckets>
<Bucket><Name>logs-2026</Name><CreationDate>2026-01-01T00:00:00.000Z</CreationDate></Bucket>
<Bucket><Name>payroll</Name><CreationDate>2026-01-02T00:00:00.000Z</CreationDate></Bucket>
<Bucket><Name>logs-2025</Name><CreationDate>2025-01-01T00:00:00.000Z</CreationDate></Bucket>
</Buckets>
<ContinuationToken>next-page</ContinuationToken>
<Prefix></Prefix>
</ListAllMyBucketsResult>""".encode()

#: ListContainers as Azure answers it: no namespace, an attribute on the root, a next marker.
AZURE_ANSWER = b"""\xef\xbb\xbf<?xml version="1.0" encoding="utf-8"?>
<EnumerationResults ServiceEndpoint="https://acct.blob.core.windows.net/">
<MaxResults>3</MaxResults>
<Containers>
<Container><Name>$web</Name><Properties><Etag>"0x1"</Etag></Properties></Container>
<Container><Name>photos</Name><Properties><Etag>"0x2"</Etag></Properties></Container>
<Container><Name>secrets</Name><Properties><Etag>"0x3"</Etag></Properties></Container>
</Containers>
<NextMarker>/acct/secrets</NextMarker>
</EnumerationResults>"""


def _names(body):
    """The entry names an answer holds, in order."""
    root = ElementTree.fromstring(body)
    return [element.text for element in root.iter() if element.tag.rsplit('}', 1)[-1] == 'Name']


def _admits(*targets):
    return lambda name: scopes_admit(targets, name, patterns=True)


# ==== Which requests are the listing ==================================================


@pytest.mark.parametrize(
    'listing, method, path, query, matches',
    [
        (S3, 'GET', '/', '', True),
        (S3, 'GET', '/', 'prefix=logs&max-buckets=10&continuation-token=x&bucket-region=us-east-1', True),
        (S3, 'GET', '/', 'x-id=ListBuckets', True),
        # another operation, another parameter, a parameter twice, another method or path: no listing
        (S3, 'GET', '/', 'x-id=ListObjects', False),
        (S3, 'GET', '/', 'acl', False),
        (S3, 'GET', '/', 'prefix=a&prefix=b', False),
        (S3, 'HEAD', '/', '', False),
        (S3, 'PUT', '/', '', False),
        (S3, 'GET', '/logs', '', False),
        (AZURE, 'GET', '/', 'comp=list', True),
        (AZURE, 'GET', '/', 'comp=list&prefix=p&marker=m&maxresults=5&include=metadata&timeout=30', True),
        # the account's other operations at its root: properties, stats, a user delegation key
        (AZURE, 'GET', '/', '', False),
        (AZURE, 'GET', '/', 'restype=service&comp=properties', False),
        (AZURE, 'GET', '/', 'comp=stats', False),
        (AZURE, 'POST', '/', 'comp=list', False),
    ],
)
def test_the_listing_is_its_own_request_and_no_other(listing, method, path, query, matches):
    assert listing.matches(method, path, query_pairs(query)) is matches


# ==== The answer, filtered ============================================================


def test_s3s_listing_keeps_the_buckets_a_pattern_names_its_marker_and_its_namespace():
    body = filter_listing(S3, S3_ANSWER, _admits('logs-*'))
    root = ElementTree.fromstring(body)
    assert root.tag == f'{{{S3_NS}}}ListAllMyBucketsResult'
    assert [b.findtext(f'{{{S3_NS}}}Name') for b in root.iter(f'{{{S3_NS}}}Bucket')] == ['logs-2026', 'logs-2025']
    assert root.findtext(f'{{{S3_NS}}}ContinuationToken') == 'next-page'
    assert root.findtext(f'{{{S3_NS}}}Owner/{{{S3_NS}}}ID') == 'owner-1'
    # the default namespace kept: no prefix a reader would not expect
    assert b'ns0:' not in body and f'xmlns="{S3_NS}"'.encode() in body and b'payroll' not in body


def test_azures_listing_keeps_the_containers_a_pattern_names_and_its_next_marker():
    body = filter_listing(AZURE, AZURE_ANSWER, _admits('$*', 'photos'))
    root = ElementTree.fromstring(body)
    assert [c.findtext('Name') for c in root.iter('Container')] == ['$web', 'photos']
    assert root.get('ServiceEndpoint') == 'https://acct.blob.core.windows.net/'
    assert root.findtext('NextMarker') == '/acct/secrets' and b'secrets</Name>' not in body


def test_a_page_that_filters_to_nothing_still_leads_to_the_next():
    body = filter_listing(AZURE, AZURE_ANSWER, _admits('archive-*'))
    root = ElementTree.fromstring(body)
    assert list(root.iter('Container')) == [] and root.findtext('NextMarker') == '/acct/secrets'


def _nested(levels):
    """S3's answer with an element nested in its Owner so the deepest is that many levels down, the root at 1."""
    inner = levels - 2
    return S3_ANSWER.replace(b'<DisplayName>me</DisplayName>', b'<a>' * inner + b'</a>' * inner)


def test_an_answer_nested_past_the_bound_is_refused_and_one_at_it_is_read():
    # Written back, a deep tree would run ElementTree's recursive writer into a RecursionError (a 500)
    with pytest.raises(ListingError, match='nests deeper than a listing does'):
        filter_listing(S3, _nested(5000), _admits('*'))
    with pytest.raises(ListingError, match='nests deeper than a listing does'):
        filter_listing(S3, _nested(MAX_DEPTH + 1), _admits('*'))
    assert _names(filter_listing(S3, _nested(MAX_DEPTH), _admits('*'))) == ['logs-2026', 'payroll', 'logs-2025']


def test_star_keeps_every_entry():
    body = filter_listing(S3, S3_ANSWER, _admits('*'))
    root = ElementTree.fromstring(body)
    assert len(list(root.iter(f'{{{S3_NS}}}Bucket'))) == 3


def test_an_entry_with_no_name_or_two_is_dropped():
    answer = S3_ANSWER.replace(
        b'<Bucket><Name>payroll</Name>', b'<Bucket><Name>logs-x</Name><Name>payroll</Name>'
    ).replace(b'<Bucket><Name>logs-2025</Name>', b'<Bucket><Size>1</Size>')
    body = filter_listing(S3, answer, _admits('*'))
    root = ElementTree.fromstring(body)
    assert [b.findtext(f'{{{S3_NS}}}Name') for b in root.iter(f'{{{S3_NS}}}Bucket')] == ['logs-2026']


@pytest.mark.parametrize(
    'answer, reason',
    [
        (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><ListAllMyBucketsResult/>', 'DOCTYPE or an ENTITY'),
        (b'<!doctype ListAllMyBucketsResult><ListAllMyBucketsResult/>', 'DOCTYPE or an ENTITY'),
        (b'<ListAllMyBucketsResult><!ENTITY a "b"></ListAllMyBucketsResult>', 'DOCTYPE or an ENTITY'),
        (b'not xml', 'not XML the proxy reads'),
        (b'<Error><Code>AccessDenied</Code></Error>', 'not the listing asked for'),
        (b'<ListAllMyBucketsResult><Buckets/><Buckets/></ListAllMyBucketsResult>', 'not the listing asked for'),
        (b'<ListAllMyBucketsResult>' + b' ' * MAX_LISTING + b'</ListAllMyBucketsResult>', 'larger than'),
    ],
    ids=['doctype', 'doctype lower', 'entity', 'not xml', 'another root', 'two holders', 'too large'],
)
def test_an_answer_the_proxy_cannot_filter_safely_is_refused_naming_why(answer, reason):
    with pytest.raises(ListingError, match=reason):
        filter_listing(S3, answer, _admits('*'))


def test_a_declaration_in_utf16_is_refused_though_no_byte_spells_it():
    # A byte-order mark and a NUL beside each character: the byte check sees no "<!doctype", and
    # ElementTree would expand the entity; the parser's own scan sees the declaration decoded
    answer = (
        '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY a "aaaa">]>'
        '<ListAllMyBucketsResult>&a;</ListAllMyBucketsResult>'
    ).encode('utf-16')
    assert answer[:2] in (b'\xff\xfe', b'\xfe\xff') and b'<!doctype' not in answer.lower()
    with pytest.raises(ListingError, match='DOCTYPE or an ENTITY'):
        filter_listing(S3, answer, _admits('*'))


# ==== Through the relay ===============================================================

ENGINE = 'engine-token-listing'
CONTROL = '0123456789abcdef0123456789abcdef'
ORIGIN = 'https://s3.us-east-1.amazonaws.com'


def _s3_schema():
    # The shipped s3, its listing named (as the shipped file names it)
    return {**fixture_schemas()['s3'], 'scopePatterns': True, 'scopeListing': 's3-list-buckets'}


def _engine_headers():
    """What the engine's AWS SDK sends: the label as its access key id, its token as its session token."""
    label = str(Label(CONTROL, 'objstore_1'))
    return {
        'authorization': (
            f'AWS4-HMAC-SHA256 Credential={label}/20261202/us-east-1/s3/aws4_request, '
            f'SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-amz-security-token, Signature={"0" * 64}'
        ),
        'x-amz-date': '20261202T000000Z',
        'x-amz-security-token': ENGINE,
        'x-amz-content-sha256': 'UNSIGNED-PAYLOAD',
        'accept-encoding': 'gzip',
    }


def _answer(status, body, **headers):
    """A stand-in S3's answer, streamed as a real transport's is (the relay reads it raw)."""
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


def _listed(targets, *, whole_list=False, answer=None, path='/h/s3/'):
    """One request through the relay to a stand-in S3; the engine's response and what S3 was sent."""
    seen = []

    def store(request):
        seen.append(request)
        if answer is not None:
            return answer
        return _answer(200, S3_ANSWER, **{'content-type': 'application/xml'})

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e-listing')

        async def grant(self, engine, label, name):
            fields = {'endpoint': ORIGIN, 'region': 'us-east-1', 'accessKeyId': 'AKIAEXAMPLE'}
            return Grant(
                label.control_id,
                label.account,
                name,
                ORIGIN,
                {'secretAccessKey': 'secret'},
                fields=fields,
                targets=targets,
                whole_list=whole_list,
            )

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(store)) as client:
            app = create_http_app(identity=Identity(), types=types_of(s3=_s3_schema()), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.get(path, headers=_engine_headers())

    return asyncio.run(go()), seen


def test_a_connection_holding_a_pattern_lists_the_buckets_it_names_and_no_other():
    response, seen = _listed(('logs-*',), whole_list=True)
    assert response.status_code == 200
    assert _names(response.content) == ['logs-2026', 'logs-2025']
    assert int(response.headers['content-length']) == len(response.content)
    # asked for unencoded, so it can be read whole
    (sent,) = seen
    assert sent.headers['accept-encoding'] == 'identity' and sent.url.raw_path == b'/'


def test_a_connection_naming_each_bucket_is_refused_the_listing_naming_why():
    response, seen = _listed(('logs-2026', 'payroll'), whole_list=True)
    assert response.status_code == 403 and seen == []
    message = response.json()['message']
    assert 'The s3 connection names each bucket it reaches' in message and 'payroll' not in message
    # a configured node's own list: worded as the node's
    response, _ = _listed(('logs-2026',))
    assert 'This node names each s3 bucket it reaches' in response.json()['message']


def test_an_encoded_or_unreadable_answer_is_never_relayed():
    encoded = _answer(200, b'\x1f\x8b junk', **{'content-encoding': 'gzip'})
    response, _ = _listed(('*',), whole_list=True, answer=encoded)
    assert (response.status_code, response.json()['error']) == (502, 'listing_unreadable')
    unsafe = _answer(200, b'<!DOCTYPE x><ListAllMyBucketsResult/>')
    response, _ = _listed(('*',), whole_list=True, answer=unsafe)
    assert (response.status_code, response.json()['error']) == (502, 'listing_unreadable')
    assert 'declares a DOCTYPE or an ENTITY' in response.json()['message']


def test_a_listing_is_filtered_on_the_worker_pool_never_the_proxys_loop(monkeypatch):
    # Up to MAX_LISTING of XML parsed and written again: on the loop, every other request would wait
    threads = []

    def recording(*args):
        threads.append(threading.get_ident())
        return filter_listing(*args)

    monkeypatch.setattr(http_relay_module, 'filter_listing', recording)
    response, _ = _listed(('logs-*',), whole_list=True)
    assert response.status_code == 200 and _names(response.content) == ['logs-2026', 'logs-2025']
    # asyncio.run ran the loop on this thread: the filter ran on another
    assert len(threads) == 1 and threads[0] != threading.get_ident()


@pytest.mark.parametrize('status', [201, 203, 206])
def test_a_listing_answered_with_another_2xx_is_never_relayed_unfiltered(status):
    # A 206 is part of a listing, none to filter whole: refused, never relayed as it came
    response, _ = _listed(('logs-*',), whole_list=True, answer=_answer(status, S3_ANSWER))
    assert (response.status_code, response.json()['error']) == (502, 'listing_unreadable')
    assert f'the answer is a {status}, not the whole listing' in response.json()['message']
    assert b'payroll' not in response.content


def test_a_listing_nested_too_deep_is_refused_through_the_relay():
    response, _ = _listed(('*',), whole_list=True, answer=_answer(200, _nested(5000)))
    assert (response.status_code, response.json()['error']) == (502, 'listing_unreadable')
    assert 'nests deeper than a listing does' in response.json()['message']


def test_an_error_answer_is_relayed_as_it_is():
    denied = _answer(403, b'<Error><Code>AccessDenied</Code></Error>')
    response, _ = _listed(('*',), whole_list=True, answer=denied)
    assert response.status_code == 403 and b'AccessDenied' in response.content


def test_a_bucket_named_by_its_pattern_is_still_judged_by_the_rules():
    # the listing is the root only: a bucket's own requests go through the type's rules as before
    response, seen = _listed(('logs-*',), whole_list=True, path='/h/s3/logs-2026/key')
    assert response.status_code == 200 and seen[0].url.raw_path == b'/logs-2026/key'
    response, seen = _listed(('logs-*',), whole_list=True, path='/h/s3/payroll/key')
    assert response.status_code == 403 and seen == []
