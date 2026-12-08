# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The HTTP clients a driver builds for itself, held to the node's connection and not to the engine's environment.

A converted node builds its own client with ``trust_env=False``, so nothing
it sends can be sent elsewhere by an ``HTTP_PROXY`` or ``HTTPS_PROXY`` in the
engine's environment, and no trust root comes from one either. Some drivers
build their client themselves and take none from their caller: astrapy builds
one per handle inside the commander that carries that handle's requests, and
chromadb builds the session its client sends on. Those clients would read the
environment, and the caller's token would go wherever it named.

``clients_ignore_the_environment`` gives such a driver's module an ``httpx``
whose clients are built with ``trust_env=False``, which covers every client
that module builds afterwards, however many it builds and whenever. A node
calls it before the driver's first client is built. Everything else about
httpx stays httpx's own.
"""

from http.cookiejar import CookieJar, DefaultCookiePolicy
from types import ModuleType
from typing import Any

__all__ = ['clients_ignore_the_environment', 'cookies_refused', 'no_cookies']


def cookies_refused() -> DefaultCookiePolicy:
    """
    The policy that keeps no cookie: every domain refused, so none is stored and none is sent.

    For a store a client holds already, such as a ``requests`` session's
    (``session.cookies.set_policy(cookies_refused())``). A client built with its own store
    takes :func:`no_cookies`.

    Returns:
        The policy.
    """
    return DefaultCookiePolicy(allowed_domains=[])


def no_cookies() -> CookieJar:
    """
    A cookie store that keeps none, for a client one caller shares across its requests.

    A client built once per caller sends every request on one session, so a cookie the
    provider sets on the first request rides on all the rest of them -- and on the
    requests of every control and every binding that shares that caller's client. Nothing
    a node does needs a cookie: the credential goes in a header the node sets itself. So
    the store refuses every domain, which stops one being kept and one being sent back.

    Returns:
        A jar for ``httpx.Client(cookies=...)``; a session that holds its own store takes
        :func:`cookies_refused` instead.
    """
    return CookieJar(policy=cookies_refused())


class _NoEnvHttpx:
    """``httpx`` as a driver's module sees it: the clients it builds read nothing from the environment."""

    def __init__(self, httpx: Any) -> None:
        self._httpx = httpx

    def __getattr__(self, name: str) -> Any:
        """Everything but the two client classes is httpx's own."""
        return getattr(self._httpx, name)

    def Client(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - httpx's own name, which the driver calls
        """An httpx client that follows no proxy the environment names and keeps no cookies."""
        return self._httpx.Client(*args, **{**kwargs, 'trust_env': False, 'cookies': no_cookies()})

    def AsyncClient(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - httpx's own name
        """The same for the async client, whether or not the node sends on one."""
        return self._httpx.AsyncClient(*args, **{**kwargs, 'trust_env': False, 'cookies': no_cookies()})


def clients_ignore_the_environment(module: ModuleType) -> None:
    """
    Hold the httpx clients a driver builds in ``module`` to what the node gives it, never the environment.

    Each client it builds afterwards carries ``trust_env=False`` and a cookie
    store that keeps none (:func:`no_cookies`), which is what a node's own
    client carries: the driver's client lives as long as the caller's, so a
    cookie set on one request would ride on all the rest of them.

    Done once per process, and harmless to call again: a module already held
    is left as it is. The module keeps the httpx it had for everything but
    the two client classes.

    Args:
        module: The driver's own module that builds the clients, which must
            build them from an ``httpx`` of its own (``astrapy.utils.api_commander``,
            ``chromadb.api.fastapi``).

    Raises:
        AttributeError: The module builds no httpx client of its own, so the
            driver changed and the node's call is looking at the wrong place.
    """
    httpx = getattr(module, 'httpx', None)
    if httpx is None:
        raise AttributeError(f'{module.__name__} builds no httpx client of its own')
    if not isinstance(httpx, _NoEnvHttpx):
        module.httpx = _NoEnvHttpx(httpx)
