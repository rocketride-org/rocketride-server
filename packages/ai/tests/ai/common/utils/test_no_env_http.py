# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The httpx clients a driver builds for itself are held to the node, not to the engine's environment.

A driver that builds its own clients and takes none from its caller is given
an ``httpx`` whose clients carry ``trust_env=False``. What is checked here is
that every client the module builds afterwards carries it, that nothing else
about httpx changes, and that a module which builds no client of its own is
refused rather than quietly left alone.
"""

import types

import httpx
import pytest

from ai.common.utils import clients_ignore_the_environment


def _driver():
    """A driver's module as one looks from the outside: it builds its clients from an httpx of its own."""
    module = types.ModuleType('a_driver.transport')
    module.httpx = httpx
    return module


def test_a_client_the_driver_builds_follows_no_proxy_the_environment_names(monkeypatch):
    """The client is the driver's own in every other way: its verify, its limits, its timeout."""
    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example:3128')
    module = _driver()

    clients_ignore_the_environment(module)
    client = module.httpx.Client(timeout=None, limits=httpx.Limits(max_connections=4))

    try:
        assert client.trust_env is False
        # httpx mounts the environment's proxies when the client is built; none was mounted
        assert client._mounts == {}
        assert client.timeout == httpx.Timeout(None)
    finally:
        client.close()


def test_the_async_client_is_held_to_the_same_rule():
    """Whether or not the node sends on one, the driver's async client reads the environment no more."""
    module = _driver()

    clients_ignore_the_environment(module)
    client = module.httpx.AsyncClient()

    assert client.trust_env is False


def test_everything_else_about_httpx_stays_httpx_s_own():
    """Only the two client classes are the node's business: the rest of the module answers as httpx does."""
    module = _driver()

    clients_ignore_the_environment(module)

    assert module.httpx.URL is httpx.URL
    assert module.httpx.Limits is httpx.Limits
    assert isinstance(module.httpx.Timeout(5.0), httpx.Timeout)


def test_a_module_already_held_is_left_as_it_is():
    """It is called once per process, and a node that calls it again changes nothing."""
    module = _driver()

    clients_ignore_the_environment(module)
    held = module.httpx
    clients_ignore_the_environment(module)

    assert module.httpx is held


def test_a_module_that_builds_no_client_of_its_own_is_refused():
    """The driver changed, or the node named the wrong module: that is said, not passed over."""
    module = types.ModuleType('a_driver.somewhere_else')

    with pytest.raises(AttributeError) as problem:
        clients_ignore_the_environment(module)

    assert 'a_driver.somewhere_else' in str(problem.value)
