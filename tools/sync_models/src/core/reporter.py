"""
Reporter — formats sync results for CLI output and GitHub PR bodies.

Produces two output formats:
  - console: coloured (if supported) plain-text lines for terminal output
  - pr_body:  markdown suitable for a GitHub PR description

The same SyncReport object is passed from the sync orchestrator; each
provider appends its ProviderReport to the shared SyncReport, and at the
end ``format_console`` / ``format_pr_body`` render the full picture.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional

from core.patcher import LIMIT_FACTOR


@dataclass
class ProviderReport:
    """
    Collects the results of syncing a single provider.

    Every key is a model id: the branch of the node's ``model`` selector it names.

    Attributes:
        provider: Display name (e.g. "openai", "anthropic")
        added: list of (model_id, profile) tuples for new branches
        updated: list of (model_id, field_name, old_val, new_val) for changed branch constants
        deprecated: list of model ids whose branch title is now marked `` (deprecated)``
        held: list of (model_id, reason) for new models the sync found but cannot add
              (the node's branches need a leaf it does not write); a human adds them
        limits_held: list of (model_id, field, old_val, new_val, reason) for limit changes the
              sync holds for a human instead of writing (see patcher.held_limits); old_val
              is None for a new branch, which is not added
        constants: the constants a branch of the node records (patcher.ModelSelector.constants);
              None when unknown, and then every limit and reasoning are described
        skipped: list of (model_id, reason) tuples (smoke test failures)
        unchanged_count: number of profiles with no changes
        retired: list of (profile_key, provider_message) for profiles a direct call
                          reported as gone, under --verify-existing
        reappeared_deprecated: list of profile_key strings the source listed again while the
                          profile stays deprecated — a hand-applied mark, or no authority to
                          lift it; needs a human to confirm or clear
        estimated_tokens: list of profile_key strings added with a best-guess token limit
                          (no authoritative source); flagged for manual review
        warning: set when the provider was intentionally skipped (e.g. no API key);
                 does NOT cause a non-zero exit code
        error: set if the provider fetch itself failed unexpectedly;
               causes exit code 1
    """

    provider: str
    added: List[tuple] = field(default_factory=list)
    updated: List[tuple] = field(default_factory=list)
    deprecated: List[str] = field(default_factory=list)
    held: List[tuple] = field(default_factory=list)
    limits_held: List[tuple] = field(default_factory=list)
    constants: Optional[tuple] = None
    skipped: List[tuple] = field(default_factory=list)
    estimated_tokens: List[str] = field(default_factory=list)
    reappeared_deprecated: List[str] = field(default_factory=list)
    retired: List[tuple] = field(default_factory=list)
    unverified: List[tuple] = field(default_factory=list)
    unchanged_count: int = 0
    warning: Optional[str] = None
    error: Optional[str] = None
    # True when --enable-discovery was set but no source was eligible for
    # discovery (e.g. provider key missing and --allow-fallback-discovery off).
    # The provider still ran enrichment-only.
    discovery_skipped: bool = False

    def has_changes(self) -> bool:
        """
        Return True if there is anything to show for this provider.

        Includes reappeared_deprecated, held and limits_held: those need a human decision, and
        a provider whose only finding is one of them must not be rendered as a
        pure skip — the early return above would drop the finding entirely.
        """
        return bool(
            self.added
            or self.updated
            or self.deprecated
            or self.held
            or self.limits_held
            or self.reappeared_deprecated
            or self.unverified
        )


@dataclass
class SyncReport:
    """Aggregates ProviderReports from all providers in a run."""

    providers: List[ProviderReport] = field(default_factory=list)
    dry_run: bool = False
    litellm_available: bool = False
    openrouter_available: bool = False

    def add(self, report: ProviderReport) -> None:
        """Append a provider report."""
        self.providers.append(report)

    def has_any_changes(self) -> bool:
        """Return True if any provider had changes."""
        return any(p.has_changes() for p in self.providers)


def _describe(profile, constants: Optional[tuple] = None) -> str:
    """
    Describe a new branch: its title and the limits it pins.

    Only what the branch is written with is named: a limit or reasoning the
    node's branches do not carry is never written, so it is not described.

    Args:
        profile: The new profile, in the merger's shape
        constants: The constants the node's branches record, or None to describe all

    Returns:
        e.g. ``GPT-9 (400,000 / 128,000 tokens, reasoning)``
    """
    if not isinstance(profile, dict):
        return str(profile)
    written = constants if constants is not None else ('modelTotalTokens', 'modelOutputTokens', 'reasoning')
    names = [name for name in ('modelTotalTokens', 'modelOutputTokens') if name in written]
    limits = [f'{profile[name]:,}' for name in names if profile.get(name)]
    notes = [' / '.join(limits) + ' tokens'] if limits else []
    if 'reasoning' in written and (profile.get('capabilities') or {}).get('reasoning'):
        notes.append('reasoning')
    title = str(profile.get('title') or profile.get('model') or '')
    return f'{title} ({", ".join(notes)})' if notes else title


def _use_colour() -> bool:
    """Return True if the terminal likely supports ANSI escape codes."""
    return os.environ.get('NO_COLOR') is None and os.isatty(1)


def _c(text: str, code: str) -> str:
    """Wrap text in an ANSI colour code if colour is supported."""
    if not _use_colour():
        return text
    return f'\033[{code}m{text}\033[0m'


def format_console(report: SyncReport) -> str:
    """
    Render the sync report as a plain-text string for terminal output.

    Args:
        report: The completed SyncReport

    Returns:
        Multi-line string ready for print()
    """
    lines: List[str] = []
    mode = '(dry run)' if report.dry_run else '(applied)'
    if report.openrouter_available:
        or_note = 'openrouter ✓'
    else:
        or_note = _c('openrouter ✗', '33')
    if report.litellm_available:
        litellm_note = 'litellm ✓'
    else:
        litellm_note = _c('litellm not installed', '33')
    lines.append(_c(f'=== Sync Models {mode} ===', '1') + f'  [{or_note}]  [{litellm_note}]')

    for pr in report.providers:
        lines.append('')
        if pr.error:
            lines.append(_c(f'[{pr.provider}] ERROR: {pr.error}', '31'))
            continue
        if pr.warning and not pr.has_changes() and not pr.skipped:
            # Pure skip — no changes at all, just a warning
            lines.append(_c(f'[{pr.provider}] SKIPPED: {pr.warning}', '33'))
            continue
        if pr.warning:
            # Ran with a fallback source — show the warning then the changes below
            lines.append(_c(f'[{pr.provider}] WARNING: {pr.warning}', '33'))
        else:
            lines.append(_c(f'[{pr.provider}]', '1'))

        if pr.discovery_skipped:
            lines.append(
                _c(
                    '  (discovery skipped — set the provider API key or pass --allow-fallback-discovery)',
                    '33',
                )
            )

        for key, profile in pr.added:
            lines.append(_c(f'  + {key:<30} {_describe(profile, pr.constants)}', '32'))

        for key, field_name, old_val, new_val in pr.updated:
            lines.append(_c(f'  ~ {key:<30} {field_name}: {old_val} → {new_val}', '33'))

        for key in pr.deprecated:
            lines.append(_c(f'  - {key}', '90'))

        for key, reason in pr.held:
            lines.append(_c(f'  ! {key:<30} not added: {reason}', '33'))

        for key, field_name, old_val, new_val, reason in pr.limits_held:
            lines.append(_c(f'  ! {key:<30} {field_name}: {old_val} → {new_val} held: {reason}', '33'))

        for model_id, reason in pr.skipped:
            lines.append(_c(f'  ! {model_id:<30} {reason}', '31'))

        for key in pr.estimated_tokens:
            lines.append(_c(f'  ? {key:<30} token limit is estimated — verify manually', '33'))

        for profile_key, _reason in pr.retired:
            lines.append(_c(f'  - {profile_key:<30} retired upstream (verified by call)', '90'))

        for profile_key, _reason in pr.unverified:
            lines.append(_c(f'  ? {profile_key:<30} 404 on call — retired, or no access with this key', '33'))

        for key in pr.reappeared_deprecated:
            lines.append(_c(f'  ? {key:<30} listed again but still deprecated — confirm or clear', '33'))

        if not pr.has_changes() and not pr.skipped:
            lines.append(_c(f'  (no changes — {pr.unchanged_count} profiles unchanged)', '90'))

    if not report.providers:
        lines.append(_c('  (no providers ran)', '90'))

    return '\n'.join(lines)


def format_pr_body(report: SyncReport) -> str:
    """
    Render the sync report as a GitHub PR body in markdown.

    Args:
        report: The completed SyncReport

    Returns:
        Markdown string suitable for use as a PR description
    """
    lines: List[str] = []
    mode = ' *(dry run — no files changed)*' if report.dry_run else ''
    lines.append(f'## LLM Model Sync{mode}')
    lines.append('')
    lines.append(
        'Automated sync of provider model lists against the `model` selector of each node: one branch per model, '
        'keyed by model id. Old pipes keep converting from `legacy.profiles`, which the sync never changes.'
    )
    lines.append('')

    if (
        not report.has_any_changes()
        and not any(p.skipped for p in report.providers)
        and not any(p.warning for p in report.providers)
        and not any(p.error for p in report.providers)
        and not any(p.discovery_skipped for p in report.providers)
    ):
        lines.append('_No changes detected._')
        return '\n'.join(lines)

    for pr in report.providers:
        if pr.warning and not pr.has_changes() and not pr.skipped:
            lines.append(f'### `{pr.provider}` — skipped')
            lines.append('')
            lines.append(f'_{pr.warning}_')
            lines.append('')
            continue
        if pr.error:
            lines.append(f'### `{pr.provider}` — ERROR')
            lines.append('')
            lines.append(f'```\n{pr.error}\n```')
            lines.append('')
            continue

        if not pr.has_changes() and not pr.skipped and not pr.discovery_skipped:
            continue

        lines.append(f'### `{pr.provider}`')
        lines.append('')

        if pr.warning:
            lines.append(f'_{pr.warning}_')
            lines.append('')

        if pr.discovery_skipped:
            lines.append(
                '_Discovery skipped — set the provider API key or pass `--allow-fallback-discovery` to enable discovery via OpenRouter/LiteLLM._'
            )
            lines.append('')

        if pr.added:
            lines.append('**Added** (smoke test passed) — a new branch with its token limits:')
            lines.append('')
            for key, profile in pr.added:
                lines.append(f'- `{key}` — {_describe(profile, pr.constants)}')
            lines.append('')

        if pr.updated:
            lines.append('**Updated** (branch constants):')
            lines.append('')
            for key, field_name, old_val, new_val in pr.updated:
                lines.append(f'- `{key}` — `{field_name}`: {old_val} → {new_val}')
            lines.append('')

        if pr.deprecated:
            lines.append('**Deprecated** (no longer in API) — the branch title now ends ` (deprecated)`:')
            lines.append('')
            for key in pr.deprecated:
                lines.append(f'- `{key}`')
            lines.append('')

        if pr.held:
            lines.append('**Not added** (found, but the sync cannot write a branch that would start):')
            lines.append('')
            for key, reason in pr.held:
                lines.append(f'- `{key}` — {reason}')
            lines.append('')

        if pr.limits_held:
            lines.append(
                '**Held for a human** (a limit change the sync will not write: an output limit above the '
                f'context window, or a move of more than {LIMIT_FACTOR}x either way; set it by hand if it is right):'
            )
            lines.append('')
            for key, field_name, old_val, new_val, reason in pr.limits_held:
                was = 'new branch' if old_val is None else f'{old_val}'
                lines.append(f'- `{key}` — `{field_name}`: {was} → {new_val} ({reason})')
            lines.append('')

        if pr.skipped:
            lines.append('**Skipped** (smoke test failed — needs manual review):')
            lines.append('')
            for model_id, reason in pr.skipped:
                lines.append(f'- `{model_id}` — {reason}')
            lines.append('')

        if pr.estimated_tokens:
            lines.append('**Estimated token limits** (no authoritative source — verify manually):')
            lines.append('')
            for key in pr.estimated_tokens:
                lines.append(f'- `{key}`')
            lines.append('')

        if pr.retired:
            lines.append('**Retired upstream** (a direct call reports the model as gone):')
            lines.append('')
            for profile_key, reason in pr.retired:
                lines.append(f'- `{profile_key}` — {reason[:200]}')
            lines.append('')

        if pr.unverified:
            lines.append('**Could not be called** (404 — either retired, or not reachable with the key used):')
            lines.append('')
            for profile_key, reason in pr.unverified:
                lines.append(f'- `{profile_key}` — {reason[:200]}')
            lines.append('')

        if pr.reappeared_deprecated:
            lines.append(
                '**Listed again but still deprecated** (a branch records no author for its mark, so the sync '
                'never lifts one: clear ` (deprecated)` from the title by hand if the model is back):'
            )
            lines.append('')
            for key in pr.reappeared_deprecated:
                lines.append(f'- `{key}`')
            lines.append('')

    lines.append('---')
    lines.append('*Generated by `tools/sync_models/src/sync_models.py`*')

    return '\n'.join(lines)
