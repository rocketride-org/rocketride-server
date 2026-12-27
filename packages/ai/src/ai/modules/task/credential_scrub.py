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
What a credential fetch handed out, masked in a run's logs, traces, status text and error text.

A node fetches its connection once, when its IGlobal is built (``node_credentials``), and keeps every field,
secrets included, for the engine's life. A node that prints one, or an SDK that quotes one in an exception,
would otherwise send it on as plain text: to its holders' statuses, run logs and watchers, to the operations
stream, to a caller's error reply and to the server's own log. This module masks it on all of those paths.

Scrubbing protects against accidents (a node that logs its key, an SDK that puts it in an error), not a hostile
node, which can reverse, XOR or split a value. So it masks text the server writes or forwards as logs, traces,
statuses and errors, and never alters pipeline data (a node's output, its data frames, a request's answer), where
masking could corrupt legitimate data that happens to equal a secret.

The registry is the server's one deliberate plaintext copy of what it handed out: in memory only, per server
process and per control. Nothing in this module logs, prints or raises with a value or a form of one, whether a
line was masked, missed or could not be masked: a line that cannot be masked is withheld whole (:data:`WITHHELD`).

A control's values are kept while the control lives, and after it ends while an engine it held may still print
them (its IGlobals' teardown, the engine's exit message): each engine pins the controls it holds (:func:`pin`)
and lets go when that output is over (:func:`unpin`).

The scan keeps no external/unbounded regex cache (such as Python's ``re._cache``): each control's held forms are
indexed by per-control literal RE2 Sets (owned by :class:`_Held` and freed on :func:`_drop`), and multi-control
snapshots share a bounded module-local cache (:data:`_merged_cache`) cleared on every mutation or drop so dropped
controls' forms never linger. Scanning releases the GIL so large answers never stall the server event loop, and falls
back to a plain substring scan when RE2 cannot encode the text or is unavailable. Every occurrence of every matched
form is found as a span of the original text before the text is cut once, so two values that overlap are both masked
whole. The held forms are taken once per event (one lock and one merge of the holders' lists, :func:`_snapshot`),
never once per string the event holds.

What is NOT masked, by design:

- **A value shorter than 8 characters** (:data:`MIN_LENGTH`). Masking a short value would mask common text
  everywhere the control writes (a 4-digit PIN matches dates, counts and ids), so a short password or PIN a node
  prints is not protected.
- **base64 inside a longer encoded text.** The value's own base64 is held, and so is the base64 of each
  ``user:password`` pair (the HTTP Basic header). But base64 of a longer text that contains the value encodes it
  differently unless the value starts on a 3-byte boundary of that text, so such a text is matched only when it is
  aligned.
- **What a node transforms.** A value split, reversed, XORed, hashed, or encoded in a way :data:`FORMS` does not
  list.
- **A short line of a multi-line secret, written on a line of its own.** The secret is held whole (with its real line
  breaks, with them escaped, and as the engine flattens them into one line of a warning's or an error's text), and
  line by line for every distinct line of :data:`MIN_LINE_LENGTH` characters or more.
- **Fewer than** :data:`MIN_TAIL` **characters of a value a cut split.** Where a text is cut inside a value (a capped
  trace's preview; a lane's text the engine cut at :data:`ENGINE_TRACE_TEXT_BYTES`; a node's output line the engine's
  output sink ended at its longest line or after its partial wait), the value's start left at the text's end is
  masked only when it is that long. A sink's cut is framed (:data:`OUTPUT_CUT`), so the rest of the value, at the
  head of the line's next piece, is masked whatever its length: the server keeps the end of the cut piece in memory,
  per engine and stream, for that (``TaskEngine._output_cuts``), never logged or sent. A text that may also begin
  inside a value (the last bytes the server keeps of what a starting task's CLI wrote, :func:`mask_cut`) is masked
  the same way at its start: a head of :data:`MIN_TAIL` characters or more that ends a held form.
- **Dictionary keys, tuples and bytes.** Only text, and the values of mappings and lists, are walked.
- **A key file's public members.** Only its secret members are held (:data:`SECRET_MEMBER_MARKS`: its private key, a
  token document's tokens, a client secret, an AWS document's secret key and session token, a passphrase); its
  account type, project id, ids, email, endpoints, domain and URL values read as written.

Masked though public, by design: every string under a secret member is held, so a non-URL member nested inside one (a
token document's ``token_type`` under its ``token``) is masked in that control's text too.
- **A token a node mints itself** from a fetched key file or refresh token: the server never handed it out.
- **An operator proxy password shorter than** :data:`MIN_LENGTH`: the operator's group (below) follows the same
  rule as every other.

The operator's own outbound credentials are held too, in one group every control reads (:data:`OPERATOR_KEY`): the
password of ``RR_OUTBOUND_PROXY``, which every engine holds and hands to its nodes' clients inside the proxy URL, and
the passwords in the server's ambient ``HTTP_PROXY``, ``HTTPS_PROXY`` and ``ALL_PROXY`` (either case). Each is held as
written decoded, percent-encoded as the outbound helpers write it, as aiohttp's URL library re-quotes it in an error's
text (:func:`_yarl_requoted`), and inside its ``user:password`` pair (its base64 is the Proxy-Authorization header).
Registered once, when the server starts (:func:`register_operator`); what reaches an engine does not change.
"""

import base64
import heapq
import json
import re
import threading
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

try:
    import re2 as _re2
except ImportError:
    _re2 = None

#: The shortest form masked; a shorter one would mask common text
MIN_LENGTH = 8

#: The shortest line of a multi-line secret held on its own (a PEM body line is 64 characters): engine output
#: arrives a line per event, so such a value is never whole in one string
MIN_LINE_LENGTH = 16

#: The longest plain field paired with a secret as an HTTP Basic user
MAX_BASIC_USER = 256

#: What a masked value reads as
MASK = '***'

#: What a text that could not be masked reads as: withheld whole, never logged or forwarded as it was
WITHHELD = '<withheld: the text could not be masked>'

#: The fetches kept per control. Past it the oldest goes (its values are then no longer masked in that control's
#: text); a node fetches once per IGlobal, so a control reaches it only by rebuilding IGlobals that many times
MAX_GROUPS_PER_CONTROL = 256


def _as_given(value: str) -> str:
    return value


def _line_end_trimmed(value: str) -> str:
    """
    ``value`` as it reads printed last on an engine line: without its trailing blanks.

    The stdio reader outputs every engine line, and the last piece of a line the engine's output sink cut, with the
    line's trailing blanks removed (``TransportStdio._read_stream``), before the server masks it. A value that ends in
    blanks (a key pasted with its trailing space), printed last on its line, reaches the masking without them.

    Args:
        value: The held value.

    Returns:
        The value without its trailing blanks; a value that ends in none unchanged.
    """
    return value.rstrip()


def _url_encoded(value: str) -> str:
    return urllib.parse.quote(value, safe='')


def _form_encoded(value: str) -> str:
    return urllib.parse.quote_plus(value, safe='')


def _url_encoded_slash_kept(value: str) -> str:
    """
    ``value`` percent-encoded with every slash left as written: ``ab/cd+ef`` reads ``ab/cd%2Bef``.

    This is ``urllib.parse.quote`` as most callers write it, with its default safe characters, the spelling of a
    value in a URL's path or in a query built that way.

    Args:
        value: The held value.

    Returns:
        The value's spelling with its slashes kept.
    """
    # The default safe set is '/', which is exactly the spelling this form names
    return urllib.parse.quote(value)


#: What JavaScript's encodeURIComponent leaves as written besides the unreserved characters
_JS_COMPONENT_KEPT = "!'()*"


def _js_component_encoded(value: str) -> str:
    """
    ``value`` as JavaScript's ``encodeURIComponent`` spells it: ``a!b/c`` reads ``a!b%2Fc``.

    A JavaScript client building a URL leaves ``! ' ( ) *`` as written where Python's fully encoded form escapes
    them, so a value holding one of them is held in this spelling too.

    Args:
        value: The held value.

    Returns:
        The value's ``encodeURIComponent`` spelling.
    """
    return urllib.parse.quote(value, safe=_JS_COMPONENT_KEPT)


#: What aiohttp's URL library (yarl) leaves decoded when it re-quotes a URL's user information: the unreserved
#: characters and these sub-delimiters. Every other character stays percent-encoded
_YARL_KEPT = "!$'()*,"


def _yarl_requoted(value: str) -> str:
    """
    ``value`` as aiohttp prints it inside a URL's user information: ``Prx!pw/2026`` reads ``Prx!pw%2F2026``.

    A client hands aiohttp a password fully percent-encoded (``Prx%21pw%2F2026``), and yarl, which every aiohttp
    error's URL goes through, decodes back the characters it allows there. That spelling matches neither the value as
    given nor its percent-encoded form, so every value is held in it too.

    Args:
        value: The held value.

    Returns:
        The value's spelling as yarl re-quotes it.
    """
    return urllib.parse.quote(value, safe=_YARL_KEPT)


#: What requests leaves as written when it re-quotes a URL besides the unreserved characters: ``safe_with_percent`` of
#: ``requests.utils.requote_uri``, the reserved characters and ``%``
_REQUESTS_KEPT = "!#$%&'()*+,/:;=?@[]~"

#: The same without ``%`` (``safe_without_percent``), used once the URL holds an escape that is not hex
_REQUESTS_KEPT_NO_PERCENT = _REQUESTS_KEPT.replace('%', '')

#: The unreserved characters, whose escapes requests decodes before it re-quotes (``requests.utils.UNRESERVED_SET``)
_UNRESERVED = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~')


def _requests_requoted(value: str) -> str:
    """
    ``value`` placed in a URL as written, as requests prepares that URL: ``ab/cd+ef gh`` reads ``ab/cd+ef%20gh``.

    requests passes every URL it prepares through ``requests.utils.requote_uri``, so a secret a node put in a URL by
    hand appears in an error's text with its spaces, quotes, angle brackets, braces, ``|``, backslashes, ``^``,
    backticks and non-ASCII characters encoded and everything else as written. Reproduced here without importing
    requests: escapes of unreserved characters are decoded and every other ``%`` kept (``unquote_unreserved``), then
    the text is quoted keeping ``_REQUESTS_KEPT``; an escape of two letters or digits that is not hex makes requests
    quote the text as it was, ``%`` included.

    Args:
        value: The value.

    Returns:
        The value as requests writes it in a URL it re-quoted.
    """
    # The text after each %: its first two characters are the escape, if there is one
    parts = value.split('%')
    for index in range(1, len(parts)):
        pair = parts[index][:2]
        if len(pair) == 2 and pair.isalnum():
            # Two letters or digits that are not hex: requests quotes the whole text with every % encoded
            try:
                char = chr(int(pair, 16))
            except ValueError:
                return urllib.parse.quote(value, safe=_REQUESTS_KEPT_NO_PERCENT)

            # An escape of an unreserved character is decoded; any other escape stays as written
            if char in _UNRESERVED:
                parts[index] = char + parts[index][2:]
                continue

        # Every % that is not decoded is kept, and quote() keeps it too
        parts[index] = '%' + parts[index]
    return urllib.parse.quote(''.join(parts), safe=_REQUESTS_KEPT)


#: What JavaScript's encodeURI leaves as written besides the unreserved characters: its reserved set, ``#``, and the
#: marks ``! ' ( ) *``. Unlike requests it encodes brackets and every ``%``
_JS_URI_KEPT = "!#$&'()*+,/:;=?@~"


def _js_uri_encoded(value: str) -> str:
    """
    ``value`` as JavaScript's ``encodeURI`` spells it: ``a/b c%`` reads ``a/b%20c%25``.

    A JavaScript client that encodes a whole URL leaves the reserved characters, ``#`` and ``! ' ( ) *`` as written
    (:data:`_JS_URI_KEPT`), so a value holding one of them is held in this spelling too.

    Args:
        value: The held value.

    Returns:
        The value's ``encodeURI`` spelling.
    """
    return urllib.parse.quote(value, safe=_JS_URI_KEPT)


#: One percent escape as Python's encoders write it, with upper-case hex digits
_PERCENT_ESCAPE = re.compile('%[0-9A-F]{2}')


def _lower_case_hex(encode: Callable[[str], str]) -> Callable[[str], str]:
    """
    A percent-encoder's spelling with its hex digits in lower case (``%2b`` for ``%2B``), as some encoders write them.

    Every encoder it is given encodes a literal ``%``, so each ``%XX`` of its output is an escape and nothing of the
    value itself is changed.

    Args:
        encode: One of the percent-encoders of :data:`FORMS`.

    Returns:
        The encoder of the lower-case spelling.
    """

    def encoded(value: str) -> str:
        """
        ``value`` in ``encode``'s spelling with each percent escape's hex digits lower-cased.

        Args:
            value: The held value.

        Returns:
            The lower-case-hex spelling.
        """
        return _PERCENT_ESCAPE.sub(lambda escape: escape.group().lower(), encode(value))

    return encoded


#: The characters the engine replaces in the text of a warning, an error and every other line its monitor writes:
#: ``string::isVerticalSpace`` over 8-bit text (packages/server/engine-core/apLib/string/api.h), which
#: ``stripVerticalWhitespace`` (packages/server/engine-lib/engLib/monitor/App.hpp) turns into one space each
_ENGINE_LINE_BREAKS = '\f\n\r\v'
_ENGINE_SPACED = str.maketrans(dict.fromkeys(_ENGINE_LINE_BREAKS, ' '))


def _engine_flattened(value: str) -> str:
    """
    A multi-line ``value`` as the engine writes it in a warning's or an error's text.

    The engine writes a space for each line-break character (CR LF reads as two spaces), so the server never sees the
    value with its real line breaks there.

    A break at either end of the value is left out: it becomes a space at the edge of the value, which the writer of
    the text may have trimmed, and the value is found with or without it.

    Args:
        value: The held value.

    Returns:
        The value with its outer line breaks dropped and each inner one a space; a one-line value unchanged.
    """
    return value.strip(_ENGINE_LINE_BREAKS).translate(_ENGINE_SPACED)


def _engine_trace_joined(value: str) -> str:
    """
    A multi-line ``value`` as the engine writes it in an error's trace.

    The trace's lines are joined with ``*`` in place of each ``\\n`` (``outputWarningOrError``, App.hpp), then every
    other line-break character becomes a space, so CR LF reads as a space and a ``*``. A break at either end of the
    value is left out, as in :func:`_engine_flattened`.

    Args:
        value: The held value.

    Returns:
        The value with its outer line breaks dropped, each inner ``\\n`` a ``*`` and every other break a space.
    """
    return value.strip(_ENGINE_LINE_BREAKS).replace('\n', '*').translate(_ENGINE_SPACED)


def _base64(value: str) -> str:
    return base64.b64encode(value.encode('utf-8')).decode('ascii')


def _base64_latin1(value: str) -> str:
    """
    ``value``'s base64 over its Latin-1 bytes: how aiohttp's ``BasicAuth`` and requests build a Basic header.

    Both encode ``user:password`` as Latin-1 by default, so a pair with a character outside ASCII (``ä``) has a
    header the UTF-8 form does not match. '' for a value Latin-1 cannot hold (no such client sends it that way);
    for ASCII it is the UTF-8 form again, which the set of forms keeps once.
    """
    try:
        return base64.b64encode(value.encode('latin-1')).decode('ascii')
    except UnicodeEncodeError:
        return ''


def _base64_url_safe(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode('utf-8')).decode('ascii')


def _json_escaped(value: str) -> str:
    return json.dumps(value)[1:-1]


def _json_escaped_ascii(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)[1:-1]


def _quoted(value: str) -> str:
    return repr(value)[1:-1]


def _single_quote_escaped(value: str) -> str:
    # Inside a longer Python string that holds both quote kinds: its repr uses single quotes and escapes each one
    return value.replace("'", "\\'")


def _single_quote_escaped_raw(value: str) -> str:
    # The same, with the value's own backslashes doubled first, as a repr writes them
    return value.replace('\\', '\\\\').replace("'", "\\'")


#: Every form one value is masked in, in one place, each with the way out it covers. A value's forms are the ones
#: at least :data:`MIN_LENGTH` long; the forms a fetch derives from its values (a multi-line secret's lines, a JSON
#: secret's members, an HTTP Basic pair) are read in :func:`handed_forms` and each held in all of these forms too
FORMS: Tuple[Tuple[str, Callable[[str], str]], ...] = (
    # Printed, logged, or inside quotes of any kind ("...", '...', `...`)
    ('as given', _as_given),
    # Printed last on an engine line, whose trailing blanks the stdio reader removes before the server masks it
    ('trailing blanks trimmed at a line end', _line_end_trimmed),
    # In a URL's path or query (percent-encoding, as a client library builds a query string)
    ('URL-encoded', _url_encoded),
    # In a form body or a query a library encodes with + for a space
    ('form-encoded', _form_encoded),
    # In a URL's path, or a query built with urllib.parse.quote's default safe: a slash stays as written
    ('URL-encoded, slash kept', _url_encoded_slash_kept),
    # In a URL a JavaScript client built (encodeURIComponent), which leaves ! ' ( ) * as written
    ('URL-encoded as JavaScript encodes a component', _js_component_encoded),
    # In a URL's user information as aiohttp prints it in an error's text
    ('URL-encoded as aiohttp re-quotes it', _yarl_requoted),
    # Placed in a URL as written, as requests re-quotes every URL it prepares (an error's text quotes that URL)
    ('URL-encoded as requests re-quotes a URL', _requests_requoted),
    # Placed in a URL a JavaScript client passed through encodeURI, which also encodes brackets and every %
    ('URL-encoded as JavaScript encodes a URI', _js_uri_encoded),
    # The three general spellings as an encoder that writes lower-case hex digits spells them. The JavaScript,
    # aiohttp and requests spellings are each one encoder's own, and all write upper case
    ('URL-encoded, lower-case hex', _lower_case_hex(_url_encoded)),
    ('form-encoded, lower-case hex', _lower_case_hex(_form_encoded)),
    ('URL-encoded, slash kept, lower-case hex', _lower_case_hex(_url_encoded_slash_kept)),
    # In a warning's or an error's text, whose line breaks the engine replaced before the server read it; a value
    # of one line is its plain form again
    ('line breaks flattened by the engine', _engine_flattened),
    ('line breaks flattened by the engine in a trace', _engine_trace_joined),
    # In a header or a document that carries it in base64 (a token header, a JSON key file's field)
    ('base64', _base64),
    # In an HTTP Basic header a client built over Latin-1 bytes (aiohttp's BasicAuth, requests)
    ('base64, Latin-1', _base64_latin1),
    # In a URL-safe token; in a JWT segment (which drops the = padding) only when the value's UTF-8 length is a
    # multiple of 3, since this form keeps its padding
    ('base64, URL-safe', _base64_url_safe),
    # Inside a JSON string (a request body echoed in an error, a structured log line)
    ('JSON-escaped', _json_escaped),
    # Inside a JSON string whose writer keeps non-ASCII characters as they are
    ('JSON-escaped, non-ASCII kept', _json_escaped_ascii),
    # Inside a Python repr (an exception's args, a dict printed by a node)
    ('Python-quoted', _quoted),
    # Inside the repr of a LONGER string that also holds a double quote: single-quoted, each ' escaped, even where
    # the value's own repr would have picked double quotes and escaped nothing
    ('Python-quoted in a longer string', _single_quote_escaped),
    ('Python-quoted in a longer string, backslashes doubled', _single_quote_escaped_raw),
)


def forms_of(value: str) -> Set[str]:
    """
    The forms one value is masked in (:data:`FORMS`), each at least :data:`MIN_LENGTH` long.

    Args:
        value: The value.

    Returns:
        Each distinct form; none for a value shorter than :data:`MIN_LENGTH`.
    """
    if not isinstance(value, str) or len(value) < MIN_LENGTH:
        return set()
    forms = {encode(value) for _name, encode in FORMS}
    return {form for form in forms if len(form) >= MIN_LENGTH}


def basic_form(user: Optional[str], password: Optional[str]) -> Optional[str]:
    """
    How a user and password appear in an HTTP Basic header: ``user:password`` (held in every form, base64 among them).

    Args:
        user: The user, or None.
        password: The password, or None.

    Returns:
        The pair, or None when either is missing.
    """
    if not isinstance(user, str) or not user or not isinstance(password, str) or not password:
        return None
    return f'{user}:{password}'


#: A real line break (CR LF or LF), or a JSON-escaped one (optionally after a JSON-escaped CR)
_LINE_BREAK = re.compile(r'\r?\n|(?:\\r)?\\n')


def lines_of(value: str) -> List[str]:
    """
    The lines of a multi-line secret worth holding on their own: a PEM key's body lines, a JSON key's lines.

    Lines are split at real line breaks and at JSON-escaped ones (``\\n``, a key quoted inside JSON). A line
    shorter than :data:`MIN_LINE_LENGTH` is left out, and so is a PEM armour line (``-----BEGIN ...``), which is
    the same in every key. Every distinct qualifying line is returned so large PEM bundles and RSA-8192 keys keep
    every body line masked.

    Args:
        value: A secret value.

    Returns:
        The lines; none for a one-line value.
    """
    if '\n' not in value and '\\n' not in value:
        return []
    result: List[str] = []
    seen: Set[str] = set()
    pos = 0
    for match in _LINE_BREAK.finditer(value):
        line = value[pos : match.start()].strip()
        pos = match.end()
        if len(line) >= MIN_LINE_LENGTH and not line.startswith('-----') and line not in seen:
            seen.add(line)
            result.append(line)
    line = value[pos:].strip()
    if len(line) >= MIN_LINE_LENGTH and not line.startswith('-----') and line not in seen:
        result.append(line)
    return result


#: How deep, and how many string members, :func:`json_members` reads in one secret that is a JSON document
MAX_JSON_DEPTH = 8
MAX_JSON_MEMBERS = 64


#: What a JSON secret's member name holds when its value is secret, compared with case, underscores and dashes
#: ignored: a key file's private key, a token document's tokens, a client's secret, an AWS document's secret access
#: key and session token, a passphrase. The server's own rule for a secret egress key is the same (a name that holds
#: token, secret or key). A name ending in id, uri or url (PUBLIC_MEMBER_ENDINGS) names an identifier or an address,
#: and a URL value is never held. Every other member (the account type, a project id, an email, a domain) is public
#: and is not held: masking it would garble every diagnostic of the control that names it ("a *** user" for "a
#: service_account user")
SECRET_MEMBER_MARKS = ('secret', 'token', 'password', 'passwd', 'passphrase', 'key')

#: A name that ends in one of these names an address or an identifier, not a secret (token_uri, a cert URL, a key's id)
PUBLIC_MEMBER_ENDINGS = ('uri', 'url', 'id')


def _member_name(name: Any) -> str:
    """A member name as :data:`SECRET_MEMBER_MARKS` reads it: lower case, underscores and dashes removed."""
    return re.sub(r'[_\-]', '', str(name)).lower()


def _secret_member(name: Any) -> bool:
    """Whether a JSON secret's member of this name holds a secret (:data:`SECRET_MEMBER_MARKS`)."""
    normalized = _member_name(name)
    if normalized.endswith(PUBLIC_MEMBER_ENDINGS):
        return False
    return any(mark in normalized for mark in SECRET_MEMBER_MARKS)


def json_members(value: str) -> List[str]:
    """
    The secret members of a secret that is a JSON object or array, each held on its own: a key file's private key and
    its id, a token document's refresh token, a client secret.

    A node that parses such a secret and prints one member prints none of the whole document's forms, so each
    secret member (:data:`SECRET_MEMBER_MARKS`, by name; never a URL) of :data:`MIN_LENGTH` or more is held as well. Members are read to
    :data:`MAX_JSON_DEPTH` levels, at most :data:`MAX_JSON_MEMBERS` of them; a value that is not a JSON object or
    array gives none.

    Args:
        value: A secret value.

    Returns:
        The secret members, in document order.
    """
    text = value.strip()
    if not text or text[0] not in '{[':
        return []
    try:
        document = json.loads(text)
    except ValueError:
        return []
    members: List[str] = []

    def walk(node: Any, depth: int, secret: bool) -> None:
        if len(members) >= MAX_JSON_MEMBERS or depth > MAX_JSON_DEPTH:
            return
        if isinstance(node, str):
            # A URL under a secret member (a token document's scope) is public: never held
            if secret and len(node) >= MIN_LENGTH and not node.lower().startswith(('http://', 'https://')):
                members.append(node)
        elif isinstance(node, Mapping):
            for name, item in node.items():
                walk(item, depth + 1, secret or _secret_member(name))
        elif isinstance(node, list):
            for item in node:
                walk(item, depth + 1, secret)

    walk(document, 0, False)
    return members[:MAX_JSON_MEMBERS]


#: The plain fields that can be the user of an HTTP Basic pair, by name with case, underscores and dashes ignored
USER_FIELDS = frozenset({'user', 'username', 'login', 'readuser', 'clientid', 'email', 'clientemail', 'account'})


def user_values(fields: Mapping[str, Any], secret_names: Iterable[str]) -> List[str]:
    """
    The plain fields of a fetch that can be the user of an HTTP Basic pair (:data:`USER_FIELDS`).

    Only these are paired with the secrets (:func:`handed_forms`): pairing every plain field (a host, a port, a
    region) with every secret would multiply the held forms for pairs no client sends.

    Args:
        fields: The fields handed out, by name.
        secret_names: The names of those that are secret.

    Returns:
        The user-like plain values.
    """
    secret = set(secret_names)
    return [
        value
        for name, value in fields.items()
        if name not in secret and re.sub(r'[_\-]', '', str(name)).lower() in USER_FIELDS
    ]


def handed_forms(secrets: Iterable[Any], users: Iterable[Any]) -> List[str]:
    """
    Everything one fetch's secrets may appear as, before encoding: each secret, each string member of one that is a
    JSON document (:func:`json_members`), each line of a multi-line one (:func:`lines_of`), and each user-like field
    paired with each secret as an HTTP Basic pair (:func:`basic_form`). :func:`register_values` holds each of them in
    every form of :data:`FORMS`.

    A pair is formed with the secrets as handed out, never with a JSON member or a line of one: a client sends a
    connection's password as the password, not a member of its key file.

    Args:
        secrets: The secret values handed out.
        users: The user-like plain values handed out (:func:`user_values`).

    Returns:
        The values to register.
    """
    given = list(dict.fromkeys(value for value in secrets if isinstance(value, str) and value))
    members: List[str] = []
    json_given: List[str] = []
    non_json_given: List[str] = []
    for value in given:
        found = json_members(value)
        if found:
            members.extend(found)
            json_given.append(value)
        else:
            non_json_given.append(value)
    pairing = {
        value
        for value in users
        if isinstance(value, str) and value and '\n' not in value and len(value) <= MAX_BASIC_USER
    }
    values: List[str] = list(dict.fromkeys(given + members))
    seen_lines: Set[str] = set()
    # Extract every distinct qualifying line per individual secret (members and non-JSON secrets first) so
    # multi-cert PEM bundles, RSA-8192 keys, and multi-member JSON secrets keep every secret body line masked.
    for secret in list(dict.fromkeys(members + non_json_given + json_given)):
        for line in lines_of(secret):
            if line not in seen_lines:
                seen_lines.add(line)
                values.append(line)
    for secret in given:
        # Every secret as handed out is paired, a multi-line one too: a one-line password may hold a literal
        # backslash-n, which reads as a JSON-escaped break, and it must still be masked in a Basic header. A user
        # equal to the secret is paired too: the pair's base64 holds neither value's own form
        values.extend(basic_form(user, secret) for user in pairing)
    return [value for value in values if value]


#: Prefix length indexed by each per-control RE2 literal Set: short enough to keep every shard's DFA small and fast
#: to compile, long enough to avoid false-positive prefix hits on ordinary text.
_MATCHER_PREFIX = 24

#: Maximum distinct prefixes per RE2 Set shard so compilation and DFA states stay well within :data:`_MATCHER_MAX_MEM`.
_MATCHER_SHARD = 2048

#: RE2 memory budget per shard (16 MiB): 2,048 literal prefixes of <=24 chars need at most ~49k states (<5 MiB).
_MATCHER_MAX_MEM = 16 * 1024 * 1024

#: Exceptions from RE2 or UTF-8 encoding (e.g. lone surrogates) that fall back to the plain Python substring scan.
_MATCHER_ERRORS: Tuple[type, ...] = (
    (_re2.error, UnicodeEncodeError, ValueError) if _re2 is not None else (UnicodeEncodeError, ValueError)
)


class _Matcher:
    """
    Per-control literal multi-pattern prefilter backed by sharded ``re2.Set`` instances.

    Owned by :class:`_Held` (or the epoch-invalidated :data:`_merged_cache`, never placed in ``re._cache``) and freed
    when the control is dropped. ``Set.Match`` runs in C++ with the GIL released, returning candidate forms whose exact
    spans are then located by :func:`held_spans`.
    """

    __slots__ = ('min_len', '_shards')

    def __init__(self, min_len: int, shards: Tuple[Tuple[Any, Tuple[Tuple[str, ...], ...]], ...]) -> None:
        self.min_len = min_len
        self._shards = shards

    def candidates(self, encoded: bytes) -> List[str]:
        found: List[str] = []
        for re2_set, groups in self._shards:
            hits = re2_set.Match(encoded)
            if hits:
                for idx in hits:
                    found.extend(groups[idx])
        return found


class _Forms(list):
    """A longest-first list of held forms carrying the per-control :class:`_Matcher` instances that index them."""

    __slots__ = ('_matchers', '_min_len')

    def __init__(self, items: Iterable[str], matchers: Optional[Tuple[_Matcher, ...]]) -> None:
        super().__init__(items)
        self._matchers = matchers
        self._min_len = min((m.min_len for m in matchers), default=MIN_LENGTH) if matchers else MIN_LENGTH


def _compile_matcher(ordered: List[str]) -> Optional[_Matcher]:
    """Build a :class:`_Matcher` for ``ordered`` (longest-first); None if RE2 is unavailable or cannot encode a form."""
    if _re2 is None or not ordered:
        return None
    by_prefix: Dict[str, List[str]] = {}
    for form in ordered:
        by_prefix.setdefault(form[:_MATCHER_PREFIX], []).append(form)
    items = list(by_prefix.items())
    shards: List[Tuple[Any, Tuple[Tuple[str, ...], ...]]] = []
    try:
        for offset in range(0, len(items), _MATCHER_SHARD):
            chunk = items[offset : offset + _MATCHER_SHARD]
            opts = _re2.Options()
            opts.literal = True
            opts.log_errors = False
            opts.max_mem = _MATCHER_MAX_MEM
            re2_set = _re2.Set.SearchSet(opts)
            groups: List[Tuple[str, ...]] = []
            for prefix, group in chunk:
                re2_set.Add(prefix.encode('utf-8'))
                groups.append(tuple(group))
            re2_set.Compile()
            shards.append((re2_set, tuple(groups)))
    except _MATCHER_ERRORS:
        return None
    return _Matcher(len(ordered[-1]), tuple(shards))


def _ensure_matcher(
    held: '_Held', ordered: List[str], compiled: Optional[Tuple[List[str], Optional[_Matcher]]]
) -> Optional[_Matcher]:
    """Return the cached :class:`_Matcher` for ``ordered``, compiling it lock-free if needed."""
    if compiled is not None and compiled[0] is ordered:
        return compiled[1]
    matcher = _compile_matcher(ordered)
    if held.ordered is ordered:
        held.compiled = (ordered, matcher)
    return matcher


@dataclass
class _Held:
    """
    One control's held forms.

    Attributes:
        groups: Each fetch's forms, oldest first. A fetch handing out the same forms again moves its group last.
        counts: How many groups hold each form, so a form two groups share goes with the last of them.
        ordered: Every held form, longest first. Replaced, never changed in place, so a reader holding it is safe;
            maintained in longest-first order as forms come and go.
        groups_key: Frozen set of held groups, used to collapse controls holding identical keys in :func:`_snapshot`.
        compiled: Cached ``(ordered, matcher)`` pair matching the current ``ordered`` list identity.
    """

    groups: 'OrderedDict[FrozenSet[str], None]' = field(default_factory=OrderedDict)
    counts: Dict[str, int] = field(default_factory=dict)
    ordered: List[str] = field(default_factory=list)
    groups_key: FrozenSet[FrozenSet[str]] = field(default_factory=frozenset)
    compiled: Optional[Tuple[List[str], Optional[_Matcher]]] = None


#: The held forms, per control
_held: Dict[str, _Held] = {}
_lock = threading.Lock()

#: Bounded cache of deduplicated multi-control snapshots, cleared on any registry mutation or control drop so no
#: evicted or dropped control's forms ever linger here.
_MAX_MERGED_CACHE = 64
_merged_cache: Dict[FrozenSet[int], _Forms] = {}
_cache_epoch = 0


def _invalidate_merged_cache() -> None:
    """Clear cached multi-control snapshots; the caller holds ``_lock``."""
    global _cache_epoch
    _cache_epoch += 1
    _merged_cache.clear()


#: The engines each control held whose output may still quote its values, and the controls that ended meanwhile
_pins: Dict[str, Set[str]] = {}
_retired: Set[str] = set()

#: The engine events whose text is a log, a trace, an error, a status shown as text or the engine's exit, and the
#: members of each that hold it. Pipeline data (data frames, node-to-UI messages, a request's answer) is never
#: masked, and neither is ``apaevt_status_info``: its values are consumed by what reads them (a port, an address),
#: not shown, and masking could change them
TEXT_MEMBERS: Dict[str, Tuple[str, ...]] = {
    'apaevt_status_message': ('message',),
    'apaevt_status_warning': ('message',),
    'apaevt_status_error': ('message',),
    'apaevt_status_object': ('object',),
    'apaevt_status_download': ('info',),
    'apaevt_status_user': ('notes',),
    'apaevt_trace': ('trace',),
    'apaevt_exit': ('message',),
    'output': ('output',),
}


def _longest_first(form: str) -> int:
    """The order held forms are kept in: longer first, so a longer form is masked before a shorter one inside it."""
    return -len(form)


def _remove_group(held: _Held, forms: FrozenSet[str]) -> None:
    """Let go of one group's forms; a form another group still holds stays. The caller holds the lock."""
    gone = set()
    for form in forms:
        left = held.counts[form] - 1
        if left:
            held.counts[form] = left
        else:
            del held.counts[form]
            gone.add(form)
    if gone:
        # A filter keeps the order: nothing is sorted
        held.ordered = [form for form in held.ordered if form not in gone]
        held.compiled = None


def collect_forms(values: Iterable[Any]) -> FrozenSet[str]:
    """
    Every encoded form of ``values`` (:func:`forms_of`), ready to register with :func:`register_forms`.

    Pure and lock-free, so callers on an event loop can run it in a worker thread before registering.
    """
    forms: Set[str] = set()
    for value in values:
        forms |= forms_of(value)
    return frozenset(forms)


def register_forms(control_key: str, group: FrozenSet[str]) -> None:
    """
    Hold a precomputed group of forms (from :func:`collect_forms`) for ``control_key``.

    One fetch's forms are one group, kept while the control's values are. A control keeps at most
    :data:`MAX_GROUPS_PER_CONTROL` groups; past it the oldest goes.
    """
    if not group or not control_key:
        return
    with _lock:
        held = _held.setdefault(control_key, _Held())
        if group in held.groups:
            # The same values handed out again: the group moves to the newest place
            held.groups.move_to_end(group)
            return
        held.groups[group] = None
        new = [form for form in group if form not in held.counts]
        for form in group:
            held.counts[form] = held.counts.get(form, 0) + 1
        changed = False
        if new:
            # A new list, so a reader holding the old one is never changed under it; Timsort merges the
            # already-sorted held.ordered with new in C without O(M^2) insertions
            ordered = held.ordered + new
            ordered.sort(key=len, reverse=True)
            held.ordered = ordered
            held.compiled = None
            changed = True
        while len(held.groups) > MAX_GROUPS_PER_CONTROL:
            oldest = next(iter(held.groups))
            del held.groups[oldest]
            _remove_group(held, oldest)
            changed = True
        held.groups_key = frozenset(held.groups)
        if changed:
            _invalidate_merged_cache()


def register_values(control_key: str, values: Iterable[Any]) -> None:
    """
    Hold the values a fetch handed out, so the logs, traces, statuses and errors of the control's engines mask them.

    One fetch's forms are one group, kept while the control's values are. A control keeps at most
    :data:`MAX_GROUPS_PER_CONTROL` groups; past it the oldest goes.

    Args:
        control_key: The control the fetch was answered for.
        values: The values handed out (:func:`handed_forms`); each is held in every form of :data:`FORMS`.
    """
    if not control_key:
        return
    register_forms(control_key, collect_forms(values))


def _keys(control_keys: Iterable[str]) -> Tuple[str, ...]:
    """
    The control keys as a tuple, the operator's group (:data:`OPERATOR_KEY`) always among them.

    One key given as text is that one key, never its characters. The operator's outbound credentials are in every
    engine and reach every control's clients, so every text is masked with them, whichever controls it belongs to.
    """
    keys = (control_keys,) if isinstance(control_keys, str) else tuple(control_keys)
    return keys if OPERATOR_KEY in keys else (*keys, OPERATOR_KEY)


#: The group the operator's own outbound credentials are held in, read beside every control's (:func:`_keys`)
OPERATOR_KEY = 'operator:outbound'

#: The proxy variables of the server's own environment whose passwords join the operator's group, in either case
AMBIENT_PROXY_VARIABLES = frozenset({'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'})


def proxy_login(url: Any) -> Optional[Tuple[str, str]]:
    """
    The user and password a proxy URL carries, decoded; None for a URL with no password, or one that does not parse.

    Args:
        url: A proxy URL (``http://user:password@host:port``).

    Returns:
        ``(user, password)``, or None.
    """
    if not isinstance(url, str) or '@' not in url:
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip())
        user, password = parts.username, parts.password
    except ValueError:
        return None
    if not password:
        return None
    return urllib.parse.unquote(user or ''), urllib.parse.unquote(password)


def register_operator(proxy_auth: str, environ: Mapping[str, str]) -> None:
    """
    Hold the operator's outbound proxy password, and those of the server's ambient proxy variables, for every control.

    Called once when the server starts; a later call replaces the group (a restart reads the setting again).

    Args:
        proxy_auth: The outbound setting's ``user:password`` as the server holds it (percent-encoded); '' for none.
        environ: The server's environment, for ``HTTP_PROXY``, ``HTTPS_PROXY`` and ``ALL_PROXY`` in either case.
    """
    logins: List[Tuple[str, str]] = []
    if proxy_auth and ':' in proxy_auth:
        user, _, password = proxy_auth.partition(':')
        logins.append((urllib.parse.unquote(user), urllib.parse.unquote(password)))
    for name, value in environ.items():
        if str(name).upper() in AMBIENT_PROXY_VARIABLES:
            login = proxy_login(value)
            if login is not None:
                logins.append(login)
    values: List[str] = []
    for user, password in logins:
        values.extend(handed_forms([password], [user] if user else []))
        # The re-quoted spelling is a form of every value (FORMS); here it is a value too, held in every other form:
        # the proxy URL an error quotes may itself sit inside a repr or a JSON string, which escape what yarl kept
        values.append(_yarl_requoted(password))
        # A proxy URL with no user (http://:password@host) still gets a Basic header from aiohttp, over ':password';
        # basic_form pairs only a named user, so the empty-user pair is held here
        if not user and password:
            values.append(f':{password}')
        # handed_forms pairs only what looks like a user among a fetch's fields (one line, up to MAX_BASIC_USER), but
        # a proxy URL's user is a user whatever it holds: of any length, or with a line break or tab percent-encoded
        # in it. The client base64-encodes the pair into its Basic header all the same, so the pair is held here
        if user and password:
            values.append(f'{user}:{password}')
    with _lock:
        if _held.pop(OPERATOR_KEY, None) is not None:
            _invalidate_merged_cache()
    register_values(OPERATOR_KEY, values)


def _holds_any(control_keys: Sequence[str]) -> bool:
    """Whether any of the named controls holds a form (a quick, TOCTOU-safe test before any text is walked)."""
    return any((held := _held.get(key)) is not None and bool(held.counts) for key in control_keys)


def holds_any(control_keys: Iterable[str]) -> bool:
    """Whether any of the named controls (or the operator's group) holds a form: lock-free truthiness check."""
    return _holds_any(_keys(control_keys))


def _snapshot(control_keys: Sequence[str]) -> List[str]:
    """
    The held forms of the named controls, longest first and deduplicated, taken once for a whole event.

    Controls holding the exact same set of groups collapse before merging (common on a shared engine where N
    controls use the same connection), and distinct multi-control merges are deduplicated and cached until any
    control's forms change or are dropped.
    """
    with _lock:
        epoch = _cache_epoch
        seen_groups: Set[FrozenSet[FrozenSet[str]]] = set()
        entries: List[Tuple[_Held, List[str], Optional[Tuple[List[str], Optional[_Matcher]]]]] = []
        for key in control_keys:
            held = _held.get(key)
            if held is None or not held.ordered:
                continue
            if held.groups_key in seen_groups:
                continue
            seen_groups.add(held.groups_key)
            entries.append((held, held.ordered, held.compiled))
        if len(entries) > 1:
            cache_key = frozenset(id(ordered) for _, ordered, _ in entries)
            cached = _merged_cache.get(cache_key)
            if cached is not None:
                return cached
    if not entries:
        return []
    if len(entries) == 1:
        held, ordered, compiled = entries[0]
        matcher = _ensure_matcher(held, ordered, compiled)
        return _Forms(ordered, (matcher,) if matcher is not None else None)
    merged = list(dict.fromkeys(heapq.merge(*(ordered for _, ordered, _ in entries), key=_longest_first)))
    matcher = _compile_matcher(merged)
    result = _Forms(merged, (matcher,) if matcher is not None else None)
    with _lock:
        if _cache_epoch == epoch:
            if len(_merged_cache) >= _MAX_MERGED_CACHE:
                _merged_cache.clear()
            _merged_cache[cache_key] = result
    return result


def _mask_with(text: str, forms: Sequence[str]) -> str:
    """
    ``text`` with every occurrence of every form masked, in one pass over the original text.

    Each form's occurrences are found as spans of the ORIGINAL text, overlapping and adjacent spans are merged, and
    the text is cut once (:func:`held_spans`). Replacing form by form would let the first replacement destroy an
    overlapping (not containing) occurrence of another, leaving part of it showing.
    """
    spans = held_spans(text, forms)
    if not spans:
        return text
    return replace_spans(text, spans, lambda _held: MASK)


def replace_spans(
    text: str, spans: Sequence[Tuple[int, int]], held: Callable[[str], str], between: Callable[[str], str] = str
) -> str:
    """
    ``text`` with each of ``spans`` (merged, in order) replaced by ``held(its text)`` and the rest by ``between``.

    The one cut both the client's copy (``held`` gives :data:`MASK`) and the stored copy (``held`` seals, ``between``
    escapes: ``run_log_seal``) are made with, from one scan (:func:`held_spans`).

    Args:
        text: The original text.
        spans: Merged, sorted ``(start, end)`` spans of it.
        held: What a span's text becomes.
        between: What the text between spans becomes (as it is, by default).

    Returns:
        The new text.
    """
    pieces: List[str] = []
    cursor = 0
    for start, end in spans:
        pieces.append(between(text[cursor:start]))
        pieces.append(held(text[start:end]))
        cursor = end
    pieces.append(between(text[cursor:]))
    return ''.join(pieces)


def held_spans(text: str, forms: Sequence[str]) -> List[Tuple[int, int]]:
    """
    Where held forms occur in ``text``: merged ``(start, end)`` spans of the original text, in order; none is empty.

    When ``forms`` carries compiled per-control RE2 matchers (:class:`_Forms`), a single C++ multi-pattern pass
    (releasing the GIL) identifies the candidate forms present in ``text`` before locating their exact spans.

    The scan of one form is linear in the text, however its occurrences overlap. A run of occurrences one period
    apart (a value that repeats itself, in a line that repeats it) grows by the form's period, comparing only the
    characters it adds, and the next search starts where an occurrence could still reach past the span so far:
    any occurrence starting earlier ends inside it. Searching again one character after every match would cost a
    whole comparison of the form for each character of such a run.
    """
    if not forms or not text:
        return []
    scan: Sequence[str] = forms
    if isinstance(forms, _Forms) and forms._matchers is not None:
        if len(text) < forms._min_len:
            return []
        try:
            encoded = text.encode('utf-8')
            if len(forms._matchers) == 1:
                candidates = forms._matchers[0].candidates(encoded)
            else:
                candidates = []
                for matcher in forms._matchers:
                    if len(text) >= matcher.min_len:
                        hits = matcher.candidates(encoded)
                        if hits:
                            candidates.extend(hits)
        except _MATCHER_ERRORS:
            scan = forms
        else:
            if not candidates:
                return []
            scan = candidates
    spans: List[Tuple[int, int]] = []
    for form in scan:
        start = text.find(form)
        if start == -1:
            # Most lines hold none of the forms: one search each, and nothing more per form
            continue
        size = len(form)
        period = 0
        while start != -1:
            end = start + size
            if not period:
                # Only for a form that occurs here: no held value is kept in any cache
                period = _period(form)
            if period < size:
                # What each next occurrence adds; whole blocks of periods first, so a short period is no slow loop
                added = form[size - period :]
                block = added * max(1, _RUN_BLOCK // period)
                while text.startswith(block, end):
                    end += len(block)
                while text.startswith(added, end):
                    end += period
            spans.append((start, end))
            start = text.find(form, max(start + 1, end - size + 1))
    if not spans:
        return spans
    spans.sort()
    merged: List[Tuple[int, int]] = []
    span_start, span_end = spans[0]
    for start, end in spans[1:]:
        if start <= span_end:
            span_end = max(span_end, end)
            continue
        merged.append((span_start, span_end))
        span_start, span_end = start, end
    merged.append((span_start, span_end))
    return merged


#: How many characters :func:`_mask_with` compares at once while a run of occurrences one period apart continues
_RUN_BLOCK = 4096


def _period(form: str) -> int:
    """
    The form's smallest period: the least shift at which it matches itself (its length when it matches at none).

    Two occurrences of a form closer than its length overlap, and their distance is a period of the form. Read from
    the longest proper prefix that is also a suffix (the prefix function), in one pass over the form.
    """
    border = [0] * len(form)
    length = 0
    for index in range(1, len(form)):
        while length and form[index] != form[length]:
            length = border[length - 1]
        if form[index] == form[length]:
            length += 1
        border[index] = length
    return len(form) - (border[-1] if form else 0)


def _mask_cut_tail(text: str, forms: Sequence[str]) -> str:
    """
    ``text`` with every held form masked, and a tail that is the start of one: what a cut through a value leaves.

    A trace over its cap ships a preview cut at a byte count, and the engine cuts a lane's text in a trace at its own
    limit (:data:`ENGINE_TRACE_TEXT_BYTES`); either cut can fall inside a held value, and the part before the cut is
    no whole form, so :func:`_mask_with` cannot see it. The longest tail of :data:`MIN_TAIL` characters or more that
    begins a held form is masked. A shorter tail of a cut value is left showing.

    The tail is read in the text as it arrived, and the whole forms and the tail are cut in one pass
    (:func:`replace_spans`): a held value masked first could cover the start of a longer one the cut split, or end
    inside it, and leave the rest of that value showing.

    Each form costs one search of the text's end for the form's first :data:`MIN_TAIL` characters, and a comparison
    only where they are found: this runs on every text the engine cut, and most hold the start of no form.

    Args:
        text: The cut text as it arrived, nothing in it masked.
        forms: The held forms.

    Returns:
        The text, each held form and the tail replaced by :data:`MASK`; the text itself when it holds neither.
    """
    return _mask_with_ends(text, forms, 0, _cut_tail(text, forms))


def _mask_cut_ends(text: str, forms: Sequence[str]) -> str:
    """
    As :func:`_mask_cut_tail`, for a text that may also begin inside a held value: the last bytes kept of a longer one.

    A head of :data:`MIN_TAIL` characters or more that ends a held form is masked as well (:func:`_cut_head`). As a
    multi-line value is held whole with its real line breaks, this masks what of it a text begins with, its short
    lines included, which line by line are held only from :data:`MIN_LINE_LENGTH` characters.

    Args:
        text: The text as it was read, nothing in it masked.
        forms: The held forms.

    Returns:
        The text, each held form, the head and the tail replaced by :data:`MASK`; the text itself when it holds none.
    """
    return _mask_with_ends(text, forms, _cut_head(text, forms), _cut_tail(text, forms))


def _mask_with_ends(text: str, forms: Sequence[str], head: int, tail: int) -> str:
    """
    ``text`` with every held form masked, and its first ``head`` and last ``tail`` characters, in one pass.

    Args:
        text: The text as it arrived, nothing in it masked.
        forms: The held forms.
        head: How many characters at the text's start end a held form; 0 for none.
        tail: How many characters at the text's end begin a held form; 0 for none.

    Returns:
        The text with those spans replaced by :data:`MASK`; the text itself when there is none.
    """
    # The whole forms and the ends as spans of the text as it arrived; an end takes in every whole form that reaches
    # it, so the spans stay merged for the one cut
    spans = held_spans(text, forms)
    if head:
        end = head
        while spans and spans[0][0] <= end:
            end = max(end, spans.pop(0)[1])
        spans.insert(0, (0, end))
    if tail:
        start = len(text) - tail
        while spans and spans[-1][1] >= start:
            start = min(start, spans.pop()[0])
        spans.append((start, len(text)))
    return replace_spans(text, spans, lambda _held: MASK) if spans else text


def _cut_tail(text: str, forms: Sequence[str]) -> int:
    """
    How long the longest tail of ``text`` is that begins a held form, :data:`MIN_TAIL` characters or more; 0 for none.

    Args:
        text: The cut text.
        forms: The held forms.

    Returns:
        The tail's length in characters.
    """
    best = 0
    for form in forms:
        # A tail is a proper start of the form, so it is at most one character shorter than the form: only that much
        # of the text's end can hold one, and only a tail longer than the best found so far is of interest
        reach = min(len(form) - 1, len(text))
        if reach < MIN_TAIL or reach <= best:
            continue
        window = text[len(text) - reach :]
        head = form[:MIN_TAIL]
        # Each place the form's first characters occur in the window is a candidate, leftmost (longest) first; the
        # first that matches the form all the way to the text's end is this form's longest tail
        at = window.find(head)
        while at != -1 and reach - at > best:
            if form.startswith(window[at:]):
                best = reach - at
                break
            at = window.find(head, at + 1)
    return best


def _cut_head(text: str, forms: Sequence[str]) -> int:
    """
    How long the longest head of ``text`` is that ends a held form, :data:`MIN_TAIL` characters or more; 0 for none.

    The mirror of :func:`_cut_tail`, for a text that begins inside a value.

    Args:
        text: The text that may begin inside a value.
        forms: The held forms.

    Returns:
        The head's length in characters.
    """
    best = 0
    for form in forms:
        # A head is a proper end of the form, so it is at most one character shorter than the form
        reach = min(len(form) - 1, len(text))
        if reach < MIN_TAIL or reach <= best:
            continue
        window = text[:reach]
        tail = form[-MIN_TAIL:]
        # Each place the form's last characters occur in the window is a candidate, rightmost (longest) first; the
        # first whose head of the text ends the form is this form's longest head
        at = window.rfind(tail)
        while at != -1 and at + MIN_TAIL > best:
            if form.endswith(window[: at + MIN_TAIL]):
                best = at + MIN_TAIL
                break
            at = window.rfind(tail, 0, at + MIN_TAIL - 1)
    return best


#: The shortest tail (:func:`_cut_tail`) or head (:func:`_cut_head`) of a cut value that is masked: shorter would mask
#: ordinary ends of a cut text
MIN_TAIL = 4

#: How many bytes of UTF-8 the engine keeps of a text or table lane's payload in a trace at the FULL level. It cuts
#: there and flags nothing: this mirrors the literal ``2000`` of ``substr(0, 2000)`` in ``Binder::writeText`` and
#: ``Binder::writeTable`` (packages/server/engine-lib/engLib/store/core/binder.cpp), a count of bytes of 8-bit text
ENGINE_TRACE_TEXT_BYTES = 2000

#: The members of a trace's ``data`` the engine cuts at :data:`ENGINE_TRACE_TEXT_BYTES`: the lane's own name
ENGINE_CUT_MEMBERS = ('text', 'table')


def _engine_cut_members(trace: Any) -> List[str]:
    """
    The members of a trace's ``data`` that are as long as the engine leaves a text it cut.

    The engine cuts at a byte count and says nothing, so a text of exactly :data:`ENGINE_TRACE_TEXT_BYTES` bytes of
    UTF-8 is read as cut (one that happened to be that long is read so too). The cut can fall inside a character's
    bytes; such a line is not valid UTF-8, the transport that reads the engine's output drops it whole, and it never
    arrives here, so every cut text that does arrive has exactly that many bytes.

    Args:
        trace: An ``apaevt_trace`` event's ``trace``, before masking (masking changes a text's length).

    Returns:
        The names, of :data:`ENGINE_CUT_MEMBERS`; none for a trace with no such text.
    """
    data = trace.get('data') if isinstance(trace, dict) else None
    if not isinstance(data, dict):
        return []
    cut: List[str] = []
    for name in ENGINE_CUT_MEMBERS:
        text = data.get(name)
        # A character is one to four bytes of UTF-8, so only a text within those bounds is worth encoding to count
        if not isinstance(text, str) or not len(text) <= ENGINE_TRACE_TEXT_BYTES <= 4 * len(text):
            continue
        if len(text.encode('utf-8')) == ENGINE_TRACE_TEXT_BYTES:
            cut.append(name)
    return cut


def _walk(value: Any, forms: Sequence[str], leaf: Optional[Callable[[str], str]] = None) -> Any:
    """``value`` with every text inside it masked: mappings' keys and values, and lists, walked."""
    mask_val = leaf or (lambda text: _mask_with(text, forms) if text else text)
    if isinstance(value, str):
        return mask_val(value)
    if not isinstance(value, (Mapping, list)):
        return value
    root: Any = {} if isinstance(value, Mapping) else [None] * len(value)
    active: Set[int] = {id(value)}
    stack: List[Tuple[Any, Any, Any]] = [
        (value, root, iter(value.items()) if isinstance(value, Mapping) else enumerate(value))
    ]
    while stack:
        src, dst, it = stack[-1]
        try:
            key_or_idx, item = next(it)
        except StopIteration:
            stack.pop()
            active.discard(id(src))
            continue
        out_key = (
            _mask_with(key_or_idx, forms)
            if isinstance(src, Mapping) and isinstance(key_or_idx, str) and key_or_idx
            else key_or_idx
        )
        if isinstance(item, str):
            dst[out_key] = mask_val(item)
        elif isinstance(item, (Mapping, list)):
            item_id = id(item)
            if item_id in active:
                raise ValueError('cyclic container in credential_scrub._walk')
            child: Any = {} if isinstance(item, Mapping) else [None] * len(item)
            dst[out_key] = child
            active.add(item_id)
            stack.append((item, child, iter(item.items()) if isinstance(item, Mapping) else enumerate(item)))
        else:
            dst[out_key] = item
    return root


def mask(text: Any, control_keys: Iterable[str]) -> Any:
    """
    ``text`` with every form held for the named controls masked (one pass over the text: :func:`_mask_with`).

    Never raises, and never returns text it could not mask: a text that cannot be masked reads :data:`WITHHELD`.

    Args:
        text: A log line, a trace's text, a status's text or an error's text. Anything that is not text is
            returned as it is.
        control_keys: The controls whose runs the text may belong to: the controls the engine that wrote it holds.
            Never every control on the server, so no control's values are tried against another's text.

    Returns:
        The text, each held form replaced by :data:`MASK`.
    """
    if not isinstance(text, str) or not text:
        return text
    try:
        keys = _keys(control_keys)
        if not _holds_any(keys):
            return text
        return _mask_with(text, _snapshot(keys))
    except Exception:
        return WITHHELD


def mask_cut(text: Any, control_keys: Iterable[str]) -> Any:
    """
    As :func:`mask`, for a text that may begin or end inside a held value: the last bytes kept of a longer output, a read
    cut short, or a process killed while it wrote.

    A head of :data:`MIN_TAIL` characters or more that ends a held form, and a tail as long that begins one, are masked
    too (:func:`_mask_cut_ends`).

    Args:
        text: The text as it was read. Anything that is not text is returned as it is.
        control_keys: As :func:`mask`.

    Returns:
        The text, each held form and such a head and tail replaced by :data:`MASK`; :data:`WITHHELD` when it cannot be
        masked.
    """
    if not isinstance(text, str) or not text:
        return text
    try:
        return _mask_cut_ends(text, _snapshot(_keys(control_keys)))
    except Exception:
        return WITHHELD


def mask_strings(value: Any, control_keys: Iterable[str]) -> Any:
    """
    ``value`` with every text value inside it masked: mappings' keys and values, and lists, walked.

    The held forms are taken once for the whole value (one lock and one merge, :func:`_snapshot`), never per string.

    Args:
        value: A text-bearing member of an event (a trace's payload, a status's notes).
        control_keys: As :func:`mask`.

    Returns:
        The masked copy; numbers, flags and bytes as they are. A member that cannot be walked reads :data:`WITHHELD`.
    """
    keys = _keys(control_keys)
    if not _holds_any(keys):
        return value
    try:
        return _walk(value, _snapshot(keys))
    except Exception:
        return WITHHELD


def mask_errors(body: Any, control_keys: Iterable[str]) -> Any:
    """
    ``body`` with the reply's own failure text masked; everything else as it is.

    A successful response can carry a failure's text in exactly two places: a close's ``error`` (the object's
    completion error, at the top of the body) and a tool call's result's ``error`` (``body['result']['error']``,
    the node's own account of what went wrong). Either may quote a credential a fetch handed out. Nothing else is
    touched: the rest of a body is the pipeline's output, where a field that happens to be named ``error`` is data.

    Args:
        body: A successful response's body.
        control_keys: As :func:`mask`: the frame's own control.

    Returns:
        The body, those two members masked in new containers (the body itself is not changed).
    """
    keys = _keys(control_keys)
    if not isinstance(body, Mapping) or not _holds_any(keys):
        return body
    masked = dict(body)
    try:
        forms = _snapshot(keys)
        if 'error' in masked:
            masked['error'] = _walk(masked['error'], forms)
        result = masked.get('result')
        if isinstance(result, Mapping) and 'error' in result:
            masked['result'] = {**result, 'error': _walk(result['error'], forms)}
    except Exception:
        if 'error' in masked:
            masked['error'] = WITHHELD
        if isinstance(masked.get('result'), Mapping) and 'error' in masked['result']:
            masked['result'] = {**masked['result'], 'error': WITHHELD}
    return masked


#: The code of an answer that could not be masked: it is refused, never sent as it was
MASKING_FAILED = 'masking_failed'


class MaskingFailed(Exception):
    """An answer (or a member of it) could not be masked; the caller refuses it with :data:`MASKING_FAILED`."""


def held_forms(control_keys: Iterable[str]) -> List[str]:
    """
    The forms held for the named controls, longest first: one lock and one merge (``[]`` when none holds any).

    Args:
        control_keys: The controls whose values apply.

    Returns:
        The forms.
    """
    keys = _keys(control_keys)
    if not _holds_any(keys):
        return []
    forms = _snapshot(keys)
    if isinstance(forms, _Forms):
        return _Forms(forms, forms._matchers)
    return list(forms)


#: Matches leading JSON whitespace (RFC 8259) followed by '{' or '[' without copying the string via ``lstrip()``.
_JSON_OPEN = re.compile(r'[ \t\r\n]*[{\[]')


def _odd_backslashes(text: str, pos: int) -> bool:
    """Whether an odd run of backslashes immediately precedes ``pos`` (without slicing ``text[:pos]``)."""
    count = 0
    while pos > 0 and text[pos - 1] == '\\':
        count += 1
        pos -= 1
    return bool(count & 1)


def _mask_json_spans(text: str, spans: Sequence[Tuple[int, int]], forms: Sequence[str]) -> str:
    """Mask ``text`` using precomputed non-empty ``spans``, preserving valid JSON on escape collisions."""
    masked = replace_spans(text, spans, lambda _held: MASK)
    # Only an escape collision (every match starting after an odd run of backslashes, turning e.g. \n into \***)
    # requires falling back to parsing and walking the JSON document.
    if not all(_odd_backslashes(text, start) for start, _end in spans):
        return masked
    try:
        json.loads(masked)
        return masked
    except ValueError:
        try:
            parsed = json.loads(text)
        except ValueError:
            return masked
        return json.dumps(_walk(parsed, forms), separators=(',', ':'), ensure_ascii=False)


def _mask_json_text(text: str, forms: Sequence[str]) -> str:
    """
    A member that holds JSON text, masked so it stays JSON: as text when that still parses, else parsed and walked.

    Every held form is a value's content without its quotes, so masking the text leaves it JSON almost always. The
    one way it does not: a form matching from the second character of an escape the value is not part of (a value
    starting ``n`` right after an escaped newline), leaving ``\\***``. Then the parsed value is walked and written
    again, which cannot break it. Any other text that no longer parses once masked (a held value that is itself JSON,
    masked whole) is answered as the masked text: no longer JSON, never the value.
    """
    spans = held_spans(text, forms)
    if not spans:
        return text
    return _mask_json_spans(text, spans, forms)


def mask_answer(body: Any, forms: Sequence[str]) -> Any:
    """
    A data request's whole answer as the client is served it: every held value of the frame's control ``***``.

    The answer is pipeline output and is never stored; masking it here is the server-to-client boundary for it.
    Mappings' keys and values, and lists, are walked, numbers and flags as they are. A string member that held
    JSON text before masking holds JSON after (:func:`_mask_json_text`).

    Args:
        body: The engine's answer body.
        forms: The frame's own control's held forms (:func:`held_forms`), read once by the caller: the same forms
            decide whether to mask and what to mask, so a release between the two never leaves the answer bare.

    Returns:
        The masked copy (the body itself when there are no forms).

    Raises:
        MaskingFailed: Any member could not be masked: the answer must not go out as it was.
    """
    if not forms:
        return body

    def mask_leaf(text: str) -> str:
        if not text:
            return text
        spans = held_spans(text, forms)
        if not spans:
            return text
        if _JSON_OPEN.match(text) is not None:
            return _mask_json_spans(text, spans, forms)
        return replace_spans(text, spans, lambda _held: MASK)

    try:
        return _walk(body, forms, leaf=mask_leaf)
    except Exception as e:
        raise MaskingFailed(type(e).__name__) from None


#: The member the stdio reader sets on an ``output`` event that is a piece of one node line the engine's output sink
#: cut (its ``>CUT`` frame): True on a piece the sink ended itself, the node's line going on in the next piece of the
#: same stream; False on the last piece, which the node's own newline ended. A plain line has no such member.
#: :func:`mask_event` takes it off: it is the server's own, and no reader is sent it
OUTPUT_CUT = 'cut'


def _mask_piece(text: str, goes_on: bool, forms: Sequence[str], cuts: Dict[str, str], stream: str) -> str:
    """
    One piece of a node line the engine's output sink cut, masked across the cut.

    The line's text before this piece (``cuts[stream]``, kept by the piece before) is read in front of it, so the
    rest of a value that started there is masked at this piece's head, and a whole value inside the piece is masked
    as on any line. A piece the line goes on after has its tail masked at once when that tail, read with the carry,
    begins a held form (as a cut trace text's is, :func:`_mask_cut_tail`): nothing is held back waiting for the rest.
    The end of such a piece becomes the stream's carry, as long as the longest form less one character (what a value
    the next cut splits can have left here); the last piece drops it.

    Args:
        text: The piece as the reader delivered it, ending in the newline the reader gave it.
        goes_on: Whether the sink ended the piece and the node's line goes on in the next piece of the stream.
        forms: The held forms, longest first.
        cuts: The engine's carry per stream, changed in place.
        stream: The piece's stream (the output event's category).

    Returns:
        The piece, each held form and each part of one the cut split replaced by :data:`MASK`.
    """
    # The newline the reader ended the piece with is no part of the node's line
    own = text[:-1] if text.endswith('\n') else text
    # The line before this piece, as it arrived: a value that started there ends here
    before = cuts.pop(stream, '')
    joined = before + own
    start = len(before)

    # Every held form that reaches into this piece is masked in it: a whole one, and the rest of one the cut split
    spans = [(max(begin, start) - start, end - start) for begin, end in held_spans(joined, forms) if end > start]

    if goes_on:
        # The line goes on: a tail that begins a held form is masked now, before its rest arrives, and the piece's end
        # is kept for the next piece. The tail is read across the carry, so short pieces add up to a tail too
        tail = _cut_tail(joined, forms)
        if tail and len(own) > len(joined) - tail - start:
            spans.append((max(len(joined) - tail - start, 0), len(own)))
        keep = len(forms[0]) - 1 if forms else 0
        if keep > 0:
            cuts[stream] = joined[-keep:]

    # The spans merged in order, so the piece is cut once (replace_spans takes merged spans)
    merged: List[Tuple[int, int]] = []
    for begin, end in sorted(spans):
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        elif end > begin:
            merged.append((begin, end))
    masked = replace_spans(own, merged, lambda _held: MASK) if merged else own
    return masked + text[len(own) :]


def mask_event(event_type: str, body: Any, control_keys: Iterable[str], cuts: Optional[Dict[str, str]] = None) -> None:
    """
    Mask, in place, the text members of an engine event that is a log, a trace, an error or an exit (:data:`TEXT_MEMBERS`).

    Called where the server first reads an engine's event, before anything stores, rebuilds or forwards it, so its
    status, run log, watchers and operations stream all see the masked text. Identity members (ids, keys, counters)
    are never touched, and neither is any event that carries pipeline data. The held forms are taken once for the
    event. A trace is expected capped already (the engine caps it before this); a capped trace's preview, cut at a
    byte count, has any tail that begins a held form masked too (:func:`_mask_cut_tail`), and so has a lane's text
    the engine cut at its own limit with no flag (:func:`_engine_cut_members`). An ``output`` event that is a piece of
    a node line the engine's output sink cut (:data:`OUTPUT_CUT`) is masked across the cut with the engine's carry
    (:func:`_mask_piece`). A tail shorter than :data:`MIN_TAIL` characters of a value any of these cuts split is left
    showing.

    Args:
        event_type: The event's name.
        body: The event's body, changed in place.
        control_keys: The controls whose values the event may quote.
        cuts: The engine's carry of the line its sink last cut, per stream, kept by the caller across the engine's
            events and changed in place; None masks a piece as a line of its own.
    """
    members = TEXT_MEMBERS.get(event_type)
    if not members or not isinstance(body, dict):
        return
    # A piece of a node line the sink cut: its member is the server's own and comes off here, whatever is held
    piece = body.pop(OUTPUT_CUT, None) if event_type == 'output' else None
    stream = str(body.get('category', ''))
    keys = _keys(control_keys)
    if not _holds_any(keys):
        # Nothing to mask, so nothing of the line is carried to its next piece
        if cuts is not None and piece is not None:
            cuts.pop(stream, None)
        return
    try:
        forms = _snapshot(keys)
        if piece is not None and cuts is not None and isinstance(body.get('output'), str):
            body['output'] = _mask_piece(body['output'], bool(piece), forms, cuts, stream)
            return
        # Which lane texts the engine cut is read from their lengths as they arrived: masking changes a length
        engine_cut = _engine_cut_members(body.get('trace')) if event_type == 'apaevt_trace' else []
        # The trace as it arrived (the walk builds new containers): a cut text is masked from it, not from the
        # walked copy, where a held value already masked could hide the start of the value the cut split
        arrived = body.get('trace')
        for member in members:
            if member in body:
                body[member] = _walk(body[member], forms)
        # A value the engine's cut split left its start at the text's end, where no whole form is: the text is masked
        # again from its arrived form, tail and whole forms in one pass (a trace with such a text is a mapping with a
        # data mapping, and stays one)
        for name in engine_cut:
            data = body['trace']['data']
            data[name] = _mask_cut_tail(arrived['data'][name], forms)
        trace = body.get('trace') if event_type == 'apaevt_trace' else None
        if isinstance(trace, dict) and trace.get('truncated') and isinstance(trace.get('preview'), str):
            # A capped trace's preview is the trace serialized as JSON: every string in it is escaped once more, so a
            # value a trace string already held escaped (JSON text in a tool's args, an exception's repr) is escaped
            # twice there. Each form's own JSON-escaped form is masked too, and the cut tail is read in both, in the
            # preview as it arrived, as a cut lane text is
            escaped = [_json_escaped(form) for form in forms]
            both = sorted(set(forms) | set(escaped), key=_longest_first)
            trace['preview'] = _mask_cut_tail(arrived['preview'], both)
    except Exception:
        # Withheld whole, and nothing of a cut line is carried past a piece that could not be masked
        if cuts is not None and piece is not None:
            cuts.pop(stream, None)
        for member in members:
            if member in body:
                body[member] = WITHHELD


def _drop(control_key: str) -> None:
    """Forget a control's forms; the caller holds the lock."""
    if _held.pop(control_key, None) is not None:
        _invalidate_merged_cache()
    _retired.discard(control_key)


def pin(control_key: str, engine: str) -> None:
    """
    Keep a control's values while ``engine`` may print them, even after the control ends.

    Args:
        control_key: The control's registry key.
        engine: The engine object's pin token (``TaskEngine.pin_ref``).
    """
    with _lock:
        _pins.setdefault(control_key, set()).add(engine)


def unpin(control_key: str, engine: str) -> None:
    """
    ``engine`` prints nothing more of the control's: its values go if the control has ended and no engine pins it.

    Args:
        control_key: The control's registry key.
        engine: The engine object's pin token.
    """
    with _lock:
        engines = _pins.get(control_key)
        if engines is not None:
            engines.discard(engine)
            if not engines:
                del _pins[control_key]
        if control_key in _retired and control_key not in _pins:
            _drop(control_key)


def release_control(control_key: str) -> None:
    """
    The control ended: drop its values now, or once the last engine that pins it lets go (:func:`unpin`).

    Args:
        control_key: The control's registry key.
    """
    with _lock:
        if _pins.get(control_key):
            _retired.add(control_key)
        else:
            _drop(control_key)


def held_count(control_key: str) -> int:
    """How many forms a control holds, for tests (never the forms themselves)."""
    with _lock:
        held = _held.get(control_key)
        return len(held.counts) if held is not None else 0
