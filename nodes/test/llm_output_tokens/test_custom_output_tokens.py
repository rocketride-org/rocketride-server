# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The output limit can be set on a custom model, wherever the node uses it.

Each LLM node sends ``modelOutputTokens`` to its provider as the reply's length limit
(``max_tokens``). Built-in models pin their own limit as a constant of their branch.
A custom model (the "custom" branch of the model selector, where the user types the
model id) carries an editable limit of its own, defaulting to the node's default
model's limit, so a custom model that sets nothing keeps the limit it always had
rather than ChatBase's 4,096 fallback, which a reasoning model can spend entirely
on thinking and return nothing.

These tests check, through the OpenAI node's real startup path on the engine-resolved
schema, that a value typed in the form reaches the request and that a custom model
without one keeps the default model's limit. That every custom branch declares the
field is checked for every LLM node by test/test_llm_custom_branch.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

import rocketlib
from rocketlib.config import resolveConfig

from test.framework.discovery import _parse_service_json

_NODES = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(_NODES) in sys.path:
    sys.path.remove(str(_NODES))
sys.path.insert(0, str(_NODES))

from llm_openai import openai_client  # noqa: E402


class _RecordingClient:
    """Stand-in for the OpenAI clients that records what it was built with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _sent(monkeypatch, conn_config: dict) -> tuple:
    """Run one call of the OpenAI node: (its model, the output limit its request carries).

    The chat is built the way its IGlobal builds it (the stored config resolved,
    the per-call leaves refused); the call's settings are that config, as for a
    call that sets no parameter. The limit is max_tokens, or
    max_completion_tokens for reasoning models.
    """
    monkeypatch.setattr(openai_client, 'ChatOpenAI', _RecordingClient)
    monkeypatch.setattr(openai_client, 'OpenAI', _RecordingClient)
    schema = rocketlib.getServiceSchema('rocketride.llm_openai')
    assert schema is not None, 'llm_openai is not registered with the engine'
    view = resolveConfig(schema, conn_config)

    chat = openai_client.Chat('llm_openai', view.restricted(refuse_params=True), {}, 'sk-test-connection-key')
    with chat.calling(chat.resolve_call(view)):
        kwargs = chat.call_kwargs()
    return kwargs['model'], kwargs.get('max_tokens') or kwargs.get('max_completion_tokens')


_CUSTOM = {'customModel': 'my-model', 'modelTotalTokens': 200000}


def _service(service_file: str) -> dict:
    service = _parse_service_json(str(_NODES / service_file))
    assert service is not None
    return service


def _model_selector(service: dict) -> dict | None:
    """The ``model`` selector of a converted definition, or None when the model is a plain leaf."""
    for prop in service.get('properties') or []:
        if isinstance(prop, dict) and prop.get('name') == 'model' and isinstance(prop.get('enum'), dict):
            return prop
    return None


def _default_output_limit() -> int:
    """The default model's pinned output limit, which the custom branch inherits."""
    service = _service('llm_openai/services.json')
    selector = _model_selector(service)
    branch = selector['enum'][selector['default']]
    return next(
        p['default'] for p in branch['properties'] if isinstance(p, dict) and p.get('name') == 'modelOutputTokens'
    )


def test_a_value_from_the_form_reaches_the_request(monkeypatch):
    """Custom OpenAI model, output limit 32,000 typed in the form: the request carries it."""
    _, limit = _sent(monkeypatch, {'model': 'custom', 'custom': {**_CUSTOM, 'modelOutputTokens': 32000}})
    assert limit == 32000


def test_a_custom_model_without_a_value_keeps_the_default_models_limit(monkeypatch):
    """Nothing set in the form: the default model's limit applies, clamped to the custom window."""
    _, limit = _sent(monkeypatch, {'model': 'custom', 'custom': dict(_CUSTOM)})
    assert limit == min(_default_output_limit(), _CUSTOM['modelTotalTokens'])
