"""
Live API tests for the sync script.

These tests call the real provider APIs to verify that every non-deprecated
profile in services.json has a model ID that still exists in the live API.

All tests are skipped when the required API key environment variable is not set.

Run with all keys:
  pytest tools/sync_models/test/test_sync_live.py

Run for a single provider:
  ROCKETRIDE_OPENAI_KEY=sk-... pytest tools/sync_models/test/test_sync_live.py -k openai
"""

from __future__ import annotations

import os
import warnings
from pathlib import Path
from typing import Dict, Any, Set

import pytest

# markers.py is a regular module in tools/sync_models/test/ (importable unlike conftest)
from markers import (
    requires_openai,
    requires_anthropic,
    requires_gemini,
    requires_mistral,
    requires_deepseek,
    requires_xai,
    requires_perplexity,
    requires_qwen,
    requires_minimax,
    requires_baidu_qianfan,
    requires_glm,
    requires_gmi_cloud,
    requires_nebius,
)
from core.patcher import get_profiles

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).parent.parent.parent.parent


def _load_profiles(node_name: str, file_name: str = 'services.json') -> Dict[str, Any]:
    """
    Load all non-deprecated profiles from one of a node's services files.

    Args:
        node_name: Node directory name
        file_name: Services file inside it (a node may define several services)

    Returns:
        Profile key → profile dict
    """
    path = _REPO_ROOT / 'nodes' / 'src' / 'nodes' / node_name / file_name
    all_profiles = get_profiles(str(path))
    return {key: p for key, p in all_profiles.items() if isinstance(p, dict) and not p.get('deprecated')}


# Sources where a missing model ID is an error vs a warning.
_ERROR_SOURCES = frozenset({'provider', 'manual'})


def _check_missing_models(
    profiles: Dict[str, Any],
    live_ids: Set[str],
    node_label: str,
) -> None:
    """
    Check that model IDs in profiles exist in the live API.

    - modelSource "provider" or "manual" (or absent): missing ID → test failure.
    - Any other source (e.g. "openrouter", "litellm"): missing ID → warning only.
    """
    error_missing: Set[str] = set()
    warn_missing: Set[str] = set()

    for profile in profiles.values():
        model = profile.get('model')
        if not model or model in live_ids:
            continue
        source = profile.get('modelSource', 'manual')
        if source in _ERROR_SOURCES:
            error_missing.add(model)
        else:
            warn_missing.add(model)

    if warn_missing:
        warnings.warn(
            f'{node_label}: model IDs not found in live API (modelSource is not provider/manual — non-critical): {sorted(warn_missing)}',
            UserWarning,
            stacklevel=3,
        )

    assert not error_missing, (
        f'These {node_label} model IDs (modelSource: provider/manual) are in services.json but not in the live API: {sorted(error_missing)}'
    )


def _fetch_openai_model_ids(api_key: str, base_url: str | None = None) -> Set[str]:
    """
    List model IDs from an OpenAI-compatible API.

    Args:
        api_key: API key for that endpoint
        base_url: Endpoint base URL; None for OpenAI itself

    Returns:
        Set of model IDs
    """
    import openai

    kwargs = {'api_key': api_key}
    if base_url:
        kwargs['base_url'] = base_url
    client = openai.OpenAI(**kwargs)
    return {m.id for m in client.models.list().data}


def _fetch_anthropic_model_ids(api_key: str) -> Set[str]:
    """
    List model IDs from the Anthropic API.

    Args:
        api_key: Anthropic API key

    Returns:
        Set of model IDs
    """
    import anthropic

    client = anthropic.Anthropic(api_key=api_key)
    return {m.id for m in client.models.list().data}


def _fetch_gemini_model_ids(api_key: str) -> Set[str]:
    """
    List model names from the Gemini API.

    Args:
        api_key: Google AI Studio API key

    Returns:
        Set of model names (with the ``"models/"`` prefix)
    """
    from google import genai  # type: ignore[import]

    client = genai.Client(api_key=api_key)
    return {m.name for m in client.models.list()}


def _compat(base_url: str):
    """
    Lister for an OpenAI-compatible endpoint.

    Args:
        base_url: The endpoint's base URL

    Returns:
        A function from an API key to the endpoint's model IDs
    """
    return lambda api_key: _fetch_openai_model_ids(api_key, base_url)


def _fetch_gemini_bare_ids(api_key: str) -> Set[str]:
    """Gemini model names without the ``"models/"`` prefix, as accessibility_describe stores them."""
    return {model_id.removeprefix('models/') for model_id in _fetch_gemini_model_ids(api_key)}


def _case(node: str, env_var: str, marker, fetch, file_name: str = 'services.json', label: str | None = None):
    """
    One node's live check: its services file, the key it needs, and how its provider lists models.

    Args:
        node: Node directory name
        env_var: Environment variable holding the provider key
        marker: The skip marker for that key
        fetch: Function from an API key to the live model IDs
        file_name: Services file inside the node directory
        label: Name in the report and the test ID; the node name by default

    Returns:
        A pytest param
    """
    label = label or node
    return pytest.param(label, node, file_name, env_var, fetch, marks=marker, id=label)


_MISTRAL = _compat('https://api.mistral.ai/v1')

_CASES = [
    _case('llm_openai', 'ROCKETRIDE_OPENAI_KEY', requires_openai, _fetch_openai_model_ids),
    _case('embedding_openai', 'ROCKETRIDE_OPENAI_KEY', requires_openai, _fetch_openai_model_ids),
    _case('llm_vision_openai', 'ROCKETRIDE_OPENAI_KEY', requires_openai, _fetch_openai_model_ids),
    _case('llm_anthropic', 'ROCKETRIDE_ANTHROPIC_KEY', requires_anthropic, _fetch_anthropic_model_ids),
    _case('llm_gemini', 'ROCKETRIDE_GEMINI_KEY', requires_gemini, _fetch_gemini_model_ids),
    _case('llm_vision_gemini', 'ROCKETRIDE_GEMINI_KEY', requires_gemini, _fetch_gemini_model_ids),
    _case('accessibility_describe', 'ROCKETRIDE_GEMINI_KEY', requires_gemini, _fetch_gemini_bare_ids),
    _case('llm_mistral', 'ROCKETRIDE_MISTRAL_KEY', requires_mistral, _MISTRAL),
    _case('llm_vision_mistral', 'ROCKETRIDE_MISTRAL_KEY', requires_mistral, _MISTRAL),
    _case('llm_deepseek', 'ROCKETRIDE_DEEPSEEK_KEY', requires_deepseek, _compat('https://api.deepseek.com')),
    _case('llm_xai', 'ROCKETRIDE_XAI_KEY', requires_xai, _compat('https://api.x.ai/v1')),
    _case('llm_perplexity', 'ROCKETRIDE_PERPLEXITY_KEY', requires_perplexity, _compat('https://api.perplexity.ai')),
    _case(
        'llm_qwen',
        'ROCKETRIDE_QWEN_KEY',
        requires_qwen,
        _compat('https://dashscope-intl.aliyuncs.com/compatible-mode/v1'),
    ),
    _case('llm_minimax', 'ROCKETRIDE_MINIMAX_KEY', requires_minimax, _compat('https://api.minimax.io/v1')),
    _case(
        'llm_baidu_qianfan',
        'ROCKETRIDE_BAIDU_QIANFAN_KEY',
        requires_baidu_qianfan,
        _compat('https://qianfan.baidubce.com/v2'),
    ),
    _case('llm_glm', 'ROCKETRIDE_GLM_KEY', requires_glm, _compat('https://api.z.ai/api/paas/v4')),
    _case('llm_gmi_cloud', 'ROCKETRIDE_GMI_CLOUD_KEY', requires_gmi_cloud, _compat('https://api.gmi-serving.com/v1')),
    _case(
        'llm_openai_api',
        'ROCKETRIDE_NEBIUS_KEY',
        requires_nebius,
        _compat('https://api.tokenfactory.nebius.com/v1/'),
        file_name='services.nebius.json',
        label='llm_nebius',
    ),
]


@pytest.mark.parametrize('label, node, file_name, env_var, fetch', _CASES)
def test_profiles_exist_in_api(label, node, file_name, env_var, fetch):
    """Every non-deprecated profile model ID of the node must be in its provider's live API."""
    profiles = _load_profiles(node, file_name)
    if node == 'llm_deepseek':
        # Ollama-style "model:size" IDs are local models, not DeepSeek cloud ones
        profiles = {k: p for k, p in profiles.items() if ':' not in p.get('model', '')}
    _check_missing_models(profiles, fetch(os.environ[env_var]), label)
