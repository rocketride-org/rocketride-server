# Copyright 2026 Aparavi Software AG. MIT License.
"""Error normalization for MCP tool handlers.

The RocketRide client's exception surface is inconsistent: some failures
collapse to a bare ``RuntimeError``, others carry typed classes
(``ConnectionError``, ``AuthenticationException``, ``TimeoutError``, ...)
with an attached ``dap_result`` body. ``normalize_error`` classifies by
type-name (not class identity, since most failures collapse to
``RuntimeError``) into either a hard failure (raised as ``HardError``,
surfaced to the agent as an MCP tool error) or a structured, self-correctable
result dict.
"""

from typing import Any, Optional

from ai.common.close_body import object_failed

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


def _pipeline_failure(result: Any) -> dict:
    """The envelope fields that turn a tool's result into a failure when its pipeline failed the object.

    The engine answers a close normally for an object the pipeline failed and
    puts the completion error on the body (``ai.common.close_body``), so a
    tool that returns a ``send()`` result reads it here: ``{}`` for an object
    that did not fail, else ``ok: False`` with ``error_type: 'PipelineFailed'``
    and the error's message, to merge over the tool's own result (which keeps
    the close body, so its ``error`` details and ``traceId`` still reach the
    caller).
    """
    if not object_failed(result):
        return {}
    error = result['error']
    message = error.get('message') if isinstance(error, dict) else error
    return {
        'ok': False,
        'error_type': 'PipelineFailed',
        'message': str(message or 'the pipeline failed the object'),
        'hint': 'the pipeline ran and failed this input: result.error names the cause, and '
        'log_traces (when the run was traced) shows the node that raised it',
    }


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


def normalize_error(exc: Exception, *, hint: Optional[str] = None) -> dict:
    """Classify ``exc`` into a hard failure or a structured result dict.

    Hard failures (type name in ``HARD_EXC_NAMES``) raise ``HardError`` so
    the MCP dispatch layer surfaces them as a tool error. Everything else
    returns ``{ok: False, error_type, message, hint}`` so the agent can
    self-correct (e.g. missing required argument -> retry with it filled in).
    """
    error_type = type(exc).__name__
    # isinstance covers builtin subclasses (ConnectionResetError,
    # ConnectionAbortedError, ...) whose type NAME isn't in the set; the name
    # check stays as the fallback for SDK classes that collapse to their own
    # names (e.g. AuthenticationException).
    if isinstance(exc, (ConnectionError, TimeoutError)) or error_type in HARD_EXC_NAMES:
        raise HardError(str(exc), error_type=error_type)
    return {
        'ok': False,
        'error_type': error_type,
        'message': _extract_dap_failure(exc) or str(exc),
        'hint': hint,
    }
