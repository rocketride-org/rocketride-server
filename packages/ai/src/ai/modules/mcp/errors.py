# Copyright 2026 Aparavi Software AG. MIT License.
"""Error normalization for MCP tool handlers.

The RocketRide client's exception surface is inconsistent: some failures
collapse to a bare ``RuntimeError``, others carry typed classes
(``ConnectionError``, ``AuthenticationException``, ``TimeoutError``, ...)
with an attached ``dap_result`` body. ``normalize_error`` classifies by
type-name (not class identity, since most failures collapse to
``RuntimeError``) into either a hard failure (raised as ``HardError``,
surfaced to the agent as an MCP tool error) or a structured, self-correctable
result dict. A refusal's machine-readable ``code`` rides in that dict, and a
start refused for want of connections (``TASK_AUTH_REQUIRED``) carries its
``missing`` list, so a coding agent can act on each node.
"""

from typing import Any, Optional

HARD_EXC_NAMES = ('ConnectionError', 'AuthenticationException', 'TimeoutError')


class HardError(Exception):
    """A non-self-correctable failure (connection/auth lost, timeout).

    Raised by ``normalize_error`` for exceptions whose type name is in
    ``HARD_EXC_NAMES``; callers let this propagate so the MCP dispatch layer
    surfaces it as an MCP tool error rather than an in-band ``{ok: False}``
    result.
    """

    def __init__(self, message: str, error_type: str = 'hard'):
        super().__init__(message)
        self.message = message
        self.error_type = error_type


def _bad(message: str, hint: str) -> dict:
    """Build a structured bad-request result for a tool handler."""
    return {
        'ok': False,
        'error_type': 'BadRequest',
        'message': message,
        'hint': hint,
    }


def _timeout(message: str, hint: str) -> dict:
    """Build a structured, self-correctable timeout result for a tool handler.

    Every blocking seam call in this module is wrapped in
    ``asyncio.wait_for(..., timeout=...)`` since neither the SDK's `use()`/
    `send()` nor the `rrext_log` calls have a wall-clock timeout of their
    own. A bare ``asyncio.TimeoutError`` is caught locally rather than left
    to propagate to ``normalize_error``: that function treats the
    `TimeoutError` type name as a hard, non-self-correctable failure
    (``HARD_EXC_NAMES``) and raises ``HardError``, which surfaces as an MCP
    tool error -- appropriate for a lost connection, but not for "this one
    call happened to run long." Deliberately uses ``error_type: 'Timeout'``
    (not ``'TimeoutError'``) so it never collides with ``HARD_EXC_NAMES``.
    """
    return {'ok': False, 'error_type': 'Timeout', 'message': message, 'hint': hint}


def _extract_dap_failure(exc: Exception) -> Optional[str]:
    """Pull the failure message out of an attached DAP result, if any.

    Returns ``None`` when the exception has no ``dap_result`` attribute, or
    when the attached ``dap_result`` does not report ``success is False``.
    """
    dap_result: Any = getattr(exc, 'dap_result', None)
    if not isinstance(dap_result, dict):
        return None
    if dap_result.get('success') is False:
        return dap_result.get('message')
    return None


#: The code of a start refused for want of connections; its ``missing`` names each node and why.
AUTH_REQUIRED = 'TASK_AUTH_REQUIRED'

#: What one ``missing`` entry may carry: the node, its connection's type and label, the name it gives, the
#: reason code, the level a connection was found at, its id, what it does not allow, and the sentence.
MISSING_KEYS = ('node', 'type', 'label', 'name', 'reason', 'level', 'credentialId', 'scopes', 'text')

#: What a coding agent does about a start refused for want of connections.
AUTH_REQUIRED_HINT = (
    'Each entry of missing names a node and why it has no connection (reason). Write "connection": "<name>" '
    "in that node's config, naming a connection of its type the user has (list_integrations gives the "
    'standard name), or ask the user to add, enable or widen it in Settings > Agent Connections.'
)


def _plain(value: Any) -> bool:
    """Whether a scoped value is plain: text, a number, true or false, none, or a list of texts and numbers."""
    if value is None or isinstance(value, (str, int, float)):
        return True
    return isinstance(value, list) and all(isinstance(item, (str, int, float)) for item in value)


def _scope_entries(value: Any) -> Optional[list]:
    """What a ``not_allowed`` entry does not allow, each as ``{field, value}`` alone; None when it is no list.

    An item that is not an object, names no setting, or holds a value that is
    not plain (:func:`_plain`) is left out.

    Args:
        value: The entry's ``scopes``: ``[{field, value}]``.

    Returns:
        The items kept, or None.
    """
    if not isinstance(value, list):
        return None
    return [
        {'field': item['field'], 'value': item.get('value')}
        for item in value
        if isinstance(item, dict) and isinstance(item.get('field'), str) and _plain(item.get('value'))
    ]


def _missing_entries(value: Any) -> list:
    """The ``missing`` entries of a refusal, each with only the members :data:`MISSING_KEYS` names.

    A member that is not text is left out, but ``scopes``, which keeps each
    setting and its plain value (:func:`_scope_entries`); so is an entry that
    is not an object. Nothing but names, plain words and a node's own setting
    values reaches a reply that goes to a third-party model.
    """
    if not isinstance(value, list):
        return []
    entries = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        entry = {}
        for key in MISSING_KEYS:
            member = raw.get(key)
            if key == 'scopes':
                scopes = _scope_entries(member)
                if scopes is not None:
                    entry[key] = scopes
            elif isinstance(member, str):
                entry[key] = member
        entries.append(entry)
    return entries


def normalize_error(exc: Exception, *, hint: Optional[str] = None) -> dict:
    """Classify ``exc`` into a hard failure or a structured result dict.

    Hard failures (type name in ``HARD_EXC_NAMES``) raise ``HardError`` so
    the MCP dispatch layer surfaces them as a tool error. Everything else
    returns ``{ok: False, error_type, message, hint}`` so the agent can
    self-correct (e.g. missing required argument -> retry with it filled in).
    A refusal whose DAP result carries a ``code`` adds it; one with
    :data:`AUTH_REQUIRED` adds ``missing`` too, one entry per node, and a hint
    when the caller gave none.
    """
    error_type = type(exc).__name__
    # isinstance covers builtin subclasses (ConnectionResetError,
    # ConnectionAbortedError, ...) whose type NAME isn't in the set; the name
    # check stays as the fallback for SDK classes that collapse to their own
    # names (e.g. AuthenticationException).
    if isinstance(exc, (ConnectionError, TimeoutError)) or error_type in HARD_EXC_NAMES:
        raise HardError(str(exc), error_type=error_type)
    result = {
        'ok': False,
        'error_type': error_type,
        'message': _extract_dap_failure(exc) or str(exc),
        'hint': hint,
    }
    dap_result: Any = getattr(exc, 'dap_result', None)
    code = dap_result.get('code') if isinstance(dap_result, dict) else None
    if isinstance(code, str) and code:
        result['code'] = code
        if code == AUTH_REQUIRED:
            result['missing'] = _missing_entries(dap_result.get('missing'))
            result['hint'] = hint or AUTH_REQUIRED_HINT
    return result
