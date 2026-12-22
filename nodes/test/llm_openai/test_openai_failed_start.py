# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""An OpenAI chat that fails to build closes the HTTP clients it built.

The engine calls no endGlobal after a failed start, so a chat whose
construction fails part way closes what it opened itself: both clients when
the chat object fails, and the sync client when the async one cannot be built.
These tests build the real chat on the control's resolved view, as the IGlobal
does, with the failing step replaced; nothing is sent.
"""

import sys
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai import openai_client  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_openai'
_MODEL = 'gpt-4o'

#: The key of the node's OpenAI connection.
_KEY = 'sk-test-connection-key'  # gitleaks:allow


def _view():
    """The control's resolved view, as the IGlobal hands it to the chat."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': _MODEL}).restricted(refuse_params=True)


def _recorded(real, built):
    """A client factory that keeps every client ``real`` builds in ``built``."""

    def build(**kwargs):
        client = real(**kwargs)
        built.append(client)
        return client

    return build


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    built = []
    monkeypatch.setattr(openai_client, 'DefaultHttpxClient', _recorded(openai_client.DefaultHttpxClient, built))
    monkeypatch.setattr(
        openai_client, 'DefaultAsyncHttpxClient', _recorded(openai_client.DefaultAsyncHttpxClient, built)
    )

    def refused(**kwargs):
        """The LangChain object failing to build once it has been given the chat's clients."""
        raise RuntimeError('the chat could not be built')

    monkeypatch.setattr(openai_client, 'ChatOpenAI', refused)

    with pytest.raises(RuntimeError, match='could not be built'):
        openai_client.Chat(_LOGICAL_TYPE, _view(), {}, _KEY)

    assert len(built) == 2, built
    assert built[0].is_closed, 'the failed start left its client open'
    assert built[1].is_closed, 'the failed start left its async client open'


def test_a_failed_async_client_closes_the_client_built_before_it(monkeypatch):
    """The async client fails to build after the sync one exists: the failed start closes the sync client."""
    built = []
    monkeypatch.setattr(openai_client, 'DefaultHttpxClient', _recorded(openai_client.DefaultHttpxClient, built))

    def refused(**kwargs):
        """An async client that cannot be built."""
        raise RuntimeError('the async client could not be built')

    monkeypatch.setattr(openai_client, 'DefaultAsyncHttpxClient', refused)

    with pytest.raises(RuntimeError, match='async client could not be built'):
        openai_client.Chat(_LOGICAL_TYPE, _view(), {}, _KEY)

    (client,) = built
    assert client.is_closed, 'the failed start left its client open'
