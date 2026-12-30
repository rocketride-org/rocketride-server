"""
Offline tests for the vision and model-host providers, and for the wiring that
every provider needs (registry, config, services file, CI workflow).

The wiring tests exist because a provider registered in the tool but missing
from the workflow is never synced, and nothing else would notice.

Run: pytest tools/sync_models/test/test_new_providers.py
"""

from __future__ import annotations

import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import sync_models
from core import merger, patcher, smoke
from core.patcher import get_profiles
from providers.anthropic import AnthropicProvider
from providers.base import CloudProvider

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WORKFLOW = _REPO_ROOT / '.github' / 'workflows' / 'sync-models.yml'
# OpenRouter's routing variants. The part after the colon tells OpenRouter how to
# route and is no part of the name a vendor answers to.
_ROUTING_VARIANTS = ('batch', 'free', 'thinking', 'nitro', 'floor', 'online', 'extended')


def _client(data):
    """
    Build a client stand-in whose model list returns ``data``.

    Args:
        data: Model objects

    Returns:
        The client stand-in
    """
    return types.SimpleNamespace(models=types.SimpleNamespace(list=lambda: types.SimpleNamespace(data=data)))


@pytest.fixture(scope='module')
def config():
    """The parsed sync_models.config.json."""
    return sync_models._load_config()


def _branch_leaves(branch):
    """
    Name every leaf a model branch supplies.

    Args:
        branch: A branch of a ``model`` selector, as data

    Returns:
        Constants and inline properties by name, references by their last segment
    """
    leaves = set()
    for entry in branch.get('properties') or []:
        if isinstance(entry, str):
            leaves.add(entry.rsplit('.', 1)[-1])
        elif isinstance(entry, dict):
            leaves.add(str(entry.get('name') or str(entry.get('base', '')).rsplit('.', 1)[-1]))
    return leaves


# ---------------------------------------------------------------------------
# Wiring shared by every provider
# ---------------------------------------------------------------------------


class TestProviderWiring:
    """Everything a registered provider needs to be synced."""

    def test_each_provider_is_complete(self, config):
        """Config block, services file and handler class all exist and agree, for every provider."""
        for name in sorted(sync_models._PROVIDER_REGISTRY):
            assert name in config['providers'], f'{name}: no config block'
            assert name in sync_models._SERVICES_JSON_PATHS, f'{name}: no services.json path'
            assert (_REPO_ROOT / sync_models._SERVICES_JSON_PATHS[name]).is_file(), name
            cls = sync_models._import_provider_class(sync_models._PROVIDER_REGISTRY[name])
            assert issubclass(cls, CloudProvider), name
            assert cls.provider_name == name

    def test_the_workflow_syncs_every_provider_with_its_key(self, config):
        """Every enabled provider is in the workflow map, with the key its config names."""
        text = _WORKFLOW.read_text(encoding='utf-8')
        mapped = dict(re.findall(r'\[(\w+)\]=(\w+)', text))
        for name in sync_models._PROVIDER_REGISTRY:
            if config['providers'][name].get('enabled', True) is False:
                continue
            assert mapped.get(name) == config['providers'][name]['env_var'], f'{name}: missing or wrong in the workflow'

    def test_the_workflow_passes_every_key_it_maps(self):
        """Each mapped key reaches both steps that read it."""
        text = _WORKFLOW.read_text(encoding='utf-8')
        for env_var in set(re.findall(r'\[\w+\]=(\w+)', text)):
            # Once for the partition step, once for the strict sync step.
            assert text.count(f'{env_var}: ${{{{ secrets.{env_var} }}}}') == 2, f'{env_var}: not passed to both steps'

    def test_provider_extra_profile_fields_reach_new_profiles(self, monkeypatch, config):
        """A provider's extra_profile_fields override and extend the defaults.

        Nebius reaches its API on a nebius connection, which holds the URL and the
        key: new profiles carry neither (the default key placeholder is dropped too).
        """
        captured = {}

        def fake_sync(self, **kwargs):
            """
            Capture the sync arguments.

            Args:
                **kwargs: CloudProvider.sync arguments
            """
            captured.update(kwargs)

        monkeypatch.setattr(CloudProvider, 'sync', fake_sync)
        sync_models.sync_provider('llm_nebius', config, _REPO_ROOT, apply=False)

        assert captured['extra_profile_fields'] == {}

    def test_a_new_profile_can_start_on_every_host(self):
        """
        A host whose branches all supply a leaf the sync does not write holds every new model.

        A driver that read a per-model endpoint (``serverbase``) from the model's
        branch needed every branch to supply one (a constant, an inline property
        or a reference). The sync writes only token limits and reasoning into a
        branch, so on such a node it must hold every new model rather than write
        a branch that cannot start. No synced host demands one now: the nodes
        that did (minimax, gmi_cloud) reach their providers on a connection that
        holds the endpoint. The rule stays checked for any host that comes to.
        Only providers this tool syncs are checked.
        """
        unguarded = []
        for name in sync_models._PROVIDER_REGISTRY:
            path = str(_REPO_ROOT / sync_models._SERVICES_JSON_PATHS[name])
            node = patcher.read_selector(path)
            seeded = [branch for key, branch in node.branches.items() if key != patcher.CUSTOM_BRANCH]
            assert seeded, f'{name}: no model branches read'
            # Every leaf all seeded branches supply besides what the sync writes
            supplied = [_branch_leaves(branch.data()) for branch in seeded]
            needed = set.intersection(*supplied) - set(patcher.MODEL_CONSTANTS)
            if needed != set(node.held_leaves):
                unguarded.append(f'{name}: every branch supplies {sorted(needed)}; held {list(node.held_leaves)}')
        assert not unguarded, '\n'.join(unguarded)
        # The real catalogue has no such host left: llm_deepseek, llm_minimax and
        # llm_gmi_cloud reach their providers on a connection (E3a), which holds the
        # endpoint, so no branch carries one and none is held
        held = {
            name
            for name in sync_models._PROVIDER_REGISTRY
            if patcher.read_selector(str(_REPO_ROOT / sync_models._SERVICES_JSON_PATHS[name])).held_leaves
        }
        assert held == set()

    def test_a_keyless_run_adds_no_openrouter_id_to_deepseek(self, monkeypatch, config):
        """OpenRouter's DeepSeek IDs are not the DeepSeek API's, so without its key nothing is added."""
        monkeypatch.delenv(config['providers']['llm_deepseek']['env_var'], raising=False)
        monkeypatch.setattr(
            merger, '_OPENROUTER_CACHE', {'deepseek-v9-new': (163840, 65536, 'DeepSeek: V9 New', None, True)}
        )
        monkeypatch.setattr(merger, '_OPENROUTER_AVAILABLE', True)

        report = sync_models.sync_provider(
            'llm_deepseek',
            config,
            _REPO_ROOT,
            apply=False,
            model_sources=['openrouter'],
            enable_discovery=True,
            allow_fallback_discovery=True,
        )

        assert report.added == []
        assert report.warning and 'ROCKETRIDE_DEEPSEEK_KEY' in report.warning


class TestChatAndVisionNodesAgree:
    """
    A chat node and its vision node carry the same token_limit_overrides.

    nodes/test/test_model_windows_agree.py checks the written files; this checks
    the config the sync writes them from, so a window pinned for one node only
    is caught before a run.
    """

    _PAIRS = [
        ('llm_openai', 'llm_vision_openai'),
        ('llm_gemini', 'llm_vision_gemini'),
        ('llm_mistral', 'llm_vision_mistral'),
    ]

    @pytest.mark.parametrize('chat, vision', _PAIRS)
    def test_both_nodes_pin_the_same_windows(self, config, chat, vision):
        """The two nodes' token_limit_overrides are the same."""
        providers = config['providers']

        assert providers[vision].get('token_limit_overrides', {}) == providers[chat].get('token_limit_overrides', {})

    def test_every_vision_node_with_a_text_sibling_is_checked(self, config):
        """A new llm_vision_<name> beside an llm_<name> must join the pairs above."""
        providers = config['providers']
        vision = [name for name in providers if name.startswith('llm_vision_')]
        pairs = {(name.replace('llm_vision_', 'llm_', 1), name) for name in vision}

        assert {pair for pair in pairs if pair[0] in providers} == set(self._PAIRS)


class TestRoutingAliases:
    """
    OpenRouter's routing variants must never become profiles.

    It lists them as models of their own — `gpt-4o:batch`, `gpt-oss-120b:free` —
    but the suffix is an instruction to OpenRouter, not part of the name the
    vendor answers to, so no native SDK accepts such an ID.
    """

    class _Provider(CloudProvider):
        """Takes every ID the cache offers, so only the alias filter decides."""

        provider_name = 'llm_test_alias'

        def make_client(self, api_key: str) -> object:
            """
            Args:
                api_key: Ignored

            Returns:
                Nothing usable; this provider never fetches
            """
            raise AssertionError('the fallback path must not build a client')

        def fetch_models(self, client: object) -> list:
            """
            Args:
                client: Ignored

            Returns:
                Nothing; discovery runs from the OpenRouter cache here
            """
            raise AssertionError('the fallback path must not call the provider API')

    def test_discovery_skips_them_and_keeps_the_base_model(self, monkeypatch):
        """The base model is listed separately, so nothing is lost by dropping the variant."""
        monkeypatch.setattr(
            merger,
            '_OPENROUTER_CACHE',
            {
                'gpt-4o': (128000, 16384, 'OpenAI: GPT-4o', None, False),
                'gpt-4o:batch': (128000, 16384, 'OpenAI: GPT-4o (batch)', None, False),
                'gpt-oss-120b:free': (131072, 32768, 'OpenAI: gpt-oss-120b (free)', None, False),
            },
        )

        found = self._Provider({'model_filter': {'include_prefixes': ['gpt-']}})._fetch_openrouter_models()

        assert [entry['id'] for entry in found] == ['gpt-4o']

    def test_no_live_profile_carries_one(self):
        """Nothing a user can pick may hold an alias the provider cannot serve."""
        offenders = []
        checked = 0
        for name, rel in sync_models._SERVICES_JSON_PATHS.items():
            # A branch records no source, so every branch a user can pick is checked
            for model_id, profile in get_profiles(str(_REPO_ROOT / rel)).items():
                checked += 1
                _, _, suffix = model_id.partition(':')
                if suffix in _ROUTING_VARIANTS and not profile.get('deprecated'):
                    offenders.append(f'{name}: {model_id}')
        assert checked > 100, f'only {checked} branches read'
        assert not offenders, 'live branches holding an OpenRouter routing alias:\n' + '\n'.join(offenders)


class TestAnthropicHaikuLatest:
    """
    `claude-haiku-latest` must never be offered by the Anthropic node.

    A fallback sync took it from OpenRouter as a native ID, but Anthropic's API
    answers it with 404 not_found_error. Its published Haiku IDs are versioned.
    """

    _BAD = 'claude-haiku-latest'

    @staticmethod
    def _entry(context, output, name):
        """
        Build one OpenRouter cache entry.

        Args:
            context: Context window
            output: Output token limit
            name: Display name

        Returns:
            The tuple shape the OpenRouter cache stores
        """
        return (context, output, name, None, True)

    def test_openrouter_discovery_rejects_it(self, monkeypatch, config):
        """The fallback catalogue offers it next to Haiku 4.5; only Haiku 4.5 gets through."""
        monkeypatch.setattr(
            merger,
            '_OPENROUTER_CACHE',
            {
                'claude-haiku-4.5': self._entry(200000, 64000, 'Anthropic: Claude Haiku 4.5'),
                self._BAD: self._entry(200000, 64000, 'Anthropic Claude Haiku Latest'),
            },
        )

        found = AnthropicProvider(config['providers']['llm_anthropic'])._fetch_openrouter_models()

        assert [entry['id'] for entry in found] == ['claude-haiku-4-5']

    def test_litellm_discovery_rejects_it(self, monkeypatch, config):
        """LiteLLM is the other fallback source, and it goes through the same filter."""
        module = types.ModuleType('litellm')
        module.model_cost = {
            'claude-haiku-4-5': {'max_tokens': 64000},
            f'anthropic/{self._BAD}': {'max_tokens': 64000},
        }
        monkeypatch.setitem(sys.modules, 'litellm', module)

        found = AnthropicProvider(config['providers']['llm_anthropic'])._fetch_litellm_models()

        assert [entry['id'] for entry in found] == ['claude-haiku-4-5']


# ---------------------------------------------------------------------------
# Provider handlers
# ---------------------------------------------------------------------------


class TestAnthropic:
    """The window and the completion limit Anthropic's models API gives."""

    # Named as in anthropic.types.ModelInfo, which has no context_window.
    _MODELS = [
        types.SimpleNamespace(id='claude-opus-5-6', max_input_tokens=1000000, max_tokens=128000),
        types.SimpleNamespace(id='claude-haiku-4-5', max_input_tokens=200000, max_tokens=64000),
        types.SimpleNamespace(id='claude-no-limits', max_input_tokens=None, max_tokens=None),
    ]

    def test_both_limits_are_read_from_the_model_object(self):
        """max_input_tokens is the window and max_tokens the completion limit."""
        assert AnthropicProvider({}).fetch_models(_client(self._MODELS)) == [
            {'id': 'claude-opus-5-6', 'context_window': 1000000, 'max_output_tokens': 128000},
            {'id': 'claude-haiku-4-5', 'context_window': 200000, 'max_output_tokens': 64000},
            {'id': 'claude-no-limits'},
        ]

    def test_the_api_limits_win_over_litellm(self, monkeypatch):
        """With both limits from the API, a new branch takes them, not litellm's 128000 for both."""
        monkeypatch.setattr(merger, '_litellm_info', lambda model_id: (128000, 128000))
        listed = AnthropicProvider({}).fetch_models(_client(self._MODELS[:1]))

        updated, _ = merger.merge(
            current_profiles={},
            api_models=listed,
            title_mappings={},
            token_overrides={},
            output_token_overrides={},
            model_sources=['provider', 'litellm'],
            output_limit_below_context=True,
        )

        assert updated['claude-opus-5-6']['modelTotalTokens'] == 1000000
        assert updated['claude-opus-5-6']['modelOutputTokens'] == 128000


class TestMistral:
    """Mistral's model card and the vision handler."""

    def test_capabilities_are_kept_from_the_model_card(self):
        """The capabilities object is copied onto each entry that has one."""
        from providers.mistral import MistralProvider

        data = [
            types.SimpleNamespace(id='mistral-large-2512', capabilities={'vision': True}),
            types.SimpleNamespace(id='codestral-2508', capabilities={'vision': False}),
            types.SimpleNamespace(id='no-card'),
            # Anything that is not dict-shaped is dropped
            types.SimpleNamespace(id='m', capabilities='vision'),
        ]

        assert MistralProvider({}).fetch_models(_client(data)) == [
            {'id': 'mistral-large-2512', 'capabilities': {'vision': True}},
            {'id': 'codestral-2508', 'capabilities': {'vision': False}},
            {'id': 'no-card'},
            {'id': 'm'},
        ]


class TestVisionGemini:
    """The two Gemini vision nodes store IDs differently."""

    def test_llm_vision_gemini_keeps_the_native_prefix(self):
        """llm_vision_gemini stores "models/..." like llm_gemini."""
        from providers.vision_gemini import VisionGeminiProvider

        provider = VisionGeminiProvider({})
        assert provider.smoke_type == 'vision_gemini'
        assert provider.normalize_model_id('models/gemini-2.5-flash') == 'models/gemini-2.5-flash'
        assert provider.litellm_to_native_model_id('gemini-2.5-flash') == 'models/gemini-2.5-flash'

    def test_accessibility_describe_stores_bare_ids(self):
        """accessibility_describe stores bare IDs in every direction."""
        from providers.vision_gemini import AccessibilityDescribeProvider

        provider = AccessibilityDescribeProvider({})
        assert provider.smoke_type == 'vision_gemini'
        assert provider.normalize_model_id('models/gemini-2.5-flash') == 'gemini-2.5-flash'
        assert provider.litellm_to_native_model_id('gemini-2.5-flash') == 'gemini-2.5-flash'
        assert provider.normalize_profile_model_id('gemini-2.5-flash') == 'gemini-2.5-flash'
        assert provider.derive_title('gemini-2.5-flash', {'gemini-': 'Gemini '}) == 'Gemini 2.5 Flash'


class TestModelHosts:
    """GMI Cloud and Nebius."""

    def test_the_context_window_is_read_whatever_the_host_calls_it(self):
        """Known field names are read; missing and non-integer values are not."""
        from providers.gmi_cloud import GmiCloudProvider

        data = [
            types.SimpleNamespace(id='Qwen/Qwen3-32B-FP8', context_length=131072),
            types.SimpleNamespace(id='meta-llama/Llama-3.3-70B-Instruct', max_model_len=65536),
            types.SimpleNamespace(id='org/no-window', context_length=None),
            types.SimpleNamespace(id='org/flag', context_window=True),
        ]

        assert GmiCloudProvider({}).fetch_models(_client(data)) == [
            {'id': 'Qwen/Qwen3-32B-FP8', 'context_window': 131072},
            {'id': 'meta-llama/Llama-3.3-70B-Instruct', 'context_window': 65536},
            {'id': 'org/no-window'},
            {'id': 'org/flag'},
        ]

    @pytest.mark.parametrize(
        'model_id, looked_up',
        [
            ('openai/gpt-5.2', 'gpt-5.2'),
            # Open-weight models the host runs itself keep their ID, which matches
            # nothing in the databases — including the gpt-oss family.
            ('openai/gpt-oss-120b', 'openai/gpt-oss-120b'),
            ('Qwen/Qwen3-32B-FP8', 'Qwen/Qwen3-32B-FP8'),
        ],
    )
    def test_only_proxied_vendor_models_are_looked_up(self, model_id, looked_up, config):
        """A resold vendor model maps to the vendor's bare ID; a self-hosted model does not."""
        from providers.gmi_cloud import GmiCloudProvider

        provider = GmiCloudProvider(config['providers']['llm_gmi_cloud'])
        assert provider.token_lookup_id(model_id) == looked_up

    def test_exclude_patterns_ignore_case(self):
        """A lowercase pattern excludes a mixed-case host ID; the include prefixes still apply."""
        from providers.gmi_cloud import GmiCloudProvider

        provider = GmiCloudProvider(
            {'model_filter': {'include_prefixes': ['meta-llama/'], 'exclude_patterns': ['guard']}}
        )
        assert not provider.should_include('meta-llama/Llama-Guard-4-12B')
        assert provider.should_include('meta-llama/Llama-3.3-70B-Instruct')
        assert not provider.should_include('BAAI/bge-m3')

    @pytest.mark.parametrize(
        'model_id, title',
        [
            ('deepseek-ai/DeepSeek-V3.2', 'DeepSeek V3.2'),
            ('google/gemma-3-27b-it', 'Gemma 3 27b it'),
            ('openai/gpt-5.2', 'GPT-5.2'),
        ],
    )
    def test_titles_drop_the_org_prefix(self, model_id, title):
        """Titles come from the model name; mapped names use the shared rules."""
        from providers.gmi_cloud import GmiCloudProvider

        mappings = {'gpt-': 'GPT-', 'claude-': 'Claude ', 'deepseek-': 'DeepSeek '}
        assert GmiCloudProvider({}).derive_title(model_id, mappings) == title


# ---------------------------------------------------------------------------
# Vision smoke tests
# ---------------------------------------------------------------------------


class TestVisionSmoke:
    """The image checks used for vision nodes."""

    def test_openai_compatible_check_sends_text_and_image(self):
        """The chat call carries the text prompt and a PNG data URL."""
        client = MagicMock()
        assert smoke.run('vision_openai_compat', client, 'gpt-x').passed()

        parts = client.chat.completions.create.call_args.kwargs['messages'][0]['content']
        assert parts[0] == {'type': 'text', 'text': smoke._SMOKE_TEXT}
        assert parts[1]['image_url']['url'].startswith('data:image/png;base64,')

    def test_gemini_check_sends_the_image_inline(self):
        """The generateContent call carries the PNG bytes and the prompt."""
        client = MagicMock()
        assert smoke.run('vision_gemini', client, 'models/gemini-x').passed()

        contents = client.models.generate_content.call_args.kwargs['contents']
        parts = contents[0]['parts']
        assert parts[0]['inline_data'] == {'mime_type': 'image/png', 'data': smoke._SMOKE_IMAGE_PNG}
        assert parts[1] == {'text': smoke._SMOKE_TEXT}

    def test_gemini_vision_contents_are_valid_sdk_input(self):
        """google-genai accepts the dict form of the contents."""
        genai_types = pytest.importorskip('google.genai.types')
        content = genai_types.Content.model_validate(smoke._SMOKE_VISION_CONTENTS[0])
        assert content.parts[0].inline_data.data == smoke._SMOKE_IMAGE_PNG
        assert content.parts[1].text == smoke._SMOKE_TEXT

    def test_a_rejected_image_is_a_skip_not_a_retirement(self):
        """A model that refuses images is skipped, never deprecated."""
        client = MagicMock()
        client.chat.completions.create.side_effect = Exception('400 image input is not supported by this model')
        result = smoke.run('vision_openai_compat', client, 'text-only')
        assert result.outcome == 'skip'
