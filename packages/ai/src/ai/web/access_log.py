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
Redaction of credentials in uvicorn's request log lines.

uvicorn logs every HTTP response start on the ``uvicorn.access`` logger with the
template ``'%s - "%s %s HTTP/%s" %d'`` and five positional args (client, method,
request target, HTTP version, status), and every WebSocket handshake on
``uvicorn.error`` with a template starting ``'%s - "WebSocket %s"'`` and the
target as the second arg. The target holds the full path and raw query string.

Engine routes take credentials in both places: an OAuth callback's ``code`` and
``state``, the ``?auth=`` header fallback, a signed ``/task/fetch?token=``, the
broker's ``?tokens=``, the signed ``/task/fetch/{token}/{subpath}`` of
the directory links earlier versions made, and the one-time ``/mcp/upload/{nonce}`` route.

``RequestTargetRedactor`` is a ``logging.Filter`` installed on those two loggers.
For a request-line record, recognised by template and argument count, it redacts
the target, whatever the target's form: ``/path?q`` for an origin-form request
line, ``http://host/path?q`` when the h11 backend receives an absolute-form
one (``http%3A//host/path?q`` before uvicorn 0.55). It replaces the values of
credential-like query parameters (see ``is_sensitive_param``), the
``/task/fetch/{token}`` and ``/mcp/upload/{nonce}`` segments, and the ``user:password@`` part of an
absolute-form target. Any other record on those
loggers fails closed: every word of its message and arguments goes through the
same redaction, so a URL in a template a later uvicorn adds is redacted too.
Numbers keep their type, so ``%d`` still formats.

A logger-level filter runs before any handler, so every handler and formatter,
the stock ``AccessFormatter`` included, sees only the redacted args. The ASGI
scope is untouched: authentication, the OAuth code exchange and file delivery
keep the real values.

The name list is not exhaustive. Not covered: ``;`` as a query separator,
credentials nested inside another parameter's value, names that match neither
the list nor an ending in ``SENSITIVE_PARAM_SUFFIXES``, exception tracebacks, and
uvicorn's TRACE-level ASGI message log, which the engine does not enable.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any, FrozenSet, Optional, Tuple
from urllib.parse import unquote_plus

REDACTED = '[redacted]'

# Query parameter names whose values are replaced, in canonical form: lower case,
# letters and digits only, after percent-decoding, so ``api-key``, ``API_KEY`` and
# ``apikey`` are one name. Values are never decoded.
SENSITIVE_QUERY_PARAMS: FrozenSet[str] = frozenset(
    {
        # OAuth / OIDC
        'code',
        'state',
        'idtoken',
        'accesstoken',
        'refreshtoken',
        'clientsecret',
        'codeverifier',
        # Credentials this engine and its clients put in query strings
        'auth',  # AuthMiddleware header fallback; chat/dropper links; MCP upload URLs
        'token',  # /task/fetch signed JWT; task tokens on /task/*
        'tokens',  # OAuth broker result on /auth/vscode/*
        # Other usual credential carriers
        'apikey',
        'apitoken',
        'accesskey',
        'secretkey',
        'privatekey',
        'key',
        'authorization',
        'bearer',
        'jwt',
        'password',
        'passwd',
        'secret',
        'session',
        'sessionid',
        'sig',
        'signature',
    }
)

# Canonical endings that mark a credential, so ``github_token``, ``db-password`` and
# ``X-Amz-Signature`` match without being listed. ``key`` counts only as a whole
# name: as an ending it would also take ``sort_key`` or ``primary_key``.
SENSITIVE_PARAM_SUFFIXES: Tuple[str, ...] = (
    'token',
    'secret',
    'password',
    'passwd',
    'apikey',
    'accesskey',
    'secretkey',
    'privatekey',
    'sessionid',
    'signature',
)


def _pct_literal(text: str) -> str:
    """Regex matching ``text`` with any character optionally percent-encoded (case-insensitive hex)."""
    parts = []
    for ch in text:
        hex_pat = ''.join(f'[{d}{d.upper()}]' if d.isalpha() else d for d in f'{ord(ch):02x}')
        parts.append(f'(?:{re.escape(ch)}|%{hex_pat})')
    return ''.join(parts)


# The token segment of a directory link, which earlier versions made and served. Not
# anchored: an absolute-form target has the scheme and host in front of the path.
# Matches percent-encoded forms of ``/task/fetch/`` and ``/mcp/upload/`` (and ``%2F``
# ending the token) because uvicorn logs raw_path while Starlette routes on the decoded path.
_FETCH_PATH_TOKEN = re.compile(rf'({_pct_literal("/task/fetch/")})(?:[^/?#%]|%(?!2[fF]))+')
_UPLOAD_PATH_NONCE = re.compile(rf'({_pct_literal("/mcp/upload/")})(?:[^/?#%]|%(?!2[fF]))+')

# ``user:password@`` after the scheme of an absolute URL, plain or as h11 logs it
# (``http%3A//user%3Apass%40host``), is found in three steps, each of which reads
# a stretch of the target once, so the whole scan is linear in the target's
# length. One pattern for all of it
# (``\b([a-z][a-z0-9+.-]*(?::|%3a)//)[^/?#\s]*(@|%40)``) is not: on a long run of
# scheme characters with no ``://`` behind it (``/a.a.a.a...``) it reads to the end
# of the run from every word boundary in it, and one request line of a few hundred
# kilobytes then holds the event loop for minutes.
#
# Step 1, ``_SCHEME_RUN``: every maximal run of scheme characters, together with the
# ``://`` or ``%3a//`` that follows it when one does. The separator is optional, so a
# run with none behind it is one match that is passed over, not a failure to retry
# from the run's next character.
_SCHEME_RUN = re.compile(r'(?i)([a-z0-9+.-]+)((?::|%3a)//)?')

# Step 2, ``_SCHEME_START``: a scheme begins with a letter at a word boundary, so
# ``1http://`` and ``_http://`` name none. Searched inside one run only.
_SCHEME_START = re.compile(r'(?i)\b[a-z]')

# Step 3, ``_AUTHORITY``: what follows the separator up to the first ``/``, ``?``,
# ``#`` or white space, so an ``@`` in the path is left alone. The userinfo ends at
# the last ``@`` or ``%40`` in it.
_AUTHORITY = re.compile(r'[^/?#\s]*')
_USERINFO_ENDS = ('@', '%40')

# A word of free text, for records of unknown shape. Quotes and brackets end it,
# so a URL inside a quoted or bracketed value is found.
_TEXT_WORD = re.compile(r'[^\s"\'<>()\[\]{},]+')

UVICORN_LOGGERS = ('uvicorn.access', 'uvicorn.error')

# uvicorn's request-line templates. test_access_log.py checks them against the
# source of every HTTP and WebSocket backend in the installed uvicorn.
HTTP_ACCESS_TEMPLATE = '%s - "%s %s HTTP/%s" %d'  # args: client, method, target, http version, status
WEBSOCKET_TEMPLATE_PREFIX = '%s - "WebSocket %s"'  # args: client, target[, status]
_HTTP_TARGET_INDEX = 2
_WEBSOCKET_TARGET_INDEX = 1


def is_sensitive_param(name: str) -> bool:
    """Tell whether a query parameter name, as sent, names a credential."""
    canonical = re.sub(r'[^a-z0-9]', '', unquote_plus(name).lower())
    return canonical in SENSITIVE_QUERY_PARAMS or canonical.endswith(SENSITIVE_PARAM_SUFFIXES)


def redact_query_string(query: str) -> str:
    """Replace the value of every sensitive ``key=value`` pair; keep everything else byte for byte."""
    out = []
    for pair in query.split('&'):
        key, sep, _value = pair.partition('=')
        if sep and is_sensitive_param(key):
            out.append(f'{key}={REDACTED}')
        else:
            out.append(pair)
    return '&'.join(out)


def redact_userinfo(text: str) -> str:
    """
    Replace the ``user:password`` of every absolute URL in ``text``, in time linear in its length.

    A URL is a scheme (a letter at a word boundary, then letters, digits, ``+``,
    ``.`` or ``-``), then ``://`` or ``%3a//``, then an authority. The userinfo is
    the authority up to its last ``@`` or ``%40``; the scheme, the separator and
    that marker are kept.

    Args:
        text: A request target's path part, or any text without a ``?``.

    Returns:
        ``text`` with each userinfo replaced by ``REDACTED``; ``text`` itself when it holds none.
    """
    out = []
    copied = 0
    for run in _SCHEME_RUN.finditer(text):
        # A run with no separator behind it is not a scheme. One that begins inside
        # the userinfo just replaced (the ``40`` of its ``%40``) belongs to that URL.
        if run.group(2) is None or run.end(1) <= copied:
            continue

        # A scheme needs a letter at a word boundary somewhere in the run; which one
        # does not matter, since the scheme is kept whole either way. The search is
        # bounded by the run, and runs do not overlap, so all of them together read
        # the text once.
        if _SCHEME_START.search(text, max(run.start(1), copied), run.end(1)) is None:
            continue

        # The authority ends at the first ``/``, so it cannot reach the next
        # separator: the authorities read here do not overlap either.
        authority = _AUTHORITY.match(text, run.end()).group(0)
        cut, marker = max((authority.rfind(end), end) for end in _USERINFO_ENDS)
        if cut < 0:
            continue

        # Keep everything up to and including the separator, drop the userinfo,
        # keep its closing marker, and go on from behind it.
        out.append(text[copied : run.end()])
        out.append(REDACTED)
        out.append(marker)
        copied = run.end() + cut + len(marker)

    # No URL with userinfo: the text is returned as it came
    if not out:
        return text
    out.append(text[copied:])
    return ''.join(out)


def redact_request_target(target: str) -> str:
    """Redact userinfo, path-carried tokens and sensitive query values of a request target of any form."""
    path, sep, query = target.partition('?')
    path = redact_userinfo(path)
    path = _FETCH_PATH_TOKEN.sub(rf'\g<1>{REDACTED}', path)
    path = _UPLOAD_PATH_NONCE.sub(rf'\g<1>{REDACTED}', path)
    return f'{path}{sep}{redact_query_string(query)}'


def redact_text(text: str) -> str:
    """Redact every URL-like word of free text: a target, or a bare ``name=value`` list."""

    def word(match: re.Match) -> str:
        found = match.group(0)
        redacted = redact_request_target(found)
        if '?' not in found and '=' in found:
            redacted = redact_query_string(redacted)
        return redacted

    return _TEXT_WORD.sub(word, text)


def request_target_index(record: logging.LogRecord) -> Optional[int]:
    """Index of the request target in ``record.args`` for uvicorn's request-line records, else ``None``."""
    msg, args = record.msg, record.args
    if not isinstance(msg, str) or not isinstance(args, tuple):
        return None
    if msg == HTTP_ACCESS_TEMPLATE and len(args) == 5:
        return _HTTP_TARGET_INDEX
    if msg.startswith(WEBSOCKET_TEMPLATE_PREFIX) and len(args) >= 2:
        return _WEBSOCKET_TARGET_INDEX
    return None


def _redact_arg(value: Any) -> Any:
    """Redact one argument of a record of unknown shape; numbers and ``None`` keep their type."""
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (int, float)):
        return value
    text = str(value)
    redacted = redact_text(text)
    return value if redacted == text else redacted


class RequestTargetRedactor(logging.Filter):
    """Rewrite the request target in ``record.args`` so no handler can format the original."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact the target of a request-line record, or every word of any other record; every record is kept."""
        index = request_target_index(record)
        if index is not None and isinstance(record.args[index], str):
            args = list(record.args)
            args[index] = redact_request_target(args[index])
            record.args = tuple(args)
            return True
        # Fail closed: a record in a shape this module does not know may still carry a URL.
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_arg(arg) for arg in record.args)
        elif isinstance(record.args, Mapping):
            record.args = {key: _redact_arg(value) for key, value in record.args.items()}
        return True


# One instance: Logger.addFilter skips an instance that is already attached, so
# every WebServer construction in a process can call install_access_log_redaction.
_REDACTOR = RequestTargetRedactor()


def install_access_log_redaction() -> None:
    """Attach the redactor to the uvicorn access and error loggers (idempotent)."""
    for name in UVICORN_LOGGERS:
        logging.getLogger(name).addFilter(_REDACTOR)
