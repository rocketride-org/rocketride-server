# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A failed NER model call fails the call; it used to return [], the same as a text with no entities."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture
def recognizer(monkeypatch):
    """The checked-out recognizer, loaded with the model loader stubbed (no weights, no model server)."""
    loader = types.ModuleType('ai.common.models.transformers')
    loader.pipeline = lambda **kwargs: None
    monkeypatch.setitem(sys.modules, 'ai.common.models.transformers', loader)

    source = Path(__file__).parents[1] / 'src' / 'nodes' / 'ner' / 'ner_recognizer.py'
    spec = importlib.util.spec_from_file_location('ner_recognizer_errors', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.NERRecognizer.__new__(module.NERRecognizer)


def test_a_failed_model_call_raises_instead_of_returning_no_entities(recognizer):
    """The model server is down: the error reaches the caller instead of an empty entity list."""

    def stub_pipeline(inputs):
        """Stand in for a model server that is down."""
        raise ConnectionError('model server unreachable')

    recognizer.ner_pipeline = stub_pipeline
    with pytest.raises(ConnectionError, match='unreachable'):
        recognizer.extract_entities('Alice works at Acme', 0.9)
