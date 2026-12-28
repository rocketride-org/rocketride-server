# Copyright 2026 Aparavi Software AG. MIT License.
"""Clean credential-shaped text out of the error text a model reads.

Tool errors repeat text from the engine, from providers and from the caller, and the model now
reaches database, connection and probe functions whose failures can echo a connection string.
``clean_text`` turns such a value into a string and replaces each of these with ``[redacted]``:

* the value after a credential name (``password``, ``api_key``, ``AccountKey``, ``Pwd``,
  ``dsn`` and the rest of ``ai.web.access_log``'s list): ``name=value``, ``name="value"``,
  ``Pwd={value}`` and ``Password=value with spaces;`` in a connection string, and
  ``"name": "value"`` in JSON or a dict. ``name: value`` counts when the name or the value is
  quoted, or the name is ``Authorization``, so prose such as "send needs a token: call use
  first" is left alone. Names that are also ordinary words in errors (``code``, ``state``,
  ``key``, ``auth``, ...) count only as a URL query parameter (after ``?`` or ``&``). A dotted
  name counts when its part after the last dot does, so a connection's stored name of a
  credential mode's field (``user.grant``, ``stdio.env``) counts as its short name does;
* the ``user:password@`` part of a URL, and the token of a ``/task/fetch/<token>`` path;
* ``Bearer <token>``, a JWT, a PEM private key, and keys by their shape: RocketRide ``rr_`` and
  ``rrr_``, OpenAI and Anthropic ``sk-``, AWS ``AKIA``/``ASIA``, GitHub, Slack and Google.

Plain text comes back unchanged. Only error text goes through here; a successful result never
does. It errs toward cutting too much: a value it takes for a credential is gone from the error.
Every pattern runs in time linear in the text, since a caller controls some of it.
"""

import re
from typing import Any

from ai.web.access_log import REDACTED, SENSITIVE_QUERY_PARAMS, SENSITIVE_PARAM_SUFFIXES

# Names that mark a credential beyond the request log's list: connection-string and SDK forms.
_EXTRA_NAMES = frozenset({'pwd', 'accountkey', 'credential', 'credentials', 'dsn', 'connectionstring', 'connstr'})
# The secret fields of the connection types whose names end in none of that list's suffixes
# (test_errors_clean_every_secret_field_a_connection_holds checks them against the nodes).
_CONNECTION_NAMES = frozenset(
    {
        'apiheaders',
        'connectionsshkey',
        'connectionsshpassphrase',
        'env',
        'grant',
        'headers',
        'passphrase',
        'pat',
        'serviceaccountkey',
        'sshkey',
        'sslkey',
        'webhookheadervalue',
        'webhookurl',
    }
)
# Credential names in a URL's query that are ordinary words in an error's prose.
_PROSE_NAMES = frozenset({'code', 'state', 'key', 'auth', 'tokens', 'session', 'sig', 'signature'})

_UNQUOTED = r'[^\s"\',;&<>(){}\[\]]'
_CLOSERS = {'{': '}', '(': ')', '[': ']', '<': '>'}
_BRACKETED = 1024  # how far a bracketed value, or a connection-string value, may run
# A name, then = or :, and the first character of a value. A match takes only ``name=``, so a
# value that is not a credential is scanned for further names, and the extent of a credential's
# value is found once, by _value_end. A name starts only where a run of name characters starts.
_PAIR = re.compile(
    r'(?P<q>["\']?)(?<![\w.-])(?P<name>[A-Za-z_][\w.-]*)(?P=q)(?P<sep>[ \t]*[:=][ \t]*)'
    rf'(?=(?P<value>["\'{{(\[<]|{_UNQUOTED}))'
)
_QUOTED_END = {'"': re.compile(r'"(?:[^"\\\n]|\\.)*"'), "'": re.compile(r"'(?:[^'\\\n]|\\.)*'")}
_NEXT_ELEMENT = re.compile(r'[ \t]*(?:$|\n|[\w .-]{1,64}=)')
_WORDS = re.compile(rf'(?i:(?:bearer|basic|token)[ \t]+)?{_UNQUOTED}+')
# Up to the last ``@`` before the path, since a password may hold an ``@``.
_USERINFO = re.compile(r'(?i)(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*(?::|%3a)//)[^/?#\s]*(?:@|%40)')
_FETCH_TOKEN = re.compile(r'(/task/fetch/)[^/?\s]+')
_BEARER = re.compile(r'(?i)(?<![A-Za-z0-9_-])(bearer)[ \t]+[A-Za-z0-9._~+/=-]{16,}')
_SHAPES = re.compile(
    '|'.join(
        (
            r'(?<![A-Za-z0-9])rrr?_[A-Za-z0-9_-]{20,}',
            r'(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}',
            r'(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])',
            r'(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})',
            r'(?<![A-Za-z0-9])xox[abposr]-[A-Za-z0-9-]{10,}',
            r'(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}',
            # Bounded, so a long run that is not a JWT is not rescanned from each eyJ in it.
            r'(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{1,512}\.[A-Za-z0-9_-]{1,16384}\.[A-Za-z0-9_-]*',
            r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)',
        )
    )
)


def _sensitive(name: str, before: str) -> bool:
    """Whether ``name`` names a credential; ``before`` is the character in front of it ('' at the start).

    A connection stores a credential mode's field as ``<mode>.<name>`` (``user.grant``,
    ``streamableHttp.headers``), so a dotted name is also read by its part after the last dot.
    """
    return _sensitive_name(name, before) or ('.' in name and _sensitive_name(name.rsplit('.', 1)[-1], before))


def _sensitive_name(name: str, before: str) -> bool:
    """Whether ``name``, read whole, is one of the credential names or ends in one of their endings."""
    canonical = re.sub(r'[^a-z0-9]', '', name.lower())
    if canonical in _PROSE_NAMES:
        return before in '?&' and before != ''
    return (
        canonical in _EXTRA_NAMES
        or canonical in _CONNECTION_NAMES
        or canonical in SENSITIVE_QUERY_PARAMS
        or canonical.endswith(SENSITIVE_PARAM_SUFFIXES)
    )


def _value_end(text: str, start: int, in_conn: bool) -> int:
    """Where the credential value starting at ``start`` ends.

    ``in_conn``: the name follows a ``;``, so it is one element of a connection string.
    """
    first = text[start]
    newline = text.find('\n', start, start + _BRACKETED)
    line_end = newline if newline != -1 else min(len(text), start + _BRACKETED)
    if first in _QUOTED_END:
        match = _QUOTED_END[first].match(text, start)
        return match.end() if match else line_end  # an unclosed quote: the rest of the line
    if first in _CLOSERS:
        close = text.find(_CLOSERS[first], start, line_end)
        return close + 1 if close != -1 else line_end
    # In a connection string the value runs to the ``;`` that ends it: one followed by the end of
    # the line or the next ``name=``. Its last element runs to the end of the line.
    semi = text.find(';', start, line_end)
    if semi != -1 and _NEXT_ELEMENT.match(text, semi + 1):
        return semi
    if in_conn:
        return line_end
    return _WORDS.match(text, start).end()


def _drop_pairs(text: str) -> str:
    """Replace the value after each credential name with ``[redacted]``."""
    kept, pos = [], 0
    for match in _PAIR.finditer(text):
        start = match.start('name') - len(match['q'])
        if start < pos or not _sensitive(match['name'], text[start - 1 : start]):
            continue
        if '=' not in match['sep']:
            quoted = match['q'] or match['value'] in '"\'{'
            if not quoted and not match['name'].lower().endswith('authorization'):
                continue
        kept.append(text[pos : match.end()] + REDACTED)
        pos = _value_end(text, match.end(), text[max(0, start - 8) : start].rstrip(' \t').endswith(';'))
    kept.append(text[pos:])
    return ''.join(kept)


def clean_text(value: Any) -> str:
    """Return ``value`` as a string with credential-shaped text replaced by ``[redacted]``."""
    text = _drop_pairs(str(value))
    text = _USERINFO.sub(rf'\g<1>{REDACTED}@', text)
    text = _FETCH_TOKEN.sub(rf'\g<1>{REDACTED}', text)
    text = _BEARER.sub(rf'\g<1> {REDACTED}', text)
    return _SHAPES.sub(REDACTED, text)


def clean_strings(value: Any) -> Any:
    """``value`` with every string in it, at any depth, passed through :func:`clean_text`."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {key: clean_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean_strings(item) for item in value]
    return value
