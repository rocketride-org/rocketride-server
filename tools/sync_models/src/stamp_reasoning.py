"""Stamp the ``reasoning`` constant on model branches of services files outside the sync registry.

For providers without an API handler (Ollama local) the weekly `sync_models.py`
cron skips them. This script applies the same OpenRouter + family-fallback
heuristic used by the merger to keep them in sync: a branch of the node's
``model`` selector whose model reasons gets ``{"name": "reasoning", "type":
"constant", "default": true}``, which the chat path reads as the call's
reasoning flag. It writes through ``patcher.patch`` like every other write,
so nothing outside the selector changes and no branch loses a mark. Like the
sync, it adds no constant kind a node carries nowhere: a node none of whose
branches pins ``reasoning`` (llm_ollama today) is left as it is.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from core.merger import _is_reasoning_model, _load_openrouter_cache  # noqa: E402
from core.patcher import patch, read_selector  # noqa: E402

_PATHS = [
    'nodes/src/nodes/llm_ollama/services.json',
]


def main() -> int:
    """
    Stamp ``reasoning`` on every reasoning model's branch in the files listed in ``_PATHS``.

    Returns:
        Exit code (always 0)
    """
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    _load_openrouter_cache()
    for path in _PATHS:
        selector = read_selector(path)
        if 'reasoning' not in selector.constants:
            print(f'  {path}: no branch pins a reasoning constant; skipped')
            continue
        profiles = selector.profiles()
        changed = False
        for model_id, profile in profiles.items():
            capabilities = profile.get('capabilities') or {}
            if _is_reasoning_model(model_id) and not capabilities.get('reasoning'):
                profile['capabilities'] = {**capabilities, 'reasoning': True}
                changed = True
                print(f'  {path}: {model_id} → reasoning=true')
        if changed:
            patch(path, profiles)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
