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

"""The key that signs ``/task/fetch`` links is never a value anyone outside the process can know.

A fetch link is a capability: whoever can sign a claim for a store path is
served that path. The key is the operator's ``RR_SIGNING_KEY``, or, when the
operator set none, one the engine's web server makes for itself as it starts.
With neither, nothing is minted and nothing verifies.
"""

import asyncio
import os
import time
from types import SimpleNamespace

import jwt
import pytest

from ai.account.file_store import FETCH_CLAIM_VERSION, FileStore
from ai.common import server_env
from ai.modules.task.fetch import _decode_fetch_claim
from ai.web.server import WebServer

# A value published in a public repository as a signing key: a token signed
# with it is one an outsider can always produce, so no engine may accept it.
_PUBLISHED_KEY = '<your signing key here -- replace in production>'

# An operator's key, long enough for HS256.
_OPERATOR_KEY = 'an-operators-signing-key-of-thirty-two-bytes-or-more'

# The stored file the links are for.
_PATH = 'users/user-1/files/a.png'

_SERVER_CONFIG = {'host': '127.0.0.1', 'port': 0}


def _token(key: str, **claim) -> str:
    """Sign a current-generation claim with ``key``."""
    payload = {'sub': 'user-1', 'path': _PATH, 'v': FETCH_CLAIM_VERSION, 'exp': int(time.time()) + 600}
    return jwt.encode({**payload, **claim}, key, algorithm='HS256')


def _mint() -> str:
    """The token of a link the engine makes for the stored file ``_PATH``."""

    async def no_presigned_url(*args, **kwargs):
        return None  # as a filesystem store answers: the link is signed here

    files = SimpleNamespace(
        _full_path=lambda path: path, _store=SimpleNamespace(get_url=no_presigned_url), _client_id='user-1'
    )
    return asyncio.run(FileStore.get_url(files, _PATH)).split('/task/fetch?token=', 1)[1]


@pytest.fixture
def no_signing_key(monkeypatch):
    """No RR_SIGNING_KEY for the test, no .env read, and whatever the test publishes removed afterwards."""
    monkeypatch.setenv('RR_SIGNING_KEY', 'placeholder')
    monkeypatch.delenv('RR_SIGNING_KEY')
    monkeypatch.setenv('RR_BASE_URL', 'http://localhost:5565')
    monkeypatch.setattr('ai.web.server.load_server_dotenv', lambda *args, **kwargs: False)


class TestNoKnownKey:
    """A token signed with the published value is refused, whether or not a server has started."""

    def test_refused_when_no_key_is_set_at_all(self, no_signing_key):
        """With no key anywhere, a token signed with the published value is refused 503: nothing verifies."""
        payload, error = _decode_fetch_claim(_token(_PUBLISHED_KEY))
        assert payload is None
        assert error.status_code == 503

    def test_refused_by_a_started_server_with_no_operator_key(self, no_signing_key):
        """After a server made its own key, a token signed with the published value is refused 401."""
        WebServer(config=_SERVER_CONFIG)
        payload, error = _decode_fetch_claim(_token(_PUBLISHED_KEY))
        assert payload is None
        assert error.status_code == 401

    def test_nothing_is_minted_when_no_key_is_set(self, no_signing_key):
        """With no key anywhere, minting a fetch link raises a RuntimeError naming RR_SIGNING_KEY."""
        with pytest.raises(RuntimeError, match='RR_SIGNING_KEY'):
            _mint()


class TestEphemeralKey:
    """With no operator key, the engine's web server makes one as it is constructed."""

    def test_the_server_publishes_a_random_key(self, no_signing_key):
        """A server with no operator key sets a long random RR_SIGNING_KEY, a different one on each draw."""
        WebServer(config=_SERVER_CONFIG)
        first = os.environ.get('RR_SIGNING_KEY')
        assert first and first != _PUBLISHED_KEY and len(first) >= 48

        # A second process would draw again: nothing about the value is fixed
        del os.environ['RR_SIGNING_KEY']
        WebServer(config=_SERVER_CONFIG)
        assert os.environ.get('RR_SIGNING_KEY') not in (None, '', first)

    def test_an_empty_value_counts_as_unset(self, no_signing_key, monkeypatch):
        """An empty RR_SIGNING_KEY is replaced by a generated key, as an unset one is."""
        monkeypatch.setenv('RR_SIGNING_KEY', '')
        WebServer(config=_SERVER_CONFIG)
        assert len(os.environ['RR_SIGNING_KEY']) >= 48

    def test_a_second_server_in_the_process_keeps_the_key(self, no_signing_key):
        """A second server in the same process keeps the key the first one generated."""
        WebServer(config=_SERVER_CONFIG)
        first = os.environ.get('RR_SIGNING_KEY')
        assert first
        WebServer(config=_SERVER_CONFIG)
        assert os.environ.get('RR_SIGNING_KEY') == first

    def test_a_link_minted_by_the_process_verifies_in_it(self, no_signing_key):
        """A link minted under the generated key verifies in the same process and not under the published value."""
        WebServer(config=_SERVER_CONFIG)
        token = _mint()

        payload, error = _decode_fetch_claim(token)
        assert error is None
        assert payload['path'] == _PATH

        # ...and it was not signed with the value an outsider knows
        with pytest.raises(jwt.InvalidSignatureError):
            jwt.decode(token, _PUBLISHED_KEY, algorithms=['HS256'])

    def test_one_start_up_line_says_so_without_the_key(self, no_signing_key, monkeypatch):
        """Generating the key logs one warning per process that mentions a restart and never the key itself."""
        lines = []
        monkeypatch.setattr('ai.web.server.warning', lambda *args: lines.append(' '.join(str(a) for a in args)))
        WebServer(config=_SERVER_CONFIG)
        WebServer(config=_SERVER_CONFIG)

        said = [line for line in lines if 'RR_SIGNING_KEY' in line]
        assert len(said) == 1, lines
        assert 'restart' in said[0]
        assert os.environ['RR_SIGNING_KEY'] not in said[0]

    def test_a_task_process_gets_no_key(self, no_signing_key):
        """A task process's web server, built without standard endpoints, generates no key."""
        # A task's own web server serves its data channel only: it neither mints nor verifies a link
        WebServer(config=_SERVER_CONFIG, load_env=False, standardEndpoints=False)
        assert 'RR_SIGNING_KEY' not in os.environ


class TestOperatorKey:
    """An operator's RR_SIGNING_KEY is the key, unchanged."""

    def test_the_server_keeps_it_and_says_nothing(self, no_signing_key, monkeypatch):
        """An operator's RR_SIGNING_KEY is kept unchanged and no warning about the key is logged."""
        lines = []
        monkeypatch.setattr('ai.web.server.warning', lambda *args: lines.append(' '.join(str(a) for a in args)))
        monkeypatch.setenv('RR_SIGNING_KEY', _OPERATOR_KEY)
        WebServer(config=_SERVER_CONFIG)

        assert os.environ['RR_SIGNING_KEY'] == _OPERATOR_KEY
        assert not [line for line in lines if 'RR_SIGNING_KEY' in line]

    def test_a_blank_variable_takes_the_key_in_the_dotenv(self, no_signing_key, monkeypatch, tmp_path):
        """A blank RR_SIGNING_KEY in the environment is unset: the key in the engine's .env is used, none is drawn."""
        # The engine reads the .env beside its executable, and this one names the operator's key
        (tmp_path / '.env').write_text(f'RR_SIGNING_KEY={_OPERATOR_KEY}\n', encoding='utf-8')
        monkeypatch.setattr('sys.executable', str(tmp_path / 'engine.exe'))
        monkeypatch.setattr('ai.web.server.load_server_dotenv', server_env.load_server_dotenv)

        # Blank in the environment, as a container spec or a service unit can leave it
        monkeypatch.setenv('RR_SIGNING_KEY', '')
        WebServer(config=_SERVER_CONFIG)
        assert os.environ['RR_SIGNING_KEY'] == _OPERATOR_KEY

    def test_links_are_signed_and_verified_with_it(self, no_signing_key, monkeypatch):
        """Links are signed and verified with the operator's key, and a token under any other key is refused 401."""
        monkeypatch.setenv('RR_SIGNING_KEY', _OPERATOR_KEY)
        WebServer(config=_SERVER_CONFIG)
        token = _mint()

        assert jwt.decode(token, _OPERATOR_KEY, algorithms=['HS256'])['path'] == _PATH
        payload, error = _decode_fetch_claim(token)
        assert error is None and payload['path'] == _PATH

        # A token signed with any other key is still refused
        payload, error = _decode_fetch_claim(_token(_PUBLISHED_KEY))
        assert payload is None and error.status_code == 401
