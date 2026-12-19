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

"""Regression tests for RocketRideClient environment resolution."""

import os
import unittest
from unittest.mock import patch

import pytest
from rocketride_common.env import load_dot_env

from rocketride.client import RocketRideClient
from rocketride.mixins.connection import ConnectionMixin


class TestRocketRideClientEnvLoading(unittest.TestCase):
    def test_uses_process_environment_when_env_argument_is_not_provided(self) -> None:
        """RocketRideClient should honor process env vars without requiring .env."""
        with (
            patch.dict(
                os.environ,
                {
                    'ROCKETRIDE_URI': 'http://127.0.0.1:8765',
                    'ROCKETRIDE_APIKEY': 'process-env-token',
                },
                clear=True,
            ),
            patch('rocketride.client.os.path.exists', return_value=False),
        ):
            client = RocketRideClient()

        self.assertEqual(client._uri, ConnectionMixin._get_websocket_uri('http://127.0.0.1:8765'))
        self.assertEqual(client._apikey, 'process-env-token')


@pytest.mark.parametrize('blank', ['', '  ', '\r\n'])
def test_a_blank_process_variable_does_not_hide_the_dotenv_value(tmp_path, monkeypatch, blank):
    # The workspace .env names the key; the process sets the variable to nothing
    (tmp_path / '.env').write_text('ROCKETRIDE_APIKEY=from-dotenv\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', blank)
    assert RocketRideClient(uri='http://127.0.0.1:9')._apikey == 'from-dotenv'


def test_a_process_variable_with_a_value_wins_over_the_dotenv(tmp_path, monkeypatch):
    (tmp_path / '.env').write_text('ROCKETRIDE_APIKEY=from-dotenv\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'from-process')
    assert RocketRideClient(uri='http://127.0.0.1:9')._apikey == 'from-process'


@pytest.mark.parametrize('blank', ['', '  '])
def test_the_cli_dotenv_fills_a_blank_variable_and_never_a_set_one(tmp_path, monkeypatch, blank):
    # The CLIs' loader: a set variable wins; a blank one is unset and the file fills it
    (tmp_path / '.env').write_text('ROCKETRIDE_APIKEY=from-dotenv\nROCKETRIDE_URI=http://file:1\n', encoding='utf-8')
    monkeypatch.setenv('ROCKETRIDE_APIKEY', blank)
    monkeypatch.setenv('ROCKETRIDE_URI', 'http://process:2')
    load_dot_env(str(tmp_path))
    assert os.environ['ROCKETRIDE_APIKEY'] == 'from-dotenv'
    assert os.environ['ROCKETRIDE_URI'] == 'http://process:2'


@pytest.mark.parametrize('name', ['ROCKETRIDE_URI', 'ROCKETRIDE_DEPLOY_URI', 'ROCKETRIDE_DEPLOY_APIKEY'])
def test_the_cli_dotenv_fills_every_blank_connection_setting(tmp_path, monkeypatch, name):
    # The two connection pairs: a blank one is unset, as the key is
    (tmp_path / '.env').write_text(f'{name}=from-dotenv\n', encoding='utf-8')
    monkeypatch.setenv(name, ' ')
    load_dot_env(str(tmp_path))
    assert os.environ[name] == 'from-dotenv'


@pytest.mark.parametrize('name', ['HTTPS_PROXY', 'NO_PROXY', 'OPENAI_API_KEY', 'ROCKETRIDE_OTHER'])
@pytest.mark.parametrize('blank', ['', '  '])
def test_the_cli_dotenv_never_fills_a_blank_variable_that_is_no_connection_setting(tmp_path, monkeypatch, name, blank):
    # An empty value can be the setting itself (a blank proxy is no proxy), so the environment's blank stands
    (tmp_path / '.env').write_text(f'{name}=from-dotenv\n', encoding='utf-8')
    monkeypatch.setenv(name, blank)
    load_dot_env(str(tmp_path))
    assert os.environ[name] == blank


@pytest.mark.parametrize('blank', ['', '  '])
def test_the_client_keeps_a_blank_variable_that_is_no_connection_setting(tmp_path, monkeypatch, blank):
    # The client's own copy of the environment follows the CLIs' rule
    (tmp_path / '.env').write_text('HTTPS_PROXY=from-dotenv\nROCKETRIDE_URI=http://127.0.0.1:9\n', encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('HTTPS_PROXY', blank)
    monkeypatch.setenv('ROCKETRIDE_URI', blank)
    client = RocketRideClient()
    assert client._env['HTTPS_PROXY'] == blank
    assert client._env['ROCKETRIDE_URI'] == 'http://127.0.0.1:9'
