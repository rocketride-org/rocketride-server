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
The two-replica test of anomaly_detector (plan 4.3, section 12, Step 3c PR 5).

The calls of one control alternate between two replicas, each with its own
import of the node and its own IGlobal, sharing only the server's state store:
every answer must equal a single replica's, a series is scored from one
history whichever replica serves it, and one caller's values never enter
another caller's series. A history is named by its Series, never by a node:
detectors naming their own Series keep their own windows, detectors naming one
Series share it, and the node keeps a bounded number of histories in the
caller's shared pool. The node's settings come from the engine-resolved
schema, so the per-call params (a selector among them) are resolved exactly as
on a running engine.
"""

import time
from typing import List

import pytest

from ai.account.state_store import MemoryStateStore
from ai.common.schema import Doc, DocMetadata
from nodes.anomaly_detector.IInstance import MAX_HISTORIES, history_key

from ..framework.replicas import NODES_DIR, Call, Owner, Replica, ReplicaServer, run, run_alternating_and_alone

# ==== The node and its calls =====================================================

NODE_DIR = NODES_DIR / 'anomaly_detector'
NODE_ID = 'anomaly_1'

#: A steady series with two spikes, then a level shift.
VALUES = [100, 101, 99, 100, 102, 98, 100, 101, 160, 100, 99, 101, 100, 40, 100, 100, 130, 131, 129, 130]

ALICE = Owner(orgId='org-a', userId='alice')
BOB = Owner(orgId='org-b', userId='bob')


def _text(owner, value, **params):
    """One call carrying one value on the text lane."""
    return Call(owner=owner, params=params, invoke=lambda instance: instance.writeText(str(value)))


def _documents(owner, rows, **params):
    """One call carrying documents whose metadata hold the metric and the host."""

    def invoke(instance):
        docs = [
            Doc(page_content='', metadata=DocMetadata(objectId=f'o{i}', chunkId=0, **row)) for i, row in enumerate(rows)
        ]
        instance.writeDocuments(docs)

    return Call(owner=owner, params=params, invoke=invoke)


def _texts(outputs):
    """The text each call forwarded."""
    return [args[0] for call in outputs for name, args in call if name == 'writeText']


def _severities(outputs):
    """The severity of every document each call forwarded."""
    return [
        [doc.metadata.anomaly_severity for doc in args[0]]
        for call in outputs
        for name, args in call
        if name == 'writeDocuments'
    ]


def _run(calls):
    """Play the calls alternately on two replicas and on one."""
    return run_alternating_and_alone(NODE_DIR, 'rocketride.anomaly_detector', NODE_ID, calls)


# ==== One series, two replicas ====================================================


def test_one_series_scores_identically_on_two_replicas():
    alternating, reference = _run([_text(ALICE, value) for value in VALUES])
    assert alternating == reference
    assert _texts(reference)[8].startswith('160 [ANOMALY: critical')
    assert _texts(reference)[13].startswith('40 [ANOMALY: critical')


def test_per_call_params_reach_the_detector_on_either_replica():
    # The method is a selector param: a call switches it, and the branch's own
    # sensitivity and window apply; the series is a param too
    calls = [_text(ALICE, value) for value in VALUES[:8]]
    calls += [_text(ALICE, 160, method='iqr', **{'iqr.sensitivity': 0.5})]
    calls += [_text(ALICE, value, series='cpu') for value in (5, 5, 6, 5, 50)]
    calls += [_text(ALICE, 101, method='rolling_avg', **{'rolling_avg.windowSize': 10})]
    alternating, reference = _run(calls)
    assert alternating == reference
    texts = _texts(reference)
    assert '[ANOMALY' in texts[8]
    # The cpu series starts empty: its own history, not the default one's
    assert texts[9:13] == ['5', '5', '6', '5']


def test_documents_split_into_series_by_the_series_field():
    owner = Owner(orgId='org-a', userId='alice', config=(('seriesField', 'host'),))
    calls = [
        _documents(owner, [{'host': 'web-1', 'value': 100 + i % 3 - 1}, {'host': 'web-2', 'value': 10 + i % 3 - 1}])
        for i in range(8)
    ]
    calls += [_documents(owner, [{'host': 'web-1', 'value': 10}, {'host': 'web-2', 'value': 10}])]
    alternating, reference = _run(calls)
    assert alternating == reference
    # 10 is critical for web-1 (it lives near 100) and normal for web-2
    assert _severities(reference)[-1] == ['critical', 'normal']


# ==== Owners never see each other's series ========================================


def test_another_owners_values_never_enter_a_series():
    # Bob shares the series name, the node id and the address, and sends what
    # would make Alice's spike look normal; Alice's answers stay her own
    alice = [_text(ALICE, value) for value in VALUES]
    bob = [_text(BOB, 160) for _ in VALUES]
    interleaved = [call for pair in zip(alice, bob) for call in pair]

    together, _reference = _run(interleaved)
    alone, _ = _run(alice)
    assert _texts(together)[0::2] == _texts(alone)
    assert all('[ANOMALY' not in text for text in _texts(together)[1::2][2:])


def test_two_owners_of_one_organization_keep_their_own_series():
    # Same organization, address, node id and series: only the owner differs,
    # so the owner segment of the key alone keeps the histories apart
    carol = Owner(orgId='org-a', userId='carol')
    alice = [_text(ALICE, value) for value in VALUES]
    carol_calls = [_text(carol, 160) for _ in VALUES]
    interleaved = [call for pair in zip(alice, carol_calls) for call in pair]

    together, _reference = _run(interleaved)
    alone, _ = _run(alice)
    assert _texts(together)[0::2] == _texts(alone)
    assert all('[ANOMALY' not in text for text in _texts(together)[1::2][2:])


# ==== Two detectors: a history is named by its series =============================


def _two_detectors(calls):
    """Play the calls on two detector nodes of one server in turn (calls 0, 2, ... on the first)."""
    # Two detector nodes over one server; the keys the state store holds once the calls are played
    with ReplicaServer() as server:
        detectors = [
            Replica(server, NODE_DIR, 'rocketride.anomaly_detector', node_id) for node_id in (NODE_ID, 'anomaly_2')
        ]
        try:
            outputs = run(calls, detectors)
        finally:
            for detector in detectors:
                detector.end()
        keys = sorted(key.rsplit('/', 1)[1] for keys in server.state._scopes.values() for key in keys)
    return outputs, keys


def test_two_detectors_naming_their_own_series_keep_their_own_windows():
    """Two detectors naming two Series keep two histories, and no key names a node."""
    # One caller, two detector nodes: the second is fed what would make the first
    # one's spikes look normal, under a Series name of its own
    calls = [call for value in VALUES for call in (_text(ALICE, value), _text(ALICE, 160, series='feed-b'))]
    together, keys = _two_detectors(calls)
    alone, _ = _run([_text(ALICE, value) for value in VALUES])
    assert _texts(together)[0::2] == _texts(alone)
    assert all('[ANOMALY' not in text for text in _texts(together)[1::2][2:])
    # One history per Series name, and the index listing them; no node id in any key
    assert keys == [
        'anomaly_detector.histories',
        'anomaly_detector.history%3Adefault',
        'anomaly_detector.history%3Afeed-b',
    ]


def test_two_detectors_of_two_pipelines_naming_one_series_share_its_history():
    """Two pipelines whose detectors name one Series score one history between them."""
    # The key carries no node id and no pipeline address: one Series name is one history
    other_pipeline = Owner(orgId='org-a', userId='alice', address='acme.other.webhook')
    calls = [_text(ALICE if index % 2 else other_pipeline, value) for index, value in enumerate(VALUES)]
    together, _ = _two_detectors(calls)
    alone, _ = _run([_text(ALICE, value) for value in VALUES])
    assert _texts(together) == _texts(alone)


def test_a_series_field_value_is_a_history_inside_the_series():
    """A field's value names a history inside the Series, and no name can spell another's."""
    assert history_key('cpu') == 'anomaly_detector.history:cpu'
    assert history_key('cpu', 'web-1') == 'anomaly_detector.history:cpu/web-1'
    # A Series name or a field value carrying the separator cannot spell another history
    assert history_key('cpu/web-1') != history_key('cpu', 'web-1')


# ==== The scope's histories are bounded ===========================================


def _deleting(owner, key):
    """One call removing one state key, as the store does when a key expires."""
    return Call(owner=owner, invoke=lambda instance: instance.state.delete(key))


def test_the_node_keeps_at_most_its_share_of_histories_and_an_expired_one_frees_its_place():
    """The node keeps 15 histories per scope; one more is refused until one expires."""
    calls = [_text(ALICE, 1, series=f's{index}') for index in range(MAX_HISTORIES)]
    with ReplicaServer() as server:
        replica = Replica(server, NODE_DIR, 'rocketride.anomaly_detector', NODE_ID)
        try:
            run(calls, [replica])

            # One more history is refused, naming the limit, and nothing is written for it
            with pytest.raises(RuntimeError, match=f'already keeps {MAX_HISTORIES} anomaly histories'):
                replica.call(_text(ALICE, 1, series='overflow'))

            # A listed history still takes values; one that expired gives its place to a new one
            replica.call(_text(ALICE, 2, series='s0'))
            replica.call(_deleting(ALICE, history_key('s3')))
            replica.call(_text(ALICE, 1, series='overflow'))
        finally:
            replica.end()
        keys = {key.rsplit('/', 1)[1] for keys in server.state._scopes.values() for key in keys}
    assert len(keys) == MAX_HISTORIES + 1
    assert 'anomaly_detector.history%3Aoverflow' in keys and 'anomaly_detector.history%3As3' not in keys


class _WatchingStore(MemoryStateStore):
    """The server's state store, recording for each history write whether the index's lock was held."""

    def __init__(self) -> None:
        """Start empty, with no history write seen."""
        super().__init__()
        self.history_writes: List[bool] = []

    async def put(self, scope, key, text, ttl, max_keys, token=None) -> None:
        """Store the value, noting for a history whether another call could take the index's lock meanwhile."""
        # A history's physical key ends in its escaped node key; the index's lock key names the index
        if 'anomaly_detector.history%3A' in key:
            self.history_writes.append(any('anomaly_detector.histories' in held for held in self._locks))
        await super().put(scope, key, text, ttl, max_keys, token)


def _deadline(server, name):
    """The monotonic expiry of the one stored value whose node key is ``name``."""
    return next(entry[1] for key, entry in server.state._values.items() if key.rsplit('/', 1)[1] == name)


def test_a_history_is_written_while_its_admission_holds_the_index():
    """A full index cannot take a history whose first write is still pending for an expired one."""
    # Every history write, the first one included, happens before the index's
    # lock is released: an admission on a full index reads a history as expired
    # only when it is not stored, so it never reads one that is about to be
    server = ReplicaServer()
    server.state = _WatchingStore()
    with server:
        replica = Replica(server, NODE_DIR, 'rocketride.anomaly_detector', NODE_ID)
        try:
            run([_text(ALICE, 1, series=f's{index}') for index in range(3)] + [_text(ALICE, 2, series='s0')], [replica])
        finally:
            replica.end()
    assert server.state.history_writes == [True, True, True, True]


class _OrderedStore(MemoryStateStore):
    """The server's state store, recording the node key of every value written, in order."""

    def __init__(self) -> None:
        """Start empty, with no write seen."""
        super().__init__()
        self.writes: List[str] = []

    async def put(self, scope, key, text, ttl, max_keys, token=None) -> None:
        """Store the value, noting its node key (the last part of its physical key)."""
        self.writes.append(key.rsplit('/', 1)[1])
        await super().put(scope, key, text, ttl, max_keys, token)


def test_the_index_outlives_every_history_it_lists():
    """The index is written after every history write, so its deadline is the later one and it never expires first."""
    # No idle limit: a history and the index both live the longest ttl from
    # their last write, so the index must be written after the history each
    # time. A clock too coarse to tell two writes apart gives both the same
    # deadline, so the order of the writes is checked too
    server = ReplicaServer()
    server.state = _OrderedStore()
    with server:
        replica = Replica(server, NODE_DIR, 'rocketride.anomaly_detector', NODE_ID)
        try:
            replica.call(_text(ALICE, 1, series='s0'))
            time.sleep(0.05)
            replica.call(_text(ALICE, 2, series='s0'))
            index = _deadline(server, 'anomaly_detector.histories')
            history = _deadline(server, 'anomaly_detector.history%3As0')
        finally:
            replica.end()
    assert index >= history
    writes = server.state.writes
    after = [writes[at + 1 : at + 2] for at, name in enumerate(writes) if name == 'anomaly_detector.history%3As0']
    assert after == [['anomaly_detector.histories'], ['anomaly_detector.histories']]
