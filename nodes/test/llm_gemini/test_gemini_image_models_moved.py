# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Gemini's image models left the Gemini LLM node for the Gemini Images node (``image_generate_gemini``).

The two catalogs share no model, every model the Gemini LLM node listed before is still offered by one
of them, and a pipeline whose Gemini LLM node still names an image model is refused at validation by
the node's schema check. Both services are read from the engine (``getServiceDefinition``), so both
nodes must be synced into it.

Run with::

    pytest nodes/test/llm_gemini/test_gemini_image_models_moved.py -v
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from rocketlib import ConfigError, IJson, getServiceDefinition

from nodes.llm_gemini.IValidator import IValidator

LLM_NODE = 'rocketride.llm_gemini'
IMAGE_NODE = 'rocketride.image_generate_gemini'

#: The image models the Gemini LLM node listed until they moved, current and deprecated
MOVED = [
    'models/gemini-nano-banana-3',
    'models/gemini-nano-banana-2.1',
    'models/gemini-3.1-flash-lite-image',
    'models/gemini-3-pro-image',
    'models/gemini-3.1-flash-image',
    'models/gemini-3.1-flash-image-preview',
    'models/gemini-3-pro-image-preview',
    'models/gemini-2.5-flash-image',
]


def _models(provider: str) -> List[str]:
    """The model ids a service's ``model`` selector lists, from the engine's definition."""
    definition = IJson.toDict(getServiceDefinition(provider))
    selector = next(p for p in definition['properties'] if isinstance(p, dict) and p.get('name') == 'model')
    return list(selector['enum'])


def _validator(stored: Dict[str, Any]) -> IValidator:
    """The node's validator over one stored configuration, as the engine builds it in CONFIG mode."""
    validator = IValidator()
    validator.glb = SimpleNamespace(
        controlId='c1',
        id='llm_1',
        name='llm_1',
        logicalType=LLM_NODE,
        physicalType='python',
        capabilities=0,
        connConfig=stored,
    )
    return validator


def test_the_image_models_are_the_image_nodes_and_no_longer_the_llm_nodes():
    images, texts = _models(IMAGE_NODE), _models(LLM_NODE)
    assert set(MOVED) <= set(images)
    assert set(images) & set(texts) == set()


@pytest.mark.parametrize('model', MOVED)
def test_a_pipeline_still_naming_an_image_model_is_refused_at_validation(model):
    with pytest.raises(ConfigError, match='"model" must be one of'):
        _validator({'model': model}).validateConfig()


def test_a_text_model_still_passes_validation():
    _validator({'model': 'models/gemini-helium'}).validateConfig()
