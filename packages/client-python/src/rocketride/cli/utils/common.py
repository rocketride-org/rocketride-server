# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Shared CLI plumbing: client lifecycle, error shaping, and prompts.

Every command runs through :func:`run_cli_command`, which owns the
Output lifecycle (JSON flush), converts raised errors into the uniform
failure shape, disconnects any live clients, and returns the command's
exit code — so individual commands contain only their own logic.

This module is the behavioral twin of the TypeScript CLI's
``src/cli/common.ts`` — changes here must be mirrored there.
"""

import argparse
import getpass
import re
import ssl
import sys
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from .output import Output


# Option grammar, identical in both CLIs
_COUNT = re.compile(r'[0-9]+')

# Number.MAX_SAFE_INTEGER: the largest count the TypeScript CLI holds exactly
_MAX_EXACT_COUNT = 2**53 - 1


def parse_count(text: Optional[str]) -> Optional[int]:
    """
    Parse a non-negative integer exactly as typed, or None when it is not an exact one.

    Python counts as high as you like, but past 2^53 a JavaScript number no
    longer holds the digits it was given; the same range is refused here so
    both CLIs answer a given count alike.
    """
    if text is None or not _COUNT.fullmatch(text):
        return None
    value = int(text)
    return value if value <= _MAX_EXACT_COUNT else None


def positive_count(text: str) -> int:
    """An argparse ``type`` for a count option such as ``--threads``: :func:`parse_count`, and at least 1."""
    value = parse_count(text)
    if value is None or value < 1:
        raise argparse.ArgumentTypeError('not a positive whole number')
    return value


# Clients opened by the running command, disconnected on exit/signal
_active_clients: List[Any] = []


async def connect_client(uri: str, apikey: str = '', on_event: Optional[Callable] = None):
    """
    Create and connect a RocketRideClient, tracked for cleanup.

    Args:
        uri: Server URI to connect to.
        apikey: Credential for authentication (may be empty for OSS).
        on_event: Optional DAP event handler (e.g. upload progress lines).

    Returns:
        The connected client.
    """
    from rocketride import RocketRideClient

    client = RocketRideClient(uri, auth=apikey or '', on_event=on_event)
    _active_clients.append(client)
    await client.connect()
    return client


async def disconnect_all() -> None:
    """
    Disconnect every client the command opened. Safe to call repeatedly.
    """
    clients = list(_active_clients)
    _active_clients.clear()
    for client in clients:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass


def _scheme_end(uri: Optional[str]) -> int:
    """
    Where the address after its ``scheme://`` starts: 0 for an address without one.

    Only a scheme's own characters may come before the ``://``, so a ``://``
    in the password of an address without a scheme is not taken for one.
    """
    match = re.match(r'[A-Za-z][A-Za-z0-9+.-]*://', uri or '')
    return match.end() if match else 0


def display_uri(uri: Optional[str]) -> str:
    """
    A server address safe to print: its userinfo (``user:password@``) is dropped.

    Everything up to the last ``@`` after the scheme goes (only a scheme that
    opens the address counts), so a password holding ``/``, ``?``, ``#`` or a
    space goes with it.

    Args:
        uri: The address as given, possibly empty.

    Returns:
        The address without its userinfo ('' for none).
    """
    if not uri:
        return ''
    prefix = uri[: _scheme_end(uri)]
    rest = uri[len(prefix) :]
    at = rest.rfind('@')
    return prefix + rest[at + 1 :] if at >= 0 else uri


def hint_for(err: Exception, uri: Optional[str] = None) -> str:
    """
    Derive the user-facing hint for a raised error.

    An exception that carries its own single-line ``hint`` (the SDK attaches one) wins.
    Auth rejections name the fix (``rocketride login``); connection
    failures point at the server address; everything else gets no hint.

    Args:
        err: The raised exception.
        uri: The server the command was talking to.

    Returns:
        A hint sentence, possibly empty.
    """
    uri = display_uri(uri)
    own_hint = getattr(err, 'hint', None)
    if isinstance(own_hint, str) and own_hint.strip() and '\n' not in own_hint.strip():
        return own_hint.strip()
    message = str(err)
    if re.search(
        r'invalid api key|not authenticated|unauthorized|authentication failed|account is waitlisted',
        message,
        re.IGNORECASE,
    ):
        return f"credentials for {uri or 'the server'} were rejected — run 'rocketride login' to re-authenticate"
    # The SDK re-raises a failed connect as ConnectionError(str(e)) inside its except block, so the OS
    # error underneath is its __context__: a refused or unreachable address, asyncio's "Multiple
    # exceptions" for a host with several addresses (localhost), or a failed name lookup. A TLS error
    # is an OSError too, but it does not mean the server is down.
    cause = err.__cause__ or err.__context__
    socket_failed = (
        isinstance(err, ConnectionError) and isinstance(cause, OSError) and not isinstance(cause, ssl.SSLError)
    )
    if socket_failed or re.search(
        r'refused|unreachable|timed? ?out|cannot reach|connection (failed|refused|closed)|getaddrinfo',
        message,
        re.IGNORECASE,
    ):
        return f'is the server at {uri or "the configured URI"} running?'
    return ''


def missing_lines(err: Exception) -> List[str]:
    """
    The lines that say which node of a refused run needs which connection.

    One per ``missing`` entry of a ``TASK_AUTH_REQUIRED`` refusal: its node
    and its sentence (``  db_1: Sales DB (yours) is disabled``).

    Args:
        err: What the command raised.

    Returns:
        The lines, in the server's order; none for any other failure.
    """
    from rocketride.core.exceptions import DAPException

    if not isinstance(err, DAPException):
        return []
    return [f'  {entry["node"]}: {entry["text"]}' for entry in err.missing]


def error_fields(err: Exception) -> Dict[str, Any]:
    """
    The machine-readable fields of a server refusal, for the ``--json`` error envelope.

    ``code`` (classify on it, not on the message), and those of its fields
    the refusal carries: ``missing``, ``pipelineKey``, ``authUrl``,
    ``reason``, ``field``, ``fields`` and ``requires``.

    Args:
        err: What the command raised.

    Returns:
        The fields that are set; none for an error that is not a refusal.
    """
    from rocketride.core.exceptions import DAPException

    if not isinstance(err, DAPException):
        return {}
    pipeline_key = err.dap_result.get('pipelineKey')
    fields = {
        'code': err.code,
        'missing': list(err.missing),
        'pipelineKey': pipeline_key if isinstance(pipeline_key, str) else None,
        'authUrl': err.authUrl,
        'reason': err.reason,
        'field': err.field,
        'fields': err.fields,
        'requires': err.requires,
    }
    return {key: value for key, value in fields.items() if value}


async def run_cli_command(args, fn: Callable[[Output], Awaitable[int]], inputs: Iterable[Optional[str]] = ()) -> int:
    """
    Run one CLI command action with uniform lifecycle handling.

    Owns the Output construction and flush, error conversion, and client
    cleanup. A ``--json=FILE`` that names one of the local files the
    command reads (``inputs``) is refused before the command runs: the
    result would replace it.

    Args:
        args: Parsed argparse namespace (carries ``json`` and ``uri``).
        fn: The command body; returns its exit code.
        inputs: The local files the command reads, as the command line
            named them (a ``.pipe`` to validate or start, a file to
            upload). A remote path, such as a store path, is never one; an
            argument not given is None and is skipped.

    Returns:
        The command's exit code.
    """
    # Only the local files the command reads are inputs the JSON file must not overwrite
    out = Output(getattr(args, 'json', None), [path for path in inputs if path])
    code = 0
    try:
        if out.input_clash:
            # Refused before anything runs: nothing is sent, and the input keeps its content
            code = out.fail(
                f'--json={out.input_clash} names a file this command reads',
                'write the JSON result to another file',
            )
        else:
            code = await fn(out)
    except Exception as err:  # noqa: BLE001
        code = out.fail(str(err), hint_for(err, getattr(args, 'uri', None)), error_fields(err))
        # A refused run: which node needs which connection, beneath the error, on stderr with it
        for line in missing_lines(err):
            print(line, file=sys.stderr)
    finally:
        await disconnect_all()
        out.finish()
    return code


def prompt_line(question: str, fallback: str = '') -> str:
    """
    Prompt for one line of input on the terminal.

    Args:
        question: The prompt text (no trailing space needed).
        fallback: Pre-filled default shown in brackets; returned on empty input.

    Returns:
        The entered (or defaulted) value, stripped.
    """
    suffix = f' [{fallback}]' if fallback else ''
    # Prompt on stderr so stdout keeps carrying only the JSON value under
    # bare --json (see utils/output.py); getpass already writes to the tty.
    sys.stderr.write(f'{question}{suffix}: ')
    sys.stderr.flush()
    answer = input().strip()
    return answer or fallback


def prompt_hidden(question: str) -> str:
    """
    Prompt for a secret on the terminal without echoing it.

    Args:
        question: The prompt text.

    Returns:
        The entered value, stripped.
    """
    return getpass.getpass(f'{question}: ').strip()
