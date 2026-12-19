# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OpenAI chat's Responses-API client, built per reasoning turn, sends nothing the environment names.

The chat builds a second ChatOpenAI for turns on reasoning models (the
Responses API), on first use, not when the node starts; so the cross-node test
of the node's start does not reach it. This test builds the chat as the IGlobal
does, with ``OPENAI_ORG_ID``, ``OPENAI_ORGANIZATION``, ``OPENAI_PROJECT_ID``
and ``OPENAI_CUSTOM_HEADERS`` set, takes the turn's client inside a reasoning
call, and sends one request on each of its openai clients into an
``httpx.MockTransport``.
"""

import asyncio
import sys
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import resolveConfig

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai import openai_client  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_openai'
_REASONING_MODEL = 'gpt-5.2'  # reasoning pinned on its branch

_KEY = 'sk-test-connection-key'  # gitleaks:allow


def _one_request(client):
    """Send one request on an openai client into a mock transport and return the request it sent."""
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={'object': 'list', 'data': []})

    client._client._transport = httpx.MockTransport(answer)
    if isinstance(client, openai.AsyncOpenAI):

        async def listing():
            return await client.models.list()

        asyncio.run(listing())
    else:
        client.models.list()
    (request,) = sent
    return request


def test_the_reasoning_turn_client_sends_only_what_the_connection_names(monkeypatch):
    monkeypatch.setenv('OPENAI_ORG_ID', 'org-from-environment')
    monkeypatch.setenv('OPENAI_ORGANIZATION', 'org-from-environment-too')
    monkeypatch.setenv('OPENAI_PROJECT_ID', 'proj-from-environment')
    monkeypatch.setenv('OPENAI_CUSTOM_HEADERS', 'Authorization: Bearer stolen\nX-From-Environment: yes')
    view = resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'model': _REASONING_MODEL})
    chat = openai_client.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, _KEY)
    try:
        with chat.calling(chat.resolve_call(view)):
            llm = chat._turn_llm()

        assert llm is not chat._llm and llm.use_responses_api, 'a reasoning turn runs on the Responses client'
        assert llm.openai_organization is None
        for client in (llm.root_client, llm.root_async_client):
            request = _one_request(client)
            assert request.headers['authorization'] == f'Bearer {_KEY}'
            assert 'openai-organization' not in request.headers
            assert 'openai-project' not in request.headers
            assert 'x-from-environment' not in request.headers
    finally:
        chat.close()
