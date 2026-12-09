"""
conftest.py — pytest fixtures and configuration for tools/sync_models/test/.

Provides:
  - sys.path setup so tools/sync_models/src/ modules are importable
  - mock_provider_api fixture for offline tests
  - sample_services_json fixture for patcher tests

Per-provider skip markers live in markers.py so they can be imported
directly by test modules without the 'conftest not on sys.path' problem.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Dict, Any, List
from unittest.mock import MagicMock

import pytest


# A store of the run's own. Without RR_STORE_URL the server code keeps its store under the
# user's home (~/.rocketlib/store), the developer's own. The same lines sit in the conftest.py
# of every pytest root, since no module is importable from all of them: packages/ai/tests,
# nodes/test, packages/client-python/tests, packages/client-mcp/tests,
# packages/server/engine-lib/rocketlib-python/tests, tools/contract_checks/test,
# tools/sync_models/test and tests/.
def _own_store() -> str:
    """Name a fresh, empty store for the run when the runner named none; return it, or '' when the runner did.

    Set in os.environ as this conftest loads, before xdist starts its workers, so the
    workers and every process a test starts inherit it. A value the runner set is kept.
    """
    import os
    import tempfile

    if os.environ.get('RR_STORE_URL'):
        return ''
    os.environ['RR_STORE_URL'] = 'filesystem://' + Path(tempfile.mkdtemp(prefix='rr-test-store-')).as_posix()
    return os.environ['RR_STORE_URL']


_OWN_STORE = _own_store()


@pytest.hookimpl(trylast=True, specname='pytest_configure')
def pytest_configure_own_store(config: pytest.Config) -> None:
    """Say once, at the top of the run, which store it uses when this conftest named it."""
    reporter = config.pluginmanager.get_plugin('terminalreporter')
    if _OWN_STORE and reporter is not None:
        reporter.write_line(f'RR_STORE_URL={_OWN_STORE} (a fresh store of this run; set RR_STORE_URL to name another)')


# ---------------------------------------------------------------------------
# Path setup — must happen before any tools/sync_models/src imports
# ---------------------------------------------------------------------------

_TOOLS_TEST = Path(__file__).parent
_TOOLS_SRC = _TOOLS_TEST.parent / 'src'

for _p in [str(_TOOLS_SRC), str(_TOOLS_TEST)]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Load .env from repo root so ROCKETRIDE_<PROVIDER>_KEY vars are available.
# This must run before markers.py is imported (skipif conditions are
# evaluated at import time).
try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None  # type: ignore[assignment]

if load_dotenv is not None:
    try:
        load_dotenv(_TOOLS_TEST.parent.parent.parent / '.env')
    except OSError as exc:
        import warnings

        warnings.warn(f'Could not load .env: {exc}', stacklevel=1)

# ---------------------------------------------------------------------------
# Mock provider API helper
# ---------------------------------------------------------------------------


def _make_model(model_id: str, context_window: int | None = None) -> MagicMock:
    """Create a mock model object as returned by SDK list() calls."""
    m = MagicMock()
    m.id = model_id
    m.context_window = context_window
    return m


def _make_model_list(model_ids: List[str]) -> MagicMock:
    """Create a mock response from client.models.list()."""
    response = MagicMock()
    response.data = [_make_model(mid) for mid in model_ids]
    return response


@pytest.fixture
def mock_openai_models() -> List[str]:
    """Canned list of OpenAI model IDs for offline tests."""
    return [
        'gpt-4o',
        'gpt-4o-mini',
        'gpt-5',
        'gpt-5-mini',
        'o3',
        'o3-mini',
        # non-chat models that should be filtered out
        'text-embedding-3-small',
        'dall-e-3',
        'whisper-1',
        'tts-1',
    ]


@pytest.fixture
def mock_anthropic_models() -> List[str]:
    """Canned list of Anthropic model IDs for offline tests."""
    return [
        'claude-sonnet-4-6-20250514',
        'claude-opus-4-6-20250514',
        'claude-haiku-4-5-20251001',
        'claude-3-5-sonnet-20241022',
    ]


@pytest.fixture
def mock_provider_client(mock_openai_models) -> MagicMock:
    """
    Return a mock SDK client whose .models.list() returns the canned OpenAI model list.

    Also mocks .chat.completions.create() to succeed (smoke test pass).
    """
    client = MagicMock()
    client.models.list.return_value = _make_model_list(mock_openai_models)

    completion = MagicMock()
    completion.choices = [MagicMock()]
    client.chat.completions.create.return_value = completion

    return client


# ---------------------------------------------------------------------------
# Sample services.json fixture
# ---------------------------------------------------------------------------

_SAMPLE_SERVICES_JSON = """\
{
\t// Node configuration
\t"title": "Test LLM",
\t"protocol": "llm_test://",
\t"classType": ["llm"],
\t//
\t// The model selector: one branch per model, keyed by model id
\t//
\t"properties": [
\t\t{
\t\t\t"name": "model",
\t\t\t"type": "string",
\t\t\t"title": "Model",
\t\t\t"default": "test-model-a",
\t\t\t"enum": {
\t\t\t\t// The catalogue's models
\t\t\t\t"test-model-a": {
\t\t\t\t\t"title": "Test Model A",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 16384 },
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 4096 }
\t\t\t\t\t]
\t\t\t\t},
\t\t\t\t"test-model-b": {
\t\t\t\t\t"title": "Test Model B",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 32768 }, // hand-checked
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 4096 }
\t\t\t\t\t]
\t\t\t\t},
\t\t\t\t"custom": {
\t\t\t\t\t"title": "Custom model",
\t\t\t\t\t"properties": ["llm_test.customModel"]
\t\t\t\t}
\t\t\t}
\t\t}
\t],
\t//
\t// The old profiles, which old pipes convert from
\t//
\t"legacy": {
\t\t"selector": "profile",
\t\t"default": "test-a",
\t\t"profiles": {
\t\t\t"test-a": { "title": "Test Model A", "model": "test-model-a", "modelTotalTokens": 16384 }
\t\t}
\t}
}
"""


@pytest.fixture
def sample_services_json_file():
    """
    Write a minimal services file in the B6 node format, with comments, to a temp file.

    Yields the file path; cleans up after the test.
    """
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False, encoding='utf-8') as fh:
        fh.write(_SAMPLE_SERVICES_JSON)
        path = fh.name
    yield path
    os.unlink(path)


@pytest.fixture
def current_profiles() -> Dict[str, Any]:
    """Profiles in the merger's shape, keyed by model id (the provider marked as their source)."""
    return {
        'test-model-a': {
            'title': 'Test Model A',
            'model': 'test-model-a',
            'modelSource': 'provider',
            'modelTotalTokens': 16384,
            'modelOutputTokens': 4096,
            'apikey': '',
        },
        'test-model-b': {
            'title': 'Test Model B',
            'model': 'test-model-b',
            'modelSource': 'provider',
            'modelTotalTokens': 32768,
            'modelOutputTokens': 4096,
            'apikey': '',
        },
    }


@pytest.fixture
def title_mappings() -> Dict[str, str]:
    """Minimal title mappings for offline tests."""
    return {
        'gpt-': 'GPT-',
        'claude-': 'Claude ',
        'gemini-': 'Gemini ',
        'test-': 'Test ',
    }
