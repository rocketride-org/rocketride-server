# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""
The operating system's trust store, for every certificate an engine process checks.

Embedded Python on Windows ships a default SSL context that loads only a
narrow subset of the Windows ROOT store (often <30 CAs in practice on
locked-down corporate machines). Any HTTPS connection whose chain ends at a
root outside that subset fails with "unable to get local issuer
certificate": a model download from a public CDN, a provider's API, a
customer's own server.

:func:`ensure` patches Python's ``ssl`` module with ``truststore`` so
certificates are checked against the OS trust store directly (SChannel on
Windows, the Security framework on macOS, OpenSSL's system roots on Linux).
Effects:
  - All public CAs in the OS store are trusted, not just the subset
    `load_default_certs()` exposes.
  - Corporate root CAs deployed via Group Policy / MDM are picked up
    automatically — needed for any environment with TLS-intercepting proxies
    (Zscaler, Netskope, BlueCoat, etc.).
  - urllib, requests, httpx, and anything using a default SSL context all
    benefit from the same patch — no per-callsite changes needed.
  - Certificates loaded into a context (``load_verify_locations``, the
    operator's ``RR_OUTBOUND_CA_FILE``) are trusted beside the OS store. A
    context trusts the OS store whatever is loaded into it, and lists no CA
    certificates (its ``get_ca_certs()`` raises ``NotImplementedError``).
  - A connection pinned to its own CA must trust that CA alone (and the
    operator's), so its context is never truststore's: :func:`pinned_context`
    builds it on the standard library's class (:class:`PinnedContext`), which
    asks OpenSSL about the certificates loaded into it and nothing else.

When: once, as the process starts, by each process entry point, before it
imports anything that could keep a reference to ``ssl.SSLContext``: the
server's ``ai/eaas.py`` first thing, a task's ``ai/node.py`` right after
its packages are resolved (``_prepare_environment``). The order is what makes
the patch safe. A library that copies the class as it is imported
(``botocore.httpsession``, ``pymongo.ssl_context``) and builds a context after
the patch gets the original class, whose property setters look
``SSLContext`` up in the ``ssl`` module again, find truststore's subclass of
it, and recurse until the process dies of a stack overflow.

truststore and certifi are packages the engine always has
(``ai/requirements.txt``), so nothing is installed here.

Scope: this patches the Python `ssl` layer of this process. A child process
(a `pip install <url>` inside a loader, which uses pip's own bundled CA
store) is NOT covered here.

If truststore can't be imported or injected, this falls back to pointing
OpenSSL at certifi's bundle — better than the partial Windows store, but
won't pick up corporate CAs — and the process starts all the same.
"""

import functools
import os
import ssl

from engLib import debug

#: The standard library's own context class, whether or not :func:`ensure` has put truststore's in its place: the
#: switch's class is a subclass of it (CPython), so it is found in the MRO of whatever the ssl module names now
_STDLIB_CONTEXT = next(
    each for each in ssl.SSLContext.__mro__ if each.__module__ == 'ssl' and each.__name__ == 'SSLContext'
)

#: The C context's own properties: what the standard library's property setters write through
_C_CONTEXT = super(_STDLIB_CONTEXT, _STDLIB_CONTEXT)


def _held_property(name: str) -> property:
    """
    The standard library's property ``name``, its setter writing the C context's value directly.

    The standard library's setter writes through ``super(SSLContext, SSLContext)``, ``SSLContext`` looked up in the
    ssl module as it runs. After the switch that name is truststore's subclass of the standard library's class, so
    the lookup lands on the standard library's property again and the setter calls itself until the stack is gone.
    This one names the C context's descriptor once, as truststore's own class does for its inner context.

    Args:
        name: The property's name (``verify_mode``, ``verify_flags``, ``options``, ``maximum_version``).

    Returns:
        The property: the standard library's getter and documentation, this setter.
    """
    stdlib = getattr(_STDLIB_CONTEXT, name)
    native = getattr(_C_CONTEXT, name)

    def write(context: ssl.SSLContext, value: object) -> None:
        """Write ``value`` into the C context."""
        native.__set__(context, value)

    return property(stdlib.fget, write, doc=stdlib.__doc__)


class PinnedContext(_STDLIB_CONTEXT):
    """
    A TLS context that trusts the certificates loaded into it and nothing else, in a process that switched too.

    The standard library's class, never truststore's: OpenSSL checks the peer's chain against what was loaded, and
    the operating system's store is never asked. Two things make it usable after :func:`ensure`:

    - Its property setters hold the class (:func:`_held_property`): the standard library's recurse after the switch.
    - ``isinstance(context, ssl.SSLContext)`` holds for the class the ssl module names now. A driver that checks the
      context it is given against ``ssl.SSLContext`` as it runs (PyMySQL, asyncio's ``start_tls``, aiohttp) would
      otherwise refuse it, since truststore's class is a subclass of this one's parent, not of this one. Python's
      ``isinstance`` asks an object's ``__class__`` when its type is no subclass; truststore's class answers there in
      the same way for the same checks, on the runtimes where it is no subclass.
    """

    verify_mode = _held_property('verify_mode')
    verify_flags = _held_property('verify_flags')
    options = _held_property('options')
    maximum_version = _held_property('maximum_version')

    @property
    def minimum_version(self) -> ssl.TLSVersion:
        """The lowest TLS version the context speaks."""
        return _STDLIB_CONTEXT.minimum_version.fget(self)

    @minimum_version.setter
    def minimum_version(self, value: ssl.TLSVersion) -> None:
        """Set it as the standard library does (SSLv3 lifts its own ban first), writing the C context directly."""
        if value == ssl.TLSVersion.SSLv3:
            self.options &= ~ssl.Options.OP_NO_SSLv3
        _C_CONTEXT.minimum_version.__set__(self, value)

    @property
    def __class__(self) -> type:
        """
        This context's type; the ssl module's class after the switch, so that a check against it holds.

        The technique is truststore's own. What it cannot give: ``context.__class__(protocol)``
        builds a new context of the ssl module's class, which is not pinned, so a library that
        clones a context that way loses the pin (none the engine uses does); and after the
        switch the context reads as a ``truststore.SSLContext`` without having its ``_ctx``.
        """
        named = ssl.SSLContext
        return type(self) if issubclass(type(self), named) else named


@functools.lru_cache(maxsize=1)
def _client_verify_flags() -> ssl.VerifyFlags:
    """
    The verification flags ``ssl.create_default_context`` gives a client context on the Python running this.

    Read from the factory's own context, once, so whatever a version adds (Python 3.13 adds VERIFY_X509_STRICT and
    VERIFY_X509_PARTIAL_CHAIN) is kept; only the flags are taken, never the roots that context loaded.
    """
    return ssl.create_default_context().verify_flags


def pinned_context(cadata: str = '', *, cafile: str = '') -> PinnedContext:
    """
    A TLS client context that trusts exactly the certificates given, and never the operating system's store.

    For a connection pinned to its own CA: the caller gives that CA and the operator's certificates
    (``ai.common.utils.outbound`` does), and a server whose chain reaches neither is refused, before the switch to
    the OS trust store and after it. Set as ``ssl.create_default_context`` sets a client's: the certificate and its
    host name checked, the runtime's verification flags; ``SSLKEYLOGFILE`` is not read.

    Args:
        cadata: PEM text of the certificates; '' for none.
        cafile: A PEM file of them; '' for none.

    Returns:
        The context.
    """
    context = PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    context.verify_flags = _client_verify_flags()
    if cafile:
        context.load_verify_locations(cafile=cafile)
    if cadata.strip():
        context.load_verify_locations(cadata=cadata)
    return context


def ensure() -> None:
    """Check every certificate this process checks against the OS trust store, or against certifi's bundle.

    Called once, by a process entry point, as the process starts (see the
    module docstring for why there). Never raises: a trust store that cannot be
    switched must not stop the process from starting.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception as exc:
        # Fallback: point Python at certifi's CA bundle. Catches the "embedded
        # Python's default trust store is too small" case but won't help with
        # corporate TLS interception. Better than nothing.
        try:
            import certifi

            os.environ.setdefault('SSL_CERT_FILE', certifi.where())
            os.environ.setdefault('REQUESTS_CA_BUNDLE', certifi.where())
        except Exception as fallback_exc:
            # Both truststore and certifi fallback failed. Leave the default SSL
            # context untouched — downstream HTTPS calls will surface their own
            # error with a real traceback if validation fails.
            debug(f'ai.common.ssl: OS trust store unavailable ({exc}), and certifi too ({fallback_exc})')
            return
        debug(f"ai.common.ssl: OS trust store unavailable ({exc}); certificates are checked against certifi's bundle")
