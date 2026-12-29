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
The server's own settings are RR_* names; a retired ROCKETRIDE_* spelling refuses the start.

A retired spelling would be a value every pipeline can reference and every
engine inherits, and the server would ignore it, so ``check_server_environment``
names it and its replacement instead of reading it.
"""

import os
from pathlib import Path
import re

import pytest

from ai.common.server_env import (
    RENAMED_SETTINGS,
    check_server_environment,
    load_server_dotenv,
    media_ffmpeg,
    media_ffmpeg_timeout,
    mocks_path,
    oauth_broker_url,
    server_api_key,
)

# ==== The startup check ==========================================================


def test_an_environment_with_only_current_names_starts():
    environ = {new: 'value' for new in RENAMED_SETTINGS.values()}
    environ.update({'ROCKETRIDE_OPENAI_KEY': 'sk-pipeline', 'ROCKETRIDE_URI': 'ws://localhost:5565'})
    check_server_environment(environ)


@pytest.mark.parametrize('old, new', sorted(RENAMED_SETTINGS.items()))
def test_a_renamed_setting_under_its_old_name_refuses_the_start(old, new):
    with pytest.raises(EnvironmentError, match=f'{old} has been renamed to {new}'):
        check_server_environment({old: 'value'})


@pytest.mark.parametrize('old, new', sorted(RENAMED_SETTINGS.items()))
def test_the_old_name_refuses_even_beside_the_new_one(old, new):
    # It would still reach every pipeline and engine under the old name
    with pytest.raises(EnvironmentError, match=old):
        check_server_environment({old: 'stale', new: 'current'})


def test_one_error_names_every_retired_variable():
    environ = {old: 'x' for old in RENAMED_SETTINGS}
    with pytest.raises(EnvironmentError) as raised:
        check_server_environment(environ)
    for old in environ:
        assert old in str(raised.value)


@pytest.mark.parametrize(
    'old, new',
    [('MEDIA_TOOLKIT_FFMPEG', 'RR_MEDIA_FFMPEG'), ('ROCKETRIDE_MEDIA_FFMPEG_TIMEOUT', 'RR_MEDIA_FFMPEG_TIMEOUT')],
)
def test_the_media_toolkit_settings_under_their_old_names_refuse_the_start(old, new):
    # The media nodes read these from their environment; the server reads the new names and passes flags
    assert RENAMED_SETTINGS[old] == new
    with pytest.raises(EnvironmentError, match=f'{old} has been renamed to {new}'):
        check_server_environment({old: '/opt/ffmpeg', 'PATH': '/usr/bin'})
    check_server_environment({new: '/opt/ffmpeg', 'PATH': '/usr/bin'})


def test_an_empty_retired_name_is_not_a_setting():
    check_server_environment({old: '' for old in RENAMED_SETTINGS})


def test_the_server_turns_the_refusal_into_its_exit():
    from ai import eaas

    with pytest.raises(SystemExit, match='ROCKETRIDE_MOCK has been renamed to RR_MOCK'):
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv('ROCKETRIDE_MOCK', 'nodes/test/mocks')
            eaas._require_current_settings()


# ==== RR_MOCK =================================================================


def test_mocks_are_read_from_rr_mock_only():
    assert mocks_path({'RR_MOCK': 'nodes/test/mocks'}) == 'nodes/test/mocks'
    assert mocks_path({'ROCKETRIDE_MOCK': 'nodes/test/mocks'}) == ''
    assert mocks_path({}) == ''


# ==== The server's own key and its .env ==========================================


@pytest.mark.parametrize('configured', ['key\n', 'key\r\n', '  key\t', 'key'])
def test_the_server_key_is_read_without_the_whitespace_around_it(configured):
    assert server_api_key({'RR_APIKEY': configured}) == 'key'


def test_the_server_key_keeps_the_whitespace_inside_it():
    assert server_api_key({'RR_APIKEY': ' a b '}) == 'a b'


@pytest.mark.parametrize('environ', [{}, {'RR_APIKEY': ''}, {'RR_APIKEY': ' \r\n'}, {'ROCKETRIDE_APIKEY': 'k'}])
def test_no_server_key_is_empty(environ):
    assert server_api_key(environ) == ''


@pytest.mark.parametrize('secret', ['RR_APIKEY', 'RR_SIGNING_KEY', 'RR_ENCRYPTION_KEY', 'RR_STORE_SECRET_KEY'])
def test_the_dotenv_fills_a_blank_secret_and_never_a_set_one(tmp_path, monkeypatch, secret):
    # A secret is set, blank, whitespace-only or unset in the environment; the file holds it
    dotenv = tmp_path / '.env'
    dotenv.write_text(f'{secret}=file\n', encoding='utf-8')
    monkeypatch.setenv(secret, 'placeholder')
    for environment, loaded in (('environment', 'environment'), ('', 'file'), (' \n', 'file'), (None, 'file')):
        if environment is None:
            monkeypatch.delenv(secret)
        else:
            monkeypatch.setenv(secret, environment)

        load_server_dotenv(str(dotenv))

        # A value wins; a blank secret is unset, so the file's value fills it
        assert os.environ[secret] == loaded, repr(environment)


def test_a_blank_secret_in_the_dotenv_leaves_the_environments_blank(tmp_path, monkeypatch):
    dotenv = tmp_path / '.env'
    dotenv.write_text('RR_APIKEY=\n', encoding='utf-8')
    monkeypatch.setenv('RR_APIKEY', '')
    load_server_dotenv(str(dotenv))
    assert os.environ['RR_APIKEY'] == ''


@pytest.mark.parametrize('name', ['RR_NODES', 'HTTPS_PROXY', 'NO_PROXY', 'RR_STORE_URL', 'RR_T_SETTING'])
@pytest.mark.parametrize('blank', ['', ' '])
def test_a_blank_setting_that_is_no_secret_stands_over_the_dotenv(tmp_path, monkeypatch, name, blank):
    # An empty value can be the setting itself (RR_NODES= is no node sources; a blank proxy is no proxy)
    dotenv = tmp_path / '.env'
    dotenv.write_text(f'{name}=file\n', encoding='utf-8')
    monkeypatch.setenv(name, blank)

    load_server_dotenv(str(dotenv))

    assert os.environ[name] == blank


def test_a_setting_the_environment_leaves_unset_takes_the_dotenv_value(tmp_path, monkeypatch):
    dotenv = tmp_path / '.env'
    dotenv.write_text('RR_T_UNSET=file\n', encoding='utf-8')
    # Set first so monkeypatch records the name and removes what the file adds afterwards
    monkeypatch.setenv('RR_T_UNSET', 'placeholder')
    monkeypatch.delenv('RR_T_UNSET')
    load_server_dotenv(str(dotenv))
    assert os.environ['RR_T_UNSET'] == 'file'


def test_a_missing_dotenv_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv('RR_T_BLANK', '')
    assert load_server_dotenv(str(tmp_path / '.env')) is False
    assert os.environ['RR_T_BLANK'] == ''


# ==== Settings handed to tasks as flags ==========================================

_TASK_SETTINGS = [
    (oauth_broker_url, 'RR_OAUTH_BROKER_URL'),
    (media_ffmpeg, 'RR_MEDIA_FFMPEG'),
    (media_ffmpeg_timeout, 'RR_MEDIA_FFMPEG_TIMEOUT'),
]

#: A valid value of each, the broker's an https URL (L4)
_TASK_SETTING_VALUES = {
    'RR_OAUTH_BROKER_URL': 'https://broker.example/oauth with spaces inside',
    'RR_MEDIA_FFMPEG': 'value/with spaces inside',
    'RR_MEDIA_FFMPEG_TIMEOUT': '30',
}


@pytest.mark.parametrize('reader, name', _TASK_SETTINGS)
def test_a_task_setting_is_read_from_its_rr_name_stripped(reader, name):
    value = _TASK_SETTING_VALUES[name]
    assert reader({name: f'  {value}  '}) == value


@pytest.mark.parametrize('reader, name', _TASK_SETTINGS)
def test_a_task_setting_unset_or_blank_is_none(reader, name):
    assert reader({}) is None
    assert reader({name: ''}) is None
    assert reader({name: '   '}) is None


def test_a_task_setting_is_read_from_its_new_name_only():
    # The old spellings refuse the start; they are never read as the setting
    assert media_ffmpeg({'MEDIA_TOOLKIT_FFMPEG': '/opt/ffmpeg'}) is None
    assert media_ffmpeg_timeout({'ROCKETRIDE_MEDIA_FFMPEG_TIMEOUT': '30'}) is None


@pytest.mark.parametrize('reader, name', _TASK_SETTINGS)
def test_a_task_setting_defaults_to_this_process_environment(monkeypatch, reader, name):
    monkeypatch.setenv(name, _TASK_SETTING_VALUES[name])
    assert reader() == _TASK_SETTING_VALUES[name]
    monkeypatch.delenv(name)
    assert reader() is None


# ==== The OAuth broker's URL (L4) ================================================

_GOOD_BROKER_URLS = [
    'https://broker.example',
    'https://broker.example:8443/oauth/',
    'HTTPS://broker.example',
    'https://[2001:db8::1]/oauth',
]

_BAD_BROKER_URLS = [
    'http://broker.example',
    'broker.example',
    '//broker.example',
    'https://',
    'https:///oauth',
    'https://admin:hunter2@broker.example',
    'https://hunter2@broker.example',
    'ftp://broker.example',
    'https://[2001:db8::1/oauth',
    # A malformed port fails where the other malformed URLs do, at the server's start
    'https://broker.example:notaport/oauth',
    'https://broker.example:99999/oauth',
    # A query or a fragment would reach every task's command line; the consumers use only the host
    'https://broker.example/oauth?token=hunter2',
    'https://broker.example/oauth#hunter2',
    'https://broker.example?',
]


@pytest.mark.parametrize('url', _GOOD_BROKER_URLS)
def test_an_https_broker_url_with_a_host_is_read_and_starts_the_server(url):
    assert oauth_broker_url({'RR_OAUTH_BROKER_URL': url}) == url
    check_server_environment({'RR_OAUTH_BROKER_URL': url})


@pytest.mark.parametrize('url', _BAD_BROKER_URLS)
def test_a_bad_broker_url_is_refused_naming_the_setting_never_the_value(url):
    with pytest.raises(ValueError) as raised:
        oauth_broker_url({'RR_OAUTH_BROKER_URL': url})
    assert 'RR_OAUTH_BROKER_URL' in str(raised.value)
    assert 'hunter2' not in str(raised.value) and 'broker.example' not in str(raised.value)


@pytest.mark.parametrize('url', _BAD_BROKER_URLS)
def test_a_bad_broker_url_refuses_the_server_start(url):
    with pytest.raises(EnvironmentError) as raised:
        check_server_environment({'RR_OAUTH_BROKER_URL': url})
    assert 'RR_OAUTH_BROKER_URL must be an https URL' in str(raised.value)
    assert 'hunter2' not in str(raised.value) and 'broker.example' not in str(raised.value)


def test_a_bad_broker_url_is_named_beside_a_retired_setting():
    # One error names every problem, so one restart fixes the whole list
    with pytest.raises(EnvironmentError) as raised:
        check_server_environment({'RR_OAUTH_BROKER_URL': 'http://broker.example', 'ROCKETRIDE_MOCK': 'x'})
    assert 'ROCKETRIDE_MOCK has been renamed to RR_MOCK' in str(raised.value)
    assert 'RR_OAUTH_BROKER_URL' in str(raised.value)


def test_the_server_exits_on_a_bad_broker_url(monkeypatch):
    from ai import eaas

    monkeypatch.setenv('RR_OAUTH_BROKER_URL', 'http://broker.example')
    with pytest.raises(SystemExit, match='RR_OAUTH_BROKER_URL must be an https URL'):
        eaas._require_current_settings()


# ==== A hosted server checks its tasks' environment at start (M3(c), R436) ====================================

#: Two environments every hosted task's start would refuse: a wide opt-in, and a credentialed private index
_WIDE_OPT_IN = {'RR_SUBPROCESS_ENV': 'PATH, AWS_*', 'PATH': '/usr/bin'}
_CREDENTIALED_INDEX = {'PIP_EXTRA_INDEX_URL': 'https://u:hunter2@private.example/simple', 'PATH': '/usr/bin'}
#: And a credentialed URL in variables the tasks would get that are no index or proxy name (M3)
_CREDENTIALED_OTHER = {
    'PIP_CONSTRAINT': 'https://u:hunter2@private.example/c.txt',
    'HF_ENDPOINT': 'https://u:hunter2@hf-mirror.example',
    'TORCH_REGISTRY_URL': 'https://u:hunter2@registry.example',
    'PATH': '/usr/bin',
}


@pytest.mark.parametrize(
    'environ',
    [_WIDE_OPT_IN, _CREDENTIALED_INDEX, _CREDENTIALED_OTHER],
    ids=['wide opt-in', 'credentialed index', 'credentialed other'],
)
def test_a_hosted_server_refuses_to_start_in_the_words_a_tasks_start_would(environ):
    """The boot check and each task's start refuse in the same words; a self-hosted server starts."""
    from ai.modules.task.task_engine import filter_subprocess_env, subprocess_env_refusals

    with pytest.raises(ValueError) as per_task:
        filter_subprocess_env(environ, hosted_or_shared_host=True)
    with pytest.raises(EnvironmentError) as boot:
        check_server_environment(environ, hosted=True)

    refusals = subprocess_env_refusals(environ)
    assert str(per_task.value) == ' '.join(refusals)
    assert all(refusal.rstrip('.') in str(boot.value) for refusal in refusals)
    assert 'hunter2' not in str(boot.value)
    for name in set(environ) - {'PATH', 'RR_SUBPROCESS_ENV'}:
        assert f'{name} holds a URL with a user name or password in it' in str(boot.value)
    check_server_environment(environ)


@pytest.mark.asyncio
async def test_run_checks_its_tasks_environment_after_the_env_file_is_loaded(monkeypatch):
    """M3(c): ``eaas.run`` calls the boot check, hosted, right AFTER ``WebServer`` (which loads the engine's .env)
    and before anything else: removing the call, or moving it ahead of ``WebServer``, fails here (the variable only
    the .env sets would be missed, and the server would go on to make itself private and add its modules).
    """
    import ai.modules.task.task_engine as engine
    from ai import eaas

    order = []

    class Stop(Exception):
        pass

    class LoadsTheEnvFile:
        """``WebServer`` as far as the boot needs it: constructing it loads the .env, which sets a variable."""

        def __init__(self, *args, **kwargs):
            order.append('WebServer')
            monkeypatch.setenv('PIP_CONSTRAINT', 'https://u:hunter2@private.example/c.txt')

        def use(self, *args, **kwargs):
            order.append('use')
            raise Stop

    monkeypatch.delenv('PIP_CONSTRAINT', raising=False)
    monkeypatch.delenv('RR_OAUTH_BROKER_URL', raising=False)
    monkeypatch.delenv('RR_SUBPROCESS_ENV', raising=False)
    monkeypatch.setattr(engine, '_is_saas_engine', lambda: True)
    monkeypatch.setattr(eaas, 'WebServer', LoadsTheEnvFile)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)
    monkeypatch.setattr(eaas, '_make_engine_private', lambda: order.append('private'))

    with pytest.raises(SystemExit, match='PIP_CONSTRAINT holds a URL with a user name or password in it') as exited:
        await eaas.run({'port': 5599, 'host': '127.0.0.1'})
    assert 'hunter2' not in str(exited.value)
    assert order == ['WebServer']


def test_a_hosted_servers_task_environment_is_named_beside_a_retired_setting():
    """One error names every problem, the tasks' environment's included."""
    with pytest.raises(EnvironmentError) as raised:
        check_server_environment({**_WIDE_OPT_IN, **_CREDENTIALED_INDEX, 'ROCKETRIDE_MOCK': 'x'}, hosted=True)
    message = str(raised.value)
    assert 'ROCKETRIDE_MOCK has been renamed to RR_MOCK' in message
    assert "RR_SUBPROCESS_ENV names 'AWS_*'" in message
    assert 'PIP_EXTRA_INDEX_URL holds a URL with a user name or password in it' in message


def test_a_hosted_server_starts_with_an_opt_in_by_name_and_a_plain_index():
    check_server_environment(
        {'RR_SUBPROCESS_ENV': 'SLACK_BOT_TOKEN,GH_*', 'PIP_EXTRA_INDEX_URL': 'https://private.example/simple'},
        hosted=True,
    )


@pytest.mark.parametrize(('startup', 'exits'), [(['--saas'], True), ([], False)])
def test_the_server_exits_on_its_tasks_environment_when_started_hosted(monkeypatch, startup, exits):
    """The boot tells hosted as every task's start does (_is_saas_engine): its --saas startup argument, or its
    account's saas capability (none here, so the startup argument decides).
    """
    import ai.account
    import ai.modules.task.task_engine as engine
    from ai import eaas

    monkeypatch.setattr(engine, 'startup_args', lambda: startup)
    monkeypatch.setattr(type(ai.account.account), 'capabilities', ())
    monkeypatch.delenv('RR_OAUTH_BROKER_URL', raising=False)
    monkeypatch.setenv('RR_SUBPROCESS_ENV', '*')

    if exits:
        with pytest.raises(SystemExit, match=re.escape("RR_SUBPROCESS_ENV names '*'")):
            eaas._require_current_settings()
    else:
        eaas._require_current_settings()


def test_every_renamed_setting_is_documented_in_changelog():
    """Every retired server setting in RENAMED_SETTINGS (and its RR_* replacement) is named in the changelog.

    An entry waits in changelog.d/ until a version bump moves it into CHANGELOG.md.
    """
    root = Path(__file__).resolve().parents[5]
    waiting = [file for file in (root / 'changelog.d').glob('[!.]*.md') if file.name != 'README.md']
    files = [root / 'CHANGELOG.md', *waiting]
    changelog = '\n'.join(file.read_text(encoding='utf-8') for file in files)
    for old, new in RENAMED_SETTINGS.items():
        assert re.search(rf'\b{re.escape(old)}\b', changelog), f'{old} missing from CHANGELOG.md and changelog.d/'
        assert re.search(rf'\b{re.escape(new)}\b', changelog), f'{new} missing from CHANGELOG.md and changelog.d/'
