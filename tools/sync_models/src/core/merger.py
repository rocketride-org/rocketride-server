"""
Merger — smart merge logic for LLM model sync.

Compares the current profiles in a services.json against a freshly fetched
list of models from a provider API and produces three buckets:

  added       — models in the API response that are not yet in services.json
  updated     — models in both, where token limits differ
  deprecated  — models in services.json that are absent from the API response
                (already-deprecated models in the same bucket but with the
                same flag set are left unchanged)
"""

from __future__ import annotations

import contextlib
import io
import re
from typing import Dict, Any, List, NamedTuple, Tuple, Optional

try:
    import litellm

    _LITELLM_AVAILABLE = True
except ImportError:
    _LITELLM_AVAILABLE = False


# ---------------------------------------------------------------------------
# OpenRouter model database
# ---------------------------------------------------------------------------

# Module-level cache — populated on first use, once per process.
# None = not yet fetched; {} = fetch attempted but failed (no retry).
_OPENROUTER_CACHE: Optional[Dict[str, Tuple[Optional[int], Optional[int], Optional[str], Optional[str], bool]]] = None
_OPENROUTER_AVAILABLE: bool = False
# Input modalities (e.g. {"text", "image"}) per bare model ID, filled with the cache above.
_OPENROUTER_INPUT_MODALITIES: Dict[str, frozenset] = {}


def _load_openrouter_cache() -> None:
    """
    Fetch the full OpenRouter model list once and cache it in memory.

    OpenRouter exposes a free, no-auth endpoint that returns context_length
    and top_provider.max_completion_tokens for hundreds of models across all
    major providers.  IDs are in ``provider/model-id`` format; we strip the
    provider prefix and index by bare model ID.

    If the request fails for any reason (network error, timeout, bad JSON)
    the cache is set to an empty dict so subsequent calls skip the retry.
    """
    global _OPENROUTER_CACHE, _OPENROUTER_AVAILABLE, _OPENROUTER_INPUT_MODALITIES
    if _OPENROUTER_CACHE is not None:
        return  # already loaded (or failed)

    try:
        import json as _json
        import urllib.request as _urllib

        req = _urllib.Request(
            'https://openrouter.ai/api/v1/models',
            headers={'User-Agent': 'rocketride-sync-models/1.0'},
        )
        with _urllib.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read())

        cache: Dict[str, Tuple[Optional[int], Optional[int], Optional[str], Optional[str], bool]] = {}
        input_modalities: Dict[str, frozenset] = {}
        for model in data.get('data', []):
            raw_id = model.get('id', '')
            bare = raw_id.split('/', 1)[1] if '/' in raw_id else raw_id
            ctx = model.get('context_length')
            top = model.get('top_provider', {})
            out = top.get('max_completion_tokens') if isinstance(top, dict) else None
            name = model.get('name') or None
            exp = model.get('expiration_date') or None
            ctx = int(ctx) if ctx is not None else None
            out = int(out) if out is not None else None
            sp = model.get('supported_parameters') or []
            reasoning = 'reasoning' in sp or 'include_reasoning' in sp
            arch = model.get('architecture')
            modalities = arch.get('input_modalities') if isinstance(arch, dict) else None
            if bare not in cache:  # keep first occurrence per bare ID
                cache[bare] = (ctx, out, name, exp, reasoning)
                if isinstance(modalities, list):
                    input_modalities[bare] = frozenset(modalities)

        _OPENROUTER_CACHE = cache
        _OPENROUTER_INPUT_MODALITIES = input_modalities
        _OPENROUTER_AVAILABLE = True
    except Exception:
        _OPENROUTER_CACHE = {}  # empty sentinel — no retry on subsequent calls


# Stable family/product roots whose variants inherit reasoning (covers distills,
# quantizations, Qwen hybrid-thinking DashScope aliases, and explicit `-thinking` snapshots).
_REASONING_FAMILIES = (
    'deepseek-r1',
    'qwen3',
    'qwen4',
    'qwq',
    'magistral',
    'qwen-plus',
    'qwen-flash',
    'qwen-turbo',
    'qwen-max',
    '-thinking',
)


def _openrouter_name_candidates(model_id: str) -> List[str]:
    """
    Names to try in the OpenRouter cache for one model ID.

    The cache is keyed by the bare vendor ID, while a node may store the same
    model under a prefix — ``"openai/gpt-5.2"`` on a host that resells it,
    ``"models/gemini-3-flash-preview"`` on Gemini — or with hyphens where
    OpenRouter writes dots (``"claude-opus-4-7"``).

    Args:
        model_id: Model ID as stored in services.json

    Returns:
        Candidate keys, most specific first, without duplicates
    """
    candidates: List[str] = []
    for name in (model_id, model_id.rsplit('/', 1)[-1].lower()):
        for form in (name, re.sub(r'(\d)-(\d)', r'\1.\2', name)):
            if form and form not in candidates:
                candidates.append(form)
    return candidates


def _is_reasoning_model(bare_id: str) -> bool:
    """
    True if the model is in OpenRouter as reasoning, or matches a known family root.

    The lookup also tries the name without its prefix. Whether a model reasons is
    a property of the model, so the same name identifies it whichever host serves
    it — unlike a context window, which belongs to one host's deployment and is
    therefore matched strictly (see ``allowed_sources`` in sync_models.config.json).
    """
    cache = get_openrouter_cache()
    entry = None
    for candidate in _openrouter_name_candidates(bare_id):
        entry = cache.get(candidate)
        if entry is not None:
            break
    if entry is not None and entry[4]:
        return True
    low = bare_id.lower()
    return any(fam in low for fam in _REASONING_FAMILIES)


def _is_swapped_output(out: Optional[int], ctx: Optional[int]) -> bool:
    """
    True when a source reports its max output tokens as the context window.

    Only meaningful for providers that actually cap completions below their
    window — see ``output_limit_below_context`` in sync_models.config.json.
    Where a provider has no separate completion limit (its API accepts
    ``max_tokens`` up to the context window), the two values are legitimately
    equal and every source reports them that way, so callers must gate this
    check on the provider rather than applying it everywhere.

    Args:
        out: Candidate max output tokens from a source.
        ctx: Context window reported by that same source.

    Returns:
        True if the pair carries the swap signature.
    """
    return out is not None and ctx is not None and out == ctx


def find_swapped_output_profiles(
    profiles: Dict[str, Any],
    confirmed_models: Optional[Dict[str, int]] = None,
) -> List[Tuple[str, int]]:
    """
    Return active profiles whose ``modelOutputTokens`` equals ``modelTotalTokens``.

    On a provider that caps completions below its window, such a profile sends
    the whole window as ``max_tokens`` and the call is rejected with a 400.
    Every model branch of a node is called through that node's own provider,
    whichever source first listed it (a branch records no source), so each one
    counts.

    Deprecated profiles and placeholder profiles (no model ID) are never
    reported: the first are unreachable, the second carry no limits.

    Args:
        profiles: model id -> profile, as ``patcher.get_profiles`` reads a node.
        confirmed_models: model id -> its ``model_output_tokens.overrides`` value.
            A human has stated that output limit, so a branch STORING exactly it
            is confirmed rather than suspect. A branch storing anything else is
            still checked: an override that was never written (held, or not yet
            synced) confirms nothing about the value the file holds.

    Returns:
        List of (profile_key, shared_token_value), sorted by key.
    """
    confirmed = confirmed_models or {}
    found: List[Tuple[str, int]] = []
    for key, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        if profile.get('deprecated') or not profile.get('model'):
            continue
        total = profile.get('modelTotalTokens')
        output = profile.get('modelOutputTokens')
        if profile.get('model') in confirmed and confirmed[profile['model']] == output:
            continue
        if isinstance(total, int) and total == output:
            found.append((key, total))
    return sorted(found)


# The canonical source keys. Display labels ('Anthropic API') and internal entry
# labels ('provider API') both reduce to one of these before any authority check.
SOURCE_KEYS = ('provider', 'openrouter', 'litellm')

# Marks a deprecation made because a call to the model failed, not because the
# model dropped out of a listing. Deliberately outside SOURCE_KEYS: the listing
# path only lifts marks whose deprecatedBy names a source, and the whole premise
# of a call-verified retirement is that the provider still lists the model. Left
# liftable by listing, the next run would resurrect it.
CALL_VERIFIED = 'provider-call'


# A retirement message usually names the replacement: "Please update your code to
# use models/gemini-3.6-flash". Requiring a digit or hyphen keeps ordinary prose
# out of the migration note.
_REPLACEMENT_RE = re.compile(r"""use\s+(?:the\s+)?['"`]?((?:models/)?[A-Za-z][\w.:/-]*[\d-][\w.:/-]*)""", re.IGNORECASE)


def _migration_from_provider(reason: str, source_label: str) -> str:
    """
    Turn a provider's retirement message into a migration note.

    Args:
        reason: The message the failed call came back with.
        source_label: Human-readable source, for the fallback wording.

    Returns:
        A sentence naming the replacement when the provider named one.
    """
    match = _REPLACEMENT_RE.search(reason or '')
    if match:
        return f"Model retired by the provider. Please use '{match.group(1).rstrip('.,')}' instead."
    return f'Model no longer available from {source_label}. Please select a current model.'


def _source_is_authoritative(source_key: str, model_source: str) -> bool:
    """
    Return True if the given sync source has authority to deprecate or
    un-deprecate a profile with the given modelSource.

    Each profile is owned by the source that originally discovered it:
      provider   → manages 'provider' and 'manual' profiles
      openrouter → manages 'openrouter' profiles
      litellm    → manages 'litellm' profiles

    Absence from a different source is meaningless — e.g. an OpenRouter alias
    not appearing in the native provider API is expected, not a deprecation signal.

    Args:
        source_key: A canonical key from SOURCE_KEYS. Callers hold this directly
            (``primary_source`` in the provider, ``_source_to_model_source`` for an
            api_entry); it is never derived from a display label.
        model_source: The profile's ``modelSource`` field.
    """
    if source_key == 'provider':
        return model_source in ('provider', 'manual')
    return source_key in SOURCE_KEYS and source_key == model_source


def get_openrouter_cache() -> Dict[str, Tuple[Optional[int], Optional[int], Optional[str], Optional[str], bool]]:
    """
    Return the OpenRouter model cache, loading it on first call.

    Safe to import directly (``from core.merger import get_openrouter_cache``)
    because the function reads the module-level variable at call time rather
    than at import time.

    Returns:
        Dict mapping bare model ID to (context_window, max_output_tokens, name, expiration_date).
        Returns an empty dict if OpenRouter is unavailable or the request failed.
    """
    _load_openrouter_cache()
    return _OPENROUTER_CACHE or {}


def is_openrouter_available() -> bool:
    """
    Return True if the OpenRouter model list was fetched successfully.

    Triggers a load on first call.  Safe to import directly.
    """
    _load_openrouter_cache()
    return _OPENROUTER_AVAILABLE


def _without_vendor(name: Optional[str]) -> Optional[str]:
    """
    Return an OpenRouter model name without its vendor prefix.

    OpenRouter names a model "Vendor: Model" ("Anthropic: Claude Opus 4.7"). A
    title is the model's own name, as the provider writes it, so the vendor goes.

    Args:
        name: The name as OpenRouter lists it, or None

    Returns:
        The text after the first ": ", or the name unchanged when it has none.
    """
    if not name or ': ' not in name:
        return name
    return name.split(': ', 1)[1].strip() or name


def _openrouter_info(model_id: str) -> Tuple[Optional[int], Optional[int], Optional[str], Optional[str]]:
    """
    Return (context_window, max_output_tokens, name, expiration_date) from the OpenRouter model list.

    Returns (None, None, None, None) if OpenRouter is unavailable or the model is not listed.

    Args:
        model_id: Provider model ID (e.g. "gpt-4o", "claude-sonnet-4-6")

    Returns:
        (context_window, max_output_tokens, name, expiration_date) — any value may be None.
        expiration_date is non-None when OpenRouter has marked the model as deprecated.
    """
    _load_openrouter_cache()
    entry = (_OPENROUTER_CACHE or {}).get(model_id)
    return entry[:4] if entry else (None, None, None, None)


def _litellm_info(model_id: str) -> Tuple[Optional[int], Optional[int]]:
    """
    Look up context window and max output tokens for a model via LiteLLM's
    built-in model database.  Returns (None, None) if LiteLLM is not installed
    or the model is not in its database.

    Two lookup strategies are tried in order:

    1. ``litellm.get_model_info(model_id)`` — direct lookup.  Works for models
       stored under their bare ID (e.g. ``"gpt-4o"``).

    2. Scan ``litellm.model_cost`` for an entry whose bare ID (provider prefix
       stripped) matches ``model_id``.  Handles models stored under prefixed keys
       such as ``"mistral/ministral-8b-latest"`` that the direct lookup misses.

    litellm prints "Provider List: ..." to stdout for every unrecognised model;
    that output is suppressed so it does not pollute the sync tool's output.

    Args:
        model_id: Provider model ID (e.g. "gpt-4o", "ministral-8b-latest")

    Returns:
        (context_window, max_output_tokens) — either value may be None
    """
    if not _LITELLM_AVAILABLE:
        return None, None

    # Strategy 1: direct lookup
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            info = litellm.get_model_info(model_id)
        ctx = info.get('max_tokens')
        out = info.get('max_output_tokens')
        if ctx is not None or out is not None:
            return ctx, out
    except Exception:
        pass

    # Strategy 2: scan model_cost for a provider-prefixed entry whose bare
    # ID (after stripping "provider/") matches the requested model_id.
    try:
        for key, data in litellm.model_cost.items():
            bare = key.split('/', 1)[1] if '/' in key else key
            if bare == model_id:
                return data.get('max_tokens'), data.get('max_output_tokens')
    except Exception:
        pass

    return None, None


class MergeResult(NamedTuple):
    """
    Outcome of a single merge operation.

    Attributes:
        added: list of (profile_key, profile_dict) tuples for new models
        updated: list of (profile_key, field_name, old_value, new_value) tuples for changed fields
        deprecated: list of profile_key strings for models no longer in provider API
        unchanged: list of profile_key strings for models with no detected changes
        estimated_tokens: list of profile_key strings where modelTotalTokens is a best-guess
                          default (no authoritative source) — needs manual review
        reappeared_deprecated: list of profile_key strings the source listed again while the
                          profile stays deprecated (hand-applied mark, or no authority) —
                          needs a human to confirm or clear
    """

    added: List[tuple]
    updated: List[tuple]
    deprecated: List[str]
    unchanged: List[str]
    estimated_tokens: List[str]
    reappeared_deprecated: List[str] = []


def _make_profile_key(model_id: str) -> str:
    """
    Derive a deterministic profile key from a provider model ID.

    Applies the same transformations described in sync_models.config.json:
      - dots, underscores, slashes, colons → hyphens
      - lowercase

    Args:
        model_id: Raw model ID as returned by the provider API (e.g. "gpt-4o", "claude-sonnet-4.6")

    Returns:
        Normalised profile key (e.g. "gpt-4o", "claude-sonnet-4-6")
    """
    key = model_id.lower()
    for ch in ['.', '_', '/', ':']:
        key = key.replace(ch, '-')
    return key


def _derive_title(model_id: str, title_mappings: Dict[str, str]) -> str:
    """
    Produce a human-readable title for a model ID using prefix mappings.

    The remainder after stripping the matched prefix is title-cased by
    splitting on hyphens and capitalising each segment, so that e.g.
    ``"mistral-medium-latest"`` → ``"Mistral Medium Latest"`` rather than
    ``"Mistral medium-latest"``.

    Args:
        model_id: Raw model ID
        title_mappings: Dict mapping prefix strings to display prefix strings,
                        from sync_models.config.json["title_mappings"]

    Returns:
        Best-effort display title (e.g. "GPT-4o", "Claude Sonnet 4.6",
        "Mistral Medium Latest")
    """
    for prefix, display_prefix in title_mappings.items():
        if model_id.startswith(prefix):
            remainder = model_id[len(prefix) :]
            raw_parts = [seg for seg in remainder.split('-') if seg]
            # Merge consecutive short numeric segments back into version numbers
            # (e.g. ["4", "6"] → "4.6", ["3", "7"] → "3.7").
            # Only merge segments of ≤ 2 digits to avoid merging long date strings
            # like "20241022" with neighbouring parts.
            merged: list = []
            i = 0
            while i < len(raw_parts):
                a = raw_parts[i]
                b = raw_parts[i + 1] if i + 1 < len(raw_parts) else None
                if b is not None and a.isdigit() and b.isdigit() and len(a) <= 2 and len(b) <= 2:
                    merged.append(f'{a}.{b}')
                    i += 2
                else:
                    merged.append(a.capitalize())
                    i += 1
            return display_prefix + ' '.join(merged)
    # Fallback: capitalise first letter
    return model_id[0].upper() + model_id[1:] if model_id else model_id


def build_new_profile(
    model_id: str,
    total_tokens: int,
    output_tokens: int,
    title_mappings: Dict[str, str],
    extra_fields: Dict[str, Any] | None = None,
    total_tokens_source: str | None = None,
    output_tokens_source: str | None = None,
    derive_title_fn=None,
    model_source: str = 'provider',
    display_name: str | None = None,
) -> Dict[str, Any]:
    """
    Build a new profile dict for a model discovered via the provider API.

    Args:
        model_id: Provider model ID (e.g. "gpt-o3")
        total_tokens: Context window size
        output_tokens: Maximum output tokens (0 for embedding models)
        title_mappings: From sync_models.config.json for title generation
        extra_fields: Additional fields to merge into the profile (e.g. {"apikey": ""})
        total_tokens_source: Human-readable label for where total_tokens came from
        output_tokens_source: Human-readable label for where output_tokens came from
        derive_title_fn: Optional callable ``(model_id, title_mappings) -> str`` that
            overrides the default ``_derive_title`` logic.  Providers can supply this
            to strip provider-specific prefixes (e.g. Gemini strips ``"models/"``).
        model_source: Where this model ID was discovered — ``"provider"``,
            ``"openrouter"``, ``"litellm"``, or ``"manual"``.
        display_name: Human-readable name from OpenRouter (``model.name``).  When
            provided it is used directly as the profile title, bypassing
            ``derive_title_fn`` and ``title_mappings``.

    Returns:
        Profile dict ready to be written into services.json "preconfig.profiles".
        Includes ``_src_modelTotalTokens`` / ``_src_modelOutputTokens`` annotation
        keys that the patcher converts to inline ``// source`` comments.
    """
    _title_fn = derive_title_fn if derive_title_fn is not None else _derive_title
    profile: Dict[str, Any] = {
        'title': display_name if display_name else _title_fn(model_id, title_mappings),
        'model': model_id,
        'modelSource': model_source,
        'modelTotalTokens': total_tokens,
    }
    if total_tokens_source:
        profile['_src_modelTotalTokens'] = total_tokens_source
    if output_tokens > 0:
        profile['modelOutputTokens'] = output_tokens
        if output_tokens_source:
            profile['_src_modelOutputTokens'] = output_tokens_source
    if _is_reasoning_model(model_id):
        profile['capabilities'] = {'reasoning': True}
    if extra_fields:
        profile.update(extra_fields)
    return profile


def merge(
    current_profiles: Dict[str, Any],
    api_models: List[Dict[str, Any]],
    title_mappings: Dict[str, str],
    token_overrides: Dict[str, int],
    output_token_overrides: Dict[str, int],
    default_output_tokens: int = 4096,
    extra_profile_fields: Dict[str, Any] | None = None,
    provider_default_context_window: int | None = None,
    protected_profile_keys: set | None = None,
    model_sources: List[str] | None = None,
    normalize_profile_model_id=None,
    deprecation_source: str = 'provider API',
    deprecation_source_key: str = 'provider',
    retired_models: Dict[str, str] | None = None,
    derive_title_fn=None,
    output_limit_below_context: bool = False,
    token_lookup_id_fn=None,
    profile_key_fn=None,
) -> tuple[Dict[str, Any], MergeResult]:
    """
    Perform a smart merge of current profiles against the provider API model list.

    Strategy:
    - New model in API, not in profiles → add
    - Model in both → update token limits if they differ; preserve title and other manual fields
    - Model in profiles but absent from API → mark deprecated (set deprecated=true)
    - Already-deprecated models that are still absent → leave unchanged

    Args:
        current_profiles: The current "preconfig.profiles" dict from services.json
        api_models: List of model dicts from provider API, each with at least:
                    {"id": str, "context_window": int (optional)}
        title_mappings: Prefix → display prefix mappings for title generation
        token_overrides: model_id → total_token_count overrides
        output_token_overrides: model_id → output_token_count overrides
        default_output_tokens: Default output token count when not overridden
        extra_profile_fields: Fields to add to every new profile (e.g. {"apikey": ""})
        normalize_profile_model_id: Optional callable that normalises a profile's
            "model" field value into the form returned by the discovery source.
            Used when the canonical form stored in services.json differs from
            the API/OpenRouter ID format (e.g. Gemini stores "models/gemini-2.5-pro"
            but OpenRouter returns "gemini-2.5-pro"). When supplied:
              - Pass 1 uses it to match incoming API model IDs against existing profiles
              - Pass 2 uses it to check whether a profile's model still exists in the API
        deprecation_source: Human-readable label for the discovery source used to
            determine deprecation (e.g. "xAI API", "OpenRouter", "LiteLLM").
            Written into the "migration" field of newly deprecated profiles so
            users understand why a model was marked deprecated. Prose only —
            never used to decide authority, since the label varies per provider.
        deprecation_source_key: The same source as a canonical SOURCE_KEYS value.
            This is what authority and the "deprecatedBy" stamp are decided on.
        retired_models: model_id → provider message, for models a direct call
            reported as gone. Unlike absence from a listing, that answer is
            evidence regardless of which source discovered the profile, so it
            deprecates without an authority check.
        token_lookup_id_fn: Optional callable mapping a model ID to the ID under
            which OpenRouter and LiteLLM file it. Only those lookups use it;
            config overrides stay keyed by the ID stored in services.json. A host
            serving another vendor's model (``"openai/gpt-5.2"`` on GMI Cloud)
            maps it to the vendor's own ID so the vendor's limits are found.
        profile_key_fn: Optional callable mapping a new model's ID to its profile
            key. Default ``_make_profile_key``. A B6 node keys its branches by
            model ID, so its sync passes the identity: the key of a new profile
            is the branch it becomes. With it, a listed model matches a branch
            only by its exact ID or by the provider's declared normalisation
            (``normalize_profile_model_id``); the derived-key collision fallback
            is for derived-key callers only, since ``vendor/model_v1`` and a
            distinct ``vendor/model-v1`` derive to one key.

    Returns:
        Tuple of (updated_profiles dict, MergeResult describing what changed)
    """
    if model_sources is None:
        model_sources = ['provider', 'openrouter', 'litellm']
    _use_openrouter = 'openrouter' in model_sources
    _use_litellm = 'litellm' in model_sources

    _norm = normalize_profile_model_id  # short alias; None = identity
    _key_for = profile_key_fn or _make_profile_key
    # Keys derived from model IDs collide by design; model IDs themselves never do
    _derived_keys = profile_key_fn is None

    # Build lookup: model_id → api entry
    api_lookup: Dict[str, Dict[str, Any]] = {m['id']: m for m in api_models}

    # Build reverse lookup: model_id → profile_key (from current profiles).
    # Two versions: raw (for exact matches) and normalised (for fallback lookup
    # when the provider stores IDs in a different form than the discovery source).
    model_to_key: Dict[str, str] = {}
    norm_model_to_key: Dict[str, str] = {}
    for key, profile in current_profiles.items():
        if isinstance(profile, dict) and 'model' in profile:
            raw_mid: str = profile['model']
            model_to_key[raw_mid] = key
            if _norm is not None:
                norm_mid = _norm(raw_mid)
                if norm_mid != raw_mid:
                    norm_model_to_key[norm_mid] = key

    updated_profiles = dict(current_profiles)

    added: List[tuple] = []
    updated_fields: List[tuple] = []
    deprecated: List[str] = []
    unchanged: List[str] = []
    estimated_tokens: List[str] = []
    reappeared_deprecated: List[str] = []

    # Track every profile key "covered" by the API in Pass 1 so Pass 2 does not
    # wrongly deprecate profiles whose stored model ID differs from the API alias
    # (e.g. profile key "devstral-medium" with model "devstral-medium-2507" that
    # the API returns as bare "devstral-medium").
    covered_keys: set = set()
    # Profiles found via model_to_key exact match — used to prevent a generic alias
    # from overwriting a versioned model that was already matched exactly.
    # Example: OpenRouter lists both "mistral-large-2512" (262144 tokens, exact match
    # for the profile storing that model ID) and "mistral-large" (128000 tokens, which
    # would match "mistral-large" profile key via collision).  Without this guard,
    # whichever alias comes last in iteration order wins — inconsistently.
    exact_matched_profiles: set = set()

    # --- Pass 1: add new models, update changed ones ---
    # Iterate in sorted model_id order so that when multiple API entries resolve
    # to the same profile (via exact, normalised, or key-collision matching) the
    # "last-seen wins" outcome is stable across runs, not driven by API response order.
    for model_id in sorted(api_lookup):
        api_entry = api_lookup[model_id]
        # Try exact match first; fall back to normalised lookup (e.g. for Gemini
        # where API returns "models/gemini-2.5-pro" but OpenRouter has "gemini-2.5-pro").
        profile_key = model_to_key.get(model_id) or norm_model_to_key.get(model_id)

        if profile_key is not None:
            exact_matched_profiles.add(profile_key)

        # Key-collision fallback: the API model derives the same profile key as an
        # existing profile even though the stored model IDs differ (e.g. the API
        # exposes alias "devstral-medium" while the profile stores the dated form
        # "devstral-medium-2507").  In this case treat the profile as existing —
        # update token limits only; preserve title and model field. Only where keys are
        # derived: a B6 branch is keyed by its model ID, and a listed ID in another
        # spelling may be a different model, so it becomes a branch of its own.
        if profile_key is None and _derived_keys:
            candidate_key = _make_profile_key(model_id)
            if candidate_key in updated_profiles:
                if candidate_key in exact_matched_profiles:
                    # A versioned model ID already claimed this profile via an exact
                    # model_to_key match.  Skip the generic alias to prevent it from
                    # overwriting the more-specific data (e.g. skip "mistral-large"
                    # once "mistral-large-2512" has been matched to profile "mistral-large").
                    continue
                profile_key = candidate_key

        # Resolve token limit — priority order:
        #   1. Manual override in sync_models.config.json  (highest)
        #   2. context_window returned by the provider API
        #   3. OpenRouter model database
        #   4. LiteLLM model database
        #   5. provider_default_context_window (per-provider config estimate)
        #   6. 16384 (global last resort, only for brand-new profiles)

        # For existing profiles, anchor OR/LiteLLM lookups to the stored model ID
        # (the "model" field), not the API-returned alias.  This prevents the token
        # limits from silently changing when the provider API returns "mistral-small-latest"
        # while the profile stores "mistral-small-2603" — both are valid aliases but OR and
        # LiteLLM may report different context windows for each.  Using the stored ID keeps
        # values stable and consistent between with-key and no-key runs.
        if profile_key is not None:
            _stored_mid = updated_profiles[profile_key].get('model', '')
            _token_lookup_id = _stored_mid if _stored_mid and _stored_mid != model_id else model_id
        else:
            _token_lookup_id = model_id

        # The ID the third-party databases file this model under. Identical to the
        # stored ID unless the provider maps it (see token_lookup_id_fn).
        _db_lookup_id = token_lookup_id_fn(_token_lookup_id) if token_lookup_id_fn is not None else _token_lookup_id

        _override = token_overrides.get(_token_lookup_id) or token_overrides.get(model_id)
        _api_ctx = api_entry.get('context_window')
        # When OpenRouter or LiteLLM was used as the fallback model source, entries
        # carry '_source': 'openrouter'/'litellm'.  Provider API entries have no '_source'.
        _api_entry_source: str = api_entry.get('_source', 'provider API')
        # Map API entry source to modelSource field value
        _source_to_model_source: Dict[str, str] = {
            'provider API': 'provider',
            'openrouter': 'openrouter',
            'litellm': 'litellm',
        }
        _model_source: str = _source_to_model_source.get(_api_entry_source, 'provider')
        _api_entry_out = api_entry.get('max_output_tokens')
        _api_entry_name: Optional[str] = api_entry.get('name')
        _or_ctx, _or_out, _or_name, _or_exp = (
            _openrouter_info(_db_lookup_id) if _use_openrouter else (None, None, None, None)
        )
        # The provider's own name is the title as written; an OpenRouter name loses its "Vendor: " prefix.
        if _api_entry_source == 'openrouter':
            _api_entry_name = _without_vendor(_api_entry_name)
        _display_name: Optional[str] = _api_entry_name or _without_vendor(_or_name)
        _litellm_ctx, _litellm_out = _litellm_info(_db_lookup_id) if _use_litellm else (None, None)
        # Cast to int — config/litellm/openrouter values may arrive as float or str
        _override = int(_override) if _override is not None else None
        _api_ctx = int(_api_ctx) if _api_ctx is not None else None
        _api_entry_out = int(_api_entry_out) if _api_entry_out is not None else None
        _or_ctx = int(_or_ctx) if _or_ctx is not None else None
        _or_out = int(_or_out) if _or_out is not None else None
        _litellm_ctx = int(_litellm_ctx) if _litellm_ctx is not None else None
        _litellm_out = int(_litellm_out) if _litellm_out is not None else None

        # Determine winning source for total tokens (for provenance annotation).
        # Config override always wins; otherwise walk model_sources in order and
        # take the first source that has data for this model.
        authoritative_total_tokens: int | None = None
        total_tokens_src: str | None = None
        if _override is not None:
            authoritative_total_tokens = _override
            total_tokens_src = 'sync_models.config.json'
        else:
            for _src in model_sources:
                if _src == 'provider' and _api_entry_source == 'provider API' and _api_ctx is not None:
                    authoritative_total_tokens = _api_ctx
                    total_tokens_src = 'provider API'
                    break
                if _src == 'openrouter':
                    # When OpenRouter is the primary discovery source the ctx is in _api_ctx;
                    # otherwise it's in the supplemental _or_ctx lookup.
                    if _api_entry_source == 'openrouter' and _api_ctx is not None:
                        authoritative_total_tokens = _api_ctx
                        total_tokens_src = 'openrouter'
                        break
                    if _or_ctx is not None:
                        authoritative_total_tokens = _or_ctx
                        total_tokens_src = 'openrouter'
                        break
                if _src == 'litellm':
                    if _api_entry_source == 'litellm' and _api_ctx is not None:
                        authoritative_total_tokens = _api_ctx
                        total_tokens_src = 'litellm'
                        break
                    if _litellm_ctx is not None:
                        authoritative_total_tokens = _litellm_ctx
                        total_tokens_src = 'litellm'
                        break

        # Determine winning source for output tokens (for provenance annotation).
        if _token_lookup_id in output_token_overrides:
            _out_override = output_token_overrides[_token_lookup_id]
        elif model_id in output_token_overrides:
            _out_override = output_token_overrides[model_id]
        else:
            _out_override = None
        api_output_tokens: int
        output_tokens_src: str
        if _out_override is not None:
            api_output_tokens = int(_out_override)
            output_tokens_src = 'sync_models.config.json'
        else:
            api_output_tokens = -1  # sentinel — replaced below
            output_tokens_src = 'default'

            # On a provider that caps completions below its window, a candidate equal
            # to its own source's context window is the swap signature — skip it and
            # try the next source rather than break, so a good value further down the
            # list still wins. Elsewhere the equality is legitimate and must be kept.
            def _usable(out: Optional[int], ctx: Optional[int]) -> bool:
                """True unless the pair carries the swap signature on a capped provider."""
                return not (output_limit_below_context and _is_swapped_output(out, ctx))

            for _src in model_sources:
                if _src == 'provider' and _api_entry_source == 'provider API' and _api_entry_out is not None:
                    if _usable(_api_entry_out, _api_ctx):
                        api_output_tokens = _api_entry_out
                        output_tokens_src = 'provider API'
                        break
                if _src == 'openrouter':
                    if _api_entry_source == 'openrouter' and _api_entry_out is not None:
                        if _usable(_api_entry_out, _api_ctx):
                            api_output_tokens = _api_entry_out
                            output_tokens_src = 'openrouter'
                            break
                    if _or_out is not None and _usable(_or_out, _or_ctx):
                        api_output_tokens = _or_out
                        output_tokens_src = 'openrouter'
                        break
                if _src == 'litellm':
                    if _api_entry_source == 'litellm' and _api_entry_out is not None:
                        if _usable(_api_entry_out, _api_ctx):
                            api_output_tokens = _api_entry_out
                            output_tokens_src = 'litellm'
                            break
                    if _litellm_out is not None and _usable(_litellm_out, _litellm_ctx):
                        api_output_tokens = _litellm_out
                        output_tokens_src = 'litellm'
                        break
            if api_output_tokens < 0:
                api_output_tokens = int(default_output_tokens)
                output_tokens_src = 'default'

        if profile_key is None:
            # Skip models that arrive already deprecated from their discovery source
            # (e.g. OpenRouter entries carrying an `expiration_date`).  Creating a
            # fresh profile just to mark it deprecated pollutes services.json and
            # causes flip-flop between the "new profile" and "existing profile"
            # branches on successive syncs.
            if _api_entry_source == 'openrouter' and api_entry.get('expiration_date'):
                continue

            # New model — use authoritative value if available, then provider default,
            # then global fallback. Track when we're guessing so the report can flag it.
            if authoritative_total_tokens:
                total_tokens = authoritative_total_tokens
                is_estimated = False
            elif provider_default_context_window:
                total_tokens = provider_default_context_window
                total_tokens_src = 'default_context_window'
                is_estimated = True
            else:
                total_tokens = 16384
                total_tokens_src = 'estimated'
                is_estimated = True

            profile_key = _key_for(model_id)
            new_profile = build_new_profile(
                model_id=model_id,
                total_tokens=total_tokens,
                output_tokens=api_output_tokens,
                title_mappings=title_mappings,
                extra_fields=extra_profile_fields,
                total_tokens_source=total_tokens_src,
                output_tokens_source=output_tokens_src,
                derive_title_fn=derive_title_fn,
                model_source=_model_source,
                display_name=_display_name,
            )
            updated_profiles[profile_key] = new_profile
            added.append((profile_key, new_profile))
            if is_estimated:
                estimated_tokens.append(profile_key)
        else:
            # Existing model — only update token limits when we have authoritative data
            existing = updated_profiles[profile_key]
            changed = False

            # Enrich capabilities.reasoning so the flag tracks OpenRouter over time.
            existing_cap = existing.get('capabilities') if isinstance(existing.get('capabilities'), dict) else {}
            should_reason = _is_reasoning_model(model_id)
            if should_reason and not existing_cap.get('reasoning'):
                merged_cap = {**existing_cap, 'reasoning': True}
                updated_profiles[profile_key]['capabilities'] = merged_cap
                updated_fields.append((profile_key, 'capabilities.reasoning', False, True))
                changed = True

            if authoritative_total_tokens is not None:
                if existing.get('modelTotalTokens') != authoritative_total_tokens:
                    old_val = existing.get('modelTotalTokens')
                    updated_profiles[profile_key]['modelTotalTokens'] = authoritative_total_tokens
                    updated_fields.append((profile_key, 'modelTotalTokens', old_val, authoritative_total_tokens))
                    changed = True
                # Always carry the source annotation so the // comment survives
                # any patcher rewrite, even when the value itself hasn't changed.
                updated_profiles[profile_key]['_src_modelTotalTokens'] = total_tokens_src

            # 'default' means no source produced a usable value (none had one, or the
            # only candidates carried the swap signature). That is a fallback for new
            # profiles, not evidence about this model — never let it overwrite a value
            # already in the catalogue.
            _output_is_fallback = output_tokens_src == 'default' and existing.get('modelOutputTokens') is not None
            if api_output_tokens > 0 and not _output_is_fallback:
                if existing.get('modelOutputTokens') != api_output_tokens:
                    old_val = existing.get('modelOutputTokens')
                    updated_profiles[profile_key]['modelOutputTokens'] = api_output_tokens
                    updated_fields.append((profile_key, 'modelOutputTokens', old_val, api_output_tokens))
                    changed = True
                # Always carry the source annotation so the // comment survives
                # any patcher rewrite, even when the value itself hasn't changed.
                updated_profiles[profile_key]['_src_modelOutputTokens'] = output_tokens_src

            # Deprecate if OpenRouter signals expiration — only when the api_entry
            # itself came from OpenRouter (openrouter-as-source mode).  When the
            # live provider API is the source, _or_exp is a supplemental token
            # lookup and must NOT drive deprecation: the model just passed the
            # provider's own API check, so it is clearly still available.
            # The expiration is also only OpenRouter's to act on: it owns the profiles
            # it discovered, and an expiry it publishes says nothing about a model the
            # native provider still serves. Without this an OpenRouter entry could
            # deprecate a 'provider' profile that works.
            _exp = api_entry.get('expiration_date') if _api_entry_source == 'openrouter' else None
            if _exp and not _source_is_authoritative(_model_source, existing.get('modelSource', 'manual')):
                _exp = None
            if _exp and not existing.get('deprecated'):
                updated_profiles[profile_key]['deprecated'] = True
                # Mark it as the sync's own so a later run may lift it.
                updated_profiles[profile_key]['deprecatedBy'] = _model_source
                if not existing.get('migration'):
                    updated_profiles[profile_key]['migration'] = (
                        f'Model deprecated by OpenRouter (expiration date: {_exp}). Please select a current model.'
                    )
                deprecated.append(profile_key)
                changed = True
            elif not _exp:
                # Un-deprecate only what this sync marked, and only when the current
                # source is authoritative for the profile. A profile deprecated by hand
                # carries no 'deprecatedBy', and is left alone: a human acted on
                # something the listing does not show — a retired model that the API
                # still lists, say — so its reappearance here is not evidence to the
                # contrary, and reverting would silently undo the correction.
                # Any authoritative source may lift a mark the sync applied, not only
                # the one that applied it: the expiration branch below can stamp a
                # 'provider' profile, and requiring a match would strand it deprecated
                # forever with no source able to clear it.
                deprecated_by = existing.get('deprecatedBy')
                if (
                    existing.get('deprecated')
                    and deprecated_by in SOURCE_KEYS
                    and _source_is_authoritative(_model_source, existing.get('modelSource', 'manual'))
                ):
                    updated_profiles[profile_key].pop('deprecated', None)
                    updated_profiles[profile_key].pop('deprecatedBy', None)
                    updated_profiles[profile_key].pop('deprecatedSince', None)
                    updated_profiles[profile_key].pop('migration', None)
                    updated_fields.append((profile_key, 'deprecated', True, None))
                    changed = True
                elif existing.get('deprecated'):
                    # Listed again but the mark stands (hand-applied, or no authority).
                    # Surfaced so a human can decide, rather than vanishing into unchanged.
                    reappeared_deprecated.append(profile_key)

            # Upgrade modelSource to "provider" when confirmed by the live provider API.
            # Only upgrade — never downgrade a "provider" profile to "openrouter"/"litellm".
            if _api_entry_source == 'provider API' and existing.get('modelSource') != 'provider':
                old_src = existing.get('modelSource')
                updated_profiles[profile_key]['modelSource'] = 'provider'
                updated_fields.append((profile_key, 'modelSource', old_src, 'provider'))
                changed = True

            if not changed:
                unchanged.append(profile_key)

        covered_keys.add(profile_key)

    _protected = protected_profile_keys or set()

    # --- Pass 2: deprecate models no longer in API ---
    for model_id, profile_key in model_to_key.items():
        if profile_key in _protected:
            unchanged.append(profile_key)
            continue
        # If this profile was covered in Pass 1 via key-collision (API alias maps to
        # the same profile key even though model IDs differ), skip deprecation.
        if profile_key in covered_keys:
            continue
        # Check both the raw profile model_id and the normalised form.
        # When api_lookup uses native IDs (e.g. "models/gemini-2.5-pro" via the
        # provider API or after litellm_to_native_model_id conversion), the raw
        # match succeeds.  When api_lookup uses bare IDs (e.g. "gemini-2.5-pro"
        # from a fallback source that doesn't add prefixes), the normalised form
        # matches instead.  Both variants must be absent before marking deprecated.
        lookup_id = _norm(model_id) if _norm is not None else model_id
        if lookup_id not in api_lookup and model_id not in api_lookup:
            profile = updated_profiles.get(profile_key, {})
            model_source = profile.get('modelSource', 'manual')

            # Each profile is owned by the source that discovered it.
            # Only deprecate when the current source has authority over this profile.
            if not _source_is_authoritative(deprecation_source_key, model_source):
                unchanged.append(profile_key)
                continue

            if not profile.get('deprecated'):
                updated_profiles[profile_key]['deprecated'] = True
                # Mark it as the sync's own, so a later run may lift it. A profile
                # deprecated by hand has no such field and is never lifted.
                updated_profiles[profile_key]['deprecatedBy'] = deprecation_source_key
                # Only set migration if not already present (don't overwrite manual msgs).
                if not profile.get('migration'):
                    updated_profiles[profile_key]['migration'] = (
                        f'Model no longer listed in {deprecation_source}. Please select a current model.'
                    )
                deprecated.append(profile_key)
            else:
                unchanged.append(profile_key)

    # --- Retired models ---
    # A direct call answered "this model is gone". That is a stronger signal than
    # absence from a listing — which is why it bypasses _source_is_authoritative:
    # a profile discovered through OpenRouter is still unusable once the provider
    # it routes to has retired the model, and OpenRouter will happily keep listing
    # it. Stamped CALL_VERIFIED, outside SOURCE_KEYS, so no listing lifts it; only
    # a human does.
    for profile_key, profile in updated_profiles.items():
        if not isinstance(profile, dict):
            continue
        reason = (retired_models or {}).get(profile.get('model', ''))
        if not reason or profile.get('deprecated'):
            continue
        updated_profiles[profile_key]['deprecated'] = True
        updated_profiles[profile_key]['deprecatedBy'] = CALL_VERIFIED
        if not profile.get('migration'):
            updated_profiles[profile_key]['migration'] = _migration_from_provider(reason, deprecation_source)
        if profile_key not in deprecated:
            deprecated.append(profile_key)
        if profile_key in unchanged:
            unchanged.remove(profile_key)
        if profile_key in reappeared_deprecated:
            reappeared_deprecated.remove(profile_key)

    # --- Pass 3: backfill missing fields ---
    # Profiles that were not processed in Pass 1 (e.g. model not listed by the
    # current source) are left untouched.  Fill in any fields that every
    # non-placeholder profile should consistently carry.
    for key, profile in updated_profiles.items():
        if not isinstance(profile, dict):
            continue
        if not profile.get('model'):  # skip custom / placeholder profiles
            continue
        # Profiles without a modelSource were added before this field existed — treat as manual.
        # This applies to deprecated profiles too (they still need provenance).
        if 'modelSource' not in profile:
            updated_profiles[key]['modelSource'] = 'manual'
            updated_fields.append((key, 'modelSource', None, 'manual'))
        # modelOutputTokens backfill only for active profiles.
        if not profile.get('deprecated') and 'modelOutputTokens' not in profile:
            updated_profiles[key]['modelOutputTokens'] = int(default_output_tokens)
            updated_profiles[key]['_src_modelOutputTokens'] = 'default'
            updated_fields.append((key, 'modelOutputTokens', None, int(default_output_tokens)))

    # --- Pass 4: ensure every token value carries a source annotation ---
    # If Pass 1 didn't establish provenance for a token field (e.g. because the
    # profile's model wasn't in the current source's response), label it 'manual'.
    # This guarantees the patcher emits a // source comment on every token line,
    # making the file self-documenting.
    for key, profile in updated_profiles.items():
        if not isinstance(profile, dict):
            continue
        if not profile.get('model'):
            continue
        if 'modelTotalTokens' in profile and '_src_modelTotalTokens' not in profile:
            profile['_src_modelTotalTokens'] = 'manual'
        if 'modelOutputTokens' in profile and '_src_modelOutputTokens' not in profile:
            profile['_src_modelOutputTokens'] = 'manual'

    return updated_profiles, MergeResult(
        added=added,
        updated=updated_fields,
        deprecated=deprecated,
        unchanged=unchanged,
        estimated_tokens=estimated_tokens,
        reappeared_deprecated=reappeared_deprecated,
    )
