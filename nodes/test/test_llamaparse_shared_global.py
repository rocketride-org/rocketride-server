# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""llamaparse on ONE IGlobal shared by several callers.

The engine gives every caller whose resolved configuration is identical the
same IGlobal, possibly across organizations, and with it the same cached
LlamaParse clients. These tests bind two callers (two instances, each with its
own caller) to one IGlobal and check that a request's own adjustments (the
longer timeouts of a large file, the page limit an empty result's retry drops)
apply to that request alone, that a caller's parse settings never reach another
caller's client, and that nothing of a caller is left on the IGlobal. The
LlamaParse SDK is a stand-in; no request leaves the process.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest

from rocketlib.testing.credentials import StandInServer

from .framework.controls import control_config

#: The component id ``control_config`` gives the node.
NODE_ID = 'node_1'


# ==== Stand-ins ==================================================================


class _FakeLlamaParse:
    """Stands in for llama_parse.LlamaParse: the attributes a request may adjust, and a record of every load."""

    #: Every ``load_data`` call, in order: the client it ran on and the values it ran with.
    loads: list = []

    #: Results the next loads return, first in first out; a load past them returns one parsed document.
    results: list = []

    def __init__(self, **kwargs):
        """Keep the constructor arguments and the SDK's defaults for the adjustable attributes."""
        # The arguments the IGlobal built it with, and the three values a request may need changed
        self.kwargs = kwargs
        self.job_timeout_in_seconds = 120
        self.max_timeout = 300
        self.max_pages = 5

    def load_data(self, file_data, extra_info=None):
        """Record the values this load ran with, then return the next scripted result."""
        # Step 1: what the request's client looked like when it parsed
        type(self).loads.append(
            {
                'client': self,
                'job_timeout_in_seconds': self.job_timeout_in_seconds,
                'max_timeout': self.max_timeout,
                'max_pages': self.max_pages,
                'file_name': (extra_info or {}).get('file_name'),
            }
        )

        # Step 2: a scripted result, or one document naming the file it came from
        if type(self).results:
            return type(self).results.pop(0)
        return [SimpleNamespace(text=f'{extra_info["file_name"]} parsed', metadata={})]


class _TextLane:
    """The instance's output lanes: records what the node writes on text."""

    def __init__(self):
        """Start with nothing written."""
        self.text = []

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        """Only the text lane is listened to."""
        return lane == 'text'

    def writeText(self, text):  # noqa: N802 (engine method name)
        """Record one text written downstream."""
        self.text.append(text)


def _stub_module(name, **attributes):
    """A stand-in module carrying the given attributes."""
    # An empty module of that name, given each attribute the node imports from it
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def shared_global(monkeypatch):
    """One llamaparse IGlobal over the engine-resolved config, begun once, over a stand-in SDK and install."""
    # Step 1: the install and the SDK are stand-ins, and the node is imported fresh over them
    monkeypatch.setitem(sys.modules, 'depends', _stub_module('depends', depends=lambda *args, **kwargs: None))
    monkeypatch.setitem(sys.modules, 'llama_parse', _stub_module('llama_parse', LlamaParse=_FakeLlamaParse))
    for name in ('nodes.llamaparse.IGlobal', 'nodes.llamaparse.parser'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    _FakeLlamaParse.loads = []
    _FakeLlamaParse.results = []

    # Step 2: the IGlobal every caller of this configuration is bound to, on the node's connection's key. The
    # parser is imported first: it loads the engine's metrics, which must not first load inside beginGlobal
    importlib.import_module('nodes.llamaparse.parser')
    iglobal_class = importlib.import_module('nodes.llamaparse.IGlobal').IGlobal
    monkeypatch.setattr(
        iglobal_class,
        'server',
        StandInServer({'llamaparse': {'apikey': 'llx-test-key'}}),
    )
    glb = iglobal_class()
    glb._config_restricted = control_config('llamaparse')
    glb.beginGlobal()
    yield glb
    glb.endGlobal()


def _caller(glb, user, org, params=None):
    """
    One caller's instance on the shared ``glb``, bound as the engine binds it.

    Args:
        glb: The shared IGlobal.
        user: The caller's user id.
        org: The caller's organization id.
        params: The call's params of this node.

    Returns:
        The instance, its caller frozen and its text lane recorded.
    """
    # The caller envelope the server stamps: who is calling and this call's params of the node
    instance = importlib.import_module('nodes.llamaparse.IInstance').IInstance()
    instance.IGlobal = glb
    instance._caller = {'userId': user, 'orgId': org, 'params': {NODE_ID: dict(params or {})}}
    instance.instance = _TextLane()
    return instance


def _parse(instance, name, data):
    """Run one document through the instance (open, its bytes, close); return what it wrote on text."""
    # The object carries the file name the parse is labelled with; a failure would land in codes
    codes = []
    instance.open(SimpleNamespace(fileName=name, size=len(data), objectFailed=False, completionCode=codes.append))
    instance._document_data = data
    instance.close()
    assert codes == []
    return instance.instance.text


# ==== Per-request adjustments ====================================================


def test_a_large_files_longer_timeouts_stay_with_its_request(shared_global):
    """A file over 50 MiB parses with raised timeouts on a copy; the next caller gets the configured ones."""
    # Step 1: two callers in different organizations, one IGlobal, the same parse settings: one cached client
    alice = _caller(shared_global, 'user-a', 'org-a')
    bob = _caller(shared_global, 'user-b', 'org-b')
    assert alice._parser() is bob._parser()
    cached = alice._parser()._llama_parse

    # Step 2: alice parses a large file, then bob a small one
    parser_module = importlib.import_module('nodes.llamaparse.parser')
    large = bytes((parser_module.LARGE_FILE_MB + 1) * 1024 * 1024)
    assert _parse(alice, 'big.pdf', large) == ['big.pdf parsed']
    assert _parse(bob, 'small.pdf', b'%PDF-1.7') == ['small.pdf parsed']

    # Step 3: alice's load ran on a copy with timeouts of at least 600 s; bob's on a copy as configured
    # (every request's copy carries its own HTTP client on the connection)
    first, second = _FakeLlamaParse.loads
    assert first['client'] is not cached and second['client'] is not cached
    assert (first['job_timeout_in_seconds'], first['max_timeout']) == (600, 600)
    assert (second['job_timeout_in_seconds'], second['max_timeout']) == (120, 300)

    # Step 4: the cached client still carries the configured values
    assert (cached.job_timeout_in_seconds, cached.max_timeout, cached.max_pages) == (120, 300, 5)


def test_with_the_sdks_own_default_a_large_file_parses_and_every_job_is_told_the_nodes_wait(shared_global):
    """
    No job timeout set by the pipeline: the SDK's own default, None, neither fails a large file nor leaves a job open.

    llama-cloud-services 0.6.94 defaults ``job_timeout_in_seconds`` to None (parse/base.py). A file over
    LARGE_FILE_MB once failed before its upload (``max(600, None)``); now it parses with 600 s, and a small file's
    job is told the node's own wait, since LlamaParse has no call that cancels a job.
    """
    alice = _caller(shared_global, 'user-a', 'org-a')
    cached = alice._parser()._llama_parse
    cached.job_timeout_in_seconds = None  # the SDK's real default when a pipeline sets none

    parser_module = importlib.import_module('nodes.llamaparse.parser')
    large = bytes((parser_module.LARGE_FILE_MB + 1) * 1024 * 1024)
    assert _parse(alice, 'big.pdf', large) == ['big.pdf parsed']
    # One instance parses both, and its text lane keeps everything the instance wrote
    assert _parse(alice, 'small.pdf', b'%PDF-1.7') == ['big.pdf parsed', 'small.pdf parsed']

    first, second = _FakeLlamaParse.loads
    assert first['job_timeout_in_seconds'] == parser_module.LARGE_FILE_TIMEOUT_SECONDS
    assert second['job_timeout_in_seconds'] == parser_module.parse_wait_seconds(0.001)
    # The cached client keeps the pipeline's (absent) setting
    assert cached.job_timeout_in_seconds is None


def test_an_empty_results_retry_keeps_the_page_limit_for_the_next_request(shared_global):
    """An empty result is retried without the page limit on a copy; the next caller still has the limit."""
    # Step 1: two callers on one IGlobal; alice's first load comes back empty, her retry finds a document
    alice = _caller(shared_global, 'user-a', 'org-a')
    bob = _caller(shared_global, 'user-b', 'org-b')
    cached = alice._parser()._llama_parse
    _FakeLlamaParse.results = [[], [SimpleNamespace(text='found on retry', metadata={})]]

    # Step 2: alice's document parses through the retry; bob's parses normally afterwards
    assert _parse(alice, 'scan.pdf', b'%PDF-1.7') == ['found on retry']
    assert _parse(bob, 'other.pdf', b'%PDF-1.7') == ['other.pdf parsed']

    # Step 3: only alice's retry ran without the limit; every load ran on a request's copy, bob's with the limit
    limits = [(load['client'] is cached, load['max_pages']) for load in _FakeLlamaParse.loads]
    assert limits == [(False, 5), (False, None), (False, 5)]
    assert cached.max_pages == 5


def test_a_timed_out_worker_keeps_its_error_in_the_parse_result(shared_global, monkeypatch):
    """The isolated call's own empty result after a timeout is the parse's result, its error kept."""
    # Step 1: the worker timed out, so the isolation answers its own empty result with the error
    parser = _caller(shared_global, 'user-a', 'org-a')._parser()
    error = {'error': 'Processing timeout after 300 seconds for 0.0MB file'}
    timed_out = {
        'text': '',
        'structured_data': [],
        'page_count': 0,
        'project_id': None,
        'file_id': None,
        'parsing_metadata': error,
    }
    monkeypatch.setattr(parser, '_safe_load_data', lambda *args: timed_out)

    # Step 2: the parse returns that result, the error in its metadata, and empty text
    result = parser.parse(b'%PDF-1.7', 'slow.pdf')
    assert result['parsing_metadata'] == error and result['text'] == ''


# ==== What the shared IGlobal keeps ==============================================


def test_two_callers_on_one_global_leave_nothing_of_theirs_on_it(shared_global):
    """Callers with their own parse settings get their own clients, and the IGlobal keeps none of their identity."""
    # Step 1: two callers in different organizations on one IGlobal, alice with instructions of her own
    alice = _caller(shared_global, 'user-a', 'org-a', {'system_prompt_append': 'alice instructions'})
    bob = _caller(shared_global, 'user-b', 'org-b')

    # Step 2: each parses a document and gets back only their own
    assert _parse(alice, 'alice.pdf', b'%PDF-1.7') == ['alice.pdf parsed']
    assert _parse(bob, 'bob.pdf', b'%PDF-1.7') == ['bob.pdf parsed']

    # Step 3: two clients, both built with the configuration's key; only alice's carries her instructions
    alice_client, bob_client = alice._parser()._llama_parse, bob._parser()._llama_parse
    assert alice_client is not bob_client
    assert alice_client.kwargs['system_prompt_append'] == 'alice instructions'
    assert 'system_prompt_append' not in bob_client.kwargs
    assert alice_client.kwargs['api_key'] == bob_client.kwargs['api_key'] == 'llx-test-key'

    # Step 4: the IGlobal holds its configuration, connection, locks, client cache and process API, and no
    # caller's identity
    assert set(vars(shared_global)) == {
        '_config_restricted',
        '_apikey',
        '_base_url',
        '_ca_pem',
        '_parserLock',
        '_cacheLock',
        '_parsers',
        '_rr_process_api',
    }
    kept = repr(list(shared_global._parsers))
    for private in ('user-a', 'org-a', 'user-b', 'org-b'):
        assert private not in kept

    # Step 5: neither cached client was changed by the requests that used it
    for client in (alice_client, bob_client):
        assert (client.job_timeout_in_seconds, client.max_timeout, client.max_pages) == (120, 300, 5)


def test_request_client_copies_only_when_a_request_changes_something(shared_global):
    """``request_client`` hands back the cached client untouched, or a copy with only the request's values."""
    # Step 1: a cached client
    parser_module = importlib.import_module('nodes.llamaparse.parser')
    cached = _FakeLlamaParse(api_key='shared-config-key')

    # Step 2: nothing to change: the cached client itself
    assert parser_module.request_client(cached, {}) is cached

    # Step 3: something to change: a copy carries it and the cached client keeps its own value
    copied = parser_module.request_client(cached, parser_module.large_file_timeouts(cached))
    assert copied is not cached
    assert (copied.job_timeout_in_seconds, copied.max_timeout) == (600, 600)
    assert (cached.job_timeout_in_seconds, cached.max_timeout) == (120, 300)


def test_request_client_copies_a_pydantic_client_through_its_own_model_copy(shared_global):
    """LlamaParse is a pydantic model: the request's copy changes its own fields and never the cached client's."""
    # Step 1: a client shaped as the SDK's is: a pydantic model with the adjustable fields
    from typing import Optional

    from pydantic import BaseModel

    class _PydanticClient(BaseModel):
        """The LlamaParse fields a request may adjust, with the SDK's defaults."""

        job_timeout_in_seconds: int = 120
        max_timeout: int = 300
        max_pages: Optional[int] = 5

    parser_module = importlib.import_module('nodes.llamaparse.parser')
    cached = _PydanticClient()

    # Step 2: a large file's timeouts and a retry's lifted page limit, each on the request's copy
    large = parser_module.request_client(cached, parser_module.large_file_timeouts(cached))
    retry = parser_module.request_client(large, {'max_pages': None})

    # Step 3: each copy carries its request's values; the cached client keeps every configured one
    assert (large.job_timeout_in_seconds, large.max_timeout, large.max_pages) == (600, 600, 5)
    assert (retry.job_timeout_in_seconds, retry.max_timeout, retry.max_pages) == (600, 600, None)
    assert (cached.job_timeout_in_seconds, cached.max_timeout, cached.max_pages) == (120, 300, 5)


# ==== The keys an advanced block carries for LlamaParse ===========================

#: An advanced block carrying a model provider's key and a proxy with a password, as a caller may send it.
_SECRET_BLOCK = '{"vendor_multimodal_api_key": "sk-vendor-secret", "http_proxy": "http://u:proxy-secret@proxy.example"}'


def test_a_key_in_the_advanced_block_reaches_the_client_and_never_the_cache_keys(shared_global):
    """The key is LlamaParse's to use, so the client gets it; the IGlobal's cache keys hold only digests."""
    # Step 1: a caller whose advanced block carries the keys LlamaParse takes for the job
    caller = _caller(
        shared_global, 'user-a', 'org-a', {'configMode': 'advanced', 'advanced.advanced_config': _SECRET_BLOCK}
    )
    client = caller._parser()._llama_parse

    # Step 2: the client was built with them
    assert client.kwargs['vendor_multimodal_api_key'] == 'sk-vendor-secret'
    assert client.kwargs['http_proxy'] == 'http://u:proxy-secret@proxy.example'

    # Step 3: what the IGlobal keeps of the configuration quotes neither
    kept = repr(list(shared_global._parsers))
    assert 'sk-vendor-secret' not in kept and 'proxy-secret' not in kept


def test_a_value_the_client_refuses_fails_naming_the_option_never_the_value(shared_global, monkeypatch):
    """The SDK's validation error quotes the value; the call's refusal names the option and chains nothing."""

    # Step 1: the client refuses the block as pydantic does, quoting the value
    class _ValidationError(ValueError):
        def errors(self):
            return [{'loc': ('vendor_multimodal_api_key',), 'input': 123}]

        def __str__(self):
            return 'vendor_multimodal_api_key input_value=sk-vendor-secret'

    def _refuse(self, **kwargs):
        raise _ValidationError()

    monkeypatch.setattr(_FakeLlamaParse, '__init__', _refuse)
    caller = _caller(
        shared_global, 'user-a', 'org-a', {'configMode': 'advanced', 'advanced.advanced_config': _SECRET_BLOCK}
    )

    # Step 2: the call's configuration is refused, the option named, the SDK's text neither shown nor chained
    with pytest.raises(RuntimeError) as refused:
        caller._parser()
    assert str(refused.value) == (
        'LlamaParse: the advanced configuration gives vendor_multimodal_api_key a value LlamaParse does not take; '
        'correct it'
    )
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
