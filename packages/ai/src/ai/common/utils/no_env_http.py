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
from typing import Any, Dict

from .outbound import httpx_kwargs, requests_kwargs, with_operator_roots

__all__ = ['clients_ignore_the_environment', 'cookies_refused', 'no_cookie_session', 'no_cookies']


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


def no_cookie_session() -> Any:
    """
    A ``requests`` session that keeps no cookie and reads nothing from the environment.

    The policy on a session's own store is not enough: ``requests`` prepares each request with a
    cookie store of its own, built with the default policy, and a redirect's ``Set-Cookie`` is
    extracted into THAT store and sent to the redirect's target -- the session's store stays empty,
    so nothing is kept for a later call, but the hop carries it. Every store this session makes
    refuses, so no hop does.

    It also sets ``trust_env = False``, rather than leaving that to each caller. Both halves are
    this module's subject, and its httpx side has always forced both: every client
    :func:`clients_ignore_the_environment` hands back carries ``trust_env=False`` and a refusing
    cookie store. A helper that quietly did one of the two was the shape that produced this defect
    twice -- seven sessions set the environment half by hand and none of them covered the redirect.
    A caller may still set it again; setting it to False twice is setting it once.

    Returns:
        The session, for a caller to hold and close as it would any other.
    """
    import requests

    class _NoCookies(requests.Session):
        """A session whose own store and whose every prepared request's store refuse."""

        def prepare_request(self, request):
            """Prepare as ``requests`` does, then hold the request's own store to the same policy."""
            prepared = super().prepare_request(request)
            jar = getattr(prepared, '_cookies', None)
            if jar is not None:
                # Kept by the copy a redirect makes of it (RequestsCookieJar.copy carries the policy)
                jar.set_policy(cookies_refused())
            return prepared

    session = _NoCookies()
    session.cookies.set_policy(cookies_refused())
    session.trust_env = False
    # The operator's outbound proxy and CA bundle, when the install names them (ai.common.utils.outbound)
    outbound = requests_kwargs()
    if 'proxies' in outbound:
        session.proxies.update(outbound['proxies'])
    if 'verify' in outbound:
        session.verify = outbound['verify']
    return session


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
        """An httpx client that follows no proxy the environment names, keeps no cookies, and takes the operator's."""
        return self._httpx.Client(*args, **_held(kwargs))

    def AsyncClient(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - httpx's own name
        """The same for the async client, whether or not the node sends on one."""
        return self._httpx.AsyncClient(*args, **_held(kwargs))


def _held(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """
    A driver's client arguments, held to the node: no environment, no cookies, the operator's proxy and roots.

    The operator's proxy always applies. A driver that passes its own verify keeps its choice, with the
    operator's certificates trusted beside it (off stays off); one that passes none gets the operator's roots.
    Unset, this adds exactly trust_env and cookies, as before.
    """
    outbound = httpx_kwargs()
    held = {**kwargs, 'trust_env': False, 'cookies': no_cookies()}
    if 'proxy' in outbound:
        held['proxy'] = outbound['proxy']
    if 'verify' in kwargs:
        held['verify'] = with_operator_roots(kwargs['verify'])
    elif 'verify' in outbound:
        held['verify'] = outbound['verify']
    return held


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
