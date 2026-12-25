# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""An Ollama model that thinks by default is sent the values that let it answer.

A local reasoning model loops at temperature 0 and can spend its whole output
budget thinking, so the node sends it temperature 1.0 and low reasoning effort,
and every other model temperature 0. Qwen 4 thinks by default
(https://ollama.com/library/qwen4, "thinking"), listed as ``qwen4:latest`` or
pulled under another tag and given as a Custom model.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

pytest.importorskip('langchain_openai')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_ollama', 'ollama.py'
)


def _request(config):
    """The values the node's driver binds onto a request for the call ``config`` resolves to."""
    view = resolveConfig(rocketlib.getServiceSchema('rocketride.llm_ollama'), config)
    spec = importlib.util.spec_from_file_location('_llm_ollama_reasoning_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The Ollama connection's default server: no request is sent
    schema = rocketlib.getServiceSchema('rocketride.llm_ollama')
    chat = module.Chat('llm_ollama', resolveConfig(schema, {}), {}, 'http://localhost:11434/v1')
    try:
        with chat.calling(chat.resolve_call(view)):
            return chat.call_kwargs()
    finally:
        chat.close()


@pytest.mark.parametrize(
    'config',
    [
        {'model': 'qwen4:latest'},
        {'model': 'custom', 'custom': {'customModel': 'qwen4:35b-a3b', 'modelTotalTokens': 1000000}},
    ],
)
def test_qwen_4_is_sent_the_values_a_reasoning_model_needs(config):
    """Qwen 4, listed or under another tag, gets temperature 1.0 and low reasoning effort."""
    kwargs = _request(config)

    assert kwargs['temperature'] == 1.0
    assert kwargs['reasoning_effort'] == 'low'


def test_the_default_model_is_sent_the_values_a_reasoning_model_needs():
    """The node's default (Qwen3.8-27B) thinks by default: temperature 1.0 and low reasoning effort."""
    kwargs = _request({})

    assert kwargs['model'] == 'qwen3.8:latest'
    assert kwargs['temperature'] == 1.0
    assert kwargs['reasoning_effort'] == 'low'


def test_a_model_that_does_not_reason_keeps_temperature_zero():
    """Gemma 4 thinks only when asked: temperature 0, no reasoning effort."""
    kwargs = _request({'model': 'gemma4:12b'})

    assert kwargs['model'] == 'gemma4:12b'
    assert kwargs['temperature'] == 0
    assert 'reasoning_effort' not in kwargs
