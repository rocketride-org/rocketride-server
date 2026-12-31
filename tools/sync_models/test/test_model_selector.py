# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Pins the sync on the B6 node format: models are the branches of the ``model`` selector (R271).

- The writer: in place, comments and formatting kept, new branches appended in
  sorted order, retired ones flagged ``"deprecated": true``, nothing deleted, ``custom``
  never touched, nothing but constants written into a branch.
- The round trip: a sync applied to a copy of a real services file keeps its
  comments and every byte outside the selector's branches, resolves the new
  branch, and a second run changes nothing.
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
from core.reporter import SyncReport, format_pr_body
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


def _sync(
    path: Path,
    models: List[Dict[str, Any]],
    apply: bool = True,
    protected=None,
    discovery: bool = True,
    verify_existing: bool = False,
):
    """Run a provider-sourced sync (discovery on by default) through the file's selector."""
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
        enable_discovery=discovery,
        global_protected_profiles=protected or ['custom'],
        verify_existing=verify_existing,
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
\t]
}
"""


def _new(model_id: str, total: int = 4000, **extra) -> Dict[str, Any]:
    """A new profile as the merger builds one."""
    return {'title': model_id.upper(), 'model': model_id, 'modelTotalTokens': total, 'modelOutputTokens': 400, **extra}


class TestBranchWriter:
    def test_new_branches_go_first_in_sorted_order(self, tmp_path):
        # A new model is the newest: the selector lists current models newest first
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles.update({'m-z': _new('m-z'), 'm-c': _new('m-c')})
        patch(str(path), profiles)
        assert list(_enum(path)) == ['m-c', 'm-z', 'm-b', 'custom', 'm-a']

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
        assert path.read_text(encoding='utf-8') == _FLAGGED
        assert get_profiles(str(path))['m-b'] == profiles['m-b']

    def test_a_branch_left_out_is_never_deleted(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        patch(str(path), {})
        patch(str(path), {'m-c': _new('m-c')})
        assert list(_enum(path)) == ['m-c', 'm-b', 'custom', 'm-a']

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
        assert _enum(path)['m-b'].get('deprecated') is None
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

    def test_a_missing_constant_is_inserted_in_place(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-a']['capabilities'] = {'reasoning': True}
        result = patch(str(path), profiles)
        assert result == _TWO_BRANCHES.replace(
            '"default": 200 }',
            '"default": 200 },\n\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }',
        )

    def test_a_constant_pinned_by_hand_survives_a_rewrite_of_its_branch(self, tmp_path):
        """A branch's fixedTemperature and inferenceProfiles stay as written when the sync sets its limits and flag.

        No source the sync reads says whether a provider fixes a model's temperature or which
        inference profiles carry it, so they are pinned by hand, and a sync writes only the
        constants it has a source for.
        """
        text = _TWO_BRANCHES.replace(
            '{ "name": "reasoning", "type": "constant", "default": true }',
            '{ "name": "reasoning", "type": "constant", "default": true },\n'
            '\t\t\t\t\t\t{ "name": "fixedTemperature", "type": "constant", "default": true },\n'
            '\t\t\t\t\t\t{ "name": "inferenceProfiles", "type": "constant", "default": ["global", "us"] }',
        )
        path = _write(tmp_path, text)
        profiles = get_profiles(str(path))
        profiles['m-b']['modelTotalTokens'] = 1500
        profiles['m-b']['modelOutputTokens'] = 150
        profiles['m-b']['deprecated'] = True
        profiles['m-c'] = _new('m-c')

        patch(str(path), profiles)

        branch = _enum(path)['m-b']
        assert branch['deprecated'] is True
        assert {entry['name']: entry['default'] for entry in branch['properties']} == {
            'modelTotalTokens': 1500,
            'modelOutputTokens': 150,
            'reasoning': True,
            'fixedTemperature': True,
            'inferenceProfiles': ['global', 'us'],
        }

    def test_a_missing_limit_has_no_baseline_and_is_refused(self, tmp_path):
        text = _TWO_BRANCHES.replace(
            ',\n\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 200 }', ''
        )
        path = _write(tmp_path, text)
        profiles = get_profiles(str(path))
        profiles['m-a']['modelOutputTokens'] = 300
        with pytest.raises(FormatError, match='holds no output limit'):
            patch(str(path), profiles)
        assert path.read_text(encoding='utf-8') == text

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

    @staticmethod
    def _merge(current_ids, listed, normalize=None):
        """Merge model-id-keyed profiles against a listing: (updated, result)."""
        current = {
            model_id: {'title': model_id, 'model': model_id, 'modelSource': 'manual', 'modelTotalTokens': 1000}
            for model_id in current_ids
        }
        return merger.merge(
            current,
            listed,
            {},
            {},
            {},
            model_sources=['provider'],
            normalize_profile_model_id=normalize,
            profile_key_fn=lambda model_id: model_id,
        )

    def test_a_listing_in_another_spelling_is_a_branch_of_its_own(self):
        # xAI declares no alias between the dot and hyphen forms, so the dot form is a new model
        updated, result = self._merge(
            ['grok-4-1-fast-reasoning'], [{'id': 'grok-4.1-fast-reasoning', 'context_window': 2000}]
        )
        assert [key for key, _profile in result.added] == ['grok-4.1-fast-reasoning']
        assert updated['grok-4-1-fast-reasoning']['modelTotalTokens'] == 1000
        assert not [entry for entry in result.updated if entry[:2] == ('grok-4-1-fast-reasoning', 'modelTotalTokens')]

    def test_ids_that_derive_alike_stay_two_models(self):
        # vendor/model_v1 and vendor/model-v1 derive to one key, but are distinct ids
        listed = [{'id': 'vendor/model_v1'}, {'id': 'vendor/model-v1', 'context_window': 64000}]
        updated, result = self._merge(['vendor/model_v1'], listed)
        assert [key for key, _profile in result.added] == ['vendor/model-v1']
        assert updated['vendor/model_v1']['modelTotalTokens'] == 1000
        assert updated['vendor/model-v1']['modelTotalTokens'] == 64000

    def test_a_provider_declared_alias_still_matches(self):
        # Gemini declares its "models/" prefix: the bare listing is the same branch
        def strip(model_id):
            return model_id.removeprefix('models/')

        updated, result = self._merge(
            ['models/gemini-x'], [{'id': 'gemini-x', 'context_window': 2000}], normalize=strip
        )
        assert result.added == []
        assert updated['models/gemini-x']['modelTotalTokens'] == 2000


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
    def test_a_sync_keeps_comments_and_a_second_run_is_a_no_op(self, tmp_path, provider):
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
        # Every byte outside the selector's branches is as it was: comments, everything
        assert _outside(text) == _outside(original)
        assert all(line in [x.strip() for x in text.splitlines()] for line in _comment_lines(original))
        branches = _enum(path)
        assert branches[retired].get('deprecated') is True
        assert branches[retired]['title'] == _enum(_REPO_ROOT / path.relative_to(tmp_path))[retired]['title']
        assert set(branches) == set(_enum(_REPO_ROOT / path.relative_to(tmp_path))) | {new_id}

        # A second run finds nothing to do and writes nothing
        again = _sync(path, models)
        assert not (again.added or again.updated or again.deprecated or again.held)
        assert path.read_text(encoding='utf-8') == text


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
        # The family fallback (OpenRouter is empty here): deepseek-r1, qwen3 and qwen4 reason, llama does not
        assert all(key.startswith(('deepseek-r1', 'qwen3', 'qwen4')) for key in stamped)
        assert {'deepseek-r1:7b', 'qwen4:latest'} <= stamped and 'llama3.3:latest' not in stamped
        text = path.read_text(encoding='utf-8')
        assert _outside(text) == _outside(seeded)
        stamp_reasoning.main()
        assert path.read_text(encoding='utf-8') == text


class TestHeldAndRecorded:
    @pytest.mark.parametrize('provider', ['llm_minimax', 'llm_gmi_cloud'])
    def test_a_host_whose_endpoint_is_its_connections_takes_a_new_model(self, tmp_path, provider):
        # Both nodes held every new model while each branch carried its own serverbase;
        # converted (E3a), the endpoint is the connection's and a branch is its model alone
        path = _copy(tmp_path, provider)
        # Only the new model is listed; every branch is protected, so nothing else changes
        report = _sync(
            path,
            [{'id': 'vendor/new-model-9', 'context_window': 131072}],
            protected=['custom', *get_profiles(str(path))],
        )

        assert [key for key, _profile in report.added] == ['vendor/new-model-9']
        assert report.held == []
        assert 'serverbase' not in path.read_text(encoding='utf-8')

    def test_a_change_the_branch_cannot_record_is_not_reported(self, tmp_path):
        # A vision node's branches pin no output limit, and no branch records its source
        path = _copy(tmp_path, 'llm_vision_openai')
        before = path.read_bytes()
        profiles = get_profiles(str(path))
        # The provider lists the current models; a deprecated one listed again is a finding of its own
        live = [key for key, profile in profiles.items() if not profile.get('deprecated')]
        report = _sync(path, [{'id': key} for key in live])

        assert report.updated == []
        assert not report.has_changes()
        assert report.unchanged_count == len(profiles)
        assert path.read_bytes() == before


class TestConfig:
    _MISTRAL_MODELS = {'mistral-large-4-0', 'mistral-5-flash', 'mistral-5-nano'}

    @pytest.mark.parametrize(
        ('node', 'field', 'required'),
        [
            ('llm_mistral', 'protected_profiles', _MISTRAL_MODELS),
            ('llm_vision_mistral', 'protected_profiles', _MISTRAL_MODELS),
            ('accessibility_describe', 'exclude_patterns', {'nano-banana'}),
            ('llm_anthropic', 'exclude_exact', {'claude-haiku-4-5-20251001', 'claude-opus-4-5-20251101'}),
        ],
    )
    def test_weekly_sync_keeps_required_protections_and_exclusions(self, node, field, required):
        provider = sync_models._load_config()['providers'][node]
        if field == 'protected_profiles':
            entries = {entry if isinstance(entry, str) else entry[0] for entry in provider[field]}
        else:
            entries = set(provider['model_filter'][field])
        assert required <= entries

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


# =============================================================================
# A refusal is the provider's error, in a dry run as in an applied one
# =============================================================================

#: A hand-added title-only branch on a node whose branches pin limits: it has no baseline for any
_TITLE_ONLY = """{
\t"properties": [
\t\t{
\t\t\t"name": "model",
\t\t\t"enum": {
\t\t\t\t"m-a": {
\t\t\t\t\t"title": "M A",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 2000 },
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": 200 }
\t\t\t\t\t]
\t\t\t\t},
\t\t\t\t"m-x": { "title": "M X" },
\t\t\t\t"custom": { "title": "Custom", "properties": ["x.customModel"] }
\t\t\t}
\t\t}
\t]
}
"""


#: Branches written on one line: the writer cannot insert a new one in that layout
_ONE_LINE = """{
\t"properties": [
\t\t{ "name": "model", "enum": { "m-a": { "title": "M A", "properties": [{ "name": "modelTotalTokens", "type": "constant", "default": 2000 }, { "name": "modelOutputTokens", "type": "constant", "default": 200 }] }, "custom": { "title": "Custom", "properties": ["x.customModel"] } } }
\t]
}
"""


class TestRefusalIsAnError:
    def test_the_title_only_branch_is_held_not_written(self, tmp_path):
        # The reviewer's first scenario: limits for a branch that has none have no baseline
        path = _write(tmp_path, _TITLE_ONLY)
        report = _sync(path, [{'id': 'm-a', 'context_window': 2000}, {'id': 'm-x', 'context_window': 5000}])
        assert report.error is None and report.updated == []
        assert [entry[:4] for entry in report.limits_held] == [
            ('m-x', 'modelTotalTokens', None, 5000),
            ('m-x', 'modelOutputTokens', None, 4096),
        ]
        assert path.read_text(encoding='utf-8') == _TITLE_ONLY

    @pytest.mark.parametrize('apply', [False, True])
    def test_a_refused_write_fails_the_run_and_writes_nothing(self, tmp_path, monkeypatch, capsys, apply):
        path = _write(tmp_path, _ONE_LINE)
        listing = [{'id': 'm-a', 'context_window': 2000}, {'id': 'm-n', 'context_window': 100000}]

        class Provider(_Listing):
            """The registry's class for the run: lists m-a and a new m-n."""

            provider_name = 'llm_openai'

            def __init__(self, _config):
                super().__init__(listing)

        monkeypatch.setattr(sync_models, '_load_config', lambda: {'providers': {'llm_openai': {'env_var': _KEY_ENV}}})
        monkeypatch.setattr(sync_models, '_import_provider_class', lambda _spec: Provider)
        monkeypatch.setattr(sync_models, '_find_repo_root', lambda: tmp_path)
        monkeypatch.setitem(sync_models._SERVICES_JSON_PATHS, 'llm_openai', str(path))
        argv = ['sync_models.py', '--provider', 'llm_openai', '--model-source', 'provider', '--enable-discovery']
        monkeypatch.setattr('sys.argv', argv + (['--apply'] if apply else []))

        assert sync_models.main() == 1
        out = capsys.readouterr().out
        assert '[llm_openai] ERROR' in out and 'not one per line' in out
        assert path.read_text(encoding='utf-8') == _ONE_LINE


#: _TWO_BRANCHES with m-b flagged deprecated, as the services files write the flag
_FLAGGED = _TWO_BRANCHES.replace(
    '\t\t\t\t\t"title": "M B",\n', '\t\t\t\t\t"title": "M B",\n\t\t\t\t\t"deprecated": true,\n'
)


class TestDeprecatedFlag:
    def test_a_deprecated_model_is_written_with_the_flag_and_a_clean_title(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-b']['deprecated'] = True
        assert patch(str(path), profiles) == _FLAGGED

    def test_a_model_the_provider_no_longer_lists_is_flagged(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        report = _sync(path, [{'id': 'm-a'}])
        assert report.deprecated == ['m-b']
        assert _enum(path)['m-b']['title'] == 'M B'
        assert _enum(path)['m-b'].get('deprecated') is True

    def test_a_flagged_model_stays_flagged_and_its_title_untouched(self, tmp_path):
        path = _write(tmp_path, _FLAGGED)
        assert get_profiles(str(path))['m-b'] == {
            'title': 'M B',
            'model': 'm-b',
            'modelSource': 'manual',
            'modelTotalTokens': 1000,
            'modelOutputTokens': 100,
            'capabilities': {'reasoning': True},
            'deprecated': True,
        }
        report = _sync(path, [{'id': 'm-a'}])
        assert report.deprecated == []
        assert path.read_text(encoding='utf-8') == _FLAGGED

    def test_a_flagged_model_listed_again_stays_flagged_and_is_reported(self, tmp_path):
        # A branch records no author for its flag, so the sync never lifts one: a human does
        path = _write(tmp_path, _FLAGGED)
        report = _sync(path, [{'id': 'm-a'}, {'id': 'm-b'}])
        assert report.reappeared_deprecated == ['m-b']
        assert _enum(path)['m-b'].get('deprecated') is True

    def test_a_model_no_longer_deprecated_loses_the_flag(self, tmp_path):
        path = _write(tmp_path, _FLAGGED)
        profiles = get_profiles(str(path))
        profiles['m-b'].pop('deprecated', None)
        assert patch(str(path), profiles) == _TWO_BRANCHES

    def test_a_protected_branch_keeps_its_flag(self, tmp_path):
        path = _write(tmp_path, _FLAGGED)
        profiles = get_profiles(str(path))
        profiles['m-b'].pop('deprecated', None)
        profiles['m-b']['modelTotalTokens'] = 1500  # a write happens
        result = patch(str(path), profiles, protected_profile_keys={'m-b'})
        assert result == _FLAGGED.replace('"default": 1000', '"default": 1500')

    def test_a_flag_on_a_one_line_branch_is_written_and_removed_in_place(self, tmp_path):
        path = _write(tmp_path, _TITLE_ONLY)
        profiles = get_profiles(str(path))
        profiles['m-x']['deprecated'] = True
        flagged = _TITLE_ONLY.replace('"m-x": { "title": "M X" }', '"m-x": { "title": "M X", "deprecated": true }')
        assert patch(str(path), profiles) == flagged
        del profiles['m-x']['deprecated']
        assert patch(str(path), profiles) == _TITLE_ONLY

    def test_a_new_deprecated_branch_carries_the_flag(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-c'] = _new('m-c', deprecated=True)
        patch(str(path), profiles)
        assert _enum(path)['m-c']['title'] == 'M-C'
        assert _enum(path)['m-c']['deprecated'] is True


class TestReportNamesOnlyWhatIsWritten:
    @pytest.mark.parametrize(
        'provider, new_id, named',
        [('llm_gemini', 'models/gemini-test-9-thinking', False), ('llm_openai', 'gpt-test-9-thinking', True)],
    )
    def test_reasoning_is_described_only_where_a_branch_carries_it(self, tmp_path, provider, new_id, named):
        path = _copy(tmp_path, provider)
        report = _sync(path, [{'id': new_id, 'context_window': 1_000_000, 'name': 'Test 9'}], apply=False)
        [(key, profile)] = report.added
        assert key == new_id and profile['capabilities']['reasoning']  # the merger says it reasons
        line = next(line for line in format_pr_body(SyncReport(providers=[report])).splitlines() if new_id in line)
        assert ('reasoning' in line) is named


# =============================================================================
# The limit sanity hold
# =============================================================================


#: A branch whose output is half its window
_HALF = """{
\t"properties": [
\t\t{
\t\t\t"name": "model",
\t\t\t"enum": {
\t\t\t\t"m-a": {
\t\t\t\t\t"title": "M A",
\t\t\t\t\t"properties": [
\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": TOTAL },
\t\t\t\t\t\t{ "name": "modelOutputTokens", "type": "constant", "default": OUTPUT }
\t\t\t\t\t]
\t\t\t\t},
\t\t\t\t"custom": { "title": "Custom", "properties": ["x.customModel"] }
\t\t\t}
\t\t}
\t]
}
"""


def _pair(total, output) -> str:
    """The one-branch file above with these limits."""
    return _HALF.replace('TOTAL', str(total)).replace('OUTPUT', str(output))


_T, _O = 'modelTotalTokens', 'modelOutputTokens'


class TestLimitHold:
    @pytest.mark.parametrize(
        'current, wanted, new_branch, held',
        [
            # The resulting pair: output above the window, whichever limit moved
            ({_T: 1000, _O: 100}, {_O: 1200}, False, [_O]),
            ({_T: 128000, _O: 64000}, {_T: 32000}, False, [_T]),  # a lowered window under an unchanged output
            ({_T: 128000, _O: 100000}, {_T: 50000, _O: 5000}, False, [_O, _T]),  # output held, so the window too
            ({_T: 128000, _O: 64000}, {_T: 32000, _O: 60000}, False, [_O, _T]),  # both move, still inconsistent
            # The window: more than 10x up, or below a tenth
            ({_T: 1000}, {_T: 10001}, False, [_T]),
            ({_T: 100000, _O: 100}, {_T: 9999}, False, [_T]),
            # The output: more than 2x up, or below a tenth
            ({_T: 100000, _O: 8192}, {_O: 16385}, False, [_O]),
            ({_T: 100000, _O: 8192}, {_O: 819}, False, [_O]),
            # No baseline: a limit the branch does not hold, or holds as 0
            ({_T: 100000}, {_O: 4096}, False, [_O]),
            ({_T: 100000, _O: 0}, {_O: 4096}, False, [_O]),
            ({}, {_T: 1000, _O: 100}, False, [_O, _T]),
            # A new branch: only its own pair counts
            ({}, {_T: 1000, _O: 2000}, True, [_O, _T]),
            ({}, {_T: 1000, _O: 1000}, True, []),
            # Ordinary changes, exactly 10x up for the window and exactly 2x for the output included
            ({_T: 1000, _O: 100}, {_T: 2000, _O: 200}, False, []),
            ({_T: 1000}, {_T: 10000}, False, []),
            ({_T: 100000, _O: 8192}, {_O: 16384}, False, []),
            ({_T: 128000, _O: 64000}, {_T: 64000}, False, []),
        ],
    )
    def test_which_changes_are_held(self, current, wanted, new_branch, held):
        assert sorted(patcher.held_limits(current, wanted, new_branch=new_branch)) == held

    @pytest.mark.parametrize(
        'total, output, listed, held',
        [
            # The reviewer's bypass: the window falls 4x under an unchanged output
            (128000, 64000, {'context_window': 32000}, [(_T, 128000, 32000)]),
            # The output is held (below a tenth), so the lowered window cannot be written under it
            (
                128000,
                100000,
                {'context_window': 50000, 'max_output_tokens': 5000},
                [(_O, 100000, 5000), (_T, 128000, 50000)],
            ),
            # An output of 0 has no baseline
            (128000, 0, {'max_output_tokens': 8192}, [(_O, 0, 8192)]),
            # An output more than doubling
            (128000, 8192, {'max_output_tokens': 16385}, [(_O, 8192, 16385)]),
        ],
    )
    def test_a_sync_holds_it_and_leaves_the_file(self, tmp_path, total, output, listed, held):
        path = _write(tmp_path, _pair(total, output))
        report = _sync(path, [{'id': 'm-a', **listed}])
        assert report.error is None and report.updated == []
        assert sorted(entry[1:4] for entry in report.limits_held) == sorted(held)
        assert path.read_text(encoding='utf-8') == _pair(total, output)

    def test_a_missing_window_is_held_whatever_the_output(self, tmp_path):
        # m-a lost its window by hand; m-b still pins one, so the node carries the kind
        text = _TWO_BRANCHES.replace(
            '\t\t\t\t\t\t{ "name": "modelTotalTokens", "type": "constant", "default": 2000 },\n', ''
        )
        path = _write(tmp_path, text)
        report = _sync(path, [{'id': 'm-a', 'context_window': 32000}, {'id': 'm-b'}])
        assert [entry[:4] for entry in report.limits_held] == [('m-a', _T, None, 32000)]
        assert path.read_text(encoding='utf-8') == text

    def test_an_ordinary_change_is_written(self, tmp_path):
        path = _write(tmp_path, _pair(128000, 8192))
        report = _sync(path, [{'id': 'm-a', 'context_window': 200000, 'max_output_tokens': 16384}])
        assert report.limits_held == []
        assert sorted(report.updated) == [('m-a', _O, 8192, 16384), ('m-a', _T, 128000, 200000)]
        assert path.read_text(encoding='utf-8') == _pair(200000, 16384)

    def test_a_sync_holds_them_and_writes_the_rest(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        listing = [
            {'id': 'm-a', 'context_window': 3000, 'max_output_tokens': 300},  # ordinary: written
            {'id': 'm-b', 'context_window': 1000, 'max_output_tokens': 5000},  # output above context
            {'id': 'm-c', 'context_window': 25000, 'max_output_tokens': 400},  # a new branch, fine
            {'id': 'm-n', 'context_window': 1000, 'max_output_tokens': 2000},  # a new branch, output above context
        ]
        report = _sync(path, listing)

        assert report.error is None
        assert ('m-a', _T, 2000, 3000) in report.updated
        assert ('m-a', _O, 200, 300) in report.updated
        assert [entry[:4] for entry in report.limits_held] == [
            ('m-b', _O, 100, 5000),
            ('m-n', _T, None, 1000),
            ('m-n', _O, None, 2000),
        ]
        assert [key for key, _profile in report.added] == ['m-c']
        written = get_profiles(str(path))
        assert (written['m-a'][_T], written['m-a'][_O]) == (3000, 300)
        assert written['m-b'][_O] == 100
        assert 'm-n' not in written and 'm-c' in written
        assert 'Held for a human' in format_pr_body(SyncReport(providers=[report]))

    def test_a_tenfold_move_on_a_sync_is_held(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        report = _sync(path, [{'id': 'm-a', 'context_window': 25000}, {'id': 'm-b'}])
        assert [entry[:4] for entry in report.limits_held] == [('m-a', _T, 2000, 25000)]
        assert get_profiles(str(path))['m-a'][_T] == 2000

    def test_patch_refuses_a_held_change(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        profiles = get_profiles(str(path))
        profiles['m-a'][_O] = 50000
        with pytest.raises(FormatError, match='holds a limit change'):
            patch(str(path), profiles)
        # The reviewer's bypass, at the backstop: a window lowered 4x under an unchanged output
        (tmp_path / 'bypass').mkdir()
        bypass = _write(tmp_path / 'bypass', _pair(128000, 64000))
        lowered = get_profiles(str(bypass))
        lowered['m-a'][_T] = 32000
        with pytest.raises(FormatError, match='would exceed the context window'):
            patch(str(bypass), lowered)
        assert bypass.read_text(encoding='utf-8') == _pair(128000, 64000)
        profiles = get_profiles(str(path))
        profiles['m-z'] = _new('m-z', total=1000, modelOutputTokens=2000)
        with pytest.raises(FormatError, match='would exceed the context window'):
            patch(str(path), profiles)
        assert path.read_text(encoding='utf-8') == _TWO_BRANCHES

    @pytest.mark.parametrize(
        'provider, model_id, cached, old',
        [
            (
                'llm_openai',
                'gpt-4.1-nano',
                {'gpt-4.1-nano': (1047576, 942818, 'OpenAI: GPT-4.1 Nano', None, False)},
                32768,
            ),
            (
                'llm_gemini',
                'models/gemini-flash-latest',
                {'gemini-flash-latest': (1048576, 943718, 'Google Gemini Flash Latest', None, False)},
                65536,
            ),
        ],
    )
    def test_the_reviewers_examples_are_held_in_a_dry_run(self, monkeypatch, provider, model_id, cached, old):
        # The real node, the real provider class, OpenRouter's numbers: a dry run only
        config = sync_models._load_config()
        monkeypatch.delenv(config['providers'][provider]['env_var'], raising=False)
        monkeypatch.setattr(merger, '_OPENROUTER_CACHE', cached)
        monkeypatch.setattr(merger, '_OPENROUTER_AVAILABLE', True)

        report = sync_models.sync_provider(provider, config, _REPO_ROOT, apply=False, model_sources=['openrouter'])

        assert report.error is None
        assert [entry[:4] for entry in report.limits_held] == [(model_id, _O, old, cached_out(cached))]
        assert not [entry for entry in report.updated if entry[0] == model_id and entry[1] == _O]


class TestProtectedDeprecationIsNotReported:
    def test_a_protected_branch_a_call_retired_is_neither_marked_nor_reported(self, tmp_path):
        path = _write(tmp_path, _TWO_BRANCHES)
        node = read_selector(str(path))
        report = _Listing([])._run_merge(
            report=base.ProviderReport(provider='t'),
            api_models=[{'id': 'm-a'}, {'id': 'm-b'}],
            current_profiles=node.profiles(),
            title_mappings={},
            output_token_overrides={},
            default_output_tokens=4096,
            extra_profile_fields={},
            apply=True,
            services_json_path=str(path),
            model_sources=['provider'],
            global_protected_profiles=['custom', 'm-b'],
            retired_models={'m-a': 'gone', 'm-b': 'gone'},
            node=node,
        )
        assert report.deprecated == ['m-a']
        assert _enum(path)['m-a'].get('deprecated') is True
        assert _enum(path)['m-b'].get('deprecated') is None


class TestStampReasoningRefusal:
    def test_a_refused_file_is_reported_and_the_rest_are_stamped(self, tmp_path, monkeypatch, capsys):
        import stamp_reasoning

        # A node that pins reasoning, with a hand-added title-only branch the stamp cannot edit
        bad = tmp_path / 'bad.json'
        bad.write_text(
            _TITLE_ONLY.replace('"m-x": { "title": "M X" }', '"qwen3:x": { "title": "Q X" }').replace(
                '"default": 200 }',
                '"default": 200 },\n\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }',
            ),
            encoding='utf-8',
        )
        good = _copy(tmp_path, 'llm_ollama')
        text = good.read_text(encoding='utf-8')
        last = read_selector(str(good)).branches['qwen3:latest'].get('properties').items[-1]
        good.write_text(
            text[: last.end]
            + ',\n\t\t\t\t\t\t{ "name": "reasoning", "type": "constant", "default": true }'
            + text[last.end :],
            encoding='utf-8',
        )
        before = bad.read_bytes()
        monkeypatch.setattr(stamp_reasoning, '_PATHS', [str(bad), str(good)])

        assert stamp_reasoning.main() == 1

        assert 'ERROR' in capsys.readouterr().err
        assert bad.read_bytes() == before
        assert (get_profiles(str(good))['deepseek-r1:7b'].get('capabilities') or {}).get('reasoning')


def cached_out(cached):
    """The output limit of the one OpenRouter entry ``cached`` holds."""
    [(_ctx, out, _name, _exp, _reasoning)] = cached.values()
    return out


# =============================================================================
# CodeRabbit round 1
# =============================================================================

#: _TWO_BRANCHES without its custom branch
_NO_CUSTOM = _TWO_BRANCHES.replace(
    '\t\t\t\t"custom": { "title": "Custom model", "properties": ["x.customModel"] },\n', ''
)


class TestNonPositiveLimits:
    def test_a_supplied_limit_of_zero_or_less_is_held_even_on_a_new_branch(self):
        assert patcher.held_limits({}, {_T: -1}, new_branch=True) == {
            _T: 'the context window -1 is not a positive number'
        }
        assert patcher.held_limits({}, {_T: 0, _O: 0}, new_branch=True).keys() == {_T, _O}
        assert patcher.held_limits({_T: 1000}, {_T: -5}).keys() == {_T}

    def test_a_valid_context_only_branch_is_still_added(self):
        assert patcher.held_limits({}, {_T: 128000}, new_branch=True) == {}

    def test_a_vision_node_never_writes_a_negative_window(self, tmp_path):
        # A vision node whose branches pin the window alone: it would be the new branch's only limit
        path = _copy(tmp_path, 'llm_vision_ollama')
        before = path.read_bytes()
        report = _sync(
            path,
            [{'id': key} for key in get_profiles(str(path))] + [{'id': 'mistral-9-vision', 'context_window': -1}],
        )
        assert report.added == [] and report.error is None
        assert [entry[:4] for entry in report.limits_held] == [('mistral-9-vision', _T, None, -1)]
        assert path.read_bytes() == before
        profiles = get_profiles(str(path))
        profiles['mistral-9-vision'] = {'title': 'Mistral 9 Vision', 'model': 'mistral-9-vision', _T: -1}
        with pytest.raises(FormatError, match='not a positive number'):
            patch(str(path), profiles)


class TestLineTerminators:
    def test_a_cr_only_file_keeps_its_comments_and_its_terminator(self, tmp_path):
        text = _TWO_BRANCHES.replace('\n', '\r')
        path = _write(tmp_path, text)
        profiles = get_profiles(str(path))
        assert set(profiles) == {'m-b', 'm-a'}  # the // comment ended at its CR
        profiles['m-c'] = _new('m-c')
        result = patch(str(path), profiles)
        assert '\n' not in result
        assert '// checked by hand\r' in result
        assert list(_enum(path)) == ['m-c', 'm-b', 'custom', 'm-a']


class TestCustomHoweverSpelled:
    @pytest.mark.parametrize('spelling', ['custom', "'custom'", chr(92) + 'u0063ustom'])
    def test_custom_is_recognised_as_custom(self, tmp_path, spelling):
        path = _write(tmp_path, _TWO_BRANCHES.replace('"custom":', f'{spelling}:'))
        node = read_selector(str(path))
        assert 'custom' in node.branches and 'custom' not in node.profiles()
        profiles = node.profiles()
        profiles['custom'] = {'title': 'Changed', 'model': 'custom', _T: 1}
        profiles['m-c'] = _new('m-c')
        patch(str(path), profiles)
        assert list(_enum(path)) == ['m-c', 'm-b', 'custom', 'm-a']
        assert _enum(path)['custom'] == {'title': 'Custom model', 'properties': ['x.customModel']}


class TestInsertionKeepsComments:
    @pytest.mark.parametrize('ending', ['} // reviewed m-a', '}, // reviewed m-a'])
    def test_a_comment_on_the_last_branch_stays_with_it(self, tmp_path, ending):
        # m-a is the last member, with or without a trailing comma, and a comment on its closing line.
        # The properties list is the fixture's LAST member now that the legacy section is gone, so its
        # closing bracket carries no comma: the tail this rewrites ends in "]" rather than "],"
        text = _NO_CUSTOM.replace('\t\t\t\t}\n\t\t\t}\n\t\t}\n\t]', f'\t\t\t\t{ending}\n\t\t\t}}\n\t\t}}\n\t]')
        assert ending in text
        path = _write(tmp_path, text)
        profiles = get_profiles(str(path))
        profiles['m-c'] = _new('m-c')
        result = patch(str(path), profiles)
        assert list(_enum(path)) == ['m-c', 'm-b', 'm-a']
        # The comment still closes m-a's line, and the file's tail is as it was
        closing = result.index('// reviewed m-a')
        assert result.index('"m-c": {') < result.index('"m-b": {') < closing
        assert result[:closing].rstrip().endswith(('},', '}'))
        assert result.endswith(text[text.index(ending) :])
        assert read_selector(str(path)).profiles()['m-a'] == get_profiles(str(path))['m-a']


class TestHeldWording:
    def test_an_output_doubling_is_named_as_such(self, tmp_path):
        path = _write(tmp_path, _pair(128000, 8192))
        report = _sync(path, [{'id': 'm-a', 'max_output_tokens': 16385}])
        body = format_pr_body(SyncReport(providers=[report]))
        heading = next(line for line in body.splitlines() if line.startswith('**Held for a human**'))
        assert '10x' not in heading and '2x' not in heading
        assert (
            '- `m-a` — `modelOutputTokens`: 8192 → 16385 (the output limit would grow more than 2x (8,192 → 16,385))'
            in body
        )


# =============================================================================
# A look-alike id is held, never merged or added
# =============================================================================

#: m-a renamed to xAI's hyphen spelling
_GROK = _TWO_BRANCHES.replace('"m-a"', '"grok-4-1-fast-reasoning"')


class TestLookAlike:
    def test_the_grok_look_alike_is_held_and_the_branch_left_as_it_was(self, tmp_path):
        path = _write(tmp_path, _GROK)
        report = _sync(path, [{'id': 'm-b'}, {'id': 'grok-4.1-fast-reasoning', 'context_window': 2_000_000}])

        assert report.added == [] and report.error is None
        assert [key for key, _reason in report.held] == ['grok-4.1-fast-reasoning']
        assert report.held[0][1].startswith('possible alias of `grok-4-1-fast-reasoning`')
        # Not merged, not deprecated for being listed under the other spelling
        assert report.deprecated == []
        assert not [entry for entry in report.updated if entry[0] == 'grok-4-1-fast-reasoning']
        assert path.read_text(encoding='utf-8') == _GROK
        body = format_pr_body(SyncReport(providers=[report]))
        assert '- `grok-4.1-fast-reasoning` — possible alias of `grok-4-1-fast-reasoning`' in body

    def test_a_genuinely_new_id_is_added(self, tmp_path):
        path = _write(tmp_path, _GROK)
        report = _sync(
            path, [{'id': 'm-b'}, {'id': 'grok-4-1-fast-reasoning'}, {'id': 'grok-5', 'context_window': 128000}]
        )
        assert [key for key, _profile in report.added] == ['grok-5'] and report.held == []
        assert 'grok-5' in get_profiles(str(path))

    def test_patch_refuses_to_add_a_look_alike(self, tmp_path):
        path = _write(tmp_path, _GROK)
        profiles = get_profiles(str(path))
        profiles['grok-4.1-fast-reasoning'] = _new('grok-4.1-fast-reasoning')
        with pytest.raises(FormatError, match="possible alias of 'grok-4-1-fast-reasoning'"):
            patch(str(path), profiles)
        assert path.read_text(encoding='utf-8') == _GROK


# =============================================================================
# CodeRabbit round 2: a look-alike never causes or cancels a deprecation by mistake
# =============================================================================


class TestLookAlikeDeprecation:
    def test_with_discovery_off_the_look_alike_is_still_held_and_its_branch_kept(self, tmp_path):
        # The discovery gate drops the listed m.a; m-a must not then read as unlisted
        path = _write(tmp_path, _TWO_BRANCHES)
        report = _sync(path, [{'id': 'm.a'}], discovery=False)

        assert report.added == [] and report.error is None
        assert [key for key, _reason in report.held] == ['m.a']
        assert report.held[0][1].startswith('possible alias of `m-a`')
        # m-b is genuinely absent and is deprecated; m-a is left as it was
        assert report.deprecated == ['m-b']
        branches = _enum(path)
        assert branches['m-b'].get('deprecated') is True
        assert branches['m-a'].get('deprecated') is None

    def test_a_retirement_confirmed_by_a_call_stands_beside_a_look_alike(self, tmp_path, monkeypatch):
        # m.a passes its smoke call; a direct call says m-a is retired. m.a resembling
        # m-a may cancel a mark inferred from m-a being unlisted, never this one.
        def smoke(_kind, _client, model_id):
            """m-a is retired; every other call passes."""
            return SmokeResult('retired', 'm-a was retired') if model_id == 'm-a' else SmokeResult('pass')

        monkeypatch.setattr(base, 'smoke_run', smoke)
        path = _write(tmp_path, _TWO_BRANCHES)
        report = _sync(path, [{'id': 'm-b'}, {'id': 'm.a'}], verify_existing=True)

        assert report.error is None and report.warning is None
        assert [key for key, _reason in report.held] == ['m.a']
        assert report.retired == [('m-a', 'm-a was retired')]
        assert report.deprecated == ['m-a']
        assert _enum(path)['m-a'].get('deprecated') is True


class TestDiscoveryGateNormalisation:
    def test_with_discovery_off_a_normalised_id_still_lists_its_branch(self, tmp_path, monkeypatch):
        # The provider lists m-a as models/m-a (its declared normalisation). The
        # discovery gate must keep it, or m-a reads as unlisted and is deprecated.
        monkeypatch.setattr(_Listing, 'normalize_profile_model_id', lambda _self, mid: f'models/{mid}')
        path = _write(tmp_path, _TWO_BRANCHES)
        report = _sync(path, [{'id': 'models/m-a'}, {'id': 'm-b'}], discovery=False)

        assert report.error is None
        assert report.added == [] and report.held == [] and report.deprecated == []
        branches = _enum(path)
        assert branches['m-a']['title'] == 'M A'
        assert branches['m-b']['title'] == 'M B'
