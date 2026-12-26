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

import os

from engLib import debug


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
