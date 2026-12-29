# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Gemini's image models left the Gemini LLM node for the Gemini Images node (``image_generate_gemini``).

The two catalogs share no model, and every image model the Gemini LLM node listed before is offered by
the Gemini Images node. The LLM node's side (it lists and accepts none of them) is checked in
``llm_gemini/test_gemini_image_models_moved.py``, which holds the list. Both services are read from the
engine (``getServiceDefinition``), so both nodes must be synced into it.

Run with::

    pytest nodes/test/generate_gemini/test_image_models_moved_here.py -v
"""

from __future__ import annotations

from ..llm_gemini.test_gemini_image_models_moved import LLM_NODE, MOVED, catalog_models

IMAGE_NODE = 'rocketride.image_generate_gemini'


def test_the_image_models_are_the_image_nodes_and_no_longer_the_llm_nodes():
    images, texts = catalog_models(IMAGE_NODE), catalog_models(LLM_NODE)
    assert set(MOVED) <= set(images)
    assert set(images) & set(texts) == set()
