# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Pins the sync on the B6 node format: models are the branches of the ``model`` selector (R271).

- The writer: in place, comments and formatting kept, new branches appended in
  sorted order, retired ones marked `` (deprecated)``, nothing deleted, ``custom``
  never touched, nothing but constants written into a branch.
- The round trip: a sync applied to a copy of a real services file keeps its
  comments and ``legacy`` block, still converts every old pipe the same way,
  resolves the new branch, and a second run changes nothing.
- The holds: a node whose branches each need a leaf the sync does not write
  takes no new model from it.

Run: pytest tools/sync_models/test/test_model_selector.py
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any, Dict, List

import json5
import pytest

import sync_models
from core import merger, patcher
from core.patcher import FormatError, get_profiles, patch, read_selector
from core.smoke import SmokeResult
from providers import base
from providers.base import CloudProvider

_REPO_ROOT = Path(__file__).resolve().parents[3]
_KEY_ENV = 'SYNC_MODELS_TEST_SELECTOR_KEY'


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No network: an empty, already-loaded OpenRouter cache, and every smoke call passes."""
    monkeypatch.setattr(merger, '_OPENROUTER_CACHE', {})
    monkeypatch.setattr(base, 'smoke_run', lambda *_args: SmokeResult('pass'))
    monkeypatch.setenv(_KEY_ENV, 'key')


def _copy(tmp_path: Path, provider: str) -> Path:
    """A copy of a registered provider's services file, at its own path under ``tmp_path``."""
    rel = sync_models._SERVICES_JSON_PATHS.get(provider) or f'nodes/src/nodes/{provider}/services.json'
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_REPO_ROOT / rel, target)
    return target


def _write(tmp_path: Path, text: str) -> Path:
    """A services file holding ``text``."""
    path = tmp_path / 'services.json'
    path.write_bytes(text.encode('utf-8'))
    return path


def _enum(path: Path) -> Dict[str, Any]:
    """The branches of a file's model selector, as data."""
    data = json5.loads(path.read_text(encoding='utf-8'))
    for entry in data['properties']:
        if isinstance(entry, dict) and entry.get('name') == 'model':
            return entry['enum']
        if entry == 'model':
            return data['propertyDefinitions']['model']['enum']
    raise AssertionError('no model selector')


def _outside(path_or_text) -> tuple:
    """The text before and after the selector's branches."""
    text = path_or_text.read_text(encoding='utf-8') if isinstance(path_or_text, Path) else path_or_text
    start, end = patcher.ModelSelector('x', text).span
    return text[:start], text[end:]


class _Listing(CloudProvider):
    """A provider whose API lists the models it is given; the client is never used."""

    provider_name = 'llm_test_listing'

    def __init__(self, models: List[Dict[str, Any]]):
        """
        Args:
            models: What the provider's model list returns
        """
        super().__init__({'env_var': _KEY_ENV})
        self._models = models

    def make_client(self, api_key: str) -> object:
        """Return a stand-in; the smoke call is patched."""
        return object()

    def fetch_models(self, client: object) -> List[Dict[str, Any]]:
        """Return the listing."""
        return [dict(model) for model in self._models]


def _sync(path: Path, models: List[Dict[str, Any]], apply: bool = True, protected=None):
    """Run a provider-sourced sync with discovery on, through the file's selector."""
    node = read_selector(str(path))
    return _Listing(models).sync(
        current_profiles=node.profiles(),
        title_mappings={},
        output_token_overrides={},
        default_output_tokens=4096,
        extra_profile_fields={'apikey': '', 'base_url': 'https://example.invalid/v1', 'serverbase': 'x'},
        apply=apply,
        services_json_path=str(path),
        model_sources=['provider'],
        enable_discovery=True,
        global_protected_profiles=protected or ['custom'],
        node=node,
    )


# =============================================================================
# The writer
# =============================================================================

_TWO_BRANCHES = """{
\t"classType": ["llm"],
\t"properties": [
\t\t{
\t\t\t"name": "model",
\t\t\t"enum": {
\t\t\t\t"m-b": {
\t\t\t\t\t"title": "M B",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 1000 }, // checked by hand
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 100 },
\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }
\t\t\t\t\t]
\t\t\t\t},
\t\t\t\t"custom": { "title": "Custom model", "properties": ["x.customModel"] },
\t\t\t\t"m-a": {
\t\t\t\t\t"title": "M A",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 2000 },
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 200 }
\t\t\t\t\t]
\t\t\t\t}
\t\t\t}
\t\t}
\t],
\t"legacy": { "profiles": { "old": { "model": "m-a" } } }
}
"""


def _new(model_id: str, total: int = 4000, **extra) -> Dict[str, Any]:
    """A new profile as the merger builds one."""
    return {'title': model_id.upper(), 'model': model_id, 'modelTotalTokens': total, 'modelOutputTokens': 400, **extra}


class TestBranchWriter:
    def test_new_branches_follow_the_last_model_in_sorted_order(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles.update({'m-z': _new('m-z'), 'm-c': _new('m-c')})
        patch(str(path), profiles)
        assert list(_enum(path)) == ['m-b', 'custom', 'm-a', 'm-c', 'm-z']

    def test_a_repeated_write_is_byte_identical(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles.update({'m-z': _new('m-z'), 'm-c': _new('m-c')})
        profiles['m-b']['deprecated'] = True
        first = patch(str(path), profiles)
        assert patch(str(path), copy.deepcopy(profiles)) == first
        assert patch(str(path), get_profiles(str(path))) == first
        assert path.read_text(encoding='utf-8') == first

    def test_a_retired_model_is_marked_once_and_kept(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-b']['deprecated'] = True
        patch(str(path), profiles)
        patch(str(path), get_profiles(str(path)))
        assert _enum(path)['m-b']['title'] == 'M B (deprecated)'
        assert get_profiles(str(path))['m-b'] == {**profiles['m-b'], 'title': 'M B'}

    def test_a_branch_left_out_is_never_deleted(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        patch(str(path), {})
        patch(str(path), {'m-c': _new('m-c')})
        assert list(_enum(path)) == ['m-b', 'custom', 'm-a', 'm-c']

    def test_custom_is_never_touched(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        before = _enum(path)['custom']
        profiles = get_profiles(str(path))
        profiles['custom'] = {'title': 'Changed', 'model': 'custom', 'modelTotalTokens': 1, 'deprecated': True}
        patch(str(path), profiles)
        assert _enum(path)['custom'] == before

    def test_a_protected_branch_is_never_marked(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-b']['deprecated'] = True
        profiles['m-b']['modelTotalTokens'] = 1500
        patch(str(path), profiles, protected_profile_keys={'m-b'})
        assert _enum(path)['m-b']['title'] == 'M B'
        assert get_profiles(str(path))['m-b']['modelTotalTokens'] == 1500

    def test_nothing_but_constants_reaches_a_branch(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        extra = {'apikey': 'sk-x', 'base_url': 'https://x', 'serverbase': 'https://y', 'migration': 'm', 'tier': 1}
        profiles['m-c'] = _new('m-c', capabilities={'reasoning': True}, modelSource='openrouter', **extra)
        profiles['m-a'].update(extra)
        patch(str(path), profiles)
        assert _enum(path)['m-c'] == {
            'title': 'M-C',
            'properties': [
                {'name': 'modelTotalTokens', 'type': 'constant', 'default': 4000},
                {'name': 'modelOutputTokens', 'type': 'constant', 'default': 400},
                {'name': 'reasoning', 'type': 'constant', 'default': True},
            ],
        }
        text = path.read_text(encoding='utf-8')
        assert not any(value in text for value in ('sk-x', 'https://x', 'https://y', 'openrouter'))

    def test_comments_and_formatting_outside_the_edits_are_kept(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-a']['modelTotalTokens'] = 2500
        result = patch(str(path), profiles)
        assert result == _TWO_BRANCHES.replace('"default": 2000', '"default": 2500')

    def test_a_missing_limit_is_inserted_in_place(self, tmp_path):
        path = _write(
            tmp_path,
            _TWO_BRANCHES.replace(
                ',\n\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 200 }', ''
            ),
        )
        profiles = get_profiles(str(path))
        profiles['m-a']['modelOutputTokens'] = 300
        profiles['m-a']['capabilities'] = {'reasoning': True}
        result = patch(str(path), profiles)
        assert result == _TWO_BRANCHES.replace(
            '"default": 200 }',
            '"default": 300 },\n\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }',
        )

    def test_crlf_line_endings_are_kept(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES.replace('\n', '\r\n'))
        profiles = get_profiles(str(path))
        profiles['m-c'] = _new('m-c')
        text = patch(str(path), profiles)
        assert '\n' not in text.replace('\r\n', '')

    def test_a_profile_keyed_by_anything_but_its_model_id_is_refused(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        with pytest.raises(FormatError, match='keyed by its model id'):
            patch(str(path), {'m-c-derived-key': _new('m-c')})
        assert path.read_text(encoding='utf-8') == _TWO_BRANCHES

    def test_a_branch_that_needs_a_leaf_the_sync_does_not_write_is_never_added(self, tmp_path):
        text = _TWO_BRANCHES.replace('"default": 100 }', '"default": 100 },\n\t\t\t\t\t\t"x.serverbase"').replace(
            '"default": 200 }', '"default": 200 },\n\t\t\t\t\t\t{ "base": "llm.local.serverbase" }'
        )
        path = _write(tmp_path, text)
        assert read_selector(str(path)).held_leaves == ('serverbase',)
        profiles = get_profiles(str(path))
        profiles['m-c'] = _new('m-c', serverbase='https://y')
        with pytest.raises(FormatError, match='serverbase'):
            patch(str(path), profiles)
        assert path.read_text(encoding='utf-8') == text


# =============================================================================
# Keys: a profile is keyed by its model id
# =============================================================================


class TestModelIdKeys:
    def test_a_new_profile_is_keyed_by_its_model_id(self, title_mappings):
        _updated, result = merger.merge(
            {},
            [{'id': 'gpt-5.4', 'context_window': 400000}],
            title_mappings,
            {},
            {},
            model_sources=['provider'],
            profile_key_fn=lambda model_id: model_id,
        )
        assert [key for key, _profile in result.added] == ['gpt-5.4']

    def test_an_alias_in_another_spelling_enriches_its_branch(self, title_mappings):
        current = {
            'grok-4-1-fast-reasoning': {
                'title': 'Grok',
                'model': 'grok-4-1-fast-reasoning',
                'modelSource': 'manual',
                'modelTotalTokens': 1000,
            }
        }
        _updated, result = merger.merge(
            current,
            [{'id': 'grok-4.1-fast-reasoning', 'context_window': 2000}],
            title_mappings,
            {},
            {},
            model_sources=['provider'],
            profile_key_fn=lambda model_id: model_id,
        )
        assert result.added == []
        assert ('grok-4-1-fast-reasoning', 'modelTotalTokens', 1000, 2000) in result.updated
        assert result.deprecated == []


# =============================================================================
# The round trip on real services files
# =============================================================================

#: provider -> a model id it does not list yet
_ROUND_TRIP = {
    'llm_gemini': 'models/gemini-test-9-pro',
    'llm_openai': 'gpt-test-9-thinking',
    'embedding_openai': 'text-embedding-test-9',
    'accessibility_describe': 'gemini-test-9-flash',
}


def _listing(path: Path, new_id: str):
    """Every live model of the file but the last (retired), one with a wider window, and ``new_id``."""
    profiles = get_profiles(str(path))
    live = [key for key, profile in profiles.items() if not profile.get('deprecated')]
    first, retired = live[0], live[-1]
    models = [{'id': key} for key in live if key != retired]
    models[0]['context_window'] = int(profiles[first].get('modelTotalTokens') or 1000) + 1
    models.append({'id': new_id, 'context_window': 1_000_000, 'name': 'Test Model 9'})
    return models, first, retired


def _comment_lines(text: str) -> List[str]:
    """Every line that carries a comment, stripped."""
    return [line.strip() for line in text.splitlines() if '//' in line]


@pytest.mark.parametrize('provider', sorted(_ROUND_TRIP))
class TestRoundTrip:
    def test_a_sync_keeps_comments_and_legacy_and_a_second_run_is_a_no_op(self, tmp_path, provider):
        path = _copy(tmp_path, provider)
        original = path.read_text(encoding='utf-8')
        node = read_selector(str(path))
        new_id = _ROUND_TRIP[provider]
        models, first, retired = _listing(path, new_id)

        report = _sync(path, models)

        assert [key for key, _profile in report.added] == [new_id]
        assert report.deprecated == [retired]
        widened = int(get_profiles(str(path))[first].get('modelTotalTokens') or 0)
        expected = [(first, 'modelTotalTokens', widened - 1, widened)] if 'modelTotalTokens' in node.constants else []
        assert report.updated == expected
        assert report.held == [] and report.error is None

        text = path.read_text(encoding='utf-8')
        # Every byte outside the selector's branches is as it was: comments, legacy, everything
        assert _outside(text) == _outside(original)
        assert all(line in [x.strip() for x in text.splitlines()] for line in _comment_lines(original))
        assert json5.loads(text)['legacy'] == json5.loads(original)['legacy']
        branches = _enum(path)
        assert branches[retired]['title'].endswith(' (deprecated)')
        assert set(branches) == set(_enum(_REPO_ROOT / path.relative_to(tmp_path))) | {new_id}

        # A second run finds nothing to do and writes nothing
        again = _sync(path, models)
        assert not (again.added or again.updated or again.deprecated or again.held)
        assert path.read_text(encoding='utf-8') == text

    def test_the_converter_still_resolves_it(self, tmp_path, provider):
        rocketlib = pytest.importorskip('rocketlib')
        task_convert = pytest.importorskip('ai.modules.task.task_convert')
        path = _copy(tmp_path, provider)
        before = json5.loads(path.read_text(encoding='utf-8'))
        new_id = _ROUND_TRIP[provider]
        _sync(path, _listing(path, new_id)[0])
        after = json5.loads(path.read_text(encoding='utf-8'))

        def schema_of(definition):
            """The engine's resolved schema of a definition, registered under a name of its own."""
            probe = copy.deepcopy(definition)
            name = f'{provider}_sync_probe'
            probe['protocol'] = f'{name}://'
            probe['icon'] = 'data:image/svg+xml;base64,PHN2Zy8+'  # a custom definition carries its icon inline
            entry = rocketlib.IJson.toDict(rocketlib.getServiceDefinitions([probe], True))['services'][name]
            return {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}

        def convert(schema, definition, profile):
            """Convert a one-component pipe saved on an old profile, with its key as old pipes held it: (config, errors)."""
            config = {'profile': profile, 'apikey': 'sk-old-pipe'}
            pipe = {'name': 'p', 'components': [{'id': 'c', 'provider': provider, 'name': 'c', 'config': config}]}
            result = task_convert.convert_pipeline(pipe, schema_for=lambda _provider: (schema, definition))
            return result.pipeline['components'][0]['config'], result.errors

        def resolves(schema, config):
            """None when the engine resolves ``config``, else its message."""
            try:
                rocketlib.resolveConfig(schema, rocketlib.IJson.toDict(config))
            except Exception as error:  # ConfigError and the engine's ValueError alike
                return str(error)
            return None

        old_schema, new_schema = schema_of(before), schema_of(after)
        resolved = None
        for profile in sorted(before['legacy']['profiles']):
            converted, errors = convert(new_schema, after, profile)
            old_converted, old_errors = convert(old_schema, before, profile)
            # Every old pipe converts exactly as it did before the sync, and resolves as it did
            assert (converted, errors) == (old_converted, old_errors), profile
            assert resolves(new_schema, converted) == resolves(old_schema, old_converted), profile
            if resolved is None and not errors and resolves(new_schema, converted) is None:
                resolved = converted
        assert resolved is not None, 'no old pipe converted to a config that resolves'

        # The new model is a branch the engine resolves, with the constants it pins
        view = rocketlib.resolveConfig(new_schema, rocketlib.IJson.toDict({**resolved, 'model': new_id}))
        constants = {e['name']: e['default'] for e in _enum(path)[new_id].get('properties') or []}
        assert view['model'] == new_id
        assert {name: view[name] for name in constants} == constants


# =============================================================================
# Holds, and what a report shows
# =============================================================================


class TestStampReasoning:
    def test_a_node_none_of_whose_branches_pins_reasoning_is_left_alone(self, tmp_path, monkeypatch):
        import stamp_reasoning

        path = _copy(tmp_path, 'llm_ollama')
        before = path.read_bytes()
        assert 'reasoning' not in read_selector(str(path)).constants
        monkeypatch.chdir(tmp_path)

        stamp_reasoning.main()

        assert path.read_bytes() == before

    def test_reasoning_models_are_stamped_once_where_a_branch_pins_it(self, tmp_path, monkeypatch):
        import stamp_reasoning

        # The real llm_ollama with one branch pinning reasoning, as a hand edit would
        path = _copy(tmp_path, 'llm_ollama')
        text = path.read_text(encoding='utf-8')
        last = read_selector(str(path)).branches['qwen3:latest'].get('properties').items[-1]
        pinned = ',\n\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }'
        seeded = text[: last.end] + pinned + text[last.end :]
        path.write_text(seeded, encoding='utf-8')
        monkeypatch.chdir(tmp_path)

        stamp_reasoning.main()

        stamped = {key for key, p in get_profiles(str(path)).items() if (p.get('capabilities') or {}).get('reasoning')}
        # The family fallback (OpenRouter is empty here): deepseek-r1 and qwen3 reason, llama does not
        assert all(key.startswith(('deepseek-r1', 'qwen3')) for key in stamped)
        assert 'deepseek-r1:7b' in stamped and 'llama3.3:latest' not in stamped
        text = path.read_text(encoding='utf-8')
        assert _outside(text) == _outside(seeded)
        stamp_reasoning.main()
        assert path.read_text(encoding='utf-8') == text


class TestHeldAndRecorded:
    @pytest.mark.parametrize('provider', ['llm_minimax', 'llm_gmi_cloud'])
    def test_a_host_that_needs_a_per_model_endpoint_takes_no_new_model(self, tmp_path, provider):
        path = _copy(tmp_path, provider)
        before = path.read_bytes()
        # Only the new model is listed; every branch is protected, so nothing else changes
        report = _sync(
            path,
            [{'id': 'vendor/new-model-9', 'context_window': 131072}],
            protected=['custom', *get_profiles(str(path))],
        )

        assert report.added == []
        assert [key for key, _reason in report.held] == ['vendor/new-model-9']
        assert 'serverbase' in report.held[0][1]
        assert path.read_bytes() == before

    def test_a_change_the_branch_cannot_record_is_not_reported(self, tmp_path):
        # A vision node's branches pin no output limit, and no branch records its source
        path = _copy(tmp_path, 'llm_vision_openai')
        before = path.read_bytes()
        live = list(get_profiles(str(path)))
        report = _sync(path, [{'id': key} for key in live])

        assert report.updated == []
        assert not report.has_changes()
        assert report.unchanged_count == len(live)
        assert path.read_bytes() == before


class TestConfig:
    def test_every_protected_entry_names_a_branch(self):
        """protected_profiles name model ids: the branch keys of the node's model selector."""
        config = sync_models._load_config()
        missing = []
        for name, provider in config['providers'].items():
            branches = read_selector(str(_REPO_ROOT / sync_models._SERVICES_JSON_PATHS[name])).branches
            for entry in provider.get('protected_profiles', []):
                key = entry if isinstance(entry, str) else entry[0]
                if key not in branches:
                    missing.append(f'{name}: {key}')
        assert not missing, 'protected entries that name no branch:\n' + '\n'.join(missing)
        assert [entry[0] for entry in config['default_protected_profiles']] == ['custom']
