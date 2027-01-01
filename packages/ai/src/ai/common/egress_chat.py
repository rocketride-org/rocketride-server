# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
A provider's own words, made safe to show: what a chat's failure is shown as.

:func:`sanitize_provider_message` removes from the provider's text the URLs,
hosts and credential patterns it recognises (a labelled value, a key by its
prefix, a masked key, a long run, a JWT), and
:func:`_provider_message` reads an SDK error's words through it, on one line
and bounded. It is best effort: a key or token that matches no pattern, such
as an unlabelled value shorter than 24 characters with no known prefix, is
left in the text.
"""

from __future__ import annotations

import re
import ssl
from typing import Any, Optional, Sequence, Tuple
from urllib.parse import unquote


#: The most of a reason :func:`_folded` keeps.
_REASON_MAX = 500


def _folded(text: Any) -> Optional[str]:
    """``text`` on one line and bounded, or None when it is no text or empty."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = ' '.join(text.split())
    return text if len(text) <= _REASON_MAX else text[: _REASON_MAX - 1] + '…'


#: Where a converted node's key, region and host are fixed: its connection, never a field of its own.
CONNECTION_FIX = 'check the connection chosen for this node in Agent Connections'

#: The most of a provider's raw text the sanitizer scans: :func:`sanitize_provider_message` cuts its input to this
#: before any pattern runs, so a huge error page costs little and no caller has to remember to bound it.
_RAW_SCAN_LIMIT = 4000

#: The characters that end a word at the scan limit's cut: a word the cut splits is dropped whole, so a key cut
#: short of the 24-character rule (or a URL cut before its host) cannot show its head.
_CUT_BOUNDARY = frozenset(' \t\r\n\f\v"\'<>()[]{},;')

#: The most of the provider's message a sentence carries, the ellipsis included.
PROVIDER_MESSAGE_LIMIT = 300

#: The prefix the openai SDK puts on a status error's message ("Error code: 400 - {...}").
_SDK_PREFIX = re.compile(r'^Error code: \d{3}(?: - )?')

#: A percent-encoded byte: a provider that echoes a request's query string shows a key or URL encoded.
_PERCENT_ENCODED = re.compile(r'%[0-9A-Fa-f]{2}')

#: The top-level domains a bare host is recognised by: the five converted providers' own (z.ai, bigmodel.cn,
#: moonshot.ai/.cn, minimax.io/.chat, minimaxi.com, baidubce.com, baiduqianfan.ai, gmi-serving.com), the
#: common ones, and the cluster-internal suffixes services are reached on.
_TLDS = (
    'com|net|org|io|ai|cn|chat|cloud|dev|co|us|uk|de|jp|kr|hk|sg|tw|eu|info|biz|tech|xyz|gg|site|online|top|app'
    '|local|internal|svc|example'
)

#: A single-label host only counts with a port, and only when it is ``localhost`` or carries a hyphen
#: (rr-egress-proxy:8443, a cluster service's address): "status:429" or "tokens:4096" is not a host.
_LABEL_HOST_PORT = r'(?:localhost|[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+):\d{2,5}'

#: A user and password before a host with no scheme (user:pass@host, user:pass@10.0.0.1:8080), whole. It starts
#: only after a delimiter its user and password cannot hold, so no two starts scan the same characters.
_USERINFO = re.compile(r'(?<![^\s\'"(<\[{,;])[^\s:@/\'"<>(\[{,;]+:[^\s@/\'"<>(\[{,;]+@[^\s\'"<>,;)]+')

#: A URL: one with a scheme; a bare host (a dotted name, an IPv4 address, localhost, a bracketed IPv6 address, a
#: port allowed, or a single hyphenated label with its port) followed by a path; or a
#: ``/h/<type>/`` path (the removed egress proxy's form), which names a connection type.
_URL = re.compile(
    r'(?:\b(?:https?|wss?)://[^\s\'"<>]*'
    r'|(?<![\w.\-@])(?:(?:[A-Za-z0-9\-]+\.)+[A-Za-z][A-Za-z0-9\-]*|(?:\d{1,3}\.){3}\d{1,3}|localhost'
    r'|\[[0-9A-Fa-f:.]+\])(?::\d+)?/[^\s\'"<>]*'
    r'|(?<![\w.\-@])' + _LABEL_HOST_PORT + r'/[^\s\'"<>]*'
    r'|(?<![\w.\-/])/h/[A-Za-z0-9_\-]+(?:/[^\s\'"<>]*)?)',
    re.IGNORECASE,
)

#: A bare host with no path: an IPv4 address, a dotted name ending in one of :data:`_TLDS`, localhost, a single
#: hyphenated label with its port, an IPv6 address (bracketed, or bare with its ``::`` and a digit, so a path such
#: as std::vector or a::b is not one), a port allowed. A dotted
#: word that ends otherwise (a parameter path such as messages.0.content, a file name, a model id) is left alone,
#: since a 400's message often names one and the caller needs it. A host after ``@`` (an email address's) counts.
_HOST = re.compile(
    r'(?<![\w.\-/])(?:'
    r'(?:(?:[A-Za-z0-9\-]+\.)+(?:' + _TLDS + r')|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?![\w\-]|\.[A-Za-z0-9])'
    r'|' + _LABEL_HOST_PORT + r'(?![\w.:])'
    r'|localhost(?![\w\-]|\.[A-Za-z0-9])'
    r'|\[[0-9A-Fa-f:.]+\](?::\d+)?'
    r'|(?<![:])(?=[0-9A-Fa-f:]*::)(?=[0-9A-Fa-f:]*[0-9])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])'
    r')',
    re.IGNORECASE,
)

#: The scheme words an Authorization header's value starts with.
_SCHEMES = r'(?:Bearer|Basic|Bot|Token|ApiKey|Digest)'

#: A credential after its scheme word, the scheme kept: any scheme after an Authorization label
#: ("Authorization: Token abc", "Authorization: Bot abc", "Proxy-Authorization: Basic dXNlcjpwYXNz"), a bearer token
#: anywhere that is not a plain word (so "bearer token expired" reads on), and a Discord bot token after "Bot "
#: (three dot-separated base64url segments, so "Bot online" and "Bot v1.2.3" read on). "Basic" alone is an ordinary
#: word ("the Basic plan"), so after it only a base64 pair is taken: six or more base64 characters with a digit, a
#: "+", a "/", a "=" or a lower-case letter before an upper-case one (dXNlcjpwYXNz). The value cannot start with
#: whitespace, so the run of whitespace before it is taken whole: "Bearer  token" is two spaces and a plain word,
#: never one space and a value, and a long run of spaces costs one pass, not a square.
_SCHEME = re.compile(
    r'(?i:(\bauthorization["\']?\s*(?:[:=：]\s*)?' + _SCHEMES + r'))\s+[^\s\'"<>,;]+'
    r'|(?i:(\bBearer))\s+(?![A-Za-z]+(?:[\s,;\'"]|\.(?:\s|$)|$))[^\s\'"<>,;]+'
    r'|(?i:(\bBot))\s+[A-Za-z0-9_-]{3,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{6,}(?=[\s\'"<>,;.)]|$)'
    # Case matters in the pair's test (a lower-case letter before an upper-case one), so only the word ignores it
    r'|(?i:(\bBasic))\s+(?=[A-Za-z0-9+/]*(?:[0-9+/=]|[a-z][A-Z]))[A-Za-z0-9+/]{6,}={0,2}(?=[\s\'"<>,;.)]|$)'
)

_LABELLED_NAME = (
    r'(?<![A-Za-z])(api[\s_\-]?key|access[\s_\-]?token|key|token|authorization|secret|password|passwd)(?![A-Za-z])'
)
_LABELLED_GUARD = r'(?!<|' + _SCHEMES + r'(?=\s|$))'

#: Complete quoted values after a label, run before :data:`_SCHEME` so a scheme token inside a quoted secret
#: cannot insert ``<redacted>`` and cut the quoted match short. After a bare space or ``is``, pure-word,
#: pure-number, and key-separator quoted strings (``"api_key":``) are skipped so a scheme credential ending in
#: a label word (``foo-token "api_key": ...``) never consumes the next quoted label.
_LABELLED_QUOTED = re.compile(
    _LABELLED_NAME
    + r'(["\']?\s*[:=：]\s*|(?:(?:\s+is\s+|\s+)(?!["\'](?:[A-Za-z]+|\d+)["\']|["\'][^"\'\n]{1,64}["\']\s*[:=：])))'
    + _LABELLED_GUARD
    + r'("[^"\n<>]{1,200}"|\'[^\'\n<>]{1,200}\''
    + r'|"(?![^"\n]{0,200}")[^"<>]{1,200}"|\'(?![^\'\n]{0,200}\')[^\'<>]{1,200}\')',
    re.IGNORECASE,
)

#: A value labelled as a key, token, secret, password or authorization: the label (api key, apikey, api_key,
#: x-api-key, access token, accesstoken, access_token, secret, password, passwd, any case), a quote allowed before
#: its separator ("api-key":"abc"), the separator (":", "=", the full-width "：", " is ", or a space), and the
#: value: a quoted one to its closing quote, else up to whitespace, a quote, a bracket or one of ``,;&``. A value
#: already a placeholder, or a scheme word (the scheme rule took its credential), is not one.
_LABELLED = re.compile(
    _LABELLED_NAME
    + r'(["\']?\s*[:=：]\s*|\s+is\s+|\s+)'
    + _LABELLED_GUARD
    # A quoted value whole; a quote with no closing one on its line within 200 characters, everything to the
    # next quote within 200 characters, lines included (its first run alone would leave the rest of the
    # secret showing); else one unquoted run
    + r'("[^"\n<>]{1,200}"|\'[^\'\n<>]{1,200}\''
    + r'|"(?![^"\n]{0,200}")[^"]{1,200}"?|\'(?![^\'\n]{0,200}\')[^\']{1,200}\'?'
    + r'|[(\[{`"\']?[^\s"\'`<>,;&()\[\]{}]+)',
    re.IGNORECASE,
)

#: The same for a Chinese label (密钥, 秘钥, API密钥, 令牌, 访问令牌): Chinese puts no space before the value, so
#: none is needed, and the value is the ASCII run after it.
_LABELLED_CJK = re.compile(
    r'(API\s*密钥|访问令牌|密钥|秘钥|令牌)(\s*[:=：]\s*|\s*)(?!<)(["\']?[A-Za-z0-9_\-.+/=*~]+["\']?)',
    re.IGNORECASE,
)

#: The words before a label that make the word after it a parameter's name, not a value: "Unknown key max_tokens2".
_NAMES_A_PARAMETER = re.compile(r'unknown\s+$', re.IGNORECASE)

#: The quotes and brackets before, and the punctuation after, a labelled value that are not part of it.
_VALUE_HEAD = '\'"([{`'
_VALUE_TAIL = '.,;:!?)]}\'"`'

#: A key by its vendor prefix (OpenAI and others sk-, xAI xai-, Google AIza, pk-, Luxor lx_, Tenki tk_, Stripe
#: sk_/rk_/pk_, Groq gsk_, Hugging Face hf_, GitHub ghp_/gho_/ghu_/ghs_/ghr_/github_pat_, GitLab glpat-, Slack
#: xox?-, GoHighLevel's Private Integration Token pit-), whole or masked: sk-abc***xyz, sk-...abcd,
#: sk-proj-****abcd, xai-...WXYZ, AIza****1234, sk-…abcd, pit-...abcd, pit-****abcd. A dot
#: is part of it only before another key or mask character, so a sentence's full stop after a key stays.
_PREFIXED_KEY = re.compile(
    r'(?<![A-Za-z0-9_\-])(?:[sS][kK]-|xai-|AIza|pk-|lx_|tk_|sk_|rk_|pk_|gsk_|hf_|gh[pousr]_|github_pat_|glpat-'
    # pit- is also an English word's head (pit-stop): only a mask, or eight key characters with a digit, follow it
    r'|xox[abposr]-|pit-(?=[.*…]|(?=[A-Za-z0-9_\-]{8})[A-Za-z0-9_\-]*\d))(?:[A-Za-z0-9_\-*…]|\.(?=[A-Za-z0-9_\-*.…]))+'
)

#: An AWS access key id (AKIA, or ASIA for a temporary one, and 16 upper-case letters or digits).
_AWS_KEY_ID = re.compile(r'(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])')

#: A masked key with no telling prefix: a run of two or more asterisks with the key characters around it
#: (ab12****wxyz, ****abcd, ab**cd**ef). It starts only where a run of key characters starts, so a long run with
#: no asterisk costs one pass, not a square.
_MASKED = re.compile(r'(?<![A-Za-z0-9_\-*])[A-Za-z0-9_\-]*\*{2,}[A-Za-z0-9_\-*]*')

#: A base64 run of 24 or more characters (an AWS secret key, a Basic pair, a signature): judged by
#: :func:`_base64_placeholder`, which takes it only when it holds a ``+`` or a ``/`` that is not a path of words.
_BASE64 = re.compile(r'(?<![A-Za-z0-9+/=_\-.])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=_\-])')

#: A run of key characters, dotted runs taken as one (a Z.ai key is <32 hex>.<16 characters>, a JWT three runs):
#: judged by :func:`_long_run_placeholder`. It starts only where such a run starts.
_LONG_RUN = re.compile(r'(?<![A-Za-z0-9_\-])(?<![A-Za-z0-9_\-]\.)[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*')

#: The fewest key characters in one dotted part that make it a key, token or id no prefix gives away.
_LONG_RUN_MIN = 24

#: A canonical dashed UUID (8-4-4-4-12 hex): an object's id where the caller says so (``keep_uuids``).
_UUID = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')

#: One part of a model id or a parameter name that is not a word: a number, or a short letters-digits-letters mark
#: (v1, 8k, 128k, k2, 32B, R1, qwen3, gpt4o).
_NAME_MARK = re.compile(r'\d{1,8}|[A-Za-z]{0,5}\d{1,4}[A-Za-z]{0,2}')

#: The most letters one word of a name has.
_NAME_WORD_MAX = 16

#: The hex digits' letters: a part of a name made of these alone (a UUID's) is not a real word.
_HEX_LETTERS = frozenset('abcdefABCDEF')

#: One segment of a slash path that is a word, not key material (projects/123456/databases).
_PATH_WORD = re.compile(r'[a-z]+|[A-Z][a-z]+|\d+')

#: Characters a URL match gives back: sentence punctuation after a URL is not part of it.
_URL_TAIL = '.,;:!?)]}'


def sanitize_provider_message(text: str, keep_uuids: bool = False, keep_end: bool = False) -> str:
    """
    Make a provider's error text safer to show a caller: the URLs, hosts and credentials it recognises removed.

    Best effort: the rules below remove the key and token patterns they
    recognise, not every key or token (an unlabelled value shorter than 24
    characters with no known prefix is kept). The result is one line, bounded.

    The rules, in order:

    - text longer than :data:`_RAW_SCAN_LIMIT` is cut to it before any
      pattern runs, a word the cut split dropped whole (so a key cut short
      cannot show its head), and percent-encoded bytes are decoded (a key or
      URL a provider echoes from a query string);
    - complete quoted values after a key, token, secret, password or
      authorization label become ``<redacted>`` before the scheme pass, so a
      scheme token inside a quoted secret cannot cut the quoted match short;
    - a credential after its scheme word becomes ``<redacted>``, the scheme
      kept: any scheme (Bearer, Basic, Bot, Token, ApiKey, Digest) after an
      Authorization label (``Authorization: Token <redacted>``), a bearer
      token anywhere that is not a plain word (``Bearer <redacted>``), and a
      three-part Discord bot token after ``Bot `` (``Bot <redacted>``);
    - any remaining value after a key, token, secret, password or
      authorization label becomes ``<redacted>`` (``api key``, ``apikey``, ``api_key``,
      ``x-api-key``, ``access token``, ``accesstoken``, ``access_token``,
      ``secret``, ``password``, ``passwd``, any case; the Chinese 密钥,
      秘钥, API密钥, 令牌 and 访问令牌), a quoted value to its closing
      quote, and one whose closing quote is not on its line within 200
      characters to the next quote within 200 characters, lines included:
      always after ``:``, ``=`` or the full-width ``：`` (a quote allowed
      before it, ``"api-key":"abc"``), and after a space or " is " alone
      when it is not a plain word or a number ("key ab12cd" and "the key is
      hunter2" are redacted, "the key has expired" is kept). The word after
      "unknown key" is a parameter's name and is kept. This runs before the
      URL and host rules, so a host inside a quoted secret cannot end its
      match early; a label inside a URL (``?token=...``) is left to the URL
      rule, which takes the URL whole;
    - a user and password before a host, with no scheme
      (``user:pass@host.com``), becomes ``<url>``;
    - a URL becomes ``<url>``: one with an http, https, ws or wss scheme; a
      bare host (a dotted name, an IPv4 address, localhost, a bracketed IPv6
      address, a port allowed, or a hyphenated single label with its port)
      followed by a path; or a ``/h/<type>/`` path (the removed egress proxy's form).
      Sentence punctuation after it is kept;
    - a bare host with no path becomes ``<host>``: an IPv4 address, a dotted
      name ending in a top-level domain the providers or the cluster use
      (``.com``, ``.ai``, ``.cn``, ``.chat``, ``.io``, ``.svc`` and the
      like), ``localhost``, a hyphenated single label with its port
      (``rr-egress-proxy:8443``), or an IPv6 address, a port allowed;
    - a key by its prefix (``sk-``, ``xai-``, ``AIza``, ``pk-``, ``lx_``,
      ``tk_``, Stripe's, Groq's, Hugging Face's, GitHub's, GitLab's,
      Slack's, and GoHighLevel's ``pit-``) becomes ``<redacted>``, whole or
      masked: the key characters,
      asterisks, dots and ellipses after the prefix (``sk-...abcd``,
      ``sk-proj-****abcd``, ``xai-...WXYZ``, ``AIza****1234``), a full stop
      ending the sentence kept; so does an AWS access key id;
    - any other run of two or more asterisks, with the key characters
      around it (``ab12****wxyz``), becomes ``<redacted>``;
    - a base64 run of 24 or more characters holding a ``+`` or a ``/`` (an
      AWS secret key, a signature) becomes ``<redacted>``, unless it is a
      slash path of plain words (``projects/123456/databases/default``);
    - any other run of ``[A-Za-z0-9_-]`` characters, dotted runs taken as
      one, becomes ``<redacted>`` when one of its dotted parts has 24 or
      more characters (a key, token or id with no telling prefix; a Z.ai
      key, ``<32 hex>.<16 characters>``, goes whole) or it is a JWT
      (``eyJ…`` with a dot). A model id or parameter name is kept: parts of
      words, numbers and short marks joined by ``-``, ``_`` or ``.``, one a
      real word (``moonshot-v1-8k-vision-preview-2024``,
      ``ernie-4.5-turbo-128k-preview-latest``); a canonical dashed UUID is
      not one (a legacy Pinecone key is a UUID) unless the caller passes
      ``keep_uuids`` (a provider whose objects are named by UUID and whose
      key is not one: Notion's "Could not find page with ID: ..."); one
      labelled as a key, or after a key's prefix such as ``pit-``, is
      redacted by the steps above either way;
    - whitespace runs collapse to one space, the ends stripped;
    - text longer than :data:`PROVIDER_MESSAGE_LIMIT` is cut to fit with
      ``…`` as its last character, a placeholder the cut split dropped;
      with ``keep_end``, both cuts keep the text's end instead (``…`` as its
      first character, the word or placeholder the cut split dropped whole),
      for text whose end says the most, such as a process's stderr.

    A dotted word ending otherwise (``messages.0.content``, ``config.json``,
    ``gpt-4.1``) is kept: a 400's message often names a parameter path the
    caller needs, and telling such a word from a host takes more than shape.

    Every pattern runs in time linear in the text (each starts only where a
    run starts, and no two repetitions can split the same characters), and
    the scan limit bounds the text, so a megabyte of error page costs
    milliseconds.

    Args:
        text: The provider's own message.
        keep_uuids: Keep a bare canonical dashed UUID, for a provider that
            names its objects by UUID and issues no key of that shape
            (tool_notion). Off by default: some providers' keys are UUIDs.
        keep_end: Keep the text's end where a cut is needed, not its start.
            Off by default.

    Returns:
        The sanitized message; empty when nothing is left.
    """
    text = _scan_window(text, keep_end)
    if _PERCENT_ENCODED.search(text):
        text = unquote(text)
    # Complete quoted labelled values run before the scheme pass so a scheme token inside a quoted secret
    # cannot turn into <redacted> and cut the quoted match short; scheme credentials run before unquoted
    # labelled values so a scheme token ending in a label word (foo-token password: ...) never consumes the
    # following secret label. All labelled passes run before URL and host redaction for the same reason.
    urls = [match.span() for pattern in (_USERINFO, _URL) for match in pattern.finditer(text)]
    text = _LABELLED_QUOTED.sub(lambda match: _labelled_placeholder(match, urls), text)
    text = _SCHEME.sub(_scheme_placeholder, text)
    urls = [match.span() for pattern in (_USERINFO, _URL) for match in pattern.finditer(text)]
    text = _LABELLED.sub(lambda match: _labelled_placeholder(match, urls), text)
    urls = [match.span() for pattern in (_USERINFO, _URL) for match in pattern.finditer(text)]
    text = _LABELLED_CJK.sub(lambda match: _labelled_placeholder(match, urls), text)
    text = _USERINFO.sub(_url_placeholder, text)
    text = _URL.sub(_url_placeholder, text)
    text = _HOST.sub('<host>', text)
    text = _AWS_KEY_ID.sub('<redacted>', text)
    text = _PREFIXED_KEY.sub('<redacted>', text)
    text = _MASKED.sub('<redacted>', text)
    text = _BASE64.sub(_base64_placeholder, text)
    text = _LONG_RUN.sub(lambda match: _long_run_placeholder(match, keep_uuids), text)
    text = ' '.join(text.split())
    if len(text) > PROVIDER_MESSAGE_LIMIT and keep_end:
        start = len(text) - (PROVIDER_MESSAGE_LIMIT - 1)
        cut = text[start:]
        # A word or placeholder the cut split (``acted>``) is dropped whole: the text is one line of
        # single spaces here, so the split word ends at the first space
        if text[start - 1] != ' ':
            cut = cut.partition(' ')[2]
        text = f'…{cut.lstrip()}'  # the ellipsis
    elif len(text) > PROVIDER_MESSAGE_LIMIT:
        cut = text[: PROVIDER_MESSAGE_LIMIT - 1]
        # A placeholder the cut split in two (``<redac``) would read as the provider's text
        cut = re.sub(r'<[a-z]*$', '', cut).rstrip()
        text = f'{cut}…'  # the ellipsis
    return text


def _scan_window(text: str, keep_end: bool = False) -> str:
    """
    Cut a provider's text to :data:`_RAW_SCAN_LIMIT`, dropping a word the cut split.

    The word is dropped whole, back to the last whitespace, quote, bracket,
    ``,`` or ``;``: a key cut short of the 24-character rule would show its
    head, and a URL cut before its host would not read as one.

    Args:
        text: The provider's own message, any length.
        keep_end: Keep the text's last characters, dropping the word the cut
            split at their start, instead of its first.

    Returns:
        The text itself when it fits, else its first (with ``keep_end``, its
        last) :data:`_RAW_SCAN_LIMIT` characters less the word the cut split.
    """
    if len(text) <= _RAW_SCAN_LIMIT:
        return text
    if keep_end:
        start = len(text) - _RAW_SCAN_LIMIT
        # Only a word that started before the cut was split; one that starts at it is whole
        if text[start - 1] not in _CUT_BOUNDARY:
            while start < len(text) and text[start] not in _CUT_BOUNDARY:
                start += 1
        return text[start:]
    end = _RAW_SCAN_LIMIT
    # Only a word that runs on past the cut was split; one that ends at it is whole
    if text[end] not in _CUT_BOUNDARY:
        while end and text[end - 1] not in _CUT_BOUNDARY:
            end -= 1
    return text[:end]


def _scheme_placeholder(match: re.Match) -> str:
    """
    Replace the credential after an Authorization scheme word with ``<redacted>``, keeping the scheme.

    Args:
        match: A match of the scheme pattern: the Authorization label and its
            scheme word (group 1), a bare ``Bearer`` (group 2), a bare
            ``Bot`` before a three-part token (group 3), or a bare ``Basic``
            before a base64 pair (group 4).

    Returns:
        The label and scheme word (or ``Bearer`` / ``Bot`` / ``Basic``), a space, then ``<redacted>``.
    """
    return f'{match.group(1) or match.group(2) or match.group(3) or match.group(4)} <redacted>'


def _base64_placeholder(match: re.Match) -> str:
    """
    Replace a base64 run that holds a ``+`` or a ``/`` with ``<redacted>``, unless it is a path of words.

    A run with neither is left to the long-run rule. A run with a ``/`` and
    no ``+`` whose every segment is a plain word or a number
    (``projects/123456/databases/default/documents``, a resource name a
    Google 4xx names) is kept, so the caller can read it.

    Args:
        match: A match of the base64 pattern.

    Returns:
        ``<redacted>``, or the run unchanged.
    """
    run = match.group(0)
    body = run.rstrip('=')
    if '+' not in body and '/' not in body:
        return run
    if '+' not in body and body == run and all(_PATH_WORD.fullmatch(part) for part in body.split('/') if part):
        return run
    return '<redacted>'


def _is_name(run: str) -> bool:
    """
    Whether a run of key characters is a model id or a parameter name, not a key.

    A name is two or more parts joined by ``-``, ``_`` or ``.``, each a word
    (see :func:`_is_name_word`), a number or a short letters-digits-letters
    mark, and one of them a word of three or more letters, not all hex
    digits: ``moonshot-v1-8k-vision-preview-2024``, ``kimi-k2-0905-preview``,
    ``DeepSeek-R1-Distill-Qwen-32B``, ``parallel_tool_calls_enabled``. A
    UUID's parts are hex, so it is none; a key's parts are long mixed runs,
    so it is none.

    Args:
        run: A run of ``[A-Za-z0-9_.-]`` characters.

    Returns:
        True when the run reads as a name.
    """
    parts = re.split(r'[-_.]', run)
    if len(parts) < 2:
        return False
    if not all(_is_name_word(part) or _NAME_MARK.fullmatch(part) for part in parts):
        return False
    return any(_is_name_word(part) and len(part) >= 3 and not set(part) <= _HEX_LETTERS for part in parts)


def _is_name_word(part: str) -> bool:
    """
    Whether one part of a run is a word: letters only, at most 16, cased as a word is.

    A word is lower-case, Capitalised, CamelCase with one hump (``DeepSeek``,
    ``MiniMax``, ``ChatGLM``), or upper-case of at most six letters (``AWQ``).
    A run of letters whose case changes more often (``xKzP``, ``dXNlcjpw``)
    is key material, not a word.

    Args:
        part: One part of a run, between its ``-``, ``_`` or ``.``.

    Returns:
        True when the part reads as a word.
    """
    if not part.isascii() or not part.isalpha() or len(part) > _NAME_WORD_MAX:
        return False
    if part.isupper():
        return len(part) <= 6
    humps = sum(1 for before, after in zip(part, part[1:]) if before.islower() and after.isupper())
    return humps <= 1


def _long_run_placeholder(match: re.Match, keep_uuids: bool = False) -> str:
    """
    Replace a run of key characters with ``<redacted>`` when it is a key, token or id, never a name.

    The run is dotted runs taken as one, so a key in two dotted halves (a
    Z.ai key) or three (a JWT) goes whole. It is a key when one of its
    dotted parts has :data:`_LONG_RUN_MIN` or more characters, or when it is
    a JWT (``eyJ`` and a dot); a model id or parameter name (see
    :func:`_is_name`) is kept whatever its length.

    Args:
        match: A match of the long-run pattern.
        keep_uuids: Keep a bare canonical dashed UUID (the caller's provider
            names objects by UUID and issues no key of that shape).

    Returns:
        ``<redacted>``, or the run unchanged.
    """
    run = match.group(0)
    if len(run) < _LONG_RUN_MIN and not run.startswith('eyJ'):
        return run
    if _is_name(run):
        return run
    # An object's id, for a caller whose provider allows it; one labelled as a key, or after a key's
    # prefix (pit-), went in an earlier step
    if keep_uuids and _UUID.fullmatch(run):
        return run
    if run.startswith('eyJ') and '.' in run:
        return '<redacted>'
    if any(len(part) >= _LONG_RUN_MIN for part in run.split('.')):
        return '<redacted>'
    return run


def _url_placeholder(match: re.Match) -> str:
    """
    Replace one URL match with ``<url>``, giving back the sentence punctuation the match swallowed.

    Args:
        match: A match of the URL pattern.

    Returns:
        ``<url>`` followed by the trailing punctuation.
    """
    url = match.group(0)
    kept = url.rstrip(_URL_TAIL)
    return '<url>' + url[len(kept) :]


def _labelled_placeholder(match: re.Match, urls: Sequence[Tuple[int, int]] = ()) -> str:
    """
    Replace the value after a key, token, secret, password or authorization label with ``<redacted>``.

    After ``:``, ``=`` or ``：`` the value is always replaced. After a space
    or " is " alone it is replaced only when it is not a plain word (letters
    only) or a number, so a sentence such as "the key has expired", "the
    token limit" or "token 8192 exceeded" stays readable while "key ab12cd",
    "the key is hunter2" or "token sk-...abcd" does not. The word after
    "unknown key" is a parameter's name the provider did not accept, and is
    kept ("Unknown key max_tokens2"); a key-shaped one is still caught by the
    rules after this one. A label inside a URL is left to the URL pass,
    which takes the URL whole.

    Args:
        match: A match of a labelled-value pattern.
        urls: The spans the URL and userinfo passes will replace, as
            ``(start, end)`` in the text the match was made in.

    Returns:
        The label and separator, then ``<redacted>`` and the value's trailing punctuation, or the match unchanged.
    """
    label, separator, value = match.group(1), match.group(2), match.group(3)
    # A label inside a URL (?token=..., &api_key=...), or a value that is a URL (token=https://...?sig=...),
    # is left to the URL pass, which takes the URL whole: this pass runs first, and a <redacted> put inside a
    # URL would end the URL's match early and leave the rest of its query showing
    if any(start <= match.start() < end or start <= match.start(3) < end for start, end in urls):
        return match.group(0)
    # Quotes and brackets around the value stay, so the sentence still reads
    opened = value[: len(value) - len(value.lstrip(_VALUE_HEAD))]
    bare = value[len(opened) :].rstrip(_VALUE_TAIL)
    if not bare:
        return match.group(0)
    if separator.strip().lower() in ('', 'is') and (bare.isalpha() or bare.isdigit()):
        return match.group(0)
    if _NAMES_A_PARAMETER.search(match.string, max(0, match.start() - 12), match.start()):
        return match.group(0)
    return f'{label}{separator}{opened}<redacted>{value[len(opened) + len(bare) :]}'


def _provider_message(error: Any) -> Optional[str]:
    """
    The provider's own message on an openai status error, sanitized, or None when it gave none.

    Read from the error's parsed body first (the openai SDK keeps the body's
    ``error`` object as ``body``, so ``body['message']`` is the usual place;
    ``body['error']['message']`` and a plain ``body['error']`` string are read
    too, for a body kept whole), else from the error's message with the SDK's
    ``Error code: NNN - `` prefix removed.

    The text is sanitized before ``_folded`` (the one-line,
    bounded form) sees it: a bound applied first could cut a key short of the
    sanitizer's 24-character rule and leave its head showing. The sanitizer
    cuts a long raw text to its scan limit itself, a split word dropped for
    the same reason.

    Args:
        error: The ``APIStatusError`` the call raised.

    Returns:
        The sanitized one-line message, or None when there is none.
    """
    body = getattr(error, 'body', None)
    text = ''
    if isinstance(body, dict):
        inner = body.get('error')
        if isinstance(inner, dict) and isinstance(inner.get('message'), str):
            text = inner['message']
        elif isinstance(body.get('message'), str):
            text = body['message']
        elif isinstance(inner, str):
            text = inner
    if not text.strip():
        text = _SDK_PREFIX.sub('', str(getattr(error, 'message', '') or ''), count=1)
    return _folded(sanitize_provider_message(text))


def caused_by_tls(error: BaseException) -> bool:
    """
    Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Public: a sentence that names a refused connection says "TLS refused" when this holds
    (``provider_errors.first_use_error``).

    Follows ``__cause__``, else ``__context__``, and stops at an error it has
    already seen, so a chain that loops back on itself ends.

    Args:
        error: The connection error.

    Returns:
        True when an ``ssl.SSLError`` caused it.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False
