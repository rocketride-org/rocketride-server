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
from typing import Any, Awaitable, Callable, Iterable, List, Optional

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

    check_uri(uri)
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


def _uri_userinfo(uri: Optional[str]) -> str:
    """
    The ``user:password`` part of a server address, without its ``@``.

    It runs from after the scheme to the last ``@``, so a raw ``@`` in the
    password is all of it. :func:`check_uri` refuses an address where that
    ``@`` follows a ``/ ? #`` or ``\\``, so the two never disagree on the host.

    Args:
        uri: The address as given, possibly empty.

    Returns:
        The userinfo ('' for none).
    """
    rest = (uri or '')[_scheme_end(uri) :]
    return rest[: max(rest.rfind('@'), 0)]


def display_uri(uri: Optional[str]) -> str:
    """
    A server address safe to print: its userinfo (``user:password@``) is dropped.

    Args:
        uri: The address as given, possibly empty.

    Returns:
        The address without its userinfo ('' for none).
    """
    if not uri:
        return ''
    prefix = uri[: _scheme_end(uri)]
    rest = uri[len(prefix) :]
    return prefix + rest[len(_uri_userinfo(uri)) + 1 :] if '@' in rest else uri


#: Said instead of connecting to an address whose user name or password holds a raw / ? # or \
BAD_ADDRESS = (
    'The server address has an @ after a / ? # or \\, so its host cannot be told from its user name or password'
)
#: How to write such an address so it can be read
BAD_ADDRESS_HINT = (
    'percent-encode them in the user name and password (/ as %2F, ? as %3F, # as %23, \\ as %5C, @ as %40)'
)


def check_uri(uri: Optional[str]) -> None:
    """
    Refuse, before anything connects, an address whose host the CLI and the URL parser read differently.

    The URL parser ends the host at the first ``/ ? #`` (or ``\\``) and the
    CLI's printed address at the last ``@``. When the ``@`` comes later, a
    raw one of those in a password makes the parser dial (and look up) part
    of the user name or password as the host, or quote it in its error.

    Args:
        uri: The address as given, possibly empty.

    Raises:
        ValueError: With a ``hint``, when the address has an ``@`` after a ``/ ? #`` or ``\\``.
    """
    rest = (uri or '')[_scheme_end(uri) :]
    end = min((i for i in (rest.find(c) for c in '/?#\\') if i >= 0), default=len(rest))
    if rest.rfind('@') > end:
        err = ValueError(BAD_ADDRESS)
        err.hint = BAD_ADDRESS_HINT
        raise err


#: Said instead of an error that quotes the address's user:password
QUOTED_CREDENTIAL = 'the error quoted the user name or password in the address, so it is left out'


def safe_error_text(text: str, uri: Optional[str]) -> str:
    """
    An error message safe to print for a command that talked to ``uri``.

    A backstop: an error that quotes the whole ``user:password@``, or the
    password in quotes, is replaced by a fixed sentence. The user name and
    a bare piece of the password are not looked for, so a server's own
    message that happens to hold them is printed as sent.

    Args:
        text: The error's message.
        uri: The server address the command used, possibly empty.

    Returns:
        ``text``, or the fixed sentence.
    """
    raw = _uri_userinfo(uri)
    # The URL parsers drop a tab, CR or LF anywhere in an address before they quote it, so look for that form too
    for userinfo in {raw, re.sub('[\t\r\n]', '', raw)}:
        password = userinfo.partition(':')[2]
        if userinfo and (
            f'{userinfo}@' in text or (bool(password) and (f"'{password}'" in text or f'"{password}"' in text))
        ):
            return QUOTED_CREDENTIAL
    return text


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
        code = out.fail(
            safe_error_text(str(err), getattr(args, 'uri', None)), hint_for(err, getattr(args, 'uri', None))
        )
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
