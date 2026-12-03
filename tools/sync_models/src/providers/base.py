"""
Base class for cloud API provider handlers (Handler A).

Each provider module in this package exposes a subclass of CloudProvider
that overrides ``fetch_models()`` and ``make_client()``.  The orchestrator
calls ``sync()`` which drives the full fetch → smoke-test → merge pipeline.
"""

from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from datetime import date as _date
from typing import Any, Dict, List, Optional

from core.capabilities import lookup_capability
from core.merger import (
    CALL_VERIFIED,
    _derive_title,
    _LITELLM_AVAILABLE,
    get_openrouter_cache,
    is_openrouter_available,
    merge,
)
from core.patcher import FormatError, ModelSelector, held_limits, patch
from core.reporter import ProviderReport
from core.smoke import run as smoke_run, SmokeResult

# Matches dated snapshot suffixes at the end of a model ID:
#   -2024-05-13  (YYYY-MM-DD, e.g. gpt-4-turbo-2024-04-09)
#   -0613        (MMDD, e.g. gpt-4-0613, gpt-3.5-turbo-1106)
_DATED_SNAPSHOT_RE = re.compile(r'(-20\d{2}-\d{2}-\d{2}|-\d{4})$')

# Above this share of a provider's verified models coming back "retired", the
# result is treated as an API-level failure rather than N retirements.
_RETIREMENT_ANOMALY_RATIO = 0.5


def is_retirement_anomaly(retired_count: int, verified_count: int) -> bool:
    """True when "retired" came back for too much of a provider to be believable.

    A retirement message is per-model evidence, but a break one level up produces
    the same message for every model at once: retire an API version and every call
    answers with the same 404 and the same wording. Providers do not retire most of
    a catalogue in one go, so a majority verdict says more about the API than about
    the models.

    Args:
        retired_count: Models whose call reported them retired.
        verified_count: Models actually called this run.

    Returns:
        True if the run should be treated as an API-level failure instead.
    """
    if not retired_count or not verified_count:
        return False
    return retired_count > verified_count * _RETIREMENT_ANOMALY_RATIO


def _active_protected_profiles(entries: List, today=None) -> set:
    """
    Parse a protected_profiles list from config and return the set of currently
    active profile keys.

    Each entry is either:
      - a bare string ``"key"`` — always active (legacy / no expiry)
      - ``["key", "YYYY-MM-DD"]`` — active only while today <= expiry date

    Expired entries (today > expiry) are silently dropped so the sync tool can
    deprecate a profile once its grace period is over.

    Args:
        entries: list from config, containing strings or [key, date] pairs
        today: date to compare against (defaults to date.today())

    Returns:
        Set of active profile key strings
    """
    if today is None:
        today = _date.today()
    active: set = set()
    for entry in entries:
        if isinstance(entry, str):
            active.add(entry)
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            key, expiry_str = entry[0], entry[1]
            try:
                expiry = _date.fromisoformat(str(expiry_str))
                if today <= expiry:
                    active.add(key)
            except (ValueError, TypeError):
                active.add(key)  # malformed date → treat as always active
    return active


class CloudProvider(ABC):
    """
    Abstract base for a cloud-API provider handler.

    Subclasses must implement:
      - ``fetch_models(client)`` — call the provider's models list API
      - ``make_client(api_key)`` — return the SDK client

    They may optionally override:
      - ``smoke_type`` property — which smoke function to use
      - ``normalize_model_id()`` — strip prefix/suffix from raw API IDs
      - ``litellm_to_native_model_id()`` — convert LiteLLM bare ID to native format
    """

    # Override in subclasses
    provider_name: str = ''
    display_name: str = ''  # human-readable provider name (e.g. "xAI") for messages
    smoke_type: str = 'chat_openai_compat'

    def __init__(self, config: Dict[str, Any]):
        """
        Args:
            config: The provider's entry from sync_models.config.json["providers"]
        """
        self._config = config

    @property
    def env_var(self) -> str:
        """Name of the environment variable that holds the API key."""
        return self._config['env_var']

    @property
    def token_overrides(self) -> Dict[str, int]:
        """Model ID → ``modelTotalTokens`` overrides (``token_limit_overrides``)."""
        return self._config.get('token_limit_overrides', {})

    @property
    def model_filter(self) -> Dict[str, Any]:
        """The provider's ``model_filter`` config block."""
        return self._config.get('model_filter', {})

    @property
    def required_capabilities(self) -> List[str]:
        """Capabilities a newly discovered model must have (``model_filter.require_capabilities``)."""
        return list(self.model_filter.get('require_capabilities', []))

    def get_api_key(self) -> Optional[str]:
        """Return the API key from the environment, or None if not set."""
        return os.environ.get(self.env_var)

    @abstractmethod
    def make_client(self, api_key: str) -> object:
        """
        Construct and return the provider SDK client.

        Args:
            api_key: The provider API key

        Returns:
            Provider SDK client instance
        """

    @abstractmethod
    def fetch_models(self, client: object) -> List[Dict[str, Any]]:
        """
        Fetch the list of available models from the provider API.

        Args:
            client: SDK client returned by ``make_client()``

        Returns:
            List of model dicts, each with at least ``{"id": str}``.
            Optionally include ``"context_window": int``.
        """

    def normalize_model_id(self, raw_id: str) -> str:
        """
        Normalise a raw model ID returned by the API to a canonical form.

        Default implementation returns the id unchanged. Override if the
        provider prefixes IDs (e.g. Gemini uses ``"models/gemini-2.0-flash"``).

        Args:
            raw_id: Raw model ID from the API response

        Returns:
            Canonical model ID to use in services.json profiles
        """
        return raw_id

    def derive_title(self, model_id: str, title_mappings: Dict[str, str]) -> str:
        """
        Derive a human-readable display title for a model ID.

        The default implementation delegates to the standalone ``_derive_title``
        helper in ``core.merger``, which uses the ``title_mappings`` from
        ``sync_models.config.json`` to map known prefixes to display prefixes
        (e.g. ``"claude-"`` → ``"Claude "``) and title-cases the remainder.

        Override in provider subclasses when the canonical model ID stored in
        services.json contains a provider-specific prefix that should be stripped
        before title generation.  For example, Gemini stores IDs as
        ``"models/gemini-2.5-pro"``; the Gemini override strips ``"models/"``
        so the title becomes ``"Gemini 2.5 Pro"`` rather than
        ``"Models/gemini-2.5-pro"``.

        Args:
            model_id: Provider model ID as it will be stored in the ``"model"``
                      field of the new profile (e.g. ``"models/gemini-2.5-pro"``)
            title_mappings: Prefix → display prefix dict from sync_models.config.json

        Returns:
            Human-readable title string (e.g. ``"Gemini 2.5 Pro"``)
        """
        return _derive_title(model_id, title_mappings)

    def normalize_profile_model_id(self, model_id: str) -> str:
        """
        Normalise a ``"model"`` field value from an existing services.json profile
        to match the form returned by the discovery source (provider API or
        OpenRouter) for the purpose of deprecation checking.

        This is the inverse direction of ``normalize_model_id``.  The default
        implementation is an identity (returns the id unchanged).

        Override when the canonical form stored in services.json differs from
        what the fallback discovery source (OpenRouter) returns.  For example,
        Gemini profiles store ``"models/gemini-2.5-pro"`` but OpenRouter uses
        the bare ``"gemini-2.5-pro"`` — the override strips the ``"models/"``
        prefix so the deprecation check finds a match and the profile is not
        wrongly marked deprecated.

        Args:
            model_id: ``"model"`` field value from a services.json profile

        Returns:
            Normalised model ID to use when looking up against the API model list
        """
        return model_id

    def token_lookup_id(self, model_id: str) -> str:
        """
        Return the ID under which OpenRouter and LiteLLM file this model.

        The default returns the ID unchanged. Override where the provider's ID is
        not the one the databases use — a host serving another vendor's model
        (``"openai/gpt-5.2"`` on GMI Cloud) maps it to the vendor's own ID.

        Args:
            model_id: Model ID as stored in services.json

        Returns:
            ID to look up in the third-party model databases
        """
        return model_id

    def litellm_to_native_model_id(self, litellm_bare_id: str) -> str:
        """
        Convert a bare LiteLLM model ID (provider prefix stripped) to the
        native format stored in services.json ``"model"`` fields.

        The default returns the ID unchanged.  Override when the provider's
        native format differs from LiteLLM's representation — e.g. Gemini
        stores ``"models/gemini-2.0-flash"`` but LiteLLM uses ``"gemini-2.0-flash"``.

        Args:
            litellm_bare_id: Model ID after stripping any LiteLLM provider prefix
                             (e.g. ``"gemini/"`` stripped from ``"gemini/gemini-2.0-flash"``)

        Returns:
            Native model ID for this provider's services.json profiles
        """
        return litellm_bare_id

    def should_include(self, model_id: str) -> bool:
        """
        Return True if this model ID should be considered for sync.

        Applies the ``model_filter`` rules from the config:
        - If ``include_prefixes`` is non-empty, the model must match one.
        - The model must not match any ``exclude_prefixes``.
        - The model must not contain any ``exclude_patterns``.

        Args:
            model_id: Normalised model ID

        Returns:
            bool
        """
        f = self.model_filter
        include_prefixes = f.get('include_prefixes', [])
        exclude_prefixes = f.get('exclude_prefixes', [])
        exclude_patterns = f.get('exclude_patterns', [])
        exclude_exact = f.get('exclude_exact', [])

        if model_id in exclude_exact:
            return False

        if include_prefixes:
            if not any(model_id.startswith(p) for p in include_prefixes):
                return False

        if any(model_id.startswith(p) for p in exclude_prefixes):
            return False

        if any(pat in model_id for pat in exclude_patterns):
            return False

        if self._config.get('exclude_dated_snapshots') and _DATED_SNAPSHOT_RE.search(model_id):
            return False

        return True

    def model_capability(self, entry: Dict[str, Any], capability: str, model_sources: List[str]) -> Optional[bool]:
        """
        Tell whether a model has a capability.

        The provider's own answer wins: a handler whose API reports capabilities
        copies them onto the entry as ``entry["capabilities"]``. Otherwise
        OpenRouter and LiteLLM are asked, keyed by the bare model ID.

        Args:
            entry: Model entry from the fetch step (``{"id": ..., ...}``)
            capability: Capability name (e.g. ``"vision"``)
            model_sources: Ordered source keys from the sync run

        Returns:
            True, False, or None when no source knows
        """
        reported = entry.get('capabilities')
        if isinstance(reported, dict) and capability in reported:
            return bool(reported[capability])
        return lookup_capability(self.normalize_profile_model_id(entry['id']), capability, model_sources)

    def has_capabilities(self, entry: Dict[str, Any], capabilities: List[str], model_sources: List[str]) -> bool:
        """
        Return True only when every capability is known to be present.

        Args:
            entry: Model entry from the fetch step
            capabilities: Required capability names
            model_sources: Ordered source keys from the sync run

        Returns:
            bool — an unknown answer counts as no
        """
        return all(self.model_capability(entry, cap, model_sources) is True for cap in capabilities)

    def sync(
        self,
        current_profiles: Dict[str, Any],
        title_mappings: Dict[str, str],
        output_token_overrides: Dict[str, int],
        default_output_tokens: int,
        extra_profile_fields: Dict[str, Any] | None,
        apply: bool,
        services_json_path: str,
        model_sources: List[str] | None = None,
        enable_discovery: bool = False,
        allow_fallback_discovery: bool = False,
        use_config_overrides: bool = True,
        global_protected_profiles: List[str] | None = None,
        verify_existing: bool = False,
        node: Optional[ModelSelector] = None,
    ) -> ProviderReport:
        """
        Full sync pipeline: pick source → fetch → discovery gate → smoke (if applicable) → merge.

        Args:
            current_profiles: Current profiles dict from the node's services.json
            title_mappings: From sync_models.config.json for title generation
            output_token_overrides: model_id → output token count overrides
            default_output_tokens: Default output tokens when no override exists
            extra_profile_fields: Fields to add to every new profile (e.g. {"apikey": ""})
            apply: If False, perform a dry run (no file writes)
            services_json_path: Path to the node's services.json file
            model_sources: Ordered list of sources to consult.  Allowed values:
                ``"provider"``, ``"openrouter"``, ``"litellm"``.  Order matters —
                first listed source has highest enrichment priority and is the
                preferred discovery source.  Default ``["provider", "openrouter", "litellm"]``.
            enable_discovery: If True, new models found in the discovery source
                are added as profiles.  If False (default), the sync runs in
                enrichment-only mode — token data and deprecation status are
                updated on existing profiles, but no profile keys are added.
            allow_fallback_discovery: If True, OpenRouter/LiteLLM may serve as
                discovery sources for providers whose API key is missing.
                Default False — strict mode: missing-key providers are skipped
                for discovery (existing profiles still enriched).
            use_config_overrides: If False, ignore token_limit_overrides and
                model_output_tokens.overrides from the config file.
            global_protected_profiles: Profile keys that must never be deprecated
                regardless of provider config (e.g. ["custom"])
            node: The node's ``model`` selector (``patcher.read_selector``). With it,
                profiles are keyed by model id, the report holds only what a branch
                records, and an applied sync writes through ``patcher.patch``. An
                applied sync needs it; without it a dry run merges plain profiles.

        Returns:
            ProviderReport describing what changed
        """
        if apply and node is None:
            raise ValueError("an applied sync writes through the node's model selector: pass node")
        if model_sources is None:
            model_sources = ['provider', 'openrouter', 'litellm']

        report = ProviderReport(provider=self.provider_name)

        # Per-provider config can force-disable OpenRouter (e.g. embedding providers
        # where OpenRouter has no coverage and would wrongly deprecate all models).
        if self._config.get('use_openrouter') is False:
            model_sources = [s for s in model_sources if s != 'openrouter']
        # A provider can also name the only sources it trusts: a host's org-prefixed IDs
        # match other hosts' entries in LiteLLM, whose numbers are not this host's limits.
        allowed_sources = self._config.get('allowed_sources')
        if allowed_sources is not None:
            model_sources = [s for s in model_sources if s in allowed_sources]

        api_key = self.get_api_key()

        # Some nodes store IDs that no fallback source uses (org-prefixed host IDs,
        # versioned vision IDs). Without the native API their profiles would be
        # matched against the wrong catalogue, so such a provider is not synced at all.
        if self._config.get('require_api_key') and not api_key:
            report.warning = f'API key not set ({self.env_var}) — this provider is synced only through its own API.'
            return report

        # --- Compute per-source availability for this provider ---
        # Enrichment availability: can the source contribute token data at all.
        # Discovery availability: can the source ADD new profiles (stricter — gated
        # by --allow-fallback-discovery for non-provider sources).
        def _enrichment_available(src: str) -> bool:
            """True when the source can contribute token data for this provider."""
            if src == 'provider':
                return bool(api_key)
            if src == 'openrouter':
                # Trigger the cache load lazily; is_openrouter_available() reflects post-load state.
                get_openrouter_cache()
                return is_openrouter_available()
            if src == 'litellm':
                return _LITELLM_AVAILABLE
            return False

        def _discovery_available(src: str) -> bool:
            """True when the source may add new profiles for this provider."""
            if not _enrichment_available(src):
                return False
            if src == 'provider':
                return True
            return allow_fallback_discovery

        # Pick the first enrichment-available source for fetching api_models.
        primary_source: str | None = next((s for s in model_sources if _enrichment_available(s)), None)
        if primary_source is None:
            report.warning = f'No source available for {self.provider_name}: API key {self.env_var} not set; OpenRouter/LiteLLM also unavailable.'
            return report

        # Pick the first discovery-available source (may be None even when primary_source is set —
        # e.g. provider key missing + allow_fallback_discovery=False).
        discovery_source: str | None = next((s for s in model_sources if _discovery_available(s)), None)

        # --- Fetch api_models from primary_source ---
        # If the provider SDK isn't bundled (e.g. running through the engine without
        # `pip install -r tools/requirements.txt`) fall back to the next available source.
        if primary_source == 'provider':
            try:
                self.make_client(api_key)
            except ImportError as e:
                report.warning = f'Provider SDK unavailable ({e}); falling back to OpenRouter.'
                primary_source = next((s for s in model_sources if s != 'provider' and _enrichment_available(s)), None)
                if primary_source is None:
                    report.error = f'No fallback source available: {e}'
                    return report
                if discovery_source == 'provider':
                    discovery_source = primary_source if allow_fallback_discovery else None
        try:
            if primary_source == 'provider':
                client = self.make_client(api_key)
                raw_models = self.fetch_models(client)
                # Filter and normalise model IDs (provider source only — fallback
                # sources do their own filtering inside _fetch_*_models()).
                candidate_models: List[Dict[str, Any]] = []
                for m in raw_models:
                    raw_id = m.get('id', '')
                    model_id = self.normalize_model_id(raw_id)
                    if self.should_include(model_id):
                        entry = dict(m)
                        entry['id'] = model_id
                        candidate_models.append(entry)
                api_models = candidate_models
            elif primary_source == 'openrouter':
                client = None
                api_models = self._fetch_openrouter_models()
            else:  # 'litellm'
                client = None
                api_models = self._fetch_litellm_models()
        except Exception as e:
            report.error = f'Failed to fetch models from {primary_source}: {e}'
            return report

        # Set deprecation_source label based on the actual primary source. The label
        # is prose for the migration message; primary_source is the canonical key that
        # decides authority, and is passed through unchanged.
        if primary_source == 'provider':
            provider_label = self.display_name or self.provider_name
            deprecation_source = f'{provider_label} API'
        elif primary_source == 'openrouter':
            deprecation_source = 'OpenRouter'
        else:
            deprecation_source = 'LiteLLM'
        deprecation_source_key = primary_source

        # --- Discovery gate ---
        # If discovery is off, OR no source qualifies for discovery, drop new models
        # from api_models so the merger only enriches existing profiles.
        existing_model_ids = {p.get('model') for p in current_profiles.values() if isinstance(p, dict)}

        # --- Look-alikes ---
        # A listed id that matches no branch, exactly or by the provider's declared
        # normalisation, but differs from one only in case or punctuation is held for
        # a human (see _hold_look_alikes). It is taken out here, before any gate drops
        # it: a gate that dropped it first would leave the branch it resembles looking
        # unlisted, and nothing after could tell that deprecation from a real one.
        look_alikes: Dict[str, str] = {}
        if node is not None:
            known = existing_model_ids | {self.normalize_profile_model_id(mid) for mid in existing_model_ids if mid}
            for m in api_models:
                existing = None if m['id'] in known else node.look_alike(m['id'])
                if existing is not None:
                    look_alikes[m['id']] = existing
            api_models = [m for m in api_models if m['id'] not in look_alikes]

        discovery_skipped_due_to_strict_mode = False
        if not enable_discovery:
            api_models = [m for m in api_models if m['id'] in existing_model_ids]
        elif discovery_source is None:
            api_models = [m for m in api_models if m['id'] in existing_model_ids]
            discovery_skipped_due_to_strict_mode = True

        # --- Capability gate ---
        # A node that serves one kind of model (e.g. vision) takes a new model only
        # when a source says it has that capability. Unknown counts as no, so a model
        # too new for the databases is added by a later run. Existing profiles are
        # never dropped here: absence from api_models would deprecate them.
        required = self.required_capabilities
        if required:
            api_models = [
                m
                for m in api_models
                if m['id'] in existing_model_ids or self.has_capabilities(m, required, model_sources)
            ]

        # --- Smoke gate ---
        # Smoke tests run only when (a) discovery is enabled, (b) discovery_source
        # is the native provider API (we have a client), and (c) there are new
        # models surviving the discovery gate.
        if enable_discovery and discovery_source == 'provider' and primary_source == 'provider' and client is not None:
            verified_models: List[Dict[str, Any]] = []
            for m in api_models:
                model_id = m['id']
                if model_id in existing_model_ids:
                    verified_models.append(m)
                else:
                    result: SmokeResult = smoke_run(self.smoke_type, client, model_id)
                    if result.passed():
                        verified_models.append(m)
                    else:
                        report.skipped.append((model_id, result.reason))
            api_models = verified_models

        # --- Re-verify what is already in the catalogue ---
        # The smoke gate above validates additions only, so a model that entered
        # correctly and was retired six months later is never called again. A listing
        # endpoint is no help: providers keep returning models they have retired, and
        # the call is the only thing that answers the question. Only a message naming
        # provider states the model is retired counts; a bare 404 is reported instead,
        # since OpenAI and Anthropic answer one for a gated model too, and a busy
        # service or a permission problem never reaches this at all.
        retired_models: Dict[str, str] = {}
        revived_models: set = set()
        verified_count = 0
        if verify_existing and primary_source == 'provider' and client is not None:
            protected_keys = _active_protected_profiles(self._config.get('protected_profiles', []))
            if global_protected_profiles:
                protected_keys.update(_active_protected_profiles(global_protected_profiles))
            for profile_key, profile in current_profiles.items():
                if not isinstance(profile, dict) or profile_key in protected_keys:
                    continue
                model_id = profile.get('model')
                if not model_id:
                    continue
                # Profiles this pass marked before are called again: a mark made by a
                # call can only be lifted by a call that passes, never by the model
                # turning up in a listing (it never left one).
                already_marked = profile.get('deprecated')
                if already_marked and profile.get('deprecatedBy') != CALL_VERIFIED:
                    continue
                result = smoke_run(self.smoke_type, client, model_id)
                verified_count += 1
                if result.retired():
                    if not already_marked:
                        retired_models[model_id] = result.reason
                        report.retired.append((profile_key, result.reason))
                elif result.passed() and already_marked:
                    revived_models.add(model_id)
                elif result.outcome == 'missing' and not already_marked:
                    # A bare 404: retired, or a model this key cannot reach. Not
                    # evidence enough to deprecate, so hand it to a human instead.
                    report.unverified.append((profile_key, result.reason))

            # A retirement message is per-model evidence, but a break one level up
            # produces the same message for every model at once: retire an API
            # version and each call comes back with the same 404 and the same
            # wording. Providers do not retire most of a catalogue in one go, so a
            # majority verdict says more about the API than about the models.
            # Deprecating nothing and asking for a human is the safe reading; a real
            # mass retirement is then applied deliberately rather than swept in.
            if is_retirement_anomaly(len(retired_models), verified_count):
                report.warning = (
                    f'{len(retired_models)} of {verified_count} models reported as retired — that is an API-level '
                    'failure more often than a real mass retirement. Nothing was deprecated; verify by hand.'
                )
                report.unverified.extend(report.retired)
                report.retired = []
                retired_models = {}

        # --- Warning messages for partial-result modes ---
        if primary_source != 'provider' and api_key is None:
            report.warning = (
                f'API key not set ({self.env_var}) — using {primary_source} as model source (no smoke tests).'
            )
        if discovery_skipped_due_to_strict_mode:
            report.discovery_skipped = True

        return self._run_merge(
            report=report,
            api_models=api_models,
            current_profiles=current_profiles,
            title_mappings=title_mappings,
            output_token_overrides=output_token_overrides,
            default_output_tokens=default_output_tokens,
            extra_profile_fields=extra_profile_fields,
            apply=apply,
            services_json_path=services_json_path,
            model_sources=model_sources,
            use_config_overrides=use_config_overrides,
            global_protected_profiles=global_protected_profiles,
            deprecation_source=deprecation_source,
            deprecation_source_key=deprecation_source_key,
            retired_models=retired_models,
            revived_models=revived_models,
            node=node,
            look_alikes=look_alikes,
        )

    def _fetch_litellm_models(self) -> List[Dict[str, Any]]:
        """
        Build a filtered model list from LiteLLM's built-in model database.

        Iterates ``litellm.model_cost``, strips provider prefixes (e.g. ``"openai/"``
        from ``"openai/gpt-4o"``), converts to native model IDs via
        ``litellm_to_native_model_id()``, and applies this provider's filter rules.

        Returns:
            List of model dicts ``{"id": str, "context_window": int (optional)}``.
            Each ``id`` is in this provider's native format.
        """
        import litellm  # type: ignore[import]

        seen: Dict[str, Dict[str, Any]] = {}  # native_id → entry

        for model_key, info in litellm.model_cost.items():
            # Skip template/documentation entries — litellm.model_cost contains
            # a "sample_spec" key whose values are descriptive strings, not numbers.
            # Any entry where max_tokens is not an integer is not a real model.
            raw_ctx = info.get('max_tokens')
            if raw_ctx is not None and not isinstance(raw_ctx, (int, float)):
                continue

            # Strip the LiteLLM provider prefix if present (e.g. "gemini/" from
            # "gemini/gemini-2.0-flash") to get the bare model ID for filtering.
            if '/' in model_key:
                bare_id = model_key.split('/', 1)[1]
            else:
                bare_id = model_key

            if not self.should_include(bare_id):
                continue

            native_id = self.litellm_to_native_model_id(bare_id)
            if native_id in seen:
                continue  # keep first encounter

            ctx_window: Optional[int] = int(raw_ctx) if raw_ctx is not None else None
            entry: Dict[str, Any] = {'id': native_id, '_source': 'litellm'}
            if ctx_window:
                entry['context_window'] = ctx_window
            seen[native_id] = entry

        return list(seen.values())

    def _fetch_openrouter_models(self) -> List[Dict[str, Any]]:
        """
        Build a filtered model list from the OpenRouter model database.

        Loads the cached OpenRouter model list (fetched once per process),
        applies this provider's filter rules, and converts bare model IDs to
        the native format via ``litellm_to_native_model_id()``.

        OpenRouter IDs are ``provider/model-id`` (e.g. ``"anthropic/claude-sonnet-4-6"``);
        the cache is already indexed by bare ID (``"claude-sonnet-4-6"``).

        Returns:
            List of model dicts ``{"id": str, "context_window": int (optional)}``.
            Each ``id`` is in this provider's native format.
        """
        seen: Dict[str, Dict[str, Any]] = {}  # native_id → entry

        for bare_id, (ctx, _out, _name, _exp, _reasoning) in get_openrouter_cache().items():
            # OpenRouter lists routing variants as models of their own: "gpt-4o:batch",
            # "gpt-oss-120b:free". What follows the colon tells OpenRouter how to route
            # and is no part of the name the vendor answers to, so such an ID is never
            # valid for a native SDK. The base model is listed separately anyway.
            if ':' in bare_id:
                continue
            # Apply the same two-step conversion as _fetch_litellm_models():
            # 1. normalize_model_id() — handles raw ID quirks (e.g. dots→hyphens for Anthropic)
            # 2. litellm_to_native_model_id() — converts to the native format stored in
            #    services.json (e.g. adds "models/" prefix for Gemini)
            normalized = self.normalize_model_id(bare_id)
            if not normalized:
                continue  # normalize_model_id() returns '' to reject an ID
            native_id = self.litellm_to_native_model_id(normalized)
            if not native_id:
                continue
            if not self.should_include(normalized):
                continue
            if native_id in seen:
                continue  # keep first encounter

            entry: Dict[str, Any] = {'id': native_id, '_source': 'openrouter'}
            if ctx is not None:
                entry['context_window'] = ctx
            if _out is not None:
                entry['max_output_tokens'] = _out
            if _name:
                entry['name'] = _name
            if _exp:
                entry['expiration_date'] = _exp
            seen[native_id] = entry

        return list(seen.values())

    def _run_merge(
        self,
        report: ProviderReport,
        api_models: List[Dict[str, Any]],
        current_profiles: Dict[str, Any],
        title_mappings: Dict[str, str],
        output_token_overrides: Dict[str, int],
        default_output_tokens: int,
        extra_profile_fields: Dict[str, Any] | None,
        apply: bool,
        services_json_path: str,
        model_sources: List[str] | None = None,
        use_config_overrides: bool = True,
        global_protected_profiles: List[str] | None = None,
        deprecation_source: str = 'provider API',
        deprecation_source_key: str = 'provider',
        retired_models: Dict[str, str] | None = None,
        revived_models: set | None = None,
        node: Optional[ModelSelector] = None,
        look_alikes: Dict[str, str] | None = None,
    ) -> ProviderReport:
        """
        Run the smart merge and optionally write results to disk.

        Args:
            report: ProviderReport to populate (mutated in-place and returned)
            api_models: Verified model list to merge against
            current_profiles: Current profiles dict from services.json
            title_mappings: From config for title generation
            output_token_overrides: model_id → output token count overrides
            default_output_tokens: Default output tokens when no override exists
            extra_profile_fields: Fields to add to every new profile
            apply: If True, write changed profiles to disk
            services_json_path: Path to the node's services.json file
            model_sources: Ordered list of token-data sources (``"provider"``,
                ``"openrouter"``, ``"litellm"``).  Determines enrichment priority.
            use_config_overrides: If False, ignore token_limit_overrides and
                                  output_token_overrides from the config file
            global_protected_profiles: Global keys that must never be deprecated
            deprecation_source: Human-readable label for the model discovery source
                (e.g. "xAI API", "OpenRouter", "LiteLLM"). Written into the
                "migration" field of newly deprecated profiles.
            node: The node's ``model`` selector, or None for a dry run on plain profiles
            look_alikes: listed id -> the branch it resembles, for the ids held as
                possible aliases (already out of ``api_models``)

        Returns:
            The populated ProviderReport
        """
        provider_default_ctx = self._config.get('default_context_window')
        # Merge per-provider and global protected lists, respecting expiry dates
        protected = _active_protected_profiles(self._config.get('protected_profiles', []))
        if global_protected_profiles:
            protected.update(_active_protected_profiles(global_protected_profiles))
        updated_profiles, merge_result = merge(
            current_profiles=current_profiles,
            api_models=api_models,
            title_mappings=title_mappings,
            token_overrides=self.token_overrides if use_config_overrides else {},
            output_token_overrides=output_token_overrides if use_config_overrides else {},
            default_output_tokens=default_output_tokens,
            extra_profile_fields=extra_profile_fields,
            provider_default_context_window=provider_default_ctx,
            protected_profile_keys=protected,
            model_sources=model_sources,
            normalize_profile_model_id=self.normalize_profile_model_id,
            deprecation_source=deprecation_source,
            deprecation_source_key=deprecation_source_key,
            derive_title_fn=self.derive_title,
            output_limit_below_context=bool(self._config.get('output_limit_below_context', False)),
            token_lookup_id_fn=self.token_lookup_id,
            retired_models=retired_models or {},
            revived_models=revived_models or set(),
            # A branch is keyed by its model id, so a new profile's key is the id itself
            profile_key_fn=(lambda model_id: model_id) if node is not None else None,
        )

        report.added = merge_result.added
        report.updated = merge_result.updated
        report.deprecated = merge_result.deprecated
        report.unchanged_count = len(merge_result.unchanged)
        report.estimated_tokens = merge_result.estimated_tokens
        report.reappeared_deprecated = merge_result.reappeared_deprecated
        if node is None:
            return report
        report.constants = node.constants

        # Report only what the file records. A branch holds its token limits and
        # reasoning where the node carries them, and the deprecated mark; a change to
        # anything else (modelSource, a limit the node's branches do not pin) is never
        # written, so it is not reported as one.
        report.updated = [
            (key, 'reasoning' if field == 'capabilities.reasoning' else field, old, new)
            for key, field, old, new in merge_result.updated
            if node.records(field)
        ]
        # A protected branch is never marked (patch() leaves it), so it is not reported as deprecated
        report.deprecated = [key for key in merge_result.deprecated if key not in protected]
        self._hold_look_alikes(report, node, updated_profiles, look_alikes or {}, retired_models or {})
        changed = {key for key, *_rest in report.updated} | set(report.deprecated)
        unrecorded = {key for key, *_rest in merge_result.updated} | (set(merge_result.deprecated) - changed)
        report.unchanged_count = len((set(merge_result.unchanged) | unrecorded) - changed)

        # A node whose every model branch supplies a leaf the sync does not write (a
        # per-model endpoint) takes no new model from it: the branch would not start.
        # The models are reported for a human to add by hand.
        if node.held_leaves and report.added:
            reason = (
                f'every model branch of this node supplies {", ".join(node.held_leaves)}, which the sync '
                'does not write: add the branch by hand'
            )
            report.held.extend((key, reason) for key, _profile in report.added)
            for key, _profile in report.added:
                updated_profiles.pop(key, None)
            held = {key for key, _reason in report.held}
            report.estimated_tokens = [key for key in report.estimated_tokens if key not in held]
            report.added = []

        self._hold_limits(report, node, updated_profiles)

        # The write, or in a dry run the same render without the write, so a refusal
        # (a branch the writer cannot edit, a change outside the selector) shows in a
        # dry run as it would in an applied one. It is the provider's error, which
        # fails the run, never a crash that stops the providers after it.
        if report.added or report.updated or report.deprecated:
            try:
                patch(services_json_path, updated_profiles, protected_profile_keys=protected, dry_run=not apply)
            except FormatError as error:
                report.error = str(error)

        return report

    @staticmethod
    def _hold_look_alikes(
        report: ProviderReport,
        node: ModelSelector,
        updated_profiles: Dict[str, Any],
        look_alikes: Dict[str, str],
        retired_models: Dict[str, str],
    ) -> None:
        """
        Report every listed id that differs from a branch's only in case or punctuation.

        Such an id (``grok-4.1-fast-reasoning`` beside ``grok-4-1-fast-reasoning``) may be
        the branch's model under another spelling or a different model. Merging it would
        put one model's limits on the other; adding it would quietly offer a duplicate.
        So it is neither: ``sync`` took it out of the listing, and it is reported under
        "Not added" as a possible alias. The branch it resembles is left as it was: a
        deprecation the merge inferred from the branch's own id being unlisted is
        undone, since the provider may list it under the other spelling. A retirement
        a direct call confirmed is evidence about the branch itself and stands. A
        provider's declared alias is matched by the merger and never reaches this.

        Args:
            report: The provider's report (mutated)
            node: The node's model selector
            updated_profiles: model id -> profile, as the merge left them (mutated)
            look_alikes: listed id -> the branch it resembles
            retired_models: model id -> provider message, for models a direct call found retired
        """
        original = node.profiles()
        for key, existing in sorted(look_alikes.items()):
            report.held.append(
                (
                    key,
                    f'possible alias of `{existing}`: the ids differ only in case or punctuation; add it, or declare the alias, by hand',
                )
            )
            if existing not in report.deprecated or original[existing].get('deprecated'):
                continue
            if updated_profiles[existing].get('model', existing) in retired_models:
                continue
            report.deprecated.remove(existing)
            for field in ('deprecated', 'deprecatedBy', 'migration'):
                updated_profiles[existing].pop(field, None)

    @staticmethod
    def _hold_limits(report: ProviderReport, node: ModelSelector, updated_profiles: Dict[str, Any]) -> None:
        """
        Hold the limit changes ``patcher.held_limits`` names: report them, never write them.

        A held change on an existing branch is reverted in ``updated_profiles`` and
        moved from ``report.updated`` to ``report.limits_held``; the branch's other
        changes still apply. A new branch with a held limit is not added at all.

        Args:
            report: The provider's report, its updates already limited to what a branch records
            node: The node's model selector
            updated_profiles: model id -> profile, as the merge left them (mutated)
        """
        names = [name for name in ('modelTotalTokens', 'modelOutputTokens') if name in node.constants]
        updated = {(key, field): (old, new) for key, field, old, new in report.updated}
        for key in sorted({key for key, field in updated if field in names}):
            current = node.current_constants(key)
            wanted = {
                name: updated_profiles[key][name] for name in names if updated_profiles[key].get(name) is not None
            }
            for field, reason in held_limits(current, wanted).items():
                old, new = updated.get((key, field), (current.get(field), wanted.get(field)))
                report.limits_held.append((key, field, old, new, reason))
                if field in current:
                    updated_profiles[key][field] = current[field]
                else:
                    updated_profiles[key].pop(field, None)
        held = {(key, field) for key, field, *_rest in report.limits_held}
        report.updated = [entry for entry in report.updated if (entry[0], entry[1]) not in held]

        kept = []
        for key, profile in report.added:
            wanted = {name: profile[name] for name in names if profile.get(name) is not None}
            reasons = held_limits({}, wanted, new_branch=True)
            if not reasons:
                kept.append((key, profile))
                continue
            for field, reason in reasons.items():
                report.limits_held.append((key, field, None, wanted.get(field), f'new branch: {reason}'))
            updated_profiles.pop(key, None)
        if len(kept) != len(report.added):
            dropped = {key for key, _profile in report.added} - {key for key, _profile in kept}
            report.estimated_tokens = [key for key in report.estimated_tokens if key not in dropped]
            report.added = kept
