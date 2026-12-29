# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Every LLM node's model branch that takes media names the kinds it takes, and only known ones.

A model branch of an ``llm_`` node's ``services*.json`` declares the media its model reads as
the ``mediaInput`` constant: a non-empty list of ``image``, ``audio`` and ``video``. A model that
takes text only declares none. ``ChatBase.resolve_call`` reads the constant from the call's
settings; how it converts it is tested in packages/ai (``test_native_tools.py``). Here the
constants in the services files are pinned, read from their source.
"""

from pathlib import Path

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _model_branches(services: Path):
    """Each model branch of a node's services.json source, by model id, with its constants."""
    import json5

    definition = json5.loads(services.read_text(encoding='utf-8'))
    for prop in definition.get('properties', []):
        if isinstance(prop, dict) and prop.get('name') == 'model' and isinstance(prop.get('enum'), dict):
            for model, branch in prop['enum'].items():
                constants = {
                    entry['name']: entry.get('default')
                    for entry in branch.get('properties', [])
                    if isinstance(entry, dict) and entry.get('type') == 'constant'
                }
                yield model, constants


def test_every_media_input_constant_names_known_kinds():
    declared = {}
    for services in sorted(_NODES.glob('llm_*/services*.json')):
        for model, constants in _model_branches(services):
            if 'mediaInput' in constants:
                declared[(services.parent.name, model)] = constants['mediaInput']

    assert declared, 'no model branch names the media its model takes'
    for where, kinds in declared.items():
        assert isinstance(kinds, list) and kinds and set(kinds) <= {'image', 'audio', 'video'}, where
    assert declared[('llm_anthropic', 'claude-sonnet-4-6')] == ['image']
    assert ('llm_openai', 'gpt-oss-120b') not in declared and ('llm_anthropic', 'custom') not in declared
