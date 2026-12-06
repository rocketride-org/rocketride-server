# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The per-model LLM token names shown as usage that is not charged (R520).

``ai.common.llm_adapter.report_llm_tokens`` books each count a request's model
calls report as ``llm.<kind>:<provider>:<model>`` (the provider is the node
that made the call). The engine's metrics (``ai.web.metrics``), the server's
task metrics and a status projection all read these names, so the rules
about them live here once, in a module with no imports of its own that
either process may load:

- the model is a per-call value (a free-text model id), so a table holds at
  most ``CONST_LLM_MODEL_NAMES_MAX`` per-model names, and a model past that
  is counted under its provider's overflow, ``llm.<kind>:<provider>:other``
  (``llm_model_name_within``);
- a holder who does not own the pipe sees the counts per provider only,
  ``llm.<kind>:<provider>``, never the model ids (``fold_llm_models``).
"""

from typing import Any, Dict

#: The most distinct per-model LLM names (``llm.<kind>:<provider>:<model>``)
#: one table holds: the engine's counters, each request tree's, and each
#: control's map of usage not charged. A new model past this is counted
#: under ``llm.<kind>:<provider>:other``, so the totals stay whole and no
#: snapshot or status grows with the models a run names
CONST_LLM_MODEL_NAMES_MAX = 64

#: The model part of the overflow name
_OTHER = 'other'


def _parts(name: str):
    """``(kind_name, provider, model)`` of a per-model LLM name (``kind_name`` is ``llm.<kind>``), or None."""
    if not isinstance(name, str) or not name.startswith('llm.'):
        return None
    parts = name.split(':', 2)
    return tuple(parts) if len(parts) == 3 else None


def llm_model_name_within(table: Dict[str, Any], name: str, limit: int = CONST_LLM_MODEL_NAMES_MAX) -> str:
    """
    The name a per-model LLM count is booked under in ``table``: its own, or its provider's overflow.

    A per-model name already in the table, or one more while the table holds
    fewer than ``limit`` per-model names (overflow names aside), is booked as
    it is; any other goes to ``llm.<kind>:<provider>:other``. Every other name
    is returned unchanged.

    Args:
        table: The names already booked.
        name: The name to book.
        limit: The most per-model names the table may hold.

    Returns:
        The name to book under.
    """
    parts = _parts(name)
    if parts is None or name in table or parts[2] == _OTHER:
        return name
    held = 0
    for key in table:
        held_parts = _parts(key)
        if held_parts is not None and held_parts[2] != _OTHER:
            held += 1
    return name if held < limit else f'{parts[0]}:{parts[1]}:{_OTHER}'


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
