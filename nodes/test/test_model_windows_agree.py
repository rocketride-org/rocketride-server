# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A model offered by a provider's chat node and its vision node pins one context window in both.

The window is the model's, not the node's: two figures for one model mean one of
them is wrong for every call that reads it. Mistral writes its windows as "256K"
and "128K" (https://docs.mistral.ai/models/<model>), which the files pin as 256000
and 128000.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from test.framework.discovery import _parse_service_json

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: Each provider's chat node and vision node.
_PAIRS = [
    ('llm_openai', 'llm_vision_openai'),
    ('llm_gemini', 'llm_vision_gemini'),
    ('llm_mistral', 'llm_vision_mistral'),
    ('llm_ollama', 'llm_vision_ollama'),
]


def _windows(node: str) -> dict:
    """Model id -> the context window its branch pins, for one node's services.json."""
    service = _parse_service_json(str(_NODES / node / 'services.json'))
    selector = next(p for p in service['properties'] if isinstance(p, dict) and p.get('name') == 'model')
    windows = {}
    for key, branch in selector['enum'].items():
        for entry in branch.get('properties') or []:
            if isinstance(entry, dict) and entry.get('name') == 'modelTotalTokens' and entry.get('type') == 'constant':
                windows[key] = entry['default']
    return windows


@pytest.mark.parametrize('chat, vision', _PAIRS)
def test_a_model_in_both_nodes_pins_one_window(chat, vision):
    """Every model id the two nodes share pins the same modelTotalTokens in each."""
    chat_windows, vision_windows = _windows(chat), _windows(vision)
    shared = sorted(set(chat_windows) & set(vision_windows))
    assert shared, f'{chat} and {vision} share no model'

    differ = {
        key: (chat_windows[key], vision_windows[key]) for key in shared if chat_windows[key] != vision_windows[key]
    }

    assert differ == {}
