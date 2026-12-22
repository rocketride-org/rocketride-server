# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Nebius preset leaves a reasoning model room to reason and answer.

Nemotron 3.5 Lightning (the preset's default) reasons, and Nebius lists reasoning as
"Available" (https://nebius.com/models/nvidia/Nemotron-3_5-Lightning). Its maker says
thinking is on by default and that "the tokens consumed by the reasoning trace and the
tokens consumed by the visible answer both count against ``max_tokens``"; a cap the
reasoning fills returns "no final answer"
(https://docs.nvidia.com/nim/large-language-models/2.0.10/get-started/advanced/get-started-nemotron-3.5-lightning.html).
DeepSeek V4 thinks by default and declares a 384K maximum output
(https://api-docs.deepseek.com/quick_start/pricing). Each of these branches in
services.nebius.json pins its output window and its ``reasoning`` flag; the request
sends that window. A retired model keeps the node's 4,096. The settings are the
engine's, from that file; the request values are what the node binds onto its
LangChain client (no request is sent).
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

from llm_openai_api import openai_client  # noqa: E402

_NEBIUS = 'rocketride.llm_nebius'


def _request(model):
    """The values a request for ``model`` (None: the preset's default) binds, and whether the call reasons."""
    view = resolveConfig(rocketlib.getServiceSchema(_NEBIUS), {'model': model} if model else {})
    chat = openai_client.Chat(
        _NEBIUS, view.restricted(refuse_params=True), {}, 'sk-test-connection-key', 'http://127.0.0.1:9/v1'
    )
    try:
        with chat.calling(chat.resolve_call(view)):
            return chat.call_kwargs(), chat.call.reasoning
    finally:
        chat.close()


def test_the_default_model_has_room_to_reason_and_answer():
    """Nemotron 3.5 Lightning is sent 131,072 and is treated as a reasoning model."""
    request, reasoning = _request(None)

    assert request['model'] == 'nvidia/Nemotron-3_5-Lightning'
    assert request['max_tokens'] == 131072
    assert reasoning is True


@pytest.mark.parametrize('model', ['deepseek-ai/DeepSeek-V4.1-Flash-1017', 'deepseek-ai/DeepSeek-V4-Pro-0813'])
def test_deepseek_v4_has_its_declared_output_window(model):
    """DeepSeek V4 thinks by default: it is sent DeepSeek's 384,000."""
    request, reasoning = _request(model)

    assert request['max_tokens'] == 384000
    assert reasoning is True


def test_a_retired_model_keeps_the_nodes_cap():
    """Llama 3.3 70B reasons not, and keeps 4,096."""
    request, reasoning = _request('meta-llama/Llama-3.3-70B-Instruct')

    assert request['max_tokens'] == 4096
    assert reasoning is False
