# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The operator's outbound proxy and CA bundle: one deployment setting every node's own client takes.

An install whose engines reach the internet only through a corporate proxy, or
whose traffic passes a TLS-inspecting gateway, names both once on the server:

- ``RR_OUTBOUND_PROXY``: ``http(s)://[user:password@]host:port``, the proxy
  every client a node builds for itself sends through;
- ``RR_OUTBOUND_CA_FILE``: a PEM file of one or more certificates, trusted
  beside the roots a client already trusts (never in their place).

The server reads them once at start and refuses to start on a value it cannot
use, naming the variable and never the value (the proxy URL can carry a
password). Each task it launches gets the same two variables in its own
environment and reads them as the server does (``ai.node``): they are on the
task's environment allowlist, and under docker and k8s the launcher puts the
CA file in the task and points the variable at it. No launch line carries
them.

Nothing here reads the engine's environment: a node's client takes the
operator's setting through :func:`httpx_kwargs`, :func:`requests_kwargs` or
:func:`ssl_context`, or not at all. Unset, every helper answers exactly what a
node passed before this setting existed (``trust_env=False`` and nothing
more), so an install that names neither variable behaves as it always has.

A connection's own server is reached through :func:`connection_context` and
its client shapes: the same base, the operator's certificates, and the
connection's own CA, pinned to it where the type pins.

The C++ connectors take the operator's CA, but not the proxy, through the
engine's egress code: Azure Blob and the S3-compatible store on Linux, and
Azure Blob on Windows, where its bundle stands in place of the Windows store.
Not covered yet: the server's own outbound calls (OAuth token exchange, the
database provisioner, model downloads), the S3-compatible store on Windows,
the SharePoint connector, and SDKs that build a transport with no proxy hook.
"""

import atexit
import base64
import http.client
import functools
import itertools
import os
import re
import socket
import ssl
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

__all__ = [
    'CA_FILE_VARIABLE',
    'Outbound',
    'OutboundSettingError',
    'PROXY_VARIABLE',
    'carries_userinfo',
    'current',
    'httpx_kwargs',
    'normalize_environment',
    'outbound_session',
    'read_settings',
    'requests_kwargs',
    'set_current',
    'with_operator_roots',
    'ssl_context',
    'urllib_opener',
    'connection_context',
    'connection_httpx_kwargs',
    'connection_aiohttp_kwargs',
    'connection_roots_pem',
]

#: The server's variable naming the operator's outbound proxy.
PROXY_VARIABLE = 'RR_OUTBOUND_PROXY'

#: The server's variable naming the operator's CA bundle (a PEM file).
CA_FILE_VARIABLE = 'RR_OUTBOUND_CA_FILE'

_PROXY_FORM = 'http(s)://[user:password@]host:port'
_PEM_BEGIN = '-----BEGIN CERTIFICATE-----'

#: One PEM certificate block: the only text of the CA file that is kept.
_CERTIFICATE = re.compile(r'-----BEGIN CERTIFICATE-----\r?\n.*?-----END CERTIFICATE-----', re.DOTALL)

#: The most certificate text the setting holds: every task loads it into each client it builds, and under
#: k8s it travels in every task's start stream.
MAX_CA_BYTES = 256 * 1024


class OutboundSettingError(ValueError):
    """A setting the server cannot use; its message names the variable and never the value."""


@dataclass(frozen=True)
class Outbound:
    """
    The operator's outbound setting as an engine holds it.

    Attributes:
        proxy: The proxy's ``scheme://host:port``, without credentials; empty for none.
        proxy_auth: ``user:password`` as written in the URL (percent-encoded); empty for none.
        ca_pem: The PEM text of the operator's certificates; empty for none.
    """

    proxy: str = ''
    proxy_auth: str = field(default='', repr=False)
    ca_pem: str = field(default='', repr=False)

    def proxy_url(self) -> str:
        """The proxy URL a client sends through, its credentials included; empty for none. Never logged."""
        if not self.proxy or not self.proxy_auth:
            return self.proxy
        scheme, rest = self.proxy.split('://', 1)
        return f'{scheme}://{self.proxy_auth}@{rest}'


def carries_userinfo(value: str, *, schemeless: bool = True) -> bool:
    """
    Whether any URL in ``value`` may carry userinfo (``user:password@``).

    Each item (the value split on whitespace and on commas, a uv ``name=``
    prefix taken off) counts when the text after its ``://``, or, with
    ``schemeless``, the whole item when it names no scheme (a proxy or a URL
    field), holds an ``@`` ANYWHERE. A password may hold a raw ``/``, ``?`` or
    ``#`` that a lenient parser reads past (``http://u:p/a?b#c@host/``), so an
    authority cannot be cut at the first of them, and an ``@`` in a path cannot
    be told from one ending userinfo. A path that needs one writes it ``%40``.

    Args:
        value: Text holding one URL, or several.
        schemeless: Count an item without ``://`` too (URL-valued environment
            variables or fields declared ``"format": "url"``); False for other
            values, which may hold an ``@`` that is not a URL's (such as an
            email address).

    Returns:
        True when an item holds an ``@`` after its scheme.
    """
    for item in value.replace(',', ' ').split():
        # Step 1: a uv 'name=' prefix, when the item starts with one (a name holds no ':' or '/')
        name, equals, rest = item.partition('=')
        if equals and name and not any(stop in name for stop in ':/@'):
            item = rest
        # Step 2: the text after the scheme, or the whole item without one
        scheme, separator, after = item.partition('://')
        if '@' in (after if separator else scheme if schemeless else ''):
            return True
    return False


# =============================================================================
# THE SERVER: read once at start, handed to each engine
# =============================================================================


def _proxy_parts(text: str) -> Outbound:
    """
    The proxy URL as a scheme://host:port and its credentials apart.

    Raises:
        OutboundSettingError: Not a proxy URL; the message names the variable and what is wrong, never the value.
    """

    def refuse(what: str) -> OutboundSettingError:
        return OutboundSettingError(f'{PROXY_VARIABLE} is not a usable proxy URL ({_PROXY_FORM}): {what}')

    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise refuse('it does not parse, or its port is not a number from 1 to 65535') from None
    if parts.scheme not in ('http', 'https'):
        raise refuse('its scheme is not http or https')
    if not parts.hostname:
        raise refuse('it names no host')
    if port is None:
        raise refuse('it names no port')
    if not 1 <= port <= 65535:
        raise refuse('its port is not a number from 1 to 65535')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise refuse('it has a path, a query or a fragment')
    host = f'[{parts.hostname}]' if ':' in parts.hostname else parts.hostname
    auth = ''
    if parts.username is not None:
        # Kept percent-encoded, as the URL wrote it: a client rebuilds the same URL from it
        auth = quote(unquote(parts.username), safe='')
        if parts.password is not None:
            auth += ':' + quote(unquote(parts.password), safe='')
    return Outbound(proxy=f'{parts.scheme}://{host}:{port}', proxy_auth=auth)


def _ca_pem(path: str) -> str:
    """
    The operator's certificates, as PEM text of their CERTIFICATE blocks alone, once they are known to load.

    Only the certificate blocks are kept: the text goes into a temporary
    bundle, and anything else in the file (a comment, an
    explanatory header) is left behind. A file that also holds a private key
    is refused rather than trimmed: it was named by mistake, and its key must
    never be carried anywhere.

    Raises:
        OutboundSettingError: The file cannot be read, holds a private key, holds no certificate, holds more
            than MAX_CA_BYTES of certificates, or one does not load.
    """
    try:
        with open(path, 'r', encoding='ascii') as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise OutboundSettingError(
            f'{CA_FILE_VARIABLE} names a file that cannot be read as PEM text ({type(e).__name__})'
        ) from None
    if 'PRIVATE KEY-----' in text:
        raise OutboundSettingError(
            f'{CA_FILE_VARIABLE} names a file that holds a private key: name a file of CA certificates only'
        )
    blocks = _CERTIFICATE.findall(text)
    if not blocks:
        raise OutboundSettingError(f'{CA_FILE_VARIABLE} names a file that holds no PEM certificate')
    pem = '\n'.join(block.replace('\r\n', '\n') for block in blocks) + '\n'
    if len(pem) > MAX_CA_BYTES:
        raise OutboundSettingError(
            f'{CA_FILE_VARIABLE} names {len(pem)} bytes of certificates; the most the setting holds is '
            f'{MAX_CA_BYTES} bytes (keep only the CAs the outbound traffic needs)'
        )
    try:
        ssl.create_default_context().load_verify_locations(cadata=pem)
    except (ssl.SSLError, ValueError) as e:
        raise OutboundSettingError(
            f'{CA_FILE_VARIABLE} names a file whose certificates do not load ({type(e).__name__})'
        ) from None
    return pem


def normalize_environment(environ: Any = os.environ) -> None:
    """
    Put the two variables in the one form every reader takes, in the environment they are read from.

    The server calls it as it starts and a task as it starts, before either reads the setting. The proxy is
    stripped of surrounding space. The CA file is stripped, made absolute against this process's working
    directory and resolved to the file a symbolic link names: a task is started in another directory than the
    server, a container is handed the path as it is written here, and the engine's C++ reader follows no link.
    A value of spaces alone is no value: the variable is removed.

    Args:
        environ: The environment, changed in place.
    """
    for name in (PROXY_VARIABLE, CA_FILE_VARIABLE):
        if name not in environ:
            continue
        value = str(environ[name] or '').strip()
        if not value:
            del environ[name]
        elif name == CA_FILE_VARIABLE:
            environ[name] = os.path.realpath(value)
        else:
            environ[name] = value


def read_settings(environ: Mapping[str, str] = os.environ) -> Optional[Outbound]:
    """
    The operator's outbound setting, from the server's environment; None when neither variable is set.

    Args:
        environ: The environment it is read from.

    Returns:
        The setting, or None.

    Raises:
        OutboundSettingError: A value the server cannot use: the server does not start.
    """
    proxy_text = str(environ.get(PROXY_VARIABLE, '') or '').strip()
    ca_path = str(environ.get(CA_FILE_VARIABLE, '') or '').strip()
    if not proxy_text and not ca_path:
        return None
    parts = _proxy_parts(proxy_text) if proxy_text else Outbound()
    return Outbound(proxy=parts.proxy, proxy_auth=parts.proxy_auth, ca_pem=_ca_pem(ca_path) if ca_path else '')


# =============================================================================
# THE TASK: set once from its own environment, taken by every node's own client
# =============================================================================

_current: Optional[Outbound] = None


def current() -> Optional[Outbound]:
    """
    This process's setting; None when it is unset, or the process set none.

    A task sets it once as it starts, from the two variables its environment
    holds (``ai.node``, with :func:`read_settings`). The server's own process
    sets none, so its own outbound calls are as they were.

    Returns:
        The setting, or None.
    """
    return _current


def set_current(outbound: Optional[Outbound]) -> None:
    """Set this process's setting: a task as it starts, and the tests."""
    global _current
    _current = outbound
    _bundle_path.cache = None  # type: ignore[attr-defined]


def ssl_context(*, system_store: bool = False, extra_pem: str = '') -> ssl.SSLContext:
    """
    A TLS context trusting a client's usual roots, the operator's certificates and the node's own.

    Args:
        system_store: Trust the machine's store (a self-hosted target behind a private CA) rather than certifi's
            bundle (a fixed public provider).
        extra_pem: A connection's own CA certificates, beside the rest.

    Returns:
        The context.
    """
    if system_store:
        context = ssl.create_default_context()
    else:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    outbound = current()
    if outbound is not None and outbound.ca_pem:
        context.load_verify_locations(cadata=outbound.ca_pem)
    if extra_pem:
        context.load_verify_locations(cadata=extra_pem)
    return context


def httpx_kwargs(
    *,
    system_store: bool = False,
    extra_pem: str = '',
    verify: Optional[bool] = None,
    proxy_type: Any = None,
    system_default: bool = False,
) -> Dict[str, Any]:
    """
    The keyword arguments a node's httpx client takes: no environment, and the operator's proxy and roots when set.

    Unset, and with no extra roots, this is ``{'trust_env': False}`` (plus ``'verify': True`` when the caller
    passes ``verify=True``): what a node's client passed before.

    Args:
        system_store: As :func:`ssl_context`.
        extra_pem: As :func:`ssl_context`.
        verify: False for a connection whose owner turned verification off (the operator's roots then do
            nothing); True for a client that has always passed ``verify=True`` itself, which it is then
            given whenever no context is needed; None (the default) to leave httpx's own default.
        proxy_type: The ``Proxy`` class of an httpx fork the client is built from (``httpx2.Proxy``), so an
            https proxy that needs the operator's CA is given that fork's class; None for httpx's own.
        system_default: The client's own default trust is the machine's store (httpx2's, through
            truststore): a context, when one is needed, is built on that store rather than certifi's, and
            none is passed when none is needed, so the client keeps its own default as before.

    Returns:
        ``trust_env``, and ``proxy`` and ``verify`` when they are set.
    """
    kwargs: Dict[str, Any] = {'trust_env': False}
    outbound = current()
    if outbound is not None and outbound.proxy:
        kwargs['proxy'] = _httpx_proxy(outbound, proxy_type, system_store=system_store or system_default)
    if verify is False:
        kwargs['verify'] = False
    elif system_store or extra_pem or (outbound is not None and outbound.ca_pem):
        kwargs['verify'] = ssl_context(system_store=system_store or system_default, extra_pem=extra_pem)
    elif verify is True:
        kwargs['verify'] = True
    return kwargs


def _httpx_proxy(outbound: Outbound, proxy_type: Any = None, system_store: bool = False) -> Any:
    """
    The proxy an httpx client is given: its URL, or, for an https proxy with the operator's CA, an httpx.Proxy.

    httpx verifies the hop to an https proxy with the proxy's own TLS context,
    not the client's ``verify``; given only a URL it uses its default roots,
    so a proxy whose certificate the operator's CA signs would be refused. An
    https proxy is therefore given certifi's roots plus the operator's.
    """
    url = outbound.proxy_url()
    if not (outbound.proxy.startswith('https://') and outbound.ca_pem):
        return url
    if proxy_type is None:
        import httpx

        proxy_type = httpx.Proxy
    # The proxy's own certificate is checked on the same roots as the client's (the system store for a client
    # whose default is it), with the operator's CA beside them
    return proxy_type(url, ssl_context=ssl_context(system_store=system_store))


def aiohttp_kwargs(*, system_store: bool = False, extra_pem: str = '') -> Dict[str, Any]:
    """
    The request arguments an aiohttp client takes for the same settings: ``ssl`` always, ``proxy`` when set.

    aiohttp verifies with a request's ``ssl`` context and sends through its ``proxy`` URL (a string; aiohttp
    has no proxy object). ``ssl`` is :func:`ssl_context`: unset, certifi's roots, which is what a node gave
    aiohttp before; set, the operator's CA beside them.

    Args:
        system_store: As :func:`ssl_context`.
        extra_pem: As :func:`ssl_context`.

    Returns:
        ``ssl``, and ``proxy`` when the operator names one.
    """
    kwargs: Dict[str, Any] = {'ssl': ssl_context(system_store=system_store, extra_pem=extra_pem)}
    outbound = current()
    if outbound is not None and outbound.proxy:
        kwargs['proxy'] = outbound.proxy_url()
    return kwargs


def with_operator_roots(verify: Any) -> Any:
    """
    A client's own ``verify``, with the operator's certificates trusted beside whatever it names.

    For a driver or a session that chose its own trust: False stays False (its
    owner turned verification off); a context has the operator's certificates
    added to it; a CA file or bundle path becomes a context of that file plus
    the operator's; True becomes certifi's roots plus the operator's. Unset, or
    with no operator CA, it is returned unchanged.

    Args:
        verify: What the client was given (True, False, a path, or an SSLContext).

    Returns:
        What to give it instead.
    """
    outbound = current()
    if outbound is None or not outbound.ca_pem or verify is False:
        return verify
    if isinstance(verify, ssl.SSLContext):
        verify.load_verify_locations(cadata=outbound.ca_pem)
        return verify
    if isinstance(verify, str) and verify:
        context = ssl.create_default_context(cafile=verify)
        context.load_verify_locations(cadata=outbound.ca_pem)
        return context
    return ssl_context()


def roots_pem(*, extra_pem: str = '', public: bool = True) -> str:
    """
    The PEM text of certifi's roots, the operator's certificates and a connection's own CA, for a client that
    takes its trust as one file.

    A client that reads its CA from a file (gRPC's root certificates, chromadb's ``ssl_verify``, libpq's
    ``sslrootcert``) trusts what the file holds INSTEAD of its usual roots. A connection that names its own
    CA is pinned to it on purpose, so it is given ``public=False``: its CA and the operator's, never the
    public roots it did not accept before. One that names none, on a server that names a CA, is given the
    public roots (certifi's) with the operator's CA beside them.

    Args:
        extra_pem: A connection's own CA certificates; '' for none.
        public: Open the text with certifi's roots; False for a connection pinned to its own CA.

    Returns:
        The text, each part from a line of its own.
    """
    import certifi

    parts = []
    if public:
        with open(certifi.where(), 'r', encoding='ascii') as f:
            parts.append(f.read().strip())
    outbound = current()
    if outbound is not None and outbound.ca_pem:
        parts.append(outbound.ca_pem.strip())
    if extra_pem.strip():
        parts.append(extra_pem.strip())
    return '\n'.join(parts) + '\n'


# =============================================================================
# A connection's trust: one way for every client a connection builds
# =============================================================================
#
# A connection may carry the authority its own server's certificate chains to (``caCertificate``,
# ``sslrootcert``). Every client a node builds for a connection takes its trust from these, so each starts
# from one base, adds the operator's certificates (RR_OUTBOUND_CA_FILE) and the connection's own, and pins
# to the connection's own where that type pins:
#
#   - ``base``: where trust starts: ``'system'``, the machine's store, or ``'certifi'``, certifi's bundle.
#   - ``pinned``: when the connection gives its own authority, trust it and the operator's certificates
#     only, not the public list; when it gives none, ``pinned`` changes nothing and the base applies.
#
# A type keeps its base and its pinning here exactly as it built them by hand before; which types pin is a
# product decision made per type, one argument at each call.
#
# A connection's CA field holds its own server's chain, at most 64 KB, as every form says. A provider's public
# bundle (Amazon RDS's global one is about 170 KB) is the operator's to set, in RR_OUTBOUND_CA_FILE. The same
# check refuses a larger one when the connection is saved and again when a client is built from it.

#: The most certificate text a connection's CA field holds: its own server's chain, as its form promises
MAX_CONNECTION_CA = 64 * 1024


def ca_problem(value: Any, field: str) -> Optional[str]:
    """
    What is wrong with a connection's CA field, or None when it loads.

    The one check, made when a connection is saved (so the form refuses a bad one) and when a client is built
    from it (a row saved before the check). It reads a field the type marks ``"role": "ca"``.

    Args:
        value: The field's value, not empty.
        field: The field's name, which the sentence names (never its value).

    Returns:
        A sentence naming the field; None for PEM text of at most :data:`MAX_CONNECTION_CA` characters holding
        at least one certificate.
    """
    if not isinstance(value, str):
        return f'{field} is the PEM text of one or more certificates'
    if len(value) > MAX_CONNECTION_CA:
        return (
            f"{field} is over {MAX_CONNECTION_CA // 1024} KB: a connection's CA is its own server's certificate "
            f"chain. A provider's public bundle (Amazon RDS's, for example) goes in the server's {CA_FILE_VARIABLE}"
        )
    # Text holding a non-ASCII character is refused by the loader with a TypeError
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=value)
    except (ssl.SSLError, ValueError, TypeError):
        return f'{field} is not the PEM text of a certificate'
    return None


def _within_limit(ca_pem: str, field: str) -> None:
    """
    Refuse a connection's CA over :data:`MAX_CONNECTION_CA`, in :func:`ca_problem`'s words.

    Args:
        ca_pem: The connection's CA, as the client is about to load it.
        field: The field's name.

    Raises:
        ValueError: The CA is over the limit.
    """
    if len(ca_pem) > MAX_CONNECTION_CA:
        raise ValueError(ca_problem(ca_pem, field))


def connection_context(
    ca_pem: str = '', *, base: str = 'system', pinned: bool = False, field: str = 'caCertificate'
) -> ssl.SSLContext:
    """
    A TLS context for a connection's server: the base, the operator's certificates and the connection's own CA.

    Args:
        ca_pem: The connection's own CA certificates (PEM text); '' for none.
        base: ``'system'`` (the machine's store) or ``'certifi'`` (certifi's bundle).
        pinned: Trust only the connection's CA and the operator's certificates when the connection gives one.
        field: The CA field's name, which a refusal names.

    Returns:
        The context.

    Raises:
        ValueError: An unknown base, or a CA over :data:`MAX_CONNECTION_CA`.
    """
    if base not in ('system', 'certifi'):
        raise ValueError(f'a connection trust base is system or certifi, not {base!r}')
    _within_limit(ca_pem, field)
    if pinned and ca_pem.strip():
        # The connection's authority and the operator's, nothing else: no public root is loaded
        return ssl.create_default_context(cadata=roots_pem(extra_pem=ca_pem, public=False))
    return ssl_context(system_store=base == 'system', extra_pem=ca_pem)


#: What a pinned connection's client says when its server's certificate does not chain to the connection's CA
PINNED_REFUSAL = (
    "The server's certificate is not signed by this connection's CA, the only authority it trusts: if the server "
    'uses a public certificate, clear the CA field'
)

#: OpenSSL's verify results for a chain that reaches no trusted authority: a server certificate that is its own
#: issuer (18) among them. An expired certificate (10) or one naming another host (62) is signed by the right
#: authority and keeps its own error
_UNTRUSTED_CHAIN = frozenset({2, 18, 19, 20, 21})
_UNTRUSTED_TEXT = (
    'unable to get local issuer certificate',
    'unable to get issuer certificate',
    'self-signed certificate',
    'self signed certificate',
    'unable to verify the first certificate',
)


def chain_untrusted(error: BaseException) -> bool:
    """
    Whether an error, or one it was raised from or carries, is a certificate chain that reaches no trusted authority.

    Read from ``ssl.SSLCertVerificationError``'s verify code where the error keeps it, else from OpenSSL's words
    (a driver that reports only the text). An expired certificate, or one for another host, is not this.

    Args:
        error: The error a client raised.

    Returns:
        True for an untrusted chain.
    """
    seen: set = set()
    stack: list = [error]
    while stack:
        current_error = stack.pop()
        if current_error is None or id(current_error) in seen:
            continue
        seen.add(id(current_error))
        if isinstance(current_error, ssl.SSLCertVerificationError):
            return current_error.verify_code in _UNTRUSTED_CHAIN
        text = str(current_error).lower()
        if 'certificate verify failed' in text and any(words in text for words in _UNTRUSTED_TEXT):
            return True
        stack.extend((current_error.__cause__, current_error.__context__))
        stack.extend(arg for arg in getattr(current_error, 'args', ()) if isinstance(arg, BaseException))
    return False


def pinned_refusal(error: BaseException, ca_pem: str) -> Optional[str]:
    """
    The sentence for a pinned connection's client whose server's certificate does not chain to the connection's CA.

    Args:
        error: The error the client raised.
        ca_pem: The connection's CA ('' when it gives none).

    Returns:
        :data:`PINNED_REFUSAL`, or None when the connection gives no CA or the error is another.
    """
    return PINNED_REFUSAL if ca_pem.strip() and chain_untrusted(error) else None


def _pinned_transport(context: ssl.SSLContext, proxy: Any, *, limits: Any = None) -> Any:
    """
    An httpx transport on a pinned context that says :data:`PINNED_REFUSAL` for a chain it does not trust.

    Args:
        context: The pinned context the transport verifies against.
        proxy: The operator's proxy, or None.
        limits: The ``httpx.Limits`` of the transport's pool; None is httpx's default. A client given a transport
            ignores its own ``limits``, so a caller that needs other limits gives them here.
    """
    import httpx

    # Through an https:// proxy two TLS sessions open: the proxy's own, then the target's inside the tunnel
    https_proxy = str(getattr(proxy, 'url', proxy) or '').lower().startswith('https://')

    class _PinnedTransport(httpx.HTTPTransport):
        """Sends as httpx does; a connect that fails on an untrusted chain says why, in words."""

        def handle_request(self, request: Any) -> Any:
            """
            Send; an untrusted chain is raised again in words, the original kept as its cause.

            The words are :data:`PINNED_REFUSAL` for the target's chain, the connection's CA's business, and
            :data:`PROXY_CERTIFICATE_UNTRUSTED` for an https:// proxy's own, which clearing the connection's CA
            cannot mend. httpcore tells the two apart in its trace events: the target's TLS inside a proxy tunnel is
            ``proxy.start_tls``, the proxy's own ``connection.start_tls``, so a failure before any
            ``proxy.start_tls`` began is the proxy's.
            """
            started: list = []
            caller_trace = request.extensions.get('trace')

            def trace(event: str, info: Any) -> None:
                started.append(event)
                if caller_trace is not None:
                    caller_trace(event, info)

            request.extensions['trace'] = trace
            try:
                return super().handle_request(request)
            except httpx.ConnectError as error:
                if chain_untrusted(error):
                    if https_proxy and 'proxy.start_tls.started' not in started:
                        raise httpx.ConnectError(PROXY_CERTIFICATE_UNTRUSTED, request=request) from error
                    raise httpx.ConnectError(PINNED_REFUSAL, request=request) from error
                raise

    pool = {} if limits is None else {'limits': limits}
    return _PinnedTransport(verify=context, proxy=proxy, trust_env=False, **pool)


def connection_httpx_kwargs(
    ca_pem: str = '',
    *,
    base: str = 'system',
    pinned: bool = False,
    verify: Optional[bool] = None,
    proxy_type: Any = None,
    field: str = 'caCertificate',
    limits: Any = None,
) -> Dict[str, Any]:
    """
    :func:`httpx_kwargs` for a connection's server, its trust built as :func:`connection_context` builds it.

    Args:
        ca_pem: As :func:`connection_context`.
        base: As :func:`connection_context`.
        pinned: As :func:`connection_context`.
        verify: As :func:`httpx_kwargs`: False turns checking off (the connection's own switch), True a client
            that always passed it.
        proxy_type: As :func:`httpx_kwargs`.
        field: As :func:`connection_context`.
        limits: The ``httpx.Limits`` of the pinned transport's pool (None is httpx's default). Used only when the
            keywords carry a pinned transport, which the client's own ``limits`` would not reach; otherwise the
            caller's ``limits`` on the client applies as before.

    Returns:
        ``trust_env``, and ``proxy`` and ``verify`` when they are set.

    Raises:
        ValueError: As :func:`connection_context`.
    """
    _within_limit(ca_pem, field)
    kwargs = httpx_kwargs(system_store=base == 'system', extra_pem=ca_pem, verify=verify, proxy_type=proxy_type)
    if pinned and ca_pem.strip() and kwargs.get('verify') is not False:
        # One transport carries the pinned context, the operator's proxy and the caller's pool limits (a client
        # given a transport takes none of them from its own keywords), and says PINNED_REFUSAL for a server its CA
        # does not sign
        context = connection_context(ca_pem, base=base, pinned=True, field=field)
        transport = _pinned_transport(context, kwargs.get('proxy'), limits=limits)
        return {'trust_env': False, 'transport': transport}
    return kwargs


def connection_aiohttp_kwargs(
    ca_pem: str = '', *, base: str = 'system', pinned: bool = False, field: str = 'caCertificate'
) -> Dict[str, Any]:
    """
    :func:`aiohttp_kwargs` for a connection's server, its ``ssl`` built as :func:`connection_context` builds it.

    The keywords are a request's, never ``ClientSession``'s, which takes no
    ``ssl``: spread them on each call, as in
    ``session.get(url, **connection_aiohttp_kwargs(ca_pem))``.

    Args:
        ca_pem: As :func:`connection_context`.
        base: As :func:`connection_context`.
        pinned: As :func:`connection_context`.
        field: As :func:`connection_context`.

    Returns:
        ``ssl``, and ``proxy`` when the operator names one.

    Raises:
        ValueError: As :func:`connection_context`.
    """
    _within_limit(ca_pem, field)
    kwargs = aiohttp_kwargs(system_store=base == 'system', extra_pem=ca_pem)
    kwargs['ssl'] = connection_context(ca_pem, base=base, pinned=pinned, field=field)
    return kwargs


def connection_roots_pem(
    ca_pem: str = '', *, base: str = 'certifi', pinned: bool = False, field: str = 'caCertificate'
) -> str:
    """
    The PEM text a file-only client trusts (libpq's ``sslrootcert``, gRPC's root certificates): the base's
    roots, the operator's certificates and the connection's own CA, or, pinned with a CA given, the
    connection's CA and the operator's alone.

    Such a client trusts what the file holds INSTEAD of its own roots, so the base is in the text: certifi's
    bundle, or the machine's store as PEM (read from OpenSSL's default file and directory, or on Windows from the
    ROOT store). The caller writes the text to a file of its own, as it removes it later.

    Args:
        ca_pem: As :func:`connection_context`.
        base: As :func:`connection_context`.
        pinned: As :func:`connection_context`.
        field: As :func:`connection_context`.

    Returns:
        The text, each part from a line of its own.

    Raises:
        ValueError: An unknown base, or a CA over :data:`MAX_CONNECTION_CA`.
    """
    if base not in ('system', 'certifi'):
        raise ValueError(f'a connection trust base is system or certifi, not {base!r}')
    _within_limit(ca_pem, field)
    if pinned and ca_pem.strip():
        return roots_pem(extra_pem=ca_pem, public=False)
    if base == 'certifi':
        return roots_pem(extra_pem=ca_pem)
    own = roots_pem(extra_pem=ca_pem, public=False).strip()
    return '\n'.join(part for part in (_system_roots_pem().strip(), own) if part) + '\n'


@functools.lru_cache(maxsize=1)
def _system_roots_pem() -> str:
    """
    The machine's trusted roots as PEM text, read once per process: OpenSSL's default file and directory, or on
    Windows the ROOT store (which is neither). Empty when none can be read.

    As in OpenSSL, ``SSL_CERT_FILE`` and ``SSL_CERT_DIR`` each replace their own default once set, also when what
    they name is empty or missing: the default would trust roots the operator took out. ``cafile`` and ``capath``
    of the paths do not tell that case from an unset variable.
    """
    if os.name == 'nt':
        ders = [
            der
            for der, encoding, trust in ssl.enum_certificates('ROOT')  # type: ignore[attr-defined]
            if encoding == 'x509_asn' and (trust is True or '1.3.6.1.5.5.7.3.1' in trust)
        ]
        # A client refuses a whole file for one certificate it cannot read
        return ''.join(ssl.DER_cert_to_PEM_cert(der) for der in ders if _is_readable(der))
    paths = ssl.get_default_verify_paths()
    return _store_roots_pem(
        os.environ.get(paths.openssl_cafile_env, paths.openssl_cafile),
        os.environ.get(paths.openssl_capath_env, paths.openssl_capath),
    )


def _is_readable(der: bytes) -> bool:
    """Whether OpenSSL reads this certificate: a client refuses a whole file for one it cannot."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=der)
    except ssl.SSLError:
        return False
    return True


def _der_elements(der: bytes) -> Iterator[Tuple[int, bytes]]:
    """The tag and the content of each DER element, one after another."""
    at = 0
    while at < len(der):
        tag, size, at = der[at], der[at + 1], at + 2
        if size & 0x80:
            end = at + (size & 0x7F)
            size, at = int.from_bytes(der[at:end], 'big'), end
        yield tag, der[at : at + size]
        at += size


#: The DER text types OpenSSL compares by their characters, and how each holds them: UTF8String, PrintableString,
#: T61String, IA5String, UniversalString, BMPString
_TEXT_TYPES = {12: 'utf-8', 19: 'latin-1', 20: 'latin-1', 22: 'latin-1', 28: 'utf-32-be', 30: 'utf-16-be'}


def _subject(certificate: bytes) -> Any:
    """
    The subject of a certificate as OpenSSL compares it (``X509_NAME_cmp``).

    That is by characters, not by text type, in lower case and with its spaces collapsed, ASCII only. Read from the
    DER: ``ssl`` tells the subject of a CA's certificate alone, and ``cryptography`` refuses some roots in use. A
    subject that cannot be read stands for its certificate alone.

    Args:
        certificate: The content of the certificate's DER element.
    """
    try:
        _, signed = next(_der_elements(certificate))
        # After the version (0xA0, left out when it is 1): serial number, algorithm, issuer, validity, subject
        fields = [content for tag, content in _der_elements(signed) if tag != 0xA0]
        subject = []
        for _, name in _der_elements(fields[4]):
            parts = []
            for _, part in _der_elements(name):
                (_, kind), (tag, value) = _der_elements(part)
                if tag in _TEXT_TYPES:
                    tag, value = 0, b' '.join(value.decode(_TEXT_TYPES[tag]).encode().split()).lower()
                parts.append((kind, tag, value))
            subject.append(tuple(sorted(parts)))
        return tuple(subject)
    except (IndexError, StopIteration, ValueError):
        return certificate


def _stored_pem(der: bytes, certificate: bytes) -> str:
    """
    The certificate as PEM text, with the trust settings behind it, if any; '' when OpenSSL cannot read it.

    Args:
        der: The certificate and all that stands behind it.
        certificate: The content of its first element, the certificate alone.
    """
    pem = ssl.DER_cert_to_PEM_cert(der)
    if der.index(certificate) + len(certificate) == len(der):
        return pem if _is_readable(der) else ''
    # Trust settings go under a label of their own, and OpenSSL reads them from a file alone
    pem = pem.replace(' CERTIFICATE', ' TRUSTED CERTIFICATE')
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, 'certificate.pem')
        with open(path, 'w', encoding='ascii') as f:
            f.write(pem)
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=path)
        except ssl.SSLError:
            return ''
    return pem


def _store_text(path: str) -> str:
    """The text of a store's file. A comment in it may hold any character, a certificate ASCII alone."""
    with open(path, 'rb') as f:
        return re.sub(rb'[^\x00-\x7f]', b'?', f.read()).replace(b'\r\n', b'\n').decode('ascii')


#: A certificate in an OpenSSL store: also under the old label, and with trust settings of its own behind it (TRUSTED)
_STORED_CERTIFICATE = re.compile(
    r'^-----BEGIN ((?:TRUSTED |X509 )?)CERTIFICATE-----(\s*?\n(?:(?!-----END ).*\n)*)-----END \1CERTIFICATE-----',
    re.MULTILINE,
)


def _certificates(text: str) -> Iterator[Tuple[bytes, bytes]]:
    """Each certificate of a store's file: its DER with what stands behind it, and its content alone."""
    for block in _STORED_CERTIFICATE.finditer(text):
        try:
            # A dash ends the data for OpenSSL
            der = base64.b64decode(block.group(2).partition('-')[0])
            _, certificate = next(_der_elements(der))
        except (IndexError, StopIteration, ValueError):
            return
        yield der, certificate


@functools.lru_cache(maxsize=1024)
def _certificates_before_damage(text: str) -> Mapping[str, Any]:
    """
    The certificates of a file in a store directory as PEM text, each with its subject, up to the first damaged one.

    How many they are OpenSSL says, not the pattern above, which only cuts them out.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_verify_locations(
            cadata=_STORED_CERTIFICATE.sub(r'-----BEGIN CERTIFICATE-----\2-----END CERTIFICATE-----', text)
        )
    except (ssl.SSLError, ValueError):  # ValueError: an empty file
        # What was read before the damage is in the context all the same
        pass
    count = context.cert_store_stats()['x509']
    found, read = {}, set()
    for der, certificate in _certificates(text):
        if certificate not in read and len(read) == count:
            break
        pem = _stored_pem(der, certificate)
        if not pem:
            break
        read.add(certificate)
        found[pem] = _subject(certificate)
    return found


#: The first certificate of a subject in an OpenSSL store directory, named for the subject's hash; the next of the
#: same hash end in .1, .2 (a CRL's in .rN)
_FIRST_OF_HASH = re.compile(r'[0-9a-f]{8}\.0')


def _directory_roots(directory: str) -> Iterator[Tuple[str, Any]]:
    """
    The certificates OpenSSL finds in a store directory, as PEM text, each with its subject.

    It looks a root up by its hashed name alone, from .0 on, and stops at the first name that is not there: a root
    behind the gap, or under any other name, is not in the store. A file it cannot read, or a link to nothing, is
    passed over; of a file with a damaged certificate it takes those before it.
    """
    try:
        names = sorted(name for name in os.listdir(directory) if _FIRST_OF_HASH.fullmatch(name))
    except OSError:
        # A directory that is missing or cannot be listed holds nothing this process can read
        return
    for name in names:
        for number in itertools.count():
            path = os.path.join(directory, f'{name[:-1]}{number}')
            if not os.path.lexists(path):
                break
            try:
                roots = _certificates_before_damage(_store_text(path))
            except OSError:
                continue
            yield from roots.items()


def _store_roots_pem(file: str, directories: str) -> str:
    """
    The roots of an OpenSSL store as PEM text, for a client that takes a file.

    They are the file's, then those of the directories (Debian and Ubuntu keep the store as one), as OpenSSL reads
    them. It takes nothing from a file with one certificate it cannot read. It looks for a subject in the file, then
    in each directory in turn, and stops where it finds one: a CA's old certificate in a directory does not count
    beside its new one in the file.

    Args:
        file: The store's file.
        directories: The store's directory, or several with ``os.pathsep`` between them.

    Returns:
        The text; '' when neither holds a root or can be read.
    """
    in_file = ''
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=file)
        in_file = _store_text(file)
    except OSError:  # an ssl.SSLError too
        pass
    found = {_subject(certificate) for _, certificate in _certificates(in_file)}
    added = []
    for directory in directories.split(os.pathsep):
        roots = dict(_directory_roots(directory))
        added += [root for root, subject in roots.items() if subject not in found]
        found.update(roots.values())
    if not added:
        return in_file
    return '\n'.join([in_file.rstrip(), *added]).strip() + '\n'


def _bundle_path() -> str:
    """
    A file holding certifi's roots and the operator's certificates, written once per process, for ``requests``.

    ``requests`` takes a path, not a context; the file is the engine's own,
    holds no secret, and is removed when the process exits.
    """
    cached = getattr(_bundle_path, 'cache', None)
    if cached:
        return cached
    import tempfile

    with tempfile.NamedTemporaryFile('w', suffix='.pem', delete=False, encoding='ascii') as out:
        out.write(roots_pem())
    atexit.register(_remove_quietly, out.name)
    _bundle_path.cache = out.name  # type: ignore[attr-defined]
    return out.name


def _remove_quietly(path: str) -> None:
    """Remove a file this process wrote, if it is still there."""
    try:
        os.unlink(path)
    except OSError:
        pass


def requests_kwargs() -> Dict[str, Any]:
    """
    What a node's ``requests`` session takes: the operator's proxy and roots when set; nothing when unset.

    Returns:
        ``proxies`` and ``verify`` (a bundle path) when set, for ``session.proxies``/``session.verify``.
    """
    outbound = current()
    if outbound is None:
        return {}
    kwargs: Dict[str, Any] = {}
    if outbound.proxy:
        url = outbound.proxy_url()
        kwargs['proxies'] = {'http': url, 'https': url}
    if outbound.ca_pem:
        kwargs['verify'] = _bundle_path()
    return kwargs


def outbound_session(session: Any, ca_file: str = '') -> Any:
    """
    Give a ``requests`` session another library built the outbound setting a node's own session has.

    For a session a node does not build itself (google-auth's ``AuthorizedSession``, say), where
    :func:`~ai.common.utils.no_env_http.no_cookie_session` cannot be used: it then reads nothing from the
    process environment (no proxy, ``.netrc`` or CA bundle variable), and, when the install names them,
    sends through the operator's proxy and verifies against the roots :func:`requests_kwargs` names. Unset,
    only ``trust_env`` changes: the session's own proxies and verification stay as they were.

    Args:
        session: The ``requests.Session`` (or a subclass) to configure.
        ca_file: A roots file a connection's CA was written into (its CA with the base's roots and the operator's,
            :func:`connection_roots_pem`), verified against in place of the operator's bundle; '' for none.

    Returns:
        The same session.
    """
    session.trust_env = False
    outbound = requests_kwargs()
    if 'proxies' in outbound:
        session.proxies.update(outbound['proxies'])
    if ca_file:
        session.verify = ca_file
    elif 'verify' in outbound:
        session.verify = outbound['verify']
    return session


def connection_requests_kwargs(ca_file: str) -> Dict[str, Any]:
    """
    A ``requests`` call's keywords for a connection that gives its own CA: the certificate check, and nothing else.

    For a connection that gives its server's CA (``connection_roots_pem(ca, pinned=True)`` written to a file): the
    call then verifies against that CA and the operator's only. Given per call rather than set on the session,
    because a call's own ``verify`` is the one thing requests does not let an environment CA variable replace.
    The session's proxies are left as they are, so a session that connects only to addresses it has already
    checked (``pinned_session``) keeps doing so; :func:`outbound_session` is the one that gives a session the
    operator's proxy.

    Args:
        ca_file: The file the call verifies against; empty for none.

    Returns:
        ``{'verify': ca_file}``, or ``{}`` when there is no file: the call's check is then the session's.
    """
    return {'verify': ca_file} if ca_file else {}


#: Why an https:// proxy's TLS was refused: its certificate is one neither the machine's store nor the operator's CA
#: file trusts. Names the setting, never the proxy's URL or its login
PROXY_CERTIFICATE_UNTRUSTED = (
    "The outbound proxy's certificate is not trusted: the machine's store and the operator's CA file do not "
    'vouch for it. Add the CA that issued it to RR_OUTBOUND_CA_FILE.'
)


def urllib_opener(*handlers: Any) -> urllib.request.OpenerDirector:
    """
    The urllib opener a node sends through: the operator's proxy and CA when the install names them, nothing else.

    ``urllib.request.urlopen`` and a bare ``build_opener`` read HTTP_PROXY, HTTPS_PROXY and NO_PROXY from the
    process environment and take neither the operator's proxy nor its CA. This one keeps the environment's proxies
    out (``ProxyHandler({})``), verifies against the machine's store with the operator's CA beside it
    (:func:`ssl_context` with ``system_store=True``), and sends through the operator's proxy for every host, whatever
    the environment's NO_PROXY names.

    An https:// operator proxy is reached over TLS, verified with the same context: the ``CONNECT`` and its
    ``Proxy-Authorization`` travel inside that TLS, never in clear, and the target's own TLS session runs inside the
    tunnel (:class:`_ProxyTunnelConnection`). A proxy whose certificate is not trusted is refused before anything is
    sent to it (:data:`PROXY_CERTIFICATE_UNTRUSTED`).

    Built per call, from the setting as it is then: an opener built at import would hold no setting at all, since an
    engine reads it after its nodes' modules load.

    Args:
        *handlers: The caller's own handlers (a redirect handler, say), added after these.

    Returns:
        The opener.
    """
    context = ssl_context(system_store=True)
    proxies = requests_kwargs().get('proxies')
    https_proxy = bool(proxies) and any(url.lower().startswith('https://') for url in proxies.values())
    https = _HttpsProxyTunnelHandler(context) if https_proxy else urllib.request.HTTPSHandler(context=context)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), https, *handlers)
    if proxies:
        opener.add_handler(_OperatorProxyHandler(proxies))
    return opener


class _ProxyTunnelConnection(http.client.HTTPSConnection):
    """
    An HTTPS connection through an https:// proxy: TLS to the proxy, ``CONNECT`` inside it, TLS to the target inside.

    ``http.client`` sends a tunnel's ``CONNECT`` on a plain socket, so an https:// proxy's login would cross in clear.
    Here the socket to the proxy is wrapped in TLS first (``proxy_context``, verified against the proxy's own name),
    the ``CONNECT`` and its headers are sent on that, and the target's session is a second TLS session over the
    first: urllib3's ``SSLTransport``, the transport its own https:// proxy pool uses (urllib3 ships in every engine
    with requests), verified with the request's context against the target's name. A request with no tunnel (plain
    http through the proxy) is sent on the proxy's TLS session as it is.
    """

    def __init__(self, *args: Any, proxy_context: ssl.SSLContext, **kwargs: Any) -> None:
        """An HTTPS connection whose host is the proxy; ``proxy_context`` verifies the proxy's certificate."""
        super().__init__(*args, **kwargs)
        self._proxy_context = proxy_context

    def connect(self) -> None:
        """Open TLS to the proxy, then the tunnel and the target's TLS inside it."""
        # The import is here, so a urllib3 that ever moved its transport fails the https:// proxy only
        from urllib3.util.ssltransport import SSLTransport

        sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        try:
            proxy = self._proxy_context.wrap_socket(sock, server_hostname=self.host)
        except ssl.SSLCertVerificationError:
            sock.close()
            raise OSError(PROXY_CERTIFICATE_UNTRUSTED) from None
        except BaseException:
            sock.close()
            raise
        self.sock = proxy
        if self._tunnel_host:
            # http.client's own CONNECT, its headers (Proxy-Authorization among them), and its refusal on a non-200
            # ("Tunnel connection failed: 407 ..."), all on the proxy's TLS session
            self._tunnel()
            self.sock = SSLTransport(proxy, self._context, server_hostname=self._tunnel_host)


class _HttpsProxyTunnelHandler(urllib.request.HTTPSHandler):
    """The HTTPS handler of an opener whose operator proxy is an https:// one: every request on a proxy tunnel."""

    def __init__(self, context: ssl.SSLContext) -> None:
        """Verify the proxy and the target with ``context`` (the machine's store and the operator's CA)."""
        super().__init__(context=context)
        self._tunnel_context = context

    def https_open(self, req: Any) -> Any:
        """Open the request on a :class:`_ProxyTunnelConnection` (the operator's proxy handler set the proxy)."""
        return self.do_open(
            functools.partial(_ProxyTunnelConnection, proxy_context=self._tunnel_context),
            req,
            context=self._tunnel_context,
        )


class _OperatorProxyHandler(urllib.request.ProxyHandler):
    """
    The operator's outbound proxy for every request, whatever the environment's NO_PROXY names.

    urllib's own handler skips the proxy for a host its environment lists in NO_PROXY (``proxy_bypass``);
    a node reads nothing from the environment, so this one never does. Otherwise it is urllib's.
    """

    def proxy_open(self, req: Any, proxy: str, type: str) -> Any:  # noqa: A002 (urllib's own name)
        """Send through the proxy, as urllib does, with no NO_PROXY check, and only once per request."""
        import base64

        # An http:// request through an https:// proxy comes back here as https (urllib reopens it with the proxy's
        # type): applied again, the proxy would become the request's tunnel host and the connection would send
        # CONNECT to the proxy itself. Already sent through the proxy, it goes on as it is: the absolute-form request
        # on the proxy's TLS session (:class:`_ProxyTunnelConnection` with no tunnel)
        if getattr(req, '_operator_proxied', False):
            return None
        req._operator_proxied = True
        orig_type = req.type
        proxy_type, user, password, hostport = urllib.request._parse_proxy(proxy)
        if proxy_type is None:
            proxy_type = orig_type
        # A user name sends the login, its password empty when the setting gives none (``ops:@``, ``ops@``), as
        # requests and httpx send it through the same proxy; urllib's own handler would drop it
        if user:
            creds = base64.b64encode(f'{unquote(user)}:{unquote(password or "")}'.encode()).decode('ascii')
            req.add_header('Proxy-authorization', 'Basic ' + creds)
        req.set_proxy(unquote(hostport), proxy_type)
        if orig_type == proxy_type or orig_type == 'https':
            return None
        return self.parent.open(req, timeout=req.timeout)
