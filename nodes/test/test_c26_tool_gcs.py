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
The two-replica test of tool_gcs (plan 4.3, 5.7, section 12 B).

A download used to be a temp file on one engine host, retained per process;
it is now written to the caller's ``.node-storage`` (``self.files``) and the
path of the most recent one of a bucket and prefix is the caller's state. The
calls of one control alternate between two replicas: a download made on one
is readable on the other, the next download from the same bucket and prefix
(on either replica) deletes the previous one, and another caller's downloads
never touch it. The bucket and the download cap are per-call params. Google
Cloud Storage is a stand-in: nothing reaches Google.
"""

from __future__ import annotations

import io
import re
import sys
from types import ModuleType, SimpleNamespace

import pytest

from .framework.controls import assert_config_refuses, assert_params, control_config
from .framework.replicas import NODES_DIR, Call, Owner, run_alternating_and_alone

NODE_DIR = NODES_DIR / 'tool_gcs'
NODE_ID = 'gcs_1'

ALICE = Owner(orgId='org-a', userId='alice', config=(('bucketName', 'docs'),))
BOB = Owner(orgId='org-a', userId='bob', config=(('bucketName', 'docs'),))

#: The objects of the stand-in buckets, by bucket then name.
OBJECTS = {
    'docs': {'a.txt': b'alpha', 'b.txt': b'bravo', 'big.bin': b'x' * 64},
    'other': {'a.txt': b'other-alpha'},
}


# ==== A stand-in for google.cloud.storage ==========================================


class _Blob:
    """One object: its size and a readable stream."""

    def __init__(self, bucket: str, name: str):
        self.name = name
        self._data = OBJECTS[bucket].get(name)
        self.size = None
        # The stand-in's objects have one version each, which the node reads through
        self.generation = 1

    def reload(self):
        if self._data is None:
            raise FileNotFoundError(self.name)
        self.size = len(self._data)

    def open(self, mode: str):
        return io.BytesIO(self._data)


class _Bucket:
    """One bucket's handles."""

    def __init__(self, name: str):
        self.name = name

    def blob(self, name: str, generation=None) -> _Blob:
        blob = _Blob(self.name, name)
        if generation is not None:
            # A handle of one generation, as the node reads through after sizing it
            blob.reload()
        return blob

    def list_blobs(self, prefix: str = '', max_results: int = 10):
        return [SimpleNamespace(name=name) for name in sorted(OBJECTS[self.name]) if name.startswith(prefix)][
            :max_results
        ]


class _Client:
    """The storage client: local handles, no I/O at construction."""

    def __init__(self, project=None, credentials=None, client_options=None, _http=None):
        self.project = project

    def bucket(self, name: str) -> _Bucket:
        return _Bucket(name)

    def close(self):
        pass


@pytest.fixture(autouse=True)
def stand_in_gcs(monkeypatch):
    """Replace the storage library and the package install, and give every replica's control its connection."""
    import google.cloud
    import rocketlib
    from google.oauth2 import service_account
    from rocketlib.testing.credentials import StandInServer

    storage = ModuleType('google.cloud.storage')
    storage.Client = _Client
    monkeypatch.setitem(sys.modules, 'google.cloud.storage', storage)
    monkeypatch.setattr(google.cloud, 'storage', storage, raising=False)
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    # ``self.server`` (a property of the engine's base class, which each replica's own
    # IGlobal subclasses) serves the connection's key and buckets; the key is never parsed
    server = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': '{"type": "service_account"}'}},
        scopes={'google': {'bucketName': ['docs', 'other']}},
    )
    monkeypatch.setattr(rocketlib.IGlobalBase, 'server', server)
    monkeypatch.setattr(
        service_account.Credentials, 'from_service_account_info', staticmethod(lambda info, scopes=None: None)
    )


# ==== Calls =========================================================================


#: A download's id, which leads its file name (random, so each run draws others).
DOWNLOAD_ID = re.compile(r'\b[0-9a-f]{16}-')


def _unnumbered(text: str) -> str:
    """``text`` with every download id written ``<id>-``, so two runs compare equal."""
    return DOWNLOAD_ID.sub('<id>-', text)


def _download(owner, name, **params):
    """One call downloading one object; forwards the tool's answer."""

    def invoke(instance):
        answer = instance.download_file({'file_name': name})
        instance.instance.writeText(_unnumbered(repr(sorted(answer.items()))))

    return Call(owner=owner, params=params, invoke=invoke)


def _listing(owner):
    """One call listing the caller's downloads (the provider's folder of its .node-storage) and reading each back."""

    def invoke(instance):
        """List the provider's folder, read each file, forward them (download ids blanked)."""
        # Every download the folder holds, with its bytes
        entries = instance.files.list_dir('tool_gcs').get('entries', [])
        files = {entry['name']: instance.files.read(f'tool_gcs/{entry["name"]}') for entry in entries}
        instance.instance.writeText(_unnumbered(repr(sorted(files.items()))))

    return Call(owner=owner, invoke=invoke)


def _texts(outputs):
    """The text each call forwarded."""
    return [args[0] for call in outputs for name, args in call if name == 'writeText']


def _run(calls):
    """Play the calls alternately on two replicas and on one."""
    return run_alternating_and_alone(NODE_DIR, 'rocketride.tool_gcs', NODE_ID, calls)


# ==== The schema =================================================================


def test_the_bucket_settings_are_caller_only_params():
    assert_params(
        'rocketride.tool_gcs',
        ['bucketName', 'prefix', 'maxDownloadBytes'],
        caller_only=['bucketName', 'prefix', 'maxDownloadBytes'],
    )
    assert_config_refuses(control_config('rocketride.tool_gcs'), ['bucketName', 'prefix', 'maxDownloadBytes'])


# ==== Two replicas ================================================================


def test_a_download_lands_in_the_callers_node_storage_and_replaces_the_previous_one():
    """A download lands under tool_gcs/ in the caller's node storage and replaces the previous one."""
    # Two downloads, each listed after it, played alternately on two replicas and on one
    calls = [_download(ALICE, 'a.txt'), _listing(ALICE), _download(ALICE, 'b.txt'), _listing(ALICE)]
    alternating, reference = _run(calls)
    assert alternating == reference
    texts = _texts(reference)
    assert texts[0] == repr([('path', 'tool_gcs/<id>-a.txt'), ('size', 5), ('success', True)])
    # The download is read back on the other replica
    assert texts[1] == repr([('<id>-a.txt', b'alpha')])
    assert texts[3] == repr([('<id>-b.txt', b'bravo')])


def test_a_download_on_one_replica_replaces_the_one_made_on_the_other():
    # Calls 0 and 1 run on different replicas: the second download deletes the first
    calls = [_download(ALICE, 'a.txt'), _download(ALICE, 'b.txt'), _listing(ALICE)]
    alternating, reference = _run(calls)
    assert alternating == reference
    assert _texts(reference)[2] == repr([('<id>-b.txt', b'bravo')])


def test_a_second_download_of_one_object_replaces_the_first():
    calls = [_download(ALICE, 'a.txt'), _download(ALICE, 'a.txt'), _listing(ALICE)]
    alternating, reference = _run(calls)
    assert alternating == reference
    assert _texts(reference)[2] == repr([('<id>-a.txt', b'alpha')])


def test_the_bucket_and_the_cap_are_each_calls_own():
    calls = [
        _download(ALICE, 'big.bin', maxDownloadBytes=10),
        _download(ALICE, 'a.txt', bucketName='other'),
        _listing(ALICE),
    ]
    alternating, reference = _run(calls)
    assert alternating == reference
    texts = _texts(reference)
    assert 'exceeds' in texts[0] and 'maxDownloadBytes (10)' in texts[0]
    assert texts[2] == repr([('<id>-a.txt', b'other-alpha')])


def test_each_bucket_keeps_its_own_most_recent_download():
    """A download from another bucket replaces nothing: the record is per bucket and prefix."""
    # The record is per bucket and prefix: a download from another bucket replaces nothing
    calls = [_download(ALICE, 'a.txt'), _download(ALICE, 'a.txt', bucketName='other'), _listing(ALICE)]
    alternating, reference = _run(calls)
    # The two files sort by their random ids, so either order lists the same two downloads
    both = [('<id>-a.txt', b'alpha'), ('<id>-a.txt', b'other-alpha')]
    for outputs in (alternating, reference):
        assert _texts(outputs)[2] in (repr(both), repr(both[::-1]))


def test_another_owners_download_never_touches_mine():
    calls = [_download(ALICE, 'a.txt'), _download(BOB, 'b.txt'), _listing(ALICE), _listing(BOB)]
    together, _ = _run(calls)
    texts = _texts(together)
    assert texts[2] == repr([('<id>-a.txt', b'alpha')])
    assert texts[3] == repr([('<id>-b.txt', b'bravo')])
