# Copyright 2026 Aparavi Software AG. MIT License.
"""The error shapes every MCP tool call returns.

A failed call the model can act on is ``{ok: false, error_type, message, hint}``, plus
``schema`` for bad arguments. ``ToolError`` carries that shape from wherever the failure is
found. ``normalize_error`` classifies any other exception: a lost connection or failed
authentication (``HARD_EXC_NAMES``) raises ``HardError``, which the dispatcher sends as a
protocol error, and everything else becomes the envelope with a hint.

The RocketRide client's exception surface is inconsistent: some failures collapse to a bare
``RuntimeError``, others carry typed classes with an attached ``dap_result`` body, so the
classification goes by type name rather than class identity.

A refusal's machine-readable ``code`` rides in the envelope, and a start refused for want of
connections (``TASK_AUTH_REQUIRED``) carries its ``missing`` list, so a model can act on each node.

Every message built here passes ``redact.clean_text``, so an error never hands the model a
credential, connection string or key that the engine or a provider echoed.
"""

from typing import Any, Dict, Iterable, Optional

from pydantic import ValidationError

from .ratelimit import plural
from .redact import clean_strings, clean_text

HARD_EXC_NAMES = ('ConnectionError', 'AuthenticationException', 'TimeoutError')

_HINT_FIX_CALL = 'Change the call as the message says, then try again.'
_HINT_ENGINE = (
    'The engine refused the call. Check the names and ids it uses, and that your account may do this. '
    "search shows the function's arguments."
)


class HardError(Exception):
    """A non-self-correctable failure (connection or authentication lost, a timeout).

    The dispatcher surfaces it as an MCP protocol error rather than an in-band result.
    """

    def __init__(self, message: str, error_type: str = 'hard'):
        message = clean_text(message)
        super().__init__(message)
        self.message = message
        self.error_type = error_type


class ToolError(Exception):
    """A failed call the model can correct, with what to do next."""

    def __init__(self, error_type: str, message: str, hint: str, **extra: Any) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.hint = hint
        self.extra = extra

    def envelope(self) -> Dict[str, Any]:
        """The wire shape: ``{ok: false, error_type, message, hint, **extra}``."""
        return {
            'ok': False,
            'error_type': self.error_type,
            'message': clean_text(self.message),
            'hint': self.hint,
            **self.extra,
        }


def unknown_tool(name: str, tools: Iterable[str]) -> ToolError:
    """A tool name this server does not list, such as one of the tools it had before."""
    names = list(tools)
    return ToolError(
        'UnknownTool',
        f'There is no tool named {name}. This server has {len(names)} tools: {", ".join(names)}.',
        'Call search to find the RocketRide function you need. Each result says which execute tool runs it '
        'and with what arguments.',
    )


def unknown_function(name: str) -> ToolError:
    """A function name that is not in the function table."""
    return ToolError(
        'UnknownFunction',
        f'There is no RocketRide function named {name}.',
        'Call search with a few words about what you want to do to find the right name.',
    )


def wrong_tool(name: str, right: str) -> ToolError:
    """A function called through an execute tool that is not the one for its kind."""
    return ToolError(
        'WrongTool',
        f'{name} runs only through {right}.',
        f'Call {right} with the same kind, name and args.',
        tool=right,
    )


def rate_limited(wait: int, limit: int) -> ToolError:
    """A call refused because the account reached its tool calls a minute (``ratelimit.py``)."""
    seconds = plural(wait, 'second')
    return ToolError(
        'RateLimited',
        f'This account reached its limit of {plural(limit, "tool call")} a minute to RocketRide, '
        f'so this call did not run. Try again in {seconds}.',
        f'Make no RocketRide tool calls for at least {seconds}. Every RocketRide tool counts toward this '
        'limit, and a call sent sooner is refused too. If you cannot wait, stop calling RocketRide this turn '
        f'and tell the user it can be called again in {seconds}.',
        retry_after=wait,
    )


def declined(name: str) -> ToolError:
    """The user said no when asked whether to run the call."""
    return ToolError(
        'Declined',
        f'The user declined to run {name}. Nothing was changed.',
        'Do not call it again unless the user asks you to.',
    )


def invalid_arguments(exc: ValidationError, schema: Dict[str, Any], where: str) -> ToolError:
    """Arguments that do not match a schema: each path and rule, never the value, plus the schema."""
    rules = [
        f'{".".join(str(part) for part in (where, *error["loc"]) if part != "")}: {error["msg"]}'
        for error in exc.errors(include_url=False, include_input=False, include_context=False)
    ]
    return ToolError(
        'InvalidArguments',
        'The arguments do not match the schema: ' + '; '.join(rules) + '.',
        'Fix the arguments to match the schema below, then call again.',
        schema=schema,
    )


def _extract_dap_failure(exc: Exception) -> Optional[str]:
    """Pull the failure message out of an attached DAP result, if any."""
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

#: What the model does about a start refused for want of connections.
AUTH_REQUIRED_HINT = (
    'Each entry of missing names a node and why it has no connection (reason). Write "connection": "<name>" '
    "in that node's config, naming a connection of its type the user has (describe_component gives the "
    'standard name, credentials.list their connections), or ask the user to add, enable or widen it in '
    'Settings > Agent Connections. For consent_needed or admin_consent_needed, only the user or an admin can '
    'allow the connection, in RocketRide: tell them, and do not try to answer for them.'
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


def normalize_error(exc: Exception) -> Dict[str, Any]:
    """Classify ``exc`` into a hard failure (raised as ``HardError``) or the error envelope.

    Hard failures (a lost connection, failed authentication, a timeout) raise ``HardError``.
    Everything else returns ``{ok: False, error_type, message, hint}``. A refusal whose DAP result
    carries a ``code`` adds it; one with :data:`AUTH_REQUIRED` adds ``missing`` too, one entry per
    node, cleaned like the message, and its own hint.
    """
    error_type = type(exc).__name__
    if isinstance(exc, (ConnectionError, TimeoutError)) or error_type in HARD_EXC_NAMES:
        raise HardError(str(exc), error_type=error_type)
    result = {
        'ok': False,
        'error_type': error_type,
        'message': clean_text(_extract_dap_failure(exc) or str(exc)),
        'hint': _HINT_FIX_CALL if isinstance(exc, ValueError) else _HINT_ENGINE,
    }
    dap_result: Any = getattr(exc, 'dap_result', None)
    code = dap_result.get('code') if isinstance(dap_result, dict) else None
    if isinstance(code, str) and code:
        result['code'] = code
        if code == AUTH_REQUIRED:
            result['missing'] = clean_strings(_missing_entries(dap_result.get('missing')))
            result['hint'] = AUTH_REQUIRED_HINT
    return result
