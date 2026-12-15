# Copyright 2026 Aparavi Software AG. MIT License.
"""Clean credential-shaped text out of the error text a model reads.

Tool errors repeat text from the engine, from providers and from the caller, and the model now
reaches database, connection and probe functions whose failures can echo a connection string.
``clean_text`` turns such a value into a string and replaces each of these with ``[redacted]``:

* the value after a credential name (``password``, ``api_key``, ``AccountKey``, ``Pwd``,
  ``dsn`` and the rest of ``ai.web.access_log``'s list): ``name=value``, ``name="value"``,
  ``Password=value;`` in a connection string, and ``"name": "value"`` in JSON or a dict.
  ``name: value`` counts when the name or the value is quoted, or the name is
  ``Authorization``, so prose such as "send needs a token: call use first" is left alone;
* what the request log cleaner finds (``redact_text``): the ``user:password@`` part of a URL,
  the token of a ``/task/fetch/<token>`` path and credential-named query values;
* ``Bearer <token>``, a JWT, a PEM private key, and keys by their shape: RocketRide ``rr_`` and
  ``rrr_``, OpenAI and Anthropic ``sk-``, AWS ``AKIA``/``ASIA``, GitHub, Slack and Google.

Plain text comes back unchanged. Only error text goes through here; a successful result never
does. It errs toward cutting too much: a value it takes for a credential is gone from the error.
"""

import re
from typing import Any

from ai.web.access_log import REDACTED, is_sensitive_param, redact_text

# Names that mark a credential beyond the request log's list: connection-string and SDK forms.
_EXTRA_NAMES = frozenset({'pwd', 'accountkey', 'credential', 'credentials', 'dsn', 'connectionstring', 'connstr'})
# OAuth words the request log redacts in URLs, but which mean something else in an error's prose.
_PROSE_NAMES = frozenset({'code', 'state'})

# A name, then = or :, with the value in a lookahead: a match takes only ``name=``, so a value
# that is not a credential is scanned for further names.
_PAIR = re.compile(
    r'(?P<q>["\']?)(?<![\w.-])(?P<name>[A-Za-z_][\w.-]*)(?P=q)(?P<sep>[ \t]*[:=][ \t]*)'
    r'(?=(?P<value>"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\''
    r'|(?i:bearer|basic|token)[ \t]+[^\s"\',;&<>(){}\[\]]+'
    r'|[^\s"\',;&<>(){}\[\]]+))'
)
_BEARER = re.compile(r'(?i)\b(bearer)[ \t]+[A-Za-z0-9._~+/=-]{16,}')
_SHAPES = re.compile(
    '|'.join(
        (
            r'(?<![A-Za-z0-9])rrr?_[A-Za-z0-9_-]{20,}',
            r'(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}',
            r'(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])',
            r'(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})',
            r'(?<![A-Za-z0-9])xox[abposr]-[A-Za-z0-9-]{10,}',
            r'(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}',
            r'(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*',
            r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)',
        )
    )
)


def _sensitive(name: str) -> bool:
    canonical = re.sub(r'[^a-z0-9]', '', name.lower())
    if canonical in _PROSE_NAMES:
        return False
    return canonical in _EXTRA_NAMES or is_sensitive_param(name)


def _drop_pairs(text: str) -> str:
    """Replace the value after each credential name with ``[redacted]``."""
    kept, pos = [], 0
    for match in _PAIR.finditer(text):
        if match.start() < pos or not _sensitive(match['name']):
            continue
        value = match['value']
        if '=' not in match['sep']:
            quoted = match['q'] or value[0] in '"\''
            if not quoted and not match['name'].lower().endswith('authorization'):
                continue
        kept.append(text[pos : match.end()] + REDACTED)
        pos = match.end() + len(value)
    kept.append(text[pos:])
    return ''.join(kept)


def clean_text(value: Any) -> str:
    """Return ``value`` as a string with credential-shaped text replaced by ``[redacted]``."""
    text = _drop_pairs(str(value))
    text = redact_text(text)
    text = _BEARER.sub(rf'\g<1> {REDACTED}', text)
    text = _SHAPES.sub(REDACTED, text)
    # redact_text fills an empty ``name=`` that _drop_pairs already filled.
    while REDACTED + REDACTED in text:
        text = text.replace(REDACTED + REDACTED, REDACTED)
    return text


def clean_strings(value: Any) -> Any:
    """``value`` with every string in it, at any depth, passed through :func:`clean_text`."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {key: clean_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [clean_strings(item) for item in value]
    return value
