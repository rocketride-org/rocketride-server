# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An Actor run of the Apify tool copies none of the run's log: the node hands the SDK no logger.

The SDK's ``ActorClient.call`` defaults ``logger`` to ``'default'``. For that it
builds a ``StatusMessageWatcher`` and a ``StreamedLog`` for the run; each starts
a thread of its own when entered and writes the run's log (the caller's input
and the content the Actor scraped) to stderr through a logger the SDK sets up.
These tests run the real SDK's ``call`` with only its edges replaced: the start
of the run and the wait for it (no network), and the two redirect builders,
which record that they were asked for instead of starting a thread.
"""

import contextlib
import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

pytest.importorskip('apify_client')

from apify_client import ApifyClient  # noqa: E402
from apify_client._resource_clients.actor import ActorClient  # noqa: E402
from apify_client._resource_clients.run import RunClient  # noqa: E402

from ..framework.controls import bind_call, control_config  # noqa: E402

#: The token the real SDK client is built with; no request carries it anywhere.
TOKEN = 'apify_api_test-run-log-token'  # gitleaks:allow


def _node_modules(monkeypatch):
    """The node's IGlobal and IInstance modules, imported over the real SDK with ``depends`` a no-op."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in ('nodes.tool_apify.IGlobal', 'nodes.tool_apify.IInstance'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return importlib.import_module('nodes.tool_apify.IGlobal'), importlib.import_module('nodes.tool_apify.IInstance')


@pytest.fixture
def sdk(monkeypatch):
    """
    The real SDK with its network edges and its two log redirects replaced by recorders.

    Returns:
        What the SDK was asked for: ``waits`` (one per wait for a run) and
        ``redirects`` (the name of each redirect built, each a thread the real one starts).
    """
    asked = SimpleNamespace(waits=[], redirects=[])

    def wait_for_finish(self, **kwargs):
        asked.waits.append(kwargs)
        return SimpleNamespace(default_dataset_id='')

    def redirect(name):
        def build(self, **kwargs):
            asked.redirects.append(name)
            return contextlib.nullcontext()

        return build

    monkeypatch.setattr(ActorClient, 'start', lambda self, **kwargs: SimpleNamespace(id='run-1'))
    monkeypatch.setattr(RunClient, 'wait_for_finish', wait_for_finish)
    monkeypatch.setattr(RunClient, 'get_status_message_watcher', redirect('status message watcher'))
    monkeypatch.setattr(RunClient, 'get_streamed_log', redirect('streamed log'))
    return asked


def test_a_run_is_waited_for_with_no_log_redirect_and_no_thread(monkeypatch, sdk):
    global_module, instance_module = _node_modules(monkeypatch)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(global_module.IGlobal, 'server', StandInServer({'apify': {'apikey': TOKEN}}))
    control = global_module.IGlobal()
    control._config_restricted = control_config('rocketride.tool_apify', {})
    # The control builds the real SDK client on the token and reads its run bounds from the config
    control.beginGlobal()
    assert isinstance(control.client, ApifyClient)
    instance = bind_call(instance_module.IInstance(), control)
    try:
        result = instance.run_actor(
            {'actor_id': 'apify/website-content-crawler', 'run_input': {'startUrls': [{'url': 'https://example.com'}]}}
        )
    finally:
        control.endGlobal()

    assert result == {'success': True, 'dataset_id': '', 'count': 0, 'items': []}
    assert len(sdk.waits) == 1
    assert sdk.redirects == []
