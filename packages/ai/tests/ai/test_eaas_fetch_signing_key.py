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

"""The engine refuses to start on a download-link signing key it must not use."""

import pytest

from ai import eaas


@pytest.fixture(autouse=True)
def _filesystem_store(monkeypatch, tmp_path):
    """A filesystem store and no signing key, whatever the machine that runs the tests holds."""
    monkeypatch.delenv('STORE_URL', raising=False)
    monkeypatch.delenv('RR_SIGNING_KEY', raising=False)
    monkeypatch.setenv('RR_STORE_URL', f'filesystem://{tmp_path}')


@pytest.fixture
def warned(monkeypatch):
    """What the check warned (eaas.warning is the engine's logger, not logging)."""
    seen = []
    monkeypatch.setattr(eaas, 'warning', seen.append)
    return seen


@pytest.mark.parametrize('value', ['k' * 31, ' ' * 40])
def test_short_or_blank_key_refuses_boot(monkeypatch, warned, value):
    monkeypatch.setenv('RR_SIGNING_KEY', value)

    with pytest.raises(SystemExit) as stopped:
        eaas._require_fetch_signing_key()

    assert 'RR_SIGNING_KEY must be at least 32 bytes' in str(stopped.value)
    assert value.strip() == '' or value not in str(stopped.value)
    assert warned == []


@pytest.mark.parametrize('value', [None, ''])
def test_unset_key_warns_once(monkeypatch, warned, value):
    if value is not None:
        monkeypatch.setenv('RR_SIGNING_KEY', value)

    eaas._require_fetch_signing_key()

    assert warned == [eaas.FETCH_KEY_EPHEMERAL_WARNING]


def test_valid_key_boots_quietly(monkeypatch, warned):
    monkeypatch.setenv('RR_SIGNING_KEY', 'k' * 32)

    eaas._require_fetch_signing_key()

    assert warned == []


@pytest.mark.parametrize('url', ['s3://bucket/prefix', 'azureblob://container/prefix', 'azure://container/prefix'])
@pytest.mark.parametrize('value', [None, 'k' * 31])
def test_presigning_store_skips_check(monkeypatch, warned, url, value):
    monkeypatch.setenv('RR_STORE_URL', url)
    if value is not None:
        monkeypatch.setenv('RR_SIGNING_KEY', value)

    eaas._require_fetch_signing_key()

    assert warned == []


@pytest.mark.parametrize(
    ('env', 'refused'),
    [
        # A placeholder expands before the scheme is read
        ({'RR_STORE_URL': '${STORE}:///srv', 'STORE': 'filesystem'}, True),
        ({'RR_STORE_URL': '%STORE%://bucket', 'STORE': 's3'}, False),
    ],
)
def test_store_url_expands_before_the_scheme_is_read(monkeypatch, warned, env, refused):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('RR_SIGNING_KEY', 'k' * 31)

    if refused:
        with pytest.raises(SystemExit):
            eaas._require_fetch_signing_key()
    else:
        eaas._require_fetch_signing_key()


@pytest.mark.parametrize(
    'env',
    [
        {'RR_STORE_URL': ''},  # empty: refused at boot, as Store.create refuses it
        {'RR_STORE_URL': '/srv/secret-path'},  # no scheme
        {'RR_STORE_URL': 'ftp://user:secret@host/x'},  # no backend serves it
        {'RR_STORE_URL': 'FILESYSTEM:///srv/secret-path'},  # a scheme the filesystem backend refuses as written
        {'RR_STORE_URL': '${UNSET_PLACEHOLDER_FOR_TEST}:///x'},  # unresolved placeholder
        {'RR_STORE_URL': None, 'STORE_URL': 'filesystem:///legacy-secret-path'},  # only the retired name
    ],
)
def test_unusable_store_url_refuses_boot(monkeypatch, env):
    monkeypatch.delenv('UNSET_PLACEHOLDER_FOR_TEST', raising=False)
    for name, value in env.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(SystemExit) as stopped:
        eaas._require_fetch_signing_key()

    message = str(stopped.value)
    assert message.startswith('RR_STORE_URL is not usable')
    assert 'secret' not in message


@pytest.mark.asyncio
async def test_the_check_runs_after_the_env_file_and_settings_and_before_any_module(monkeypatch):
    """``eaas.run`` calls the check after ``WebServer`` (which loads the engine's .env, where the key lives) and the
    settings check, and before any module that could mint or serve a link is added.
    """
    order = []

    class Stop(Exception):
        pass

    class LoadsTheEnvFile:
        """``WebServer`` as far as the boot needs it."""

        def __init__(self, *args, **kwargs):
            order.append('WebServer')

        def use(self, *args, **kwargs):
            order.append('use')
            raise Stop

    monkeypatch.setattr(eaas, 'WebServer', LoadsTheEnvFile)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)
    monkeypatch.setattr(eaas, '_require_current_settings', lambda: order.append('settings'))
    monkeypatch.setattr(eaas, '_require_fetch_signing_key', lambda: order.append('fetch key'))
    monkeypatch.setattr(eaas, '_make_engine_private', lambda: order.append('private'))

    with pytest.raises(Stop):
        await eaas.run({'port': 5599, 'host': '127.0.0.1'})

    assert order == ['WebServer', 'settings', 'fetch key', 'private', 'use']


def test_backend_import_failure_is_not_reported_as_a_bad_url(monkeypatch):
    """An OSError from importing the backend (a failed dependency install) propagates as it is."""
    from ai.account.store import Store

    def broken(scheme):
        raise OSError('dependency install failed')

    monkeypatch.setattr(Store, '_backend_class', staticmethod(broken))
    with pytest.raises(OSError, match='dependency install failed'):
        eaas._require_fetch_signing_key()
