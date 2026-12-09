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
The identity of a store node's stored scan state: its ``stateKeyRule`` and the stored pins it checks.

A store node (S3 and S3-compatible stores, Azure Blob Storage) keys its delta
state, and the authority of every object URL it makes, by an endpoint key. A
node that keeps an endpoint key from before it keyed by its connection holds
it as a pin in its ``stateKey`` setting: ``{"key": template, "store":
[patterns]}``. The node's services file declares, in its top-level
``stateKeyRule``, how such a key is made from the node's settings and which
store it belongs to. At a run the server (``task_credentials.fill_state_key``)
takes a pin only when it is exactly one the rule makes (:func:`pin_store`),
and only while the run's connection is for the pin's store
(:func:`store_pattern`, :func:`store_holds`). So the node keeps its scan state
and its object URLs: no full rescan, no new URLs.

A rule has four members (:data:`STATE_KEY_RULE_MEMBERS`):

- ``key``: the key's template. ``{path}`` and ``{path|default}`` read the
  node's settings at ``path`` (the default when the setting is absent);
  ``{=field}`` is a field of the run's connection the server fills.
- ``store``: the template of the store the key belongs to.
- ``storeWhenEmpty``: the store patterns when ``store`` fills to nothing
  (S3 with no url reached AWS).
- ``requires``: the settings without which the node makes no key.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from .pipeline import ALLOWED_ENV_PREFIX
from .pipeline import PLACEHOLDER as ENV_PLACEHOLDER

#: The node setting a store node holds its endpoint key pin in.
STATE_KEY_FIELD = 'stateKey'

#: The services file's top-level member that holds a store node's rule.
STATE_KEY_RULE = 'stateKeyRule'

#: The members a ``stateKeyRule`` has.
STATE_KEY_RULE_MEMBERS = frozenset({'key', 'store', 'storeWhenEmpty', 'requires'})

#: A placeholder of a ``stateKeyRule`` template: ``{path}`` or ``{path|default}`` reads the node's settings at
#: ``path`` (the default when the key is absent), ``{=field}`` is a connection field the server fills at a run
#: (``task_credentials.fill_state_key``).
STATE_PLACEHOLDER = re.compile(r'\{(=?)([^{}|]+)(?:\|([^{}]*))?\}')

#: The ports a store's address is the same with and without.
_DEFAULT_PORTS = frozenset({'80', '443'})

#: What a run logs when a stored pin is not one the node's ``stateKeyRule`` makes (``task_credentials.fill_state_key``).
PIN_REFUSED = "A stored endpoint key pin is not one the node's state key rule makes; the node keys by its connection"


# ============================================================================
# The rule
# ============================================================================


def service_definition(provider: str) -> Optional[Dict[str, Any]]:
    """
    The raw services definition of ``provider`` as the engine loaded it, or as the node store serves it.

    Args:
        provider: The node type.

    Returns:
        The definition, or None for a type neither knows.
    """
    from rocketlib import IJson, getServiceDefinition

    from . import node_store

    raw = getServiceDefinition(provider) or node_store.served(provider)
    return IJson.toDict(raw) if raw is not None else None


def state_key_rule(provider: Any) -> Optional[Dict[str, Any]]:
    """
    The ``stateKeyRule`` of a node's service, or None (no provider, no rule, or a node the server cannot read).

    A node that declares ``"sync"`` has no rule here: a pin carries the
    connection's accessKeyId into the endpoint subkey, which is harmless only
    while the node never opens the key store every caller shares (the engine
    opens it for sync endpoints alone). CI refuses such a rule in a shipped
    services file (test_state_key's rule check); this refuses it at run time
    for a node deployed outside them, so its pin fills nothing.

    Args:
        provider: The component's provider.

    Returns:
        The rule as the services file declares it; None for a sync node.
    """
    if not isinstance(provider, str) or not provider:
        return None
    try:
        raw = service_definition(provider)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    rule = raw.get(STATE_KEY_RULE)
    capabilities = raw.get('capabilities')
    if isinstance(capabilities, list) and 'sync' in capabilities:
        return None
    return rule if isinstance(rule, dict) else None


def get_path(tree: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted ``path`` of ``tree``, or None when any part is missing."""
    node: Any = tree
    for part in path.split('.'):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def set_path(tree: Dict[str, Any], path: str, value: Any) -> None:
    """Set the value at a dotted ``path`` of ``tree``, making the groups on the way."""
    node = tree
    parts = path.split('.')
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def run_filled(value: Any) -> bool:
    """
    Whether a value is text whose only braces are ``${ROCKETRIDE_*}`` references a run fills.

    A run fills them with ``pipeline.resolve_pipeline_env``, the substitution
    every node's config gets (``TaskControl.caller_config``).

    Args:
        value: A value the node's settings hold.

    Returns:
        True for text holding at least one such reference and no other brace.
    """
    if not isinstance(value, str):
        return False
    names = ENV_PLACEHOLDER.findall(value)
    if not names or not all(name.startswith(ALLOWED_ENV_PREFIX) for name in names):
        return False
    rest = ENV_PLACEHOLDER.sub('', value)
    return '{' not in rest and '}' not in rest


def state_template(template: Any, config: Mapping[str, Any], keep_references: bool = False) -> Optional[str]:
    """
    A ``stateKeyRule`` template filled from the node's settings; its ``{=field}`` placeholders are left for the server.

    A path holds a string or nothing: anything else, or a string that holds a
    brace (it could pass for a placeholder the server fills), makes no key.
    With ``keep_references``, a value whose only braces are ``${ROCKETRIDE_*}``
    references (:func:`run_filled`) is kept as written, for a run to fill.

    Args:
        template: The rule's template.
        config: The node's settings.
        keep_references: Keep a run-filled value's references as written.

    Returns:
        The text, or None when the template is no string or a value cannot be read as one.
    """
    if not isinstance(template, str):
        return None
    failed = False

    def fill(match: 're.Match[str]') -> str:
        nonlocal failed
        connection, path, default = match.group(1), match.group(2), match.group(3)
        if connection:
            return match.group(0)
        value = get_path(config, path)
        if value is None:
            return default or ''
        if keep_references and run_filled(value):
            return value
        if not isinstance(value, str) or '{' in value or '}' in value:
            failed = True
            return ''
        return value

    text = STATE_PLACEHOLDER.sub(fill, template)
    return None if failed else text


def make_state_key(rule: Any, config: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The endpoint key pin a ``stateKeyRule`` makes from a node's settings, or None.

    ``key`` is filled from the settings (``{=field}`` left for the server),
    and ``store`` (else ``storeWhenEmpty`` when it fills to nothing) gives the
    patterns a run's connection must match for the pin to hold. A setting
    ``requires`` lists that is missing or empty makes no key.

    Args:
        rule: The node's ``stateKeyRule``.
        config: The node's settings.

    Returns:
        ``{"key": template, "store": [patterns]}``, or None when there is no
        rule, the rule is malformed, a required value is missing, or a value
        it reads is no string.
    """
    if not isinstance(rule, dict) or set(rule) - STATE_KEY_RULE_MEMBERS:
        return None
    required = rule.get('requires', [])
    if not isinstance(required, list) or not all(isinstance(path, str) for path in required):
        return None
    if any(not isinstance(get_path(config, path), str) or not get_path(config, path) for path in required):
        return None
    key = state_template(rule.get('key'), config)
    store = state_template(rule.get('store'), config)
    if not key or store is None:
        return None
    if store_pattern(store):
        patterns = [store_pattern(store)]
    else:
        fallback = rule.get('storeWhenEmpty')
        if not isinstance(fallback, list) or not all(isinstance(entry, str) and entry for entry in fallback):
            return None
        patterns = [entry.lower() for entry in fallback]
    return {'key': key, 'store': patterns}


# ============================================================================
# The store a key belongs to
# ============================================================================


def store_pattern(address: str) -> str:
    """
    A store's address as the ``stateKeyRule`` store compares it: ``host[:port][/path]``, the host lower case.

    The scheme and a port it implies (80, 443) are dropped: a node may have
    chosen its scheme from a setting (``useSSL``) and a connection's endpoint
    always names one, so only the host and an explicit other port say which
    store it is. A base path stays, as written, its trailing slashes trimmed
    and a root path dropped: an S3 store off AWS may sit at one (MinIO behind
    a proxy at ``/live``), and every request goes under it, so ``/archive`` on
    the same host is another store. The query and fragment go.

    Args:
        address: A URL (``https://s3.example.com:9000/``), or a bare host or ``host:port``.

    Returns:
        The pattern, or '' when the address names no host.
    """
    text = address.strip()
    if not text:
        return ''
    try:
        # A malformed address (an unmatched '[' raises in urlsplit itself, a port that is not
        # a number in .port) names no store
        parts = urlsplit(text if '//' in text else f'//{text}')
        host, port = (parts.hostname or '').lower(), parts.port
    except ValueError:
        return ''
    # A fully qualified name's one trailing dot names the same host (s3.us-east-1.amazonaws.com.)
    host = host[:-1] if host.endswith('.') else host
    if not host:
        return ''
    authority = f'{host}:{port}' if port is not None and str(port) not in _DEFAULT_PORTS else host
    return authority + parts.path.rstrip('/')


#: The domains S3's service endpoints sit under. A store pattern that is one of them as a suffix
#: (``storeWhenEmpty``: S3 with no url reached AWS) holds only for a host :data:`_S3_SERVICE_ENDPOINT`
#: names, never for any other host AWS serves.
_AWS_SUFFIXES = frozenset({'.amazonaws.com', '.amazonaws.com.cn'})

#: An S3 service endpoint's host, the only kind S3 with no url reached: ``s3``, ``s3-fips`` or
#: ``s3-external-1``, optionally ``.dualstack``, then ``.<region>`` or the legacy ``-<region>`` (none for the global
#: ``s3.amazonaws.com``), under amazonaws.com or amazonaws.com.cn; or an S3 interface endpoint (PrivateLink,
#: ``bucket.vpce-<id>.s3.<region>.vpce.amazonaws.com``). A load balancer, an EC2 name, an access point or a bucket's
#: own virtual host is none of these, whatever its first label says.
_S3_SERVICE_ENDPOINT = re.compile(
    r'(?:s3|s3-fips|s3-external-1)(?:\.dualstack)?(?:[.-][a-z]{2}(?:-[a-z]+)+-\d+)?\.amazonaws\.com(?:\.cn)?'
    r'|bucket\.vpce-[a-z0-9-]+\.s3\.[a-z]{2}(?:-[a-z]+)+-\d+\.vpce\.amazonaws\.com(?:\.cn)?'
)


def store_holds(store: str, pattern: str) -> bool:
    """
    Whether a pin's store pattern holds for a connection's store (:func:`store_pattern`).

    A pattern holds for the store it names exactly. One that starts with ``.``
    holds for a store under that domain, except AWS's own domains: there it
    holds only for an S3 service endpoint (:data:`_S3_SERVICE_ENDPOINT`),
    the one kind of host S3 with no url reached, so a host of the caller's
    own naming under amazonaws.com (a load balancer called ``s3-x``) keeps no
    key.

    Args:
        store: The connection's store, ``host`` or ``host:port``.
        pattern: One of the pin's store patterns.

    Returns:
        True when the pattern holds.
    """
    if not isinstance(pattern, str) or not pattern or not store:
        return False
    if store == pattern:
        return True
    if not pattern.startswith('.') or not store.endswith(pattern):
        return False
    return pattern not in _AWS_SUFFIXES or bool(_S3_SERVICE_ENDPOINT.fullmatch(store))


# ============================================================================
# A stored pin, checked at a run
# ============================================================================

#: The longest pin key read back by a template of several captures: a real one is an account and a suffix. The bound
#: keeps the decoding's search small whatever an author writes into the pin; a one-capture key (a URL) needs no search.
_PIN_KEY_MAX = 2048

#: The most decodings of one key tried: each is a way the template's literal text can separate its values.
_PIN_DECODINGS_MAX = 64

#: The most steps of one key's decoding search, whatever its rule: a rule of several captures over a key that reads
#: no way at all would otherwise try every way its separators can fall. A real key takes a few dozen.
_PIN_STEPS_MAX = 4096


class _SearchExhausted(Exception):
    """A pin key's decoding search took more than :data:`_PIN_STEPS_MAX` steps: the pin is taken as no key."""


def _pin_decodings(template: str, key: str) -> Iterator[Tuple[List[str], List[str]]]:
    """
    Every way ``key`` reads as ``template`` filled: the paths, and a brace-free value for each, in order.

    The template is literal text, ``{=field}`` tokens (literal too) and
    ``{path}`` captures. A value may contain the very text that separates it
    from the next (a ``/`` in an Azure ``endpointSuffix``), so no single
    split is right in advance: each one the literals allow is yielded,
    shortest first values first, and the caller keeps the one the rule
    fills back into this key. A value holds no brace, so a scan stops at
    the first ``{`` or ``}`` in the key: a key with a stray brace has no
    decoding, at no cost beyond reading it once.

    Args:
        template: The rule's key template.
        key: The stored pin's key.

    Yields:
        ``(paths, values)``, at most ``_PIN_DECODINGS_MAX`` of them.

    Raises:
        _SearchExhausted: The search took more than ``_PIN_STEPS_MAX`` steps.
    """
    parts: List[Tuple[str, Optional[str]]] = []  # (literal text before, the capture's path or None at the end)
    paths: List[str] = []
    at, literal = 0, ''
    for match in STATE_PLACEHOLDER.finditer(template):
        literal += template[at : match.start()]
        if match.group(1):
            literal += match.group(0)
        else:
            parts.append((literal, match.group(2)))
            paths.append(match.group(2))
            literal = ''
        at = match.end()
    tail = literal + template[at:]
    yielded = steps = 0

    def walk(index: int, pos: int, values: List[str]) -> Iterator[List[str]]:
        nonlocal yielded, steps
        steps += 1
        if steps > _PIN_STEPS_MAX:
            raise _SearchExhausted
        if yielded >= _PIN_DECODINGS_MAX:
            return
        if index == len(parts):
            if key[pos:] == tail:
                yielded += 1
                yield list(values)
            return
        before, _path = parts[index]
        if not key.startswith(before, pos):
            return
        start = pos + len(before)
        # A value ends before a brace: it never spans one
        brace = min((i for i in (key.find('{', start), key.find('}', start)) if i >= 0), default=len(key))
        if index + 1 == len(parts):
            # The last value ends where the tail begins: one place, no search
            end = len(key) - len(tail)
            if start <= end <= brace:
                yield from walk(index + 1, end, values + [key[start:end]])
            return
        after = parts[index + 1][0]
        # Each place the next literal begins is a possible end; with no literal between two values, each position is
        end = start if not after or key.startswith(after, start) else key.find(after, start + 1)
        while 0 <= end <= brace and yielded < _PIN_DECODINGS_MAX:
            yield from walk(index + 1, end, values + [key[start:end]])
            end = key.find(after, end + 1) if after else end + 1

    # One capture reads in one place, at no cost beyond reading the key (an S3 url of any length); only a
    # search between several captures is bounded by the key's length
    if len(parts) > 1 and len(key) > _PIN_KEY_MAX:
        return
    for values in walk(0, 0, []):
        yield paths, values


def capture_separators(template: str) -> List[str]:
    """
    The literal text between two consecutive ``{path}`` captures of a key template, each once, in order.

    A value holding one of them can split at it another way (:func:`_pin_decodings`), so the key may read back more
    than one way. A template of one capture has none.

    Args:
        template: The rule's key template.

    Returns:
        The separators; empty for a template of one capture.
    """
    separators: List[str] = []
    literal, seen, at = '', False, 0
    for match in STATE_PLACEHOLDER.finditer(template):
        literal += template[at : match.start()]
        at = match.end()
        if match.group(1):
            literal += match.group(0)
            continue
        if seen and literal and literal not in separators:
            separators.append(literal)
        seen, literal = True, ''
    return separators


def rule_pin(rule: Any, pin: Any) -> bool:
    """Whether a stored pin is exactly one this rule makes (:func:`pin_store` gives its store)."""
    return pin_store(rule, pin) is not None


def pin_store(rule: Any, pin: Any) -> Optional[List[str]]:
    """
    The store patterns a stored pin holds for, when the pin is exactly one this rule makes.

    A pin sits in the node's settings, which a pipe's author can write. The
    key it fills is the endpoint's subkey: the authority of every object URL
    the node makes and the service's ``key``. (The store nodes that carry a
    rule declare no ``sync`` capability, so the engine opens no key store
    under it.) A pin of the author's own making could name another store's
    key while matching the author's own connection. Only the rule's own pins
    are taken: the key is parsed back through the rule's key template (each
    ``{path}`` a brace-free value, each ``{=field}`` as written), and the
    rule over those values (:func:`make_state_key`) must give this very key
    and these very store patterns. A pin with no ``store`` (a key a run
    filled from a ``${ROCKETRIDE_*}`` variable) takes the store the rule
    makes from its key; its key must still be exactly the rule's, and a
    reference a run left unfilled (the variable unset) holds a brace, so it
    parses as no key.

    Args:
        rule: The node's ``stateKeyRule`` (:func:`state_key_rule`).
        pin: The stored pin: ``{"key": template, "store": [patterns]}``.

    Returns:
        The patterns for a pin the rule makes; None for anything else, a
        missing rule included.
    """
    if not isinstance(rule, dict) or not isinstance(pin, Mapping):
        return None
    template, key, store = rule.get('key'), pin.get('key'), pin.get('store')
    if not isinstance(template, str) or not isinstance(key, str):
        return None
    if 'store' in pin and not isinstance(store, list):
        return None
    if isinstance(store, list):
        # An exact host saved before store_pattern dropped a trailing dot (minio.example.com.) reads as it reads
        # now; a .suffix entry is compared as saved, so a saved pin never widens its store
        store = [
            (store_pattern(entry) or entry) if isinstance(entry, str) and not entry.startswith('.') else entry
            for entry in store
        ]
    stores: List[List[str]] = []
    readings = 0
    try:
        for paths, values in _pin_decodings(template, key):
            readings += 1
            config: Dict[str, Any] = {}
            consistent = True
            for path, value in zip(paths, values):
                known = get_path(config, path)
                if known is not None and known != value:
                    consistent = False
                    break
                set_path(config, path, value)
            if not consistent:
                continue
            made = make_state_key(rule, config)
            if made is None or made['key'] != key:
                continue
            if 'store' in pin:
                if made['store'] == store:
                    return store
            elif made['store'] not in stores:
                stores.append(made['store'])
    except _SearchExhausted:
        # A search too long to finish names no store: the pin gives no key, as a forged one does
        return None
    # A pin with no store takes the store its key makes, only when every reading of the key makes the same one: a
    # key whose readings reached the cap may have one never read that makes another store, so it takes none
    if readings >= _PIN_DECODINGS_MAX:
        return None
    return stores[0] if len(stores) == 1 else None
