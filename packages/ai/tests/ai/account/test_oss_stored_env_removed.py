# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OSS account refuses every stored-environment subcommand.

Nothing reads stored environment variables, so ``get_env``, ``set_env``,
``update_env`` and ``env_keys`` on ``rrext_account_me``, ``rrext_account_teams``
and ``rrext_account_org`` answer one error, ``STORED_ENV_REMOVED``. None of them
lists a name or value of the server's environment, changes it, or writes a file.
"""

from __future__ import annotations

import asyncio
import os

import pytest

from ai.account.base import STORED_ENV_REMOVED
from ai.account.oss import Account

COMMANDS = ('rrext_account_me', 'rrext_account_teams', 'rrext_account_org')
SUBCOMMANDS = ('get_env', 'set_env', 'update_env', 'env_keys')


class _Conn:
    def build_response(self, request, body=None):
        return {'ok': True, 'body': body or {}}

    def build_error(self, request, message):
        return {'ok': False, 'message': message}


def _call(command, sub, **args):
    account = Account.__new__(Account)  # the constructor needs a server; the subcommands do not
    request = {'command': command, 'arguments': {'subcommand': sub, **args}}
    return asyncio.run(account.handle_account(_Conn(), request))


@pytest.fixture
def engine_dir(monkeypatch, tmp_path):
    """One stored-looking variable, and an empty folder for the executable where the .env would be."""
    monkeypatch.setenv('ROCKETRIDE_A', 'sk-one')
    monkeypatch.setattr('sys.executable', str(tmp_path / 'engine'))
    return tmp_path


def test_the_sentence_is_the_one_the_product_shows():
    assert STORED_ENV_REMOVED == (
        'Stored environment variables have been removed: nothing reads them. '
        'A node takes a secret from its connection (Settings > Agent Connections).'
    )


@pytest.mark.parametrize('command', COMMANDS)
@pytest.mark.parametrize('sub', SUBCOMMANDS)
def test_every_stored_env_subcommand_is_refused_and_writes_nothing(engine_dir, command, sub):
    before = {k: v for k, v in os.environ.items() if k.startswith('ROCKETRIDE_')}

    resp = _call(command, sub, env={'ROCKETRIDE_A': 'new', 'ROCKETRIDE_B': 'b'}, delete=['ROCKETRIDE_A'])

    assert resp == {'ok': False, 'message': STORED_ENV_REMOVED}
    assert 'sk-one' not in repr(resp)
    assert {k: v for k, v in os.environ.items() if k.startswith('ROCKETRIDE_')} == before
    assert list(engine_dir.iterdir()) == []


def test_no_env_file_writer_is_left():
    assert not hasattr(Account, '_write_env_file')
