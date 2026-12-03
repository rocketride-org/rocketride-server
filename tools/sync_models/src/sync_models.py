"""
sync_models.py — CLI entry point for LLM model list synchronisation.

Usage
-----
  python tools/sync_models/src/sync_models.py --provider openai [--apply]
  python tools/sync_models/src/sync_models.py --provider anthropic [--apply]
  python tools/sync_models/src/sync_models.py --all [--apply]

Without ``--apply`` the script runs in dry-run mode: it prints what would
change but does not write any files.

Exit codes
----------
  0  — success (even if there are no changes)
  1  — one or more providers failed to fetch/sync
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Dict, Any, List

try:
    from dotenv import load_dotenv

    load_dotenv()  # reads .env from cwd or any parent directory up to the repo root
except ImportError:
    pass  # python-dotenv not installed — rely on shell environment

# Make tools/sync_models/src importable when running as a script from any CWD
_TOOLS_SRC = Path(__file__).parent
if str(_TOOLS_SRC) not in sys.path:
    sys.path.insert(0, str(_TOOLS_SRC))

from core.merger import (
    _LITELLM_AVAILABLE,
    find_swapped_output_profiles,
    get_openrouter_cache,
    is_openrouter_available,
)
from core.patcher import FormatError, get_profiles, read_selector
from core.patcher import load as load_services
from core.reporter import SyncReport, format_console, format_pr_body
from providers.base import _active_protected_profiles

try:
    import json5 as _json5
except ImportError:
    _json5 = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

# Maps provider name (matching sync_models.config.json key) to the class that
# handles it.  Only cloud providers are registered here (Handler A).
_PROVIDER_REGISTRY: Dict[str, str] = {
    'llm_openai': 'providers.openai:OpenAIProvider',
    'embedding_openai': 'providers.embedding_openai:EmbeddingOpenAIProvider',
    'llm_anthropic': 'providers.anthropic:AnthropicProvider',
    'llm_gemini': 'providers.gemini:GeminiProvider',
    'llm_mistral': 'providers.mistral:MistralProvider',
    'llm_deepseek': 'providers.deepseek:DeepSeekProvider',
    'llm_xai': 'providers.xai:XAIProvider',
    'llm_perplexity': 'providers.perplexity:PerplexityProvider',
    'llm_qwen': 'providers.qwen:QwenProvider',
    'llm_minimax': 'providers.minimax:MiniMaxProvider',
    'llm_kimi': 'providers.kimi:KimiProvider',
    'llm_baidu_qianfan': 'providers.baidu_qianfan:BaiduQianfanProvider',
    'llm_glm': 'providers.glm:GlmProvider',
    'llm_gmi_cloud': 'providers.gmi_cloud:GmiCloudProvider',
    'llm_nebius': 'providers.nebius:NebiusProvider',
    'llm_vision_openai': 'providers.vision_openai:VisionOpenAIProvider',
    'llm_vision_gemini': 'providers.vision_gemini:VisionGeminiProvider',
    'llm_vision_mistral': 'providers.vision_mistral:VisionMistralProvider',
    'accessibility_describe': 'providers.vision_gemini:AccessibilityDescribeProvider',
}

# Maps provider name → relative path to its services.json from the repo root
_SERVICES_JSON_PATHS: Dict[str, str] = {
    'llm_openai': 'nodes/src/nodes/llm_openai/services.json',
    'embedding_openai': 'nodes/src/nodes/embedding_openai/services.json',
    'llm_anthropic': 'nodes/src/nodes/llm_anthropic/services.json',
    'llm_gemini': 'nodes/src/nodes/llm_gemini/services.json',
    'llm_mistral': 'nodes/src/nodes/llm_mistral/services.json',
    'llm_deepseek': 'nodes/src/nodes/llm_deepseek/services.json',
    'llm_xai': 'nodes/src/nodes/llm_xai/services.json',
    'llm_perplexity': 'nodes/src/nodes/llm_perplexity/services.json',
    'llm_qwen': 'nodes/src/nodes/llm_qwen/services.json',
    'llm_minimax': 'nodes/src/nodes/llm_minimax/services.json',
    'llm_kimi': 'nodes/src/nodes/llm_kimi/services.json',
    'llm_baidu_qianfan': 'nodes/src/nodes/llm_baidu_qianfan/services.json',
    'llm_glm': 'nodes/src/nodes/llm_glm/services.json',
    'llm_gmi_cloud': 'nodes/src/nodes/llm_gmi_cloud/services.json',
    'llm_nebius': 'nodes/src/nodes/llm_openai_api/services.nebius.json',
    'llm_vision_openai': 'nodes/src/nodes/llm_vision_openai/services.json',
    'llm_vision_gemini': 'nodes/src/nodes/llm_vision_gemini/services.json',
    'llm_vision_mistral': 'nodes/src/nodes/llm_vision_mistral/services.json',
    'accessibility_describe': 'nodes/src/nodes/accessibility_describe/services.json',
}

# Default extra fields added to every new profile (placeholder for API key).
# A provider's "extra_profile_fields" config entry adds to or replaces these.
# new_profile_fields leaves out any the node no longer takes.
_DEFAULT_EXTRA_FIELDS: Dict[str, Any] = {'apikey': ''}


def new_profile_fields(provider_config: Dict[str, Any], services_path: Path) -> Dict[str, Any]:
    """
    The extra fields every NEW profile gets, less any the node no longer takes (R270).

    A node whose service declares a ``credentials`` block (converted to the
    egress proxy) holds no key: its key is the connection's, kept in the
    keyring, so a profile must never get an ``apikey`` field again. And a
    field the node's ``legacy.dropped`` lists (``apikey``, a ``base_url`` or
    ``serverbase`` that moved into the connection) is gone from its schema,
    so writing it into a profile would bring it back. Both are left out,
    whatever the defaults or the provider's ``extra_profile_fields`` say.

    These fields stay on the new profile the merger builds. None of them
    reaches the services file: a branch of the ``model`` selector is written
    from its constants alone (``patcher.ModelSelector.render``).

    Args:
        provider_config: The provider's entry in sync_models.config.json.
        services_path: The node's services file.

    Returns:
        The fields to add to every new profile.
    """
    fields = {**_DEFAULT_EXTRA_FIELDS, **provider_config.get('extra_profile_fields', {})}
    service = load_services(str(services_path))
    gone = set()
    if isinstance(service, dict):
        if isinstance(service.get('credentials'), dict):
            gone.add('apikey')
        legacy = service.get('legacy')
        if isinstance(legacy, dict):
            gone.update(str(name).split('.')[-1] for name in legacy.get('dropped') or [])
    return {name: value for name, value in fields.items() if name.split('.')[-1] not in gone}


def _load_config() -> Dict[str, Any]:
    """
    Load sync_models.config.json from the same directory as this script.

    Returns:
        Parsed config dict

    Raises:
        FileNotFoundError: If the config file is missing
    """
    config_path = _TOOLS_SRC / 'sync_models.config.json'
    if _json5 is not None:
        with open(config_path, 'r', encoding='utf-8') as fh:
            return _json5.load(fh)
    # json5 not installed — fall back to stdlib json (comments will fail)
    with open(config_path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def _import_provider_class(dotted: str) -> type:
    """
    Import a provider class from a 'module:ClassName' specifier.

    Args:
        dotted: e.g. 'providers.openai:OpenAIProvider'

    Returns:
        The class object
    """
    module_path, class_name = dotted.split(':')
    module = importlib.import_module(module_path)
    return getattr(module, class_name)


def _find_repo_root() -> Path:
    """
    Walk up from the current file to find the repository root.

    The repo root is identified by the presence of a nodes/ directory.

    Returns:
        Path to the repo root

    Raises:
        RuntimeError: If the repo root cannot be found
    """
    candidate = _TOOLS_SRC.parent.parent.parent  # tools/sync_models/src -> sync_models -> tools -> repo root
    if (candidate / 'nodes').exists():
        return candidate
    # Try CWD as fallback
    cwd = Path.cwd()
    if (cwd / 'nodes').exists():
        return cwd
    raise RuntimeError('Cannot find repo root (expected a nodes/ directory). Run this script from the repository root.')


def sync_provider(
    provider_name: str,
    config: Dict[str, Any],
    repo_root: Path,
    apply: bool,
    model_sources: List[str] | None = None,
    enable_discovery: bool = False,
    allow_fallback_discovery: bool = False,
    use_config_overrides: bool = True,
    verify_existing: bool = False,
) -> 'ProviderReport':  # noqa: F821
    """
    Sync a single provider.

    Args:
        provider_name: Key in the registry / config (e.g. 'llm_openai')
        config: Full parsed sync_models.config.json
        repo_root: Absolute path to the repository root
        apply: If True, write changes to disk; otherwise dry-run
        model_sources: Ordered list of sources (``"provider"``, ``"openrouter"``,
            ``"litellm"``).  Defaults to all three in that order.
        enable_discovery: If True, allow new model profiles to be added.
        allow_fallback_discovery: If True, OpenRouter/LiteLLM may discover models
            for providers without API keys.  Requires ``enable_discovery``.

    Returns:
        ProviderReport
    """
    from core.reporter import ProviderReport

    provider_config = config['providers'].get(provider_name)
    if provider_config is None:
        r = ProviderReport(provider=provider_name)
        r.error = 'No config entry found in sync_models.config.json'
        return r

    services_rel = _SERVICES_JSON_PATHS.get(provider_name)
    if services_rel is None:
        r = ProviderReport(provider=provider_name)
        r.error = 'No services.json path registered for this provider'
        return r

    services_path = repo_root / services_rel
    if not services_path.exists():
        r = ProviderReport(provider=provider_name)
        r.error = f'services.json not found: {services_path}'
        return r

    # The node's models are the branches of its "model" selector. A file without one,
    # or in the pre-B6 format, is refused before any provider is asked, so the run
    # reports it and exits 1 (patch() refuses it too, for every other writer)
    try:
        node = read_selector(str(services_path))
    except FormatError as e:
        r = ProviderReport(provider=provider_name)
        r.error = str(e)
        return r

    class_spec = _PROVIDER_REGISTRY.get(provider_name)
    if class_spec is None:
        r = ProviderReport(provider=provider_name)
        r.error = 'No handler registered for provider'
        return r

    try:
        ProviderClass = _import_provider_class(class_spec)
    except Exception as e:
        r = ProviderReport(provider=provider_name)
        r.error = f'Failed to import handler: {e}'
        return r

    provider = ProviderClass(provider_config)
    current_profiles = node.profiles()

    title_mappings = config.get('title_mappings', {})
    output_token_overrides = config.get('model_output_tokens', {}).get('overrides', {})
    output_defaults = config.get('model_output_tokens', {}).get('defaults', {})
    default_output_tokens = (
        output_defaults.get('embedding', 0)
        if provider_name.startswith('embedding_')
        else output_defaults.get('chat', 4096)
    )
    global_protected = list(_active_protected_profiles(config.get('default_protected_profiles', [])))

    return provider.sync(
        current_profiles=current_profiles,
        title_mappings=title_mappings,
        output_token_overrides=output_token_overrides,
        default_output_tokens=default_output_tokens,
        extra_profile_fields=new_profile_fields(provider_config, services_path),
        apply=apply,
        services_json_path=str(services_path),
        model_sources=model_sources,
        enable_discovery=enable_discovery,
        allow_fallback_discovery=allow_fallback_discovery,
        use_config_overrides=use_config_overrides,
        global_protected_profiles=global_protected,
        verify_existing=verify_existing,
        node=node,
    )


def check_swapped_outputs(
    repo_root: Path, provider_names: List[str], config: Dict[str, Any], use_config_overrides: bool = True
) -> tuple[List[tuple], List[tuple]]:
    """
    Find model branches whose ``modelOutputTokens`` equals ``modelTotalTokens``.

    Equality only proves a broken value on a provider that caps completions below
    its context window (``output_limit_below_context``). There every active branch
    fails the run: the node calls each of its models through that provider, and a
    branch records no other source it could have come from. Elsewhere it is
    reported but does not fail the run: on providers with no separate completion
    limit the two values are legitimately equal.

    Args:
        repo_root: Repository root.
        provider_names: Providers whose services.json should be checked.
        config: Parsed sync_models.config.json.
        use_config_overrides: False under --no-config-overrides, where the configured
            overrides are not applied to the catalogue either — a value that is not in
            play must not count as a confirmed limit and silence the check.

    Returns:
        (errors, warnings), each a list of (provider_name, model_id, value).
    """
    providers_config = config.get('providers', {})
    # model id -> the output limit a human stated; a branch is confirmed only while it stores exactly that
    overrides = (config.get('model_output_tokens', {}) or {}).get('overrides', {}) or {}
    confirmed = {model_id: int(value) for model_id, value in overrides.items()} if use_config_overrides else {}
    errors: List[tuple] = []
    warnings: List[tuple] = []
    for provider_name in provider_names:
        rel_path = _SERVICES_JSON_PATHS.get(provider_name)
        if not rel_path:
            continue
        services_path = repo_root / rel_path
        if not services_path.exists():
            continue
        try:
            profiles = get_profiles(str(services_path))
        except FormatError:
            continue  # sync_provider has reported the file already, and the run exits 1
        capped = bool(providers_config.get(provider_name, {}).get('output_limit_below_context', False))
        for model_id, value in find_swapped_output_profiles(profiles, confirmed):
            (errors if capped else warnings).append((provider_name, model_id, value))
    return errors, warnings


def _format_gate_markdown(errors: List[tuple], warnings: List[tuple]) -> str:
    """
    Render the catalogue gate findings as a markdown section for the PR body.

    A scheduled run exits non-zero on errors, and the workflow opens the PR anyway,
    so the findings have to travel in the body or nobody sees them.

    Args:
        errors: (provider, profile_key, value) tuples that fail the run.
        warnings: (provider, profile_key, value) tuples reported only.

    Returns:
        Markdown to append to the PR body, or '' when there is nothing to report.
    """
    if not errors and not warnings:
        return ''
    lines = ['', '---', '']
    if errors:
        lines.append('### Blocking: models sending the context window as `max_tokens`')
        lines.append('')
        lines.append('Their provider caps completions below its window and rejects the call. ')
        lines.append("Set the model's real limit in `model_output_tokens.overrides`.")
        lines.append('')
        for provider_name, profile_key, value in errors:
            lines.append(f'- `{provider_name}` — `{profile_key}` ({value:,} / {value:,})')
        lines.append('')
    if warnings:
        lines.append('### Models with `modelOutputTokens` equal to `modelTotalTokens`')
        lines.append('')
        lines.append(
            'Legitimate where the provider has no separate completion limit. '
            'Confirm one by adding it to `model_output_tokens.overrides`.'
        )
        lines.append('')
        for provider_name, profile_key, value in warnings:
            lines.append(f'- `{provider_name}` — `{profile_key}` ({value:,})')
        lines.append('')
    return '\n'.join(lines)


def main() -> int:
    """
    CLI entry point.

    Returns:
        Exit code (0 = success, 1 = one or more errors)
    """
    # The bundled engine runtime ships stdout as ASCII; force UTF-8 so we can print ✓/✗.
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')

    parser = argparse.ArgumentParser(
        description='Sync LLM model lists from provider APIs into services.json files.',
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '--provider',
        choices=sorted(_PROVIDER_REGISTRY.keys()),
        action='append',
        dest='providers',
        metavar='PROVIDER',
        help='Sync one or more providers (repeat to specify multiple)',
    )
    group.add_argument(
        '--all',
        action='store_true',
        help='Sync all registered providers',
    )
    parser.add_argument(
        '--apply',
        action='store_true',
        default=False,
        help='Write changes to disk. Without this flag the script runs in dry-run mode.',
    )
    parser.add_argument(
        '--verify-existing',
        action='store_true',
        help=(
            'Call every model already in the catalogue, not just new ones, and deprecate the ones the provider '
            'reports as gone. Requires the provider API key. Slower: one request per profile.'
        ),
    )
    parser.add_argument(
        '--pr-body',
        action='store_true',
        default=False,
        help='Output a GitHub PR body in markdown format (for CI/CD use)',
    )
    parser.add_argument(
        '--model-source',
        choices=['provider', 'openrouter', 'litellm'],
        action='append',
        dest='model_sources',
        default=None,
        metavar='SOURCE',
        help=(
            "Source to consult for model lists and token data. Repeatable. Order matters — the first listed source has highest enrichment priority and is the preferred discovery source. Default if omitted: 'provider', 'openrouter', 'litellm' (in that order)."
        ),
    )
    parser.add_argument(
        '--enable-discovery',
        action='store_true',
        default=False,
        help=(
            "Allow new model profiles to be added to services.json. Default off — without this flag, the sync only enriches existing profiles' token data and deprecation status."
        ),
    )
    parser.add_argument(
        '--allow-fallback-discovery',
        action='store_true',
        default=False,
        help=(
            'Permit OpenRouter/LiteLLM to act as discovery sources for providers whose API key is missing. Requires --enable-discovery. Default off — strict mode skips discovery for providers without keys (existing profiles still enriched).'
        ),
    )
    parser.add_argument(
        '--no-config-overrides',
        action='store_true',
        default=False,
        help=(
            'Ignore token_limit_overrides and model_output_tokens.overrides from sync_models.config.json. Token limits come entirely from live data sources (provider API, OpenRouter, LiteLLM).'
        ),
    )
    args = parser.parse_args()

    # --- Validate / normalise --model-source ---
    explicit_sources = args.model_sources is not None
    if not explicit_sources:
        # Defaults degrade gracefully when litellm isn't bundled (engine runtime).
        args.model_sources = ['provider', 'openrouter']
        if _LITELLM_AVAILABLE:
            args.model_sources.append('litellm')
    if len(args.model_sources) != len(set(args.model_sources)):
        print(
            'ERROR: --model-source values must not be repeated.',
            file=sys.stderr,
        )
        return 1

    # --- Validate flag combinations ---
    if args.allow_fallback_discovery and not args.enable_discovery:
        print(
            'ERROR: --allow-fallback-discovery requires --enable-discovery.',
            file=sys.stderr,
        )
        return 1

    if 'litellm' in args.model_sources and not _LITELLM_AVAILABLE:
        print(
            'ERROR: --model-source litellm requires litellm to be installed.\n       Run: pip install litellm',
            file=sys.stderr,
        )
        return 1

    try:
        config = _load_config()
    except Exception as e:
        print(f'ERROR: Failed to load config: {e}', file=sys.stderr)
        return 1

    try:
        repo_root = _find_repo_root()
    except RuntimeError as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 1

    providers_config = config.get('providers', {})
    providers_to_sync = (
        sorted(k for k in _PROVIDER_REGISTRY if providers_config.get(k, {}).get('enabled', True) is not False)
        if args.all
        else args.providers
    )

    # Pre-load OpenRouter cache once before the provider loop so the header
    # status is accurate and all per-model lookups hit the in-memory dict.
    if 'openrouter' in args.model_sources:
        get_openrouter_cache()

    report = SyncReport(
        dry_run=not args.apply,
        litellm_available=_LITELLM_AVAILABLE,
        openrouter_available=is_openrouter_available(),
    )

    for provider_name in providers_to_sync:
        pr = sync_provider(
            provider_name=provider_name,
            config=config,
            repo_root=repo_root,
            apply=args.apply,
            model_sources=list(args.model_sources),
            enable_discovery=args.enable_discovery,
            allow_fallback_discovery=args.allow_fallback_discovery,
            use_config_overrides=not args.no_config_overrides,
            verify_existing=args.verify_existing,
        )
        report.add(pr)

    # Catalogue gate — on a provider that caps completions, a model branch sending
    # its whole context window as max_tokens is rejected at run time. Fail on those;
    # report the rest, where the equality may well be legitimate. Rendered into the PR
    # body too, so a scheduled run puts the findings in front of whoever reviews it.
    errors, warnings = check_swapped_outputs(
        repo_root, providers_to_sync, config, use_config_overrides=not args.no_config_overrides
    )

    if args.pr_body:
        body = format_pr_body(report) + _format_gate_markdown(errors, warnings)
        print(body)
        # Also write to GITHUB_ENV for the CI workflow
        github_env = os.environ.get('GITHUB_ENV')
        if github_env:
            with open(github_env, 'a', encoding='utf-8') as fh:
                fh.write(f'SYNC_OUTPUT<<EOF\n{body}\nEOF\n')
    else:
        print(format_console(report))
        if warnings:
            print(f'\nNote: {len(warnings)} model(s) have modelOutputTokens equal to modelTotalTokens.')
            print('      Legitimate where the provider has no separate completion limit; confirm a')
            print('      value by adding it to model_output_tokens.overrides to silence this.')
            for provider_name, profile_key, value in warnings:
                print(f'      {provider_name}: {profile_key} ({value:,})')

    # Exit 1 if any provider had an error
    if any(p.error for p in report.providers):
        return 1

    if errors:
        print(
            f'\nERROR: {len(errors)} model(s) send the whole context window as max_tokens.\n'
            '       Their provider caps completions below the window and rejects the call.\n'
            "       Set the model's real completion limit in sync_models.config.json under\n"
            '       model_output_tokens.overrides.',
            file=sys.stderr,
        )
        for provider_name, profile_key, value in errors:
            print(f'       {provider_name}: {profile_key} ({value:,} / {value:,})', file=sys.stderr)
        return 1

    return 0


if __name__ == '__main__':
    sys.exit(main())
