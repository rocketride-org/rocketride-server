# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Whether a Hugging Face model may run the Python code shipped in its repo.

``trust_remote_code=True`` makes transformers import and execute the
``modeling_*.py`` / ``configuration_*.py`` files of the model repo, inside the
engine process. A pipeline author can type any model name on a custom
profile, so turning it on for every name lets that author run code on the
engine. Every preset model the nodes ship (MiniLM, mpnet, BERT/RoBERTa NER,
ViT, CLIP) is a native transformers architecture and needs no remote code.

The default is therefore off. An operator who relies on a model that ships
its own code lists it in ``RR_TRUST_REMOTE_CODE_MODELS`` (comma separated,
exact names, case-insensitive); ``*`` restores the old allow-everything
behaviour. A caller in engine code that passes ``trust_remote_code``
explicitly (a pinned preset loader) keeps its own choice.
"""

import os

ENV_VAR = 'RR_TRUST_REMOTE_CODE_MODELS'

_HINT = (
    'Model {name!r} ships its own Python code, which the engine does not run by default. '
    'If you trust this model, the operator can allow it by adding it to {env} '
    '(comma-separated model names) and restarting the engine.'
)


def _allowed_names() -> frozenset[str]:
    raw = os.environ.get(ENV_VAR, '')
    return frozenset(name.strip().lower() for name in raw.split(',') if name.strip())


def remote_code_allowed(model_name: object) -> bool:
    """True when the operator allowed *model_name* (or every model) to run its own code."""
    allowed = _allowed_names()
    if '*' in allowed:
        return True
    return isinstance(model_name, str) and model_name.strip().lower() in allowed


def apply_remote_code_default(model_name: object, kwargs: dict) -> None:
    """Set ``trust_remote_code`` in *kwargs* from the operator's allowlist, unless the caller set it."""
    kwargs.setdefault('trust_remote_code', remote_code_allowed(model_name))


def explain_remote_code_refusal(model_name: object, exc: BaseException) -> BaseException:
    """
    The error to raise for a failed load.

    When transformers refused because the repo needs remote code, the
    message says how an operator can allow the model; any other error is
    returned unchanged.
    """
    if 'trust_remote_code' in str(exc):
        return ValueError(_HINT.format(name=model_name, env=ENV_VAR))
    return exc
