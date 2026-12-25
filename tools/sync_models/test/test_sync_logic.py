"""
Offline tests for the sync script logic.

These tests require no server, no running engine, and no API keys.
They test the merge, deprecation, smoke-test gate, and comment-preservation
logic against mocked provider responses.

Run: pytest tools/sync_models/test/test_sync_logic.py
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import json5
import pytest

# tools/sync_models/src is added to sys.path by conftest.py
from core import merger, patcher
from core.merger import (
    merge,
    _make_profile_key,
    _derive_title,
    _is_reasoning_model,
    find_swapped_output_profiles,
    _source_is_authoritative,
    _migration_from_provider,
    CALL_VERIFIED,
)
from core.smoke import classify_failure
from providers.base import CloudProvider, is_retirement_anomaly


class _NotFound(Exception):
    """Stands in for openai/anthropic NotFoundError and google-genai ClientError."""

    def __init__(self, message):
        super().__init__(message)
        self.status_code = 404


def _not_found(message):
    return _NotFound(message)


from core.smoke import run
from core.patcher import load as patcher_load, patch as patcher_patch, get_profiles
from core.reporter import SyncReport, ProviderReport, format_console, format_pr_body
import sync_models


# ---------------------------------------------------------------------------
# merger.py tests
# ---------------------------------------------------------------------------


class TestMakeProfileKey:
    def test_dots_become_hyphens(self):
        assert _make_profile_key('claude-sonnet-4.6') == 'claude-sonnet-4-6'

    def test_underscores_become_hyphens(self):
        assert _make_profile_key('gpt_4o') == 'gpt-4o'

    def test_slashes_become_hyphens(self):
        assert _make_profile_key('models/gemini-2.5-pro') == 'models-gemini-2-5-pro'

    def test_colons_become_hyphens(self):
        assert _make_profile_key('deepseek-r1:8b') == 'deepseek-r1-8b'

    def test_already_normalised(self):
        assert _make_profile_key('gpt-4o') == 'gpt-4o'

    def test_lowercase(self):
        assert _make_profile_key('GPT-4O') == 'gpt-4o'


class TestDeriveTitle:
    def test_known_prefix(self, title_mappings):
        assert _derive_title('gpt-4o', title_mappings) == 'GPT-4o'

    def test_claude_prefix(self, title_mappings):
        assert _derive_title('claude-sonnet-4-6', title_mappings) == 'Claude Sonnet 4.6'

    def test_fallback_capitalise(self, title_mappings):
        result = _derive_title('unknown-model-x', title_mappings)
        assert result[0].isupper()

    def test_empty_string(self, title_mappings):
        assert _derive_title('', title_mappings) == ''


class TestMerge:
    def test_new_model_added(self, current_profiles, title_mappings):
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-c'},  # NEW
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={'test-model-c': 65536},
            output_token_overrides={},
            default_output_tokens=4096,
            extra_profile_fields={'apikey': ''},
        )
        assert len(result.added) == 1
        key, profile = result.added[0]
        assert key == 'test-model-c'
        assert profile['model'] == 'test-model-c'
        assert profile['modelTotalTokens'] == 65536
        assert profile['apikey'] == ''

    def _added_title(self, current_profiles, title_mappings, entry, model_sources):
        """The title merge gives the one new model ``entry``."""
        _updated, result = merge(
            current_profiles=current_profiles,
            api_models=[{'id': 'test-model-a'}, {'id': 'test-model-b'}, entry],
            title_mappings=title_mappings,
            token_overrides={entry['id']: 65536},
            output_token_overrides={},
            default_output_tokens=4096,
            model_sources=model_sources,
        )
        assert [key for key, _profile in result.added] == [entry['id']]
        return result.added[0][1]['title']

    def test_a_new_model_takes_the_provider_name_as_written(self, current_profiles, title_mappings):
        """The provider API's own name is the title, whatever it holds."""
        entry = {'id': 'test-model-c', 'name': 'Test Model C: Preview'}
        assert self._added_title(current_profiles, title_mappings, entry, ['provider']) == 'Test Model C: Preview'

    def test_an_openrouter_listing_name_loses_its_vendor_prefix(self, current_profiles, title_mappings):
        """OpenRouter writes "Vendor: Model"; the title is the model's name alone."""
        entry = {'id': 'test-model-c', 'name': 'TestVendor: Test Model C', '_source': 'openrouter'}
        assert self._added_title(current_profiles, title_mappings, entry, ['openrouter']) == 'Test Model C'

    def test_an_openrouter_cache_name_loses_its_vendor_prefix(self, current_profiles, title_mappings, monkeypatch):
        """A provider entry with no name takes OpenRouter's, without the vendor."""
        monkeypatch.setattr(
            merger, '_OPENROUTER_CACHE', {'test-model-c': (65536, 4096, 'TestVendor: Test Model C', None, False)}
        )
        entry = {'id': 'test-model-c'}
        assert self._added_title(current_profiles, title_mappings, entry, ['provider', 'openrouter']) == 'Test Model C'

    def test_missing_model_deprecated(self, current_profiles, title_mappings):
        # test-model-b is absent from API
        api_models = [{'id': 'test-model-a'}]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert 'test-model-b' in result.deprecated
        assert updated['test-model-b'].get('deprecated') is True

    def test_token_limit_updated(self, current_profiles, title_mappings):
        # test-model-a gets a new token limit from API
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={'test-model-a': 99999},  # override differs from current 16384
            output_token_overrides={},
            default_output_tokens=4096,
        )
        changed_keys = [r[0] for r in result.updated]
        assert 'test-model-a' in changed_keys
        assert updated['test-model-a']['modelTotalTokens'] == 99999

    def test_no_changes_when_identical(self, current_profiles, title_mappings):
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={
                'test-model-a': 16384,  # Same as current
                'test-model-b': 32768,  # Same as current
            },
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert result.added == []
        assert result.updated == []
        assert result.deprecated == []
        assert set(result.unchanged) == {'test-model-a', 'test-model-b'}

    def test_already_deprecated_model_stays_unchanged(self, title_mappings):
        profiles = {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelTotalTokens': 16384,
                'deprecated': True,
                'apikey': '',
            }
        }
        api_models = []  # Still absent
        updated, result = merge(
            current_profiles=profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        # Already deprecated — should be in unchanged, not deprecated again
        assert 'test-model-a' not in result.deprecated
        assert 'test-model-a' in result.unchanged

    def test_deprecated_model_reinstated_when_back_in_api(self, title_mappings):
        profiles = {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelTotalTokens': 16384,
                'deprecated': True,
                # Marked by the sync, so the sync may lift it again. Without this the
                # mark is a human's and stays — see TestDeprecationIsNotUndoneByTheSync.
                'deprecatedBy': 'provider',
                'apikey': '',
            }
        }
        api_models = [{'id': 'test-model-a'}]  # Back in API
        updated, result = merge(
            current_profiles=profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={'test-model-a': 16384},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None
        assert any(r[0] == 'test-model-a' and r[1] == 'deprecated' for r in result.updated)

    def test_new_profile_gets_apikey_field(self, current_profiles, title_mappings):
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-new'},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={'test-model-new': 32768},
            output_token_overrides={},
            default_output_tokens=4096,
            extra_profile_fields={'apikey': ''},
        )
        new_profile = updated.get('test-model-new', {})
        assert 'apikey' in new_profile


class TestModelSources:
    """Tests for the new --model-source ordering and discovery semantics."""

    def test_default_model_sources_used_when_none_passed(self, current_profiles, title_mappings):
        """merge() must accept model_sources=None and fall back to default order."""
        api_models = [{'id': 'test-model-a'}]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            model_sources=None,  # explicit None — should default to all three
        )
        # No crash; existing profile is processed normally.
        assert 'test-model-a' in updated

    def test_provider_API_ctx_wins_with_default_order(self, current_profiles, title_mappings):
        """When the api_entry is from the provider API and has context_window, that value wins."""
        api_models = [
            {'id': 'test-model-a', 'context_window': 99999},  # _source defaults to 'provider API'
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            model_sources=['provider', 'openrouter', 'litellm'],
        )
        assert updated['test-model-a']['modelTotalTokens'] == 99999
        assert updated['test-model-a'].get('_src_modelTotalTokens') == 'provider API'

    def test_openrouter_source_marks_modelSource(self, current_profiles, title_mappings):
        """An api_entry with _source='openrouter' produces modelSource='openrouter' on new profiles."""
        api_models = [
            {'id': 'test-model-new', '_source': 'openrouter', 'context_window': 32000},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            model_sources=['openrouter', 'litellm'],
            extra_profile_fields={'apikey': ''},
        )
        new_profile = updated['test-model-new']
        assert new_profile['modelSource'] == 'openrouter'
        assert new_profile['modelTotalTokens'] == 32000

    def test_config_override_wins_over_all_sources(self, current_profiles, title_mappings):
        """token_limit_overrides always wins, regardless of model_sources order or content."""
        api_models = [
            {'id': 'test-model-a', 'context_window': 50000},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={'test-model-a': 123456},
            output_token_overrides={},
            default_output_tokens=4096,
            model_sources=['provider'],
        )
        assert updated['test-model-a']['modelTotalTokens'] == 123456
        assert updated['test-model-a'].get('_src_modelTotalTokens') == 'sync_models.config.json'


# ---------------------------------------------------------------------------
# patcher.py tests
# ---------------------------------------------------------------------------


class TestPatcher:
    def test_load_json5(self, sample_services_json_file):
        data = patcher_load(sample_services_json_file)
        assert 'preconfig' not in data
        assert data['properties'][0]['name'] == 'model'

    def test_get_profiles(self, sample_services_json_file):
        profiles = get_profiles(sample_services_json_file)
        # Keyed by model id; custom is no model
        assert set(profiles.keys()) == {'test-model-a', 'test-model-b'}
        assert profiles['test-model-a'] == {
            'title': 'Test Model A',
            'model': 'test-model-a',
            'modelSource': 'manual',
            'modelTotalTokens': 16384,
            'modelOutputTokens': 4096,
        }

    def test_patch_preserves_comments(self, sample_services_json_file):
        original = Path(sample_services_json_file).read_text(encoding='utf-8')
        comments = [line.strip() for line in original.splitlines() if '//' in line]
        assert len(comments) >= 6

        new_profiles = {
            'test-model-a': {'title': 'Test Model A', 'model': 'test-model-a', 'modelTotalTokens': 16384},
            'test-model-c': {'title': 'Test Model C', 'model': 'test-model-c', 'modelTotalTokens': 65536},
        }
        result = patcher_patch(sample_services_json_file, new_profiles, dry_run=True)

        # Every comment survives, on its own line as before
        result_lines = [line.strip() for line in result.splitlines()]
        assert all(comment in result_lines for comment in comments)

        # The new model is a branch, first: a new model is the newest
        branches = list(json5.loads(result)['properties'][0]['enum'])
        assert branches == ['test-model-c', 'test-model-a', 'test-model-b', 'custom']

        # A model the profiles leave out keeps its branch: a write never deletes one
        assert '"test-model-b": {' in result

    def test_patch_dry_run_does_not_write(self, sample_services_json_file):
        original = Path(sample_services_json_file).read_text(encoding='utf-8')
        new_profiles = {'only-new': {'title': 'Only New', 'model': 'only-new', 'modelTotalTokens': 1024}}
        patcher_patch(sample_services_json_file, new_profiles, dry_run=True)
        after = Path(sample_services_json_file).read_text(encoding='utf-8')
        assert original == after  # File must be untouched

    def test_patch_apply_writes_file(self, sample_services_json_file):
        new_profiles = {
            'test-model-a': {
                'title': 'Test Model A Updated',
                'model': 'test-model-a',
                'modelTotalTokens': 32000,
                'apikey': '',
            }
        }
        patcher_patch(sample_services_json_file, new_profiles, dry_run=False)

        # Re-read and verify: the constant changed, the title (not a sync's to rename) did not
        updated_profiles = get_profiles(sample_services_json_file)
        assert updated_profiles['test-model-a']['modelTotalTokens'] == 32000
        assert updated_profiles['test-model-a']['title'] == 'Test Model A'
        assert 'test-model-b' in updated_profiles
        assert 'apikey' not in Path(sample_services_json_file).read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# smoke.py tests
# ---------------------------------------------------------------------------


class TestSmokeTest:
    def test_pass_on_successful_call(self):
        from core.smoke import run

        client = MagicMock()
        completion = MagicMock()
        completion.choices = [MagicMock()]
        client.chat.completions.create.return_value = completion

        result = run('chat_openai_compat', client, 'gpt-test')
        assert result.passed()
        assert result.outcome == 'pass'

    def test_skip_on_auth_error(self):
        from core.smoke import run

        client = MagicMock()
        client.chat.completions.create.side_effect = Exception('403 Forbidden access_denied')

        result = run('chat_openai_compat', client, 'gpt-test')
        assert not result.passed()
        assert result.outcome == 'skip'

    def test_smoke_gates_new_model(self, current_profiles, title_mappings):
        """
        When a new model fails smoke test, it must not appear in the updated profiles.
        The sync pipeline in CloudProvider.sync() uses smoke to gate new models.
        """
        # Simulate what CloudProvider.sync() does:
        # new model "test-model-c" would be smoke-tested before adding
        client = MagicMock()
        client.chat.completions.create.side_effect = Exception('403 access_denied')

        result = run('chat_openai_compat', client, 'test-model-c')
        assert not result.passed()

        # Because smoke failed, we do NOT pass this model to merge()
        # so it should not appear in updated_profiles
        verified_models = []  # smoke failed → not included
        updated, merge_result = merge(
            current_profiles=current_profiles,
            api_models=verified_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert 'test-model-c' not in updated

    def test_unknown_smoke_type_raises(self):
        from core.smoke import run

        with pytest.raises(KeyError):
            run('chat_unknown_provider', MagicMock(), 'some-model')


# ---------------------------------------------------------------------------
# reporter.py tests
# ---------------------------------------------------------------------------


class TestReporter:
    def _make_report(self, dry_run: bool = False) -> SyncReport:
        report = SyncReport(dry_run=dry_run)
        pr = ProviderReport(provider='llm_openai')
        pr.added = [('gpt-o3', {'title': 'GPT-o3', 'model': 'gpt-o3', 'modelTotalTokens': 200000})]
        pr.updated = [('gpt-4o', 'modelTotalTokens', 128000, 200000)]
        pr.deprecated = ['gpt-4-turbo']
        pr.skipped = [('gpt-o5-preview', '503 model_overloaded')]
        report.add(pr)
        return report

    def test_console_includes_provider_name(self):
        report = self._make_report()
        output = format_console(report)
        assert 'llm_openai' in output

    def test_console_shows_added_model(self):
        report = self._make_report()
        output = format_console(report)
        assert 'gpt-o3' in output

    def test_console_shows_deprecated_model(self):
        report = self._make_report()
        output = format_console(report)
        assert 'gpt-4-turbo' in output

    def test_pr_body_is_markdown(self):
        report = self._make_report()
        body = format_pr_body(report)
        assert '##' in body
        assert '`llm_openai`' in body

    def test_pr_body_dry_run_label(self):
        report = self._make_report(dry_run=True)
        body = format_pr_body(report)
        assert 'dry run' in body.lower()

    def test_pr_body_no_changes(self):
        report = SyncReport(dry_run=False)
        pr = ProviderReport(provider='llm_test')
        pr.unchanged_count = 5
        report.add(pr)
        body = format_pr_body(report)
        assert 'No changes' in body

    def test_error_provider_shown_in_console(self):
        report = SyncReport()
        pr = ProviderReport(provider='llm_broken')
        pr.error = 'Connection refused'
        report.add(pr)
        output = format_console(report)
        assert 'ERROR' in output

    def test_discovery_skipped_shown_in_console(self):
        """When discovery_skipped is set, the console output must surface the hint."""
        report = SyncReport()
        pr = ProviderReport(provider='llm_anthropic')
        pr.discovery_skipped = True
        pr.unchanged_count = 5
        report.add(pr)
        output = format_console(report)
        assert 'discovery skipped' in output.lower()

    def test_discovery_skipped_shown_in_pr_body(self):
        """When discovery_skipped is set, the PR body must include the warning even with no changes."""
        report = SyncReport()
        pr = ProviderReport(provider='llm_anthropic')
        pr.discovery_skipped = True
        pr.unchanged_count = 5
        report.add(pr)
        body = format_pr_body(report)
        assert 'Discovery skipped' in body
        assert 'llm_anthropic' in body


# ---------------------------------------------------------------------------
# CLI flag validation tests
# ---------------------------------------------------------------------------


class TestCliValidation:
    """argparse-level validation for the new flag set."""

    def _run_cli(self, *args):
        """Invoke sync_models.py as a subprocess and return (returncode, stderr)."""
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[3]
        script = repo_root / 'tools' / 'sync_models' / 'src' / 'sync_models.py'
        result = subprocess.run(
            [sys.executable, str(script), *args],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        return result.returncode, result.stderr

    def test_allow_fallback_requires_enable_discovery(self):
        rc, stderr = self._run_cli('--provider', 'llm_openai', '--allow-fallback-discovery')
        assert rc != 0
        assert '--allow-fallback-discovery' in stderr
        assert '--enable-discovery' in stderr

    def test_duplicate_model_source_rejected(self):
        rc, stderr = self._run_cli(
            '--provider',
            'llm_openai',
            '--model-source',
            'provider',
            '--model-source',
            'provider',
        )
        assert rc != 0
        assert 'must not be repeated' in stderr.lower() or 'duplicate' in stderr.lower() or '--model-source' in stderr


# ---------------------------------------------------------------------------
# Swapped output tokens (context window reported as the completion limit)
# ---------------------------------------------------------------------------


class TestSwappedOutputTokens:
    def test_swapped_candidate_is_not_used_for_new_profile(self, current_profiles, title_mappings):
        # Source reports the same number for both fields — the swap signature.
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-c', 'context_window': 128000, 'max_output_tokens': 128000},
        ]
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            output_limit_below_context=True,
        )
        profile = updated['test-model-c']
        assert profile['modelTotalTokens'] == 128000
        assert profile['modelOutputTokens'] == 4096

    def test_equal_values_kept_when_provider_has_no_separate_limit(self, current_profiles, title_mappings):
        # Mistral and xAI accept max_tokens up to the window, so equality is real data.
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-c', 'context_window': 128000, 'max_output_tokens': 128000},
        ]
        updated, _ = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-c']['modelOutputTokens'] == 128000

    def test_genuine_output_limit_is_kept(self, current_profiles, title_mappings):
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-c', 'context_window': 128000, 'max_output_tokens': 32768},
        ]
        updated, _ = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-c']['modelOutputTokens'] == 32768

    def test_override_still_wins_over_source(self, current_profiles, title_mappings):
        api_models = [
            {'id': 'test-model-a'},
            {'id': 'test-model-b'},
            {'id': 'test-model-c', 'context_window': 128000, 'max_output_tokens': 128000},
        ]
        updated, _ = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={'test-model-c': 16384},
            default_output_tokens=4096,
            output_limit_below_context=True,
        )
        assert updated['test-model-c']['modelOutputTokens'] == 16384

    def test_fallback_default_does_not_overwrite_existing_value(self, title_mappings):
        # A profile that already carries a real limit must survive a source that
        # only offers a swapped value — the 4096 default is for new profiles.
        profiles = {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelSource': 'provider',
                'modelTotalTokens': 128000,
                'modelOutputTokens': 32768,
                'apikey': '',
            },
        }
        api_models = [{'id': 'test-model-a', 'context_window': 128000, 'max_output_tokens': 128000}]
        updated, _ = merge(
            current_profiles=profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            output_limit_below_context=True,
        )
        assert updated['test-model-a']['modelOutputTokens'] == 32768

    def test_find_swapped_output_profiles(self):
        profiles = {
            'bad': {'model': 'm1', 'modelSource': 'provider', 'modelTotalTokens': 131072, 'modelOutputTokens': 131072},
            'good': {'model': 'm2', 'modelSource': 'provider', 'modelTotalTokens': 131072, 'modelOutputTokens': 32768},
            'no-output-key': {'model': 'm3', 'modelTotalTokens': 131072},
            'custom': {'model': ''},
        }
        assert find_swapped_output_profiles(profiles) == [('bad', 131072)]

    def test_deprecated_and_confirmed_profiles_are_not_reported(self):
        profiles = {
            'dead': {
                'model': 'm1',
                'deprecated': True,
                'modelTotalTokens': 131072,
                'modelOutputTokens': 131072,
            },
            'confirmed': {'model': 'm2', 'modelTotalTokens': 16384, 'modelOutputTokens': 16384},
            'suspect': {'model': 'm3', 'modelTotalTokens': 131072, 'modelOutputTokens': 131072},
        }
        assert find_swapped_output_profiles(profiles, confirmed_models={'m2': 16384}) == [('suspect', 131072)]

    def test_every_branch_counts_whatever_first_listed_it(self):
        # A branch records no source, and the node calls every model through its own provider
        profiles = {
            'listed-natively': {'model': 'm1', 'modelTotalTokens': 131072, 'modelOutputTokens': 131072},
            'found-on-openrouter': {'model': 'm2', 'modelTotalTokens': 131072, 'modelOutputTokens': 131072},
        }
        assert len(find_swapped_output_profiles(profiles)) == 2

    def test_catalogue_gate_is_clean(self):
        # The real gate: fails where the provider caps completions below its window.
        repo_root = Path(__file__).resolve().parents[3]
        config = sync_models._load_config()
        providers = sorted(sync_models._PROVIDER_REGISTRY)
        # It reads every node's branches: a gate that read nothing would pass vacuously
        for name in providers:
            assert get_profiles(str(repo_root / sync_models._SERVICES_JSON_PATHS[name])), name
        errors, _ = sync_models.check_swapped_outputs(repo_root, providers, config)
        assert not errors, 'Models sending the context window as max_tokens:\n' + '\n'.join(
            f'{p}: {k} ({v:,})' for p, k, v in errors
        )

    def test_the_gate_fails_on_a_capped_branch(self, tmp_path):
        # A copy of llm_openai with one branch sending its whole window as max_tokens
        repo_root = Path(__file__).resolve().parents[3]
        rel = sync_models._SERVICES_JSON_PATHS['llm_openai']
        target = tmp_path / rel
        target.parent.mkdir(parents=True)
        target.write_bytes((repo_root / rel).read_bytes())
        # Seeded by hand on a current model (a deprecated branch is exempt): patch() itself holds an
        # output that grows past 2x
        node = patcher.read_selector(str(target))
        output = patcher._constant_entries(node.branches['gpt-5.5'])['modelOutputTokens'].get('default')
        target.write_text(node.text[: output.start] + '1050000' + node.text[output.end :], encoding='utf-8')

        errors, _ = sync_models.check_swapped_outputs(tmp_path, ['llm_openai'], sync_models._load_config())
        assert errors == [('llm_openai', 'gpt-5.5', 1050000)]

    @pytest.mark.parametrize('override, failing', [(8192, True), (1050000, False)])
    def test_an_override_confirms_only_the_value_it_states(self, tmp_path, override, failing):
        # A capped branch stores 1050000/1050000 and an override proposes 8192: the sync holds
        # 8192 (below a tenth), so the file keeps 1050000 and the override confirms nothing
        repo_root = Path(__file__).resolve().parents[3]
        rel = sync_models._SERVICES_JSON_PATHS['llm_openai']
        target = tmp_path / rel
        target.parent.mkdir(parents=True)
        target.write_bytes((repo_root / rel).read_bytes())
        node = patcher.read_selector(str(target))
        output = patcher._constant_entries(node.branches['gpt-5.5'])['modelOutputTokens'].get('default')
        target.write_text(node.text[: output.start] + '1050000' + node.text[output.end :], encoding='utf-8')
        assert patcher.held_limits(
            {'modelTotalTokens': 1050000, 'modelOutputTokens': 1050000}, {'modelOutputTokens': 8192}
        )
        config = sync_models._load_config()
        config['model_output_tokens']['overrides']['gpt-5.5'] = override

        errors, _ = sync_models.check_swapped_outputs(tmp_path, ['llm_openai'], config)

        assert (errors == [('llm_openai', 'gpt-5.5', 1050000)]) is failing


# ---------------------------------------------------------------------------
# Deprecation authority
# ---------------------------------------------------------------------------


class TestSourceAuthority:
    def test_a_source_owns_the_profiles_it_discovered(self):
        assert _source_is_authoritative('provider', 'provider') is True
        assert _source_is_authoritative('provider', 'manual') is True
        assert _source_is_authoritative('openrouter', 'openrouter') is True
        assert _source_is_authoritative('litellm', 'litellm') is True

    def test_a_source_has_no_authority_over_another_source_profile(self):
        assert _source_is_authoritative('provider', 'openrouter') is False
        assert _source_is_authoritative('openrouter', 'provider') is False
        assert _source_is_authoritative('openrouter', 'manual') is False
        assert _source_is_authoritative('litellm', 'openrouter') is False

    def test_display_labels_are_not_accepted_as_keys(self):
        # Authority is decided on canonical keys only; a label must never reach here.
        assert _source_is_authoritative('Anthropic API', 'provider') is False
        assert _source_is_authoritative('OpenRouter', 'openrouter') is False
        assert _source_is_authoritative('something else', 'provider') is False


class TestDeprecationIsNotUndoneByTheSync:
    def _profile(self, **extra):
        base = {
            'title': 'Test Model A',
            'model': 'test-model-a',
            'modelSource': 'provider',
            'modelTotalTokens': 16384,
            'modelOutputTokens': 4096,
            'deprecated': True,
            'migration': "Please use 'test-model-b' instead",
            'apikey': '',
        }
        base.update(extra)
        return {'test-model-a': base}

    def test_hand_marked_profile_survives_the_model_reappearing(self, title_mappings):
        # No deprecatedBy — a human marked this. The provider listing still returning
        # the model is exactly the case that made someone mark it by hand.
        updated, _ = merge(
            current_profiles=self._profile(),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is True
        assert updated['test-model-a'].get('migration') == "Please use 'test-model-b' instead"

    def test_sync_marked_profile_is_lifted_when_the_model_returns(self, title_mappings):
        updated, result = merge(
            current_profiles=self._profile(deprecatedBy='provider'),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        profile = updated['test-model-a']
        assert profile.get('deprecated') is None
        assert profile.get('deprecatedBy') is None
        assert profile.get('migration') is None
        assert any(r[0] == 'test-model-a' and r[1] == 'deprecated' for r in result.updated)

    def test_an_authoritative_source_lifts_a_mark_another_source_applied(self, title_mappings):
        # A keyless run can stamp deprecatedBy='openrouter' on a 'provider' profile via
        # the expiration branch. Requiring the stamp to match would strand it deprecated
        # with no source able to clear it, so authority over the profile is what counts.
        updated, _ = merge(
            current_profiles=self._profile(deprecatedBy='openrouter'),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None

    def test_a_source_without_authority_cannot_lift(self, title_mappings):
        updated, _ = merge(
            current_profiles=self._profile(modelSource='openrouter', deprecatedBy='openrouter'),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            deprecation_source_key='provider',
        )
        assert updated['test-model-a'].get('deprecated') is True

    def test_a_standing_mark_is_reported_not_silent(self, title_mappings):
        _, result = merge(
            current_profiles=self._profile(),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert result.reappeared_deprecated == ['test-model-a']

    def test_deprecating_records_the_source(self, current_profiles, title_mappings):
        # test-model-b absent from the API, discovered by the native provider.
        updated, result = merge(
            current_profiles=current_profiles,
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            deprecation_source='Anthropic API',
            deprecation_source_key='provider',
        )
        assert 'test-model-b' in result.deprecated
        assert updated['test-model-b']['deprecatedBy'] == 'provider'


class TestReappearedDeprecatedIsReported:
    def test_a_provider_whose_only_finding_is_a_standing_mark_is_not_a_pure_skip(self):
        pr = ProviderReport(provider='llm_gemini')
        pr.reappeared_deprecated = ['gemini-3-pro-image']
        assert pr.has_changes() is True

    def test_it_survives_the_skip_path_in_the_console_output(self):
        pr = ProviderReport(provider='llm_gemini')
        pr.warning = 'ran without a key'
        pr.reappeared_deprecated = ['gemini-3-pro-image']
        report = SyncReport(providers=[pr])
        assert 'gemini-3-pro-image' in format_console(report)

    def test_it_survives_into_the_pr_body(self):
        pr = ProviderReport(provider='llm_gemini')
        pr.reappeared_deprecated = ['gemini-3-pro-image']
        assert 'gemini-3-pro-image' in format_pr_body(SyncReport(providers=[pr]))


# ---------------------------------------------------------------------------
# Re-verifying models already in the catalogue
# ---------------------------------------------------------------------------


class TestRetiredModelsDeprecation:
    def _profiles(self, model_source='openrouter'):
        return {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelSource': model_source,
                'modelTotalTokens': 16384,
                'modelOutputTokens': 4096,
                'apikey': '',
            }
        }

    def test_a_direct_refusal_deprecates_regardless_of_who_discovered_it(self, title_mappings):
        # The provider API has no authority over an 'openrouter' profile when the
        # signal is absence from a listing. A refusal to run it is different.
        updated, result = merge(
            current_profiles=self._profiles(model_source='openrouter'),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            retired_models={'test-model-a': '404 NOT_FOUND: no longer available'},
        )
        assert updated['test-model-a']['deprecated'] is True
        # Marked as call-verified, not as the source: the listing path must not lift it.
        assert updated['test-model-a']['deprecatedBy'] == CALL_VERIFIED
        assert 'test-model-a' in result.deprecated

    def test_the_providers_suggested_replacement_becomes_the_migration_note(self, title_mappings):
        updated, _ = merge(
            current_profiles=self._profiles(),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            retired_models={
                'test-model-a': (
                    'This model models/gemini-2.5-flash is no longer available to new users. '
                    'Please update your code to use models/gemini-3.6-flash instead.'
                )
            },
        )
        assert 'models/gemini-3.6-flash' in updated['test-model-a']['migration']

    def test_a_hand_written_migration_note_is_kept(self, title_mappings):
        profiles = self._profiles()
        profiles['test-model-a']['migration'] = "Please use 'test-model-b' instead"
        updated, _ = merge(
            current_profiles=profiles,
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
            retired_models={'test-model-a': '404 not found'},
        )
        assert updated['test-model-a']['migration'] == "Please use 'test-model-b' instead"

    def test_nothing_changes_without_verification(self, title_mappings):
        updated, result = merge(
            current_profiles=self._profiles(),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None
        assert result.deprecated == []


class TestMigrationFromProvider:
    def test_extracts_the_named_replacement(self):
        note = _migration_from_provider('Please update your code to use models/gemini-3.6-flash.', 'Gemini API')
        assert "'models/gemini-3.6-flash'" in note

    def test_falls_back_when_no_replacement_is_named(self):
        note = _migration_from_provider('404 not found', 'Gemini API')
        assert 'Gemini API' in note

    def test_ignores_prose_that_is_not_a_model_id(self):
        note = _migration_from_provider('You must use a valid key to continue', 'Gemini API')
        assert 'Please select a current model' in note


class TestCallVerifiedMarksSurviveTheListing:
    """
    The premise of a call-verified retirement is that the provider still lists
    the model. So the listing path must not be able to lift one, or the next
    scheduled run — which never passes --verify-existing — resurrects it and
    deletes the provider's replacement note.
    """

    def _marked(self, deprecated_by):
        return {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelSource': 'provider',
                'modelTotalTokens': 16384,
                'modelOutputTokens': 4096,
                'deprecated': True,
                'deprecatedBy': deprecated_by,
                'migration': "Model retired by the provider. Please use 'test-model-b' instead.",
                'apikey': '',
            }
        }

    def test_a_listing_run_does_not_resurrect_a_call_made_mark(self, title_mappings):
        updated, _ = merge(
            current_profiles=self._marked(CALL_VERIFIED),
            api_models=[{'id': 'test-model-a'}],  # still listed, as expected
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a']['deprecated'] is True
        assert 'test-model-b' in updated['test-model-a']['migration']

    def test_a_listing_run_still_lifts_a_listing_made_mark(self, title_mappings):
        updated, _ = merge(
            current_profiles=self._marked('provider'),
            api_models=[{'id': 'test-model-a'}],
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None


class TestFailureClassification:
    def test_an_explicit_retirement_is_the_only_thing_that_deprecates(self):
        error = _not_found('This model is no longer available to new users. Please use model-y')
        assert classify_failure(error).outcome == 'retired'

    def test_a_bare_404_is_reported_not_acted_on(self):
        # OpenAI answers this for a retired model and for one the key cannot reach.
        error = _not_found('The model `gpt-x` does not exist or you do not have access to it.')
        assert classify_failure(error).outcome == 'missing'

    def test_a_method_mismatch_is_not_a_retirement(self):
        error = _not_found('models/x is not found for API version v1beta, or is not supported for generateContent')
        assert classify_failure(error).outcome == 'missing'

    def test_a_transient_failure_never_looks_like_a_retirement(self):
        for message in ('429 rate limit exceeded', '503 service unavailable', 'connection timeout', 'overloaded'):
            assert classify_failure(Exception(message)).outcome == 'error', message

    def test_a_404_in_the_text_of_an_untyped_error_is_not_a_404(self):
        # The old string match turned any message mentioning 404 into a retirement.
        assert classify_failure(Exception('failed to fetch the 404 page')).outcome != 'retired'

    def test_an_auth_failure_is_not_a_retirement(self):
        assert classify_failure(Exception('401 unauthorized')).outcome == 'skip'
        assert classify_failure(Exception('permission denied for this model')).outcome == 'skip'


class TestOpenRouterExpirationRespectsOwnership:
    """
    An expiry OpenRouter publishes is evidence about the models it serves, not
    about one the native provider still supports. Acting on it regardless of
    ownership lets a keyless run hide a working model.
    """

    def _profile(self, model_source):
        return {
            'test-model-a': {
                'title': 'Test Model A',
                'model': 'test-model-a',
                'modelSource': model_source,
                'modelTotalTokens': 16384,
                'modelOutputTokens': 4096,
                'apikey': '',
            }
        }

    def _expired_entry(self):
        return [{'id': 'test-model-a', '_source': 'openrouter', 'expiration_date': '2026-01-01'}]

    def test_it_deprecates_a_profile_openrouter_owns(self, title_mappings):
        updated, result = merge(
            current_profiles=self._profile('openrouter'),
            api_models=self._expired_entry(),
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a']['deprecated'] is True
        assert updated['test-model-a']['deprecatedBy'] == 'openrouter'
        assert 'test-model-a' in result.deprecated

    def test_it_leaves_a_native_profile_alone(self, title_mappings):
        updated, result = merge(
            current_profiles=self._profile('provider'),
            api_models=self._expired_entry(),
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None
        assert 'test-model-a' not in result.deprecated

    def test_it_leaves_a_hand_added_profile_alone(self, title_mappings):
        updated, _ = merge(
            current_profiles=self._profile('manual'),
            api_models=self._expired_entry(),
            title_mappings=title_mappings,
            token_overrides={},
            output_token_overrides={},
            default_output_tokens=4096,
        )
        assert updated['test-model-a'].get('deprecated') is None


class TestRetirementAnomaly:
    """
    A per-model verdict that arrives for the whole provider at once is not N
    retirements; it is one failure a level up. Retire an API version and every
    call answers with the same 404 and the same wording, which is exactly what
    the retirement phrases match.
    """

    def test_a_majority_verdict_is_treated_as_an_api_failure(self):
        assert is_retirement_anomaly(6, 10) is True
        assert is_retirement_anomaly(26, 26) is True

    def test_a_normal_handful_is_believed(self):
        # The real gemini case: five of twenty-six.
        assert is_retirement_anomaly(5, 26) is False
        assert is_retirement_anomaly(1, 3) is False

    def test_exactly_half_is_not_a_majority(self):
        assert is_retirement_anomaly(5, 10) is False

    def test_nothing_retired_is_never_an_anomaly(self):
        assert is_retirement_anomaly(0, 26) is False

    def test_nothing_verified_cannot_be_judged(self):
        # No calls were made, so there is no ratio to reason about.
        assert is_retirement_anomaly(3, 0) is False


# ---------------------------------------------------------------------------
# Reasoning flag lookup
# ---------------------------------------------------------------------------


class TestReasoningLookup:
    """
    How a stored model ID is matched against the OpenRouter cache.

    The cache is keyed by the bare vendor ID, while nodes store prefixed forms:
    a host reselling another vendor's model ("openai/gpt-5.2"), or Gemini's
    "models/..." IDs. Whether a model reasons belongs to the model, not to the
    host serving it, so the name alone is enough to recognise it.
    """

    @pytest.fixture(autouse=True)
    def _cache(self, monkeypatch):
        """Load a small OpenRouter cache, so no test reaches the network."""
        monkeypatch.setattr(
            merger,
            '_OPENROUTER_CACHE',
            {
                'gpt-5.2': (400000, 128000, 'OpenAI: GPT-5.2', None, True),
                'claude-opus-4.5': (200000, 64000, 'Anthropic: Claude Opus 4.5', None, True),
                'gemini-3-flash-preview': (1048576, 65536, 'Google: Gemini 3 Flash', None, True),
                'gpt-4o': (128000, 16384, 'OpenAI: GPT-4o', None, False),
            },
        )

    def test_a_bare_id_still_resolves(self):
        assert _is_reasoning_model('gpt-5.2') is True
        assert _is_reasoning_model('gpt-4o') is False

    def test_a_resold_vendor_model_resolves(self):
        """A host stores the vendor's model under its own prefix."""
        assert _is_reasoning_model('openai/gpt-5.2') is True
        assert _is_reasoning_model('anthropic/claude-opus-4.5') is True

    def test_a_models_prefixed_id_resolves(self):
        """Gemini stores "models/..." while OpenRouter keys the bare name."""
        assert _is_reasoning_model('models/gemini-3-flash-preview') is True

    def test_hyphens_still_match_openrouter_dots(self):
        """Anthropic profiles write claude-opus-4-5 where OpenRouter writes 4.5."""
        assert _is_reasoning_model('anthropic/claude-opus-4-5') is True

    def test_a_model_the_cache_does_not_know_falls_back_to_the_family(self):
        assert _is_reasoning_model('deepseek-ai/DeepSeek-R1') is True
        assert _is_reasoning_model('some-org/plain-chat-model') is False

    def test_qwen_4_is_a_reasoning_family(self):
        """Qwen 4 thinks by default (https://ollama.com/library/qwen4), under any tag."""
        assert _is_reasoning_model('qwen4:latest') is True
        assert _is_reasoning_model('qwen4-max') is True

    def test_a_listed_non_reasoning_model_stays_false(self):
        assert _is_reasoning_model('openai/gpt-4o') is False

    def test_candidates_are_ordered_and_unique(self):
        assert merger._openrouter_name_candidates('openai/gpt-5.2') == ['openai/gpt-5.2', 'gpt-5.2']
        assert merger._openrouter_name_candidates('claude-opus-4-5') == ['claude-opus-4-5', 'claude-opus-4.5']


# =============================================================================
# R270: a node converted to the egress proxy never gets its dropped fields back
# =============================================================================


#: Modules whose open() takes the file first and the mode second, as the builtin does
_OPEN_MODULES = frozenset({'io', 'codecs', 'builtins', 'os'})


def _call_name(call: ast.Call) -> tuple:
    """
    Name a call: (its owner when it is ``owner.name(...)`` on a plain name, its name).

    Args:
        call: A Call node

    Returns:
        (owner or None, name or None)
    """
    func = call.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        return owner, func.attr
    return None, None


def _open_writes(call: ast.Call, owner) -> bool:
    """
    Tell whether an open() call can write: its mode holds w, a, x or +, or is not a literal.

    The builtin (and io.open, codecs.open) takes the mode second; a Path's .open
    takes it first. A mode= keyword wins either way. No mode reads.
    """
    method = isinstance(call.func, ast.Attribute) and owner not in _OPEN_MODULES
    mode = next((keyword.value for keyword in call.keywords if keyword.arg == 'mode'), None)
    if mode is None:
        position = 0 if method else 1
        mode = call.args[position] if len(call.args) > position else None
    if mode is None:
        return False
    if not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)):
        return True  # a mode decided at run time could be anything
    return bool(set(mode.value) & set('wax+'))


def _writes(text: str) -> list:
    """
    Every call in ``text`` that writes a file, read from its syntax tree.

    Comments and docstrings are never calls, and a call is a call however it
    is spaced (``open (path, 'w')``).

    Args:
        text: Python source

    Returns:
        The calls' source text, in order: open() whose mode holds w, a, x or + (or
        is not a literal), and every os.replace / os.rename / shutil.copy* /
        shutil.move / .write_text / .write_bytes
    """
    found = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.Call):
            continue
        owner, name = _call_name(node)
        writes = (
            (name == 'open' and _open_writes(node, owner))
            or (owner == 'os' and name in ('replace', 'rename'))
            or (owner == 'shutil' and name is not None and (name.startswith('copy') or name == 'move'))
            or name in ('write_text', 'write_bytes')
        )
        if writes:
            found.append(((node.lineno, node.col_offset), ast.get_source_segment(text, node)))
    return [call for _position, call in sorted(found)]


def _services(tmp_path: Path, text: str) -> Path:
    """A services file with ``text`` (JSONC, as the real ones are)."""
    path = tmp_path / 'services.json'
    path.write_text(text, encoding='utf-8')
    return path


class TestFormatGuard:
    """
    The tool reads and writes the B6 node format only (R271).

    A node's models are the branches of its ``model`` selector. A file with no
    such selector lists no models the tool can read, and a pre-B6 file
    (``preconfig.profiles`` and a ``fields`` block) is no longer written: every
    node the tool syncs is B6. Both are refused, read or written, and left as
    they are.
    """

    _REPO = Path(__file__).resolve().parents[3]

    #: A shipped B6 node and its services file, relative to the repository root.
    _NODE = 'llm_gemini'
    _REL = 'nodes/src/nodes/llm_gemini/services.json'

    #: A pre-B6 node: its models in preconfig.profiles, its forms in a fields block
    _PRE_B6 = '{"preconfig": {"profiles": {"m": {"model": "m"}}, "default": "m"}, "fields": {}}'

    #: A node with no model selector (a list-form enum is no selector of branches)
    _NO_SELECTOR = '{"properties": [{"name": "model", "type": "string", "enum": [["m", "M"]]}]}'

    def _copy(self, tmp_path, text=None):
        """A shipped services file (or ``text``) at its own path under ``tmp_path``: (path, its bytes)."""
        path = tmp_path / self._REL
        path.parent.mkdir(parents=True)
        if text is None:
            path.write_bytes((self._REPO / self._REL).read_bytes())
        else:
            path.write_text(text, encoding='utf-8')
        return path, path.read_bytes()

    def test_a_b6_file_is_written(self, tmp_path):
        path, before = self._copy(tmp_path)
        profiles = get_profiles(str(path))
        profiles['models/gemini-9-pro'] = {'title': 'Gemini 9 Pro', 'model': 'models/gemini-9-pro'}

        patcher.patch(str(path), profiles)

        assert 'models/gemini-9-pro' in get_profiles(str(path))
        assert path.read_bytes() != before

    @pytest.mark.parametrize('text, refusal', [(_PRE_B6, 'pre-B6'), (_NO_SELECTOR, 'no "model" selector')])
    def test_an_unsupported_file_is_refused_and_left_untouched(self, tmp_path, text, refusal):
        path, before = self._copy(tmp_path, text)
        with pytest.raises(patcher.FormatError, match=refusal):
            patcher.patch(str(path), {'new-model': {'title': 'New', 'model': 'new-model'}})
        with pytest.raises(patcher.FormatError, match=refusal):
            get_profiles(str(path))
        assert path.read_bytes() == before

    @pytest.mark.parametrize('apply', [True, False])
    @pytest.mark.parametrize('text, refusal', [(_PRE_B6, 'pre-B6'), (_NO_SELECTOR, 'no "model" selector')])
    def test_a_sync_refuses_an_unsupported_file_before_asking_the_provider(
        self, tmp_path, monkeypatch, text, refusal, apply
    ):
        path, before = self._copy(tmp_path, text)

        def asked(*_args, **_kwargs):
            raise AssertionError('the provider was asked for models on a refused file')

        monkeypatch.setattr(CloudProvider, 'sync', asked)
        report = sync_models.sync_provider(self._NODE, sync_models._load_config(), tmp_path, apply=apply)
        assert report.error and refusal in report.error
        assert path.read_bytes() == before

    def test_an_applied_sync_needs_the_selector(self):
        # Every applied write goes through patch(), which needs the node's selector
        class _Provider(CloudProvider):
            def make_client(self, api_key):
                raise AssertionError('not reached')

            def fetch_models(self, client):
                raise AssertionError('not reached')

        with pytest.raises(ValueError, match='selector'):
            _Provider({'env_var': 'UNSET_KEY'}).sync({}, {}, {}, 4096, None, apply=True, services_json_path='x')

    #: The writes the tool makes: patch() itself, and the CI env file (no services file)
    _ALLOWED_WRITERS = [
        "core/patcher.py: open(file_path, 'w', encoding='utf-8', newline='')",
        "sync_models.py: open(github_env, 'a', encoding='utf-8')",
    ]

    def test_patch_is_the_only_writer(self):
        # No module but the patcher writes a file (the CI env file aside)
        src = Path(__file__).resolve().parents[1] / 'src'
        writers = []
        for path in sorted(src.rglob('*.py')):
            for call in _writes(path.read_text(encoding='utf-8')):
                writers.append(f'{path.relative_to(src).as_posix()}: {call}')
        assert writers == self._ALLOWED_WRITERS, writers

    @pytest.mark.parametrize(
        'code',
        [
            "open(path, 'a')",
            "open(path, 'w', encoding='utf-8')",
            "open(path, mode='x')",
            "open(path, 'r+')",
            "io.open(path, mode='wb')",
            "Path(path).open('a', encoding='utf-8')",
            'os.replace(new, path)',
            'os.rename(new, path)',
            'shutil.copyfile(new, path)',
            'shutil.copy2(new, path)',
            'shutil.move(new, path)',
            'Path(path).write_text(text)',
            'target.write_bytes(data)',
            "open (path, 'w')",  # spaced
            'open(path, mode)',  # a mode decided at run time
        ],
    )
    def test_the_writer_scan_finds_every_write(self, code):
        found = _writes(f'def f():\n    {code}\n')
        assert len(found) == 1 and found[0] in code, found

    @pytest.mark.parametrize(
        'code',
        [
            "open(path, encoding='utf-8')",
            "open(path, 'r', encoding='utf-8', newline='')",
            "open(path, 'rb')",
            'json5.load(fh)',
            "pass  # open(path, 'w') in a comment",
            '"""open(path, "a") in a docstring"""',
        ],
    )
    def test_the_writer_scan_passes_a_read(self, code):
        assert _writes(f'def f():\n    {code}\n') == []


class TestNewProfileFields:
    def test_a_node_with_a_credentials_block_gets_no_apikey(self, tmp_path):
        path = _services(
            tmp_path,
            '{"credentials": {"type": "xai"}, // the key is the connection\'s\n "preconfig": {"profiles": {}}}',
        )
        assert 'apikey' not in sync_models.new_profile_fields({}, path)

    def test_even_a_provider_config_that_names_apikey_does_not_bring_it_back(self, tmp_path):
        path = _services(tmp_path, '{"credentials": {"type": "nebius"}}')
        config = {'extra_profile_fields': {'apikey': '${ROCKETRIDE_NEBIUS_KEY}', 'tier': 'x'}}
        fields = sync_models.new_profile_fields(config, path)
        # The key is the connection's; an unrelated field stays
        assert fields == {'tier': 'x'}

    def test_a_node_without_credentials_keeps_the_key_placeholder(self, tmp_path):
        path = _services(tmp_path, '{"preconfig": {"profiles": {}}}')
        assert sync_models.new_profile_fields({}, path) == {'apikey': ''}

    def test_every_converted_shipped_node_gets_no_apikey_from_a_sync(self):
        # #3615 converted llm_openai and llm_anthropic; a sync must not re-add their key field
        repo = Path(__file__).resolve().parents[3]
        for provider in ('llm_openai', 'llm_anthropic'):
            path = repo / sync_models._SERVICES_JSON_PATHS[provider]
            fields = sync_models.new_profile_fields({}, path)
            assert 'apikey' not in fields, provider
