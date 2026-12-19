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

"""
The server's start, end to end through ``ai.eaas.run``, against a store bucket that does not exist.

The probe and the server's check have their own cases (test_store_probe.py).
This one drives the start itself and imports nothing the check added, so it
also runs on a server without the check, where it shows what was wrong: the
start went on to its first module with a bucket that does not exist.
"""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from botocore.exceptions import ClientError

from ai.account.store import Store
from ai.account.store_providers.s3 import S3Store


class _Started(Exception):
    """The start went past the store and began its first module."""


@pytest.fixture
def boto(monkeypatch):
    """A stand-in ``boto3`` whose every client is ``boto.client_obj``."""
    client = Mock()
    boto3 = MagicMock()
    boto3.client.return_value = client
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    return SimpleNamespace(module=boto3, client_obj=client)


def test_the_server_does_not_start_on_a_store_bucket_that_does_not_exist(monkeypatch, boto):
    """S3 answers NoSuchBucket to the probe's write: the start stops before any module, naming the bucket and what to do.

    Without the check the start went on to its first module, and the server
    would have served with every file operation failing. The probe's first
    request writes a test object under the store's prefix (PutObject), so that
    is the call answered here.
    """
    from ai import eaas

    boto.client_obj.put_object.side_effect = ClientError(
        {'Error': {'Code': 'NoSuchBucket', 'Message': 'The specified bucket does not exist'}}, 'PutObject'
    )
    store = Store(S3Store('s3://gone-bucket/prefix', None))
    monkeypatch.setattr(Store, 'instance', staticmethod(lambda: store))
    # The start's other checks pass here; they have cases of their own
    for name in (
        '_require_writable_task_data',
        '_require_current_settings',
        '_set_switch_interval',
        '_make_engine_private',
    ):
        monkeypatch.setattr(eaas, name, lambda *args, **kwargs: None)

    class _Server:
        def __init__(self, *args, **kwargs):
            pass

        def use(self, module):
            raise _Started(module)

    monkeypatch.setattr(eaas, 'WebServer', _Server)

    with pytest.raises(SystemExit) as refused:
        asyncio.run(eaas.run({'port': 1, 'host': '127.0.0.1'}))
    sentence = str(refused.value)
    assert 'gone-bucket' in sentence
    assert '(RR_STORE_URL) does not exist' in sentence
    assert 'The server never creates its store' in sentence
