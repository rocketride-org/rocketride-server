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
A keyless OSS engine accepts any credential as admin, so it may only listen on loopback.

``init_account`` refuses to start an engine bound to any other address while
``RR_APIKEY`` is unset; the Docker image binds 0.0.0.0, so it needs a key.
"""

import asyncio
from types import SimpleNamespace

import pytest

from ai.account.oss import Account, _is_loopback


@pytest.fixture
def account(monkeypatch):
    """An OSS account with no key in the environment whose boot seeding does nothing."""
    for name in ('RR_APIKEY', 'ROCKETRIDE_APIKEY'):
        monkeypatch.delenv(name, raising=False)
    acct = Account.__new__(Account)  # the constructor needs a server; init_account does not

    async def no_seed():
        return None

    monkeypatch.setattr(acct, '_seed_builtin_apps', no_seed)
    monkeypatch.setattr(acct, '_seed_nodes', no_seed)
    monkeypatch.setattr(acct, '_seed_pipes', no_seed)
    return acct


def _start(acct, config):
    """``init_account`` run to completion with a server whose config is ``config``."""
    return asyncio.run(acct.init_account(SimpleNamespace(config=config)))


@pytest.mark.parametrize('host', ['localhost', 'LOCALHOST', '127.0.0.1', '127.1.2.3', '::1', '[::1]'])
def test_loopback_hosts(host):
    assert _is_loopback(host)


@pytest.mark.parametrize(
    'host', ['0.0.0.0', '::', '', '10.0.0.5', '192.168.1.10', 'engine.example.com', 'host.docker.internal']
)
def test_network_hosts(host):
    assert not _is_loopback(host)


def test_no_key_on_loopback_starts(account):
    _start(account, {'host': '127.0.0.1'})


def test_no_key_with_no_host_configured_starts(account):
    # The web server's default bind address is localhost
    _start(account, {})
    asyncio.run(account.init_account(None))


@pytest.mark.parametrize('host', ['0.0.0.0', '::', '10.0.0.5', ''])
def test_no_key_on_a_network_address_refuses_to_start(account, host):
    with pytest.raises(SystemExit, match='RR_APIKEY'):
        _start(account, {'host': host})


@pytest.mark.parametrize('blank', ['', ' ', '\n', '\r\n'])
def test_an_empty_key_counts_as_no_key(account, monkeypatch, blank):
    # Whitespace is never part of the key, so a key of whitespace alone is none
    monkeypatch.setenv('RR_APIKEY', blank)
    with pytest.raises(SystemExit, match='RR_APIKEY'):
        _start(account, {'host': '0.0.0.0'})


def test_a_key_on_a_network_address_starts(account, monkeypatch):
    monkeypatch.setenv('RR_APIKEY', 'server-key')
    _start(account, {'host': '0.0.0.0'})


def test_the_clients_key_name_does_not_open_a_network_address(account, monkeypatch):
    # Either refusal will do; what matters is that the engine does not start
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'client-key')
    with pytest.raises(SystemExit, match='RR_APIKEY'):
        _start(account, {'host': '0.0.0.0'})
