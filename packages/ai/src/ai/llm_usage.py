# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The per-model LLM token names shown as usage that is not charged.

``ai.common.llm_adapter.report_llm_tokens`` books each count a request's model
calls report as ``llm.<kind>:<provider>:<model>`` (the provider is the node
that made the call). The engine's metrics (``ai.web.metrics``), the server's
task metrics and a status projection all read these names, so the rules
about them live here once, in a module with no imports of its own that
either process may load:

- the model is a per-call value (a free-text model id of any length), so a
  name's provider and model parts take at most ``CONST_LLM_LABEL_MAX``
  characters (``llm_usage_name``), a table holds at most
  ``CONST_LLM_MODEL_NAMES_MAX`` per-model names, and a model past either is
  counted under its provider's overflow, ``llm.<kind>:<provider>:other``
  (``llm_model_name_within``);
- a holder who does not own the pipe sees the counts per provider only,
  ``llm.<kind>:<provider>``, never the model ids (``fold_llm_models``).
"""

from typing import Any, Dict, Optional, Tuple

#: The most distinct per-model LLM names (``llm.<kind>:<provider>:<model>``)
#: one table holds: the engine's counters, each request tree's, and each
#: control's map of usage not charged. A new model past this is counted
#: under ``llm.<kind>:<provider>:other``, so the totals stay whole and no
#: snapshot or status grows with the models a run names
CONST_LLM_MODEL_NAMES_MAX = 64

#: The most characters the provider or the model part of a name may take. The
#: model is a per-call value with no length limit of its own
#: (``validate_model_name`` checks its characters only); a longer one is
#: counted under its provider's overflow, ``other``, so 64 names stay small.
#: 112 keeps the longest whole name, ``llm.cache_write:<112>:<112>`` (241
#: characters), inside the engine's 256 (``ai.web.metrics``'s
#: ``CONST_NAME_MAX``), so the engine never refuses one as too long
CONST_LLM_LABEL_MAX = 112

#: The model part of the overflow name
_OTHER = 'other'

#: The four standard LLM token kinds; any other kind folds into ``llm.other``
#: so distinct arbitrary ``llm.<kind>:other:other`` names cannot grow unbounded.
_KNOWN_KINDS = frozenset({'llm.input', 'llm.output', 'llm.cache_read', 'llm.cache_write'})


def _label(value: Any) -> str:
    """A provider or model as it rides a name: the text, ``unknown`` for none, ``other`` past ``CONST_LLM_LABEL_MAX``."""
    text = str(value or '').strip()
    if not text:
        return 'unknown'
    return text if len(text) <= CONST_LLM_LABEL_MAX else _OTHER


def llm_usage_name(kind_name: str, provider: Any, model: Any) -> str:
    """
    The per-model LLM name a count is booked under: ``<kind_name>:<provider>:<model>``.

    Args:
        kind_name: ``llm.input``, ``llm.output``, ``llm.cache_read`` or ``llm.cache_write``.
        provider: The node that made the call (``unknown`` for none).
        model: The model id the call named (``unknown`` for none); one longer
            than ``CONST_LLM_LABEL_MAX`` is ``other``.

    Returns:
        The name.
    """
    return f'{kind_name}:{_label(provider)}:{_label(model)}'


def _parts(name: str):
    """``(kind_name, provider, model)`` of a per-model LLM name (``kind_name`` is ``llm.<kind>``), or None."""
    if not isinstance(name, str) or not name.startswith('llm.'):
        return None
    parts = name.split(':', 2)
    return tuple(parts) if len(parts) == 3 else None


def is_llm_usage_name(name: str) -> bool:
    """Whether ``name`` is a 3-part per-model LLM name (``llm.<kind>:<provider>:<model>``)."""
    return _parts(name) is not None


def is_llm_model_name(name: str) -> bool:
    """Whether ``name`` is a per-model LLM name (3-part ``llm.<kind>:<provider>:<model>`` excluding ``:other``)."""
    parts = _parts(name)
    return parts is not None and parts[2] != _OTHER


def is_llm_overflow_name(name: str) -> bool:
    """Whether ``name`` is a per-provider overflow name (``llm.<kind>:<provider>:other`` excluding ``:other:other``)."""
    parts = _parts(name)
    return parts is not None and parts[2] == _OTHER and parts[1] != _OTHER


def count_llm_model_names(table: Dict[str, Any], limit: Optional[int] = None) -> int:
    """Count distinct non-overflow per-model LLM names in ``table``, stopping early at ``limit`` if given."""
    if limit is not None and limit <= 0:
        return 0
    held = 0
    for key in table:
        if is_llm_model_name(key):
            held += 1
            if limit is not None and held >= limit:
                return held
    return held


def count_llm_overflow_names(table: Dict[str, Any], limit: Optional[int] = None) -> int:
    """Count distinct per-provider ``:other`` overflow names in ``table``, stopping early at ``limit`` if given."""
    if limit is not None and limit <= 0:
        return 0
    held = 0
    for key in table:
        if is_llm_overflow_name(key):
            held += 1
            if limit is not None and held >= limit:
                return held
    return held


def count_llm_names(table: Dict[str, Any]) -> Tuple[int, int]:
    """Return ``(model_count, overflow_count)`` for ``table`` in a single pass."""
    models = 0
    overflows = 0
    for key in table:
        parts = _parts(key)
        if parts is None:
            continue
        if parts[2] != _OTHER:
            models += 1
        elif parts[1] != _OTHER:
            overflows += 1
    return models, overflows


def llm_model_name_within(
    table: Dict[str, Any],
    name: str,
    limit: int = CONST_LLM_MODEL_NAMES_MAX,
    *,
    held: Optional[int] = None,
    overflow_held: Optional[int] = None,
) -> str:
    """
    The name a per-model LLM count is booked under in ``table``: its own, its provider's overflow, or global overflow.

    A per-model name already in the table, or one more while the table holds
    fewer than ``limit`` per-model names (overflow names aside), is booked as
    it is; any other goes to ``llm.<kind>:<provider>:other`` while fewer than
    ``max(1, limit // 2)`` (or ``0`` when ``limit <= 0``) per-provider overflow
    names are held, and past that to ``llm.<kind>:other:other``. Unknown
    ``llm.<kind>`` prefixes fold to ``llm.other``, and provider and model
    segments longer than ``CONST_LLM_LABEL_MAX`` (including on ``:other``
    names) are bounded first. Every non-3-part name is returned unchanged.

    Args:
        table: The names already booked.
        name: The name to book.
        limit: The most per-model names the table may hold.
        held: Optional pre-computed count of non-overflow per-model names
            already in ``table`` so callers booking batches avoid rescanning.
        overflow_held: Optional pre-computed count of per-provider ``:other``
            overflow names already in ``table``.

    Returns:
        The name to book under.
    """
    parts = _parts(name)
    if parts is None:
        return name
    kind, provider, model = parts
    # Restrict kind to the known set (folding unknown/oversized kinds to llm.other)
    # and bound provider/model labels so global :other:other keys are <= 5 and <= 241 chars.
    if kind not in _KNOWN_KINDS:
        kind = f'llm.{_OTHER}'
    if len(provider) > CONST_LLM_LABEL_MAX:
        provider = _OTHER
    if len(model) > CONST_LLM_LABEL_MAX:
        model = _OTHER

    if model != _OTHER:
        candidate = name if (kind == parts[0] and provider == parts[1]) else f'{kind}:{provider}:{model}'
        if candidate in table:
            return candidate
        if held is None:
            held = count_llm_model_names(table, limit)
        if held < limit:
            return candidate
        model = _OTHER

    if provider == _OTHER:
        return f'{kind}:{_OTHER}:{_OTHER}'
    overflow_candidate = f'{kind}:{provider}:{_OTHER}'
    if overflow_candidate in table:
        return overflow_candidate
    overflow_limit = max(1, limit // 2) if limit > 0 else 0
    if overflow_held is None:
        overflow_held = count_llm_overflow_names(table, overflow_limit)
    return overflow_candidate if overflow_held < overflow_limit else f'{kind}:{_OTHER}:{_OTHER}'


def fold_llm_models(counts: Dict[str, int]) -> Dict[str, int]:
    """
    The same counts per provider, the model ids folded away: ``llm.<kind>:<provider>``, summed.

    What a holder who does not own the pipe sees: a model id can name the
    owner's own fine-tune, account or deployment. A name that is not a
    per-model LLM name is left out.

    Args:
        counts: Counts by per-model name.

    Returns:
        Counts by ``llm.<kind>:<provider>``.
    """
    folded: Dict[str, int] = {}
    for name, count in counts.items():
        parts = _parts(name)
        if parts is None:
            continue
        key = f'{parts[0]}:{parts[1]}'
        folded[key] = folded.get(key, 0) + int(count)
    return folded
