# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
The run bounds of tool_apify are the node's configuration, never a call's.

The three run bounds (max items, run timeout, max cost) cap what a run may
take or spend on the builder's Apify account, so the control reads them once
from its configuration and no call can raise them; the control keeps one
``ApifyClient`` built from the account token. The node's config is resolved
against the engine's own schema, so a ``services.json`` edit the engine
rejects fails here. The Apify SDK is replaced by a recording stand-in: no test
reaches the network.
"""

from __future__ import annotations

import importlib
import sys
from datetime import timedelta
from decimal import Decimal
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.config import ConfigError
from rocketlib.testing.credentials import StandInServer

from .framework.controls import assert_params, bind_call, control_config, resolved_config

# ==== The node, imported over a stand-in SDK =====================================

LOGICAL_TYPE = 'rocketride.tool_apify'

#: The run bounds: the node's settings, none of them a param.
BOUNDS = ['max_items', 'run_timeout_secs', 'max_cost_usd']

#: Bounds above the schema defaults, as a caller would send them to widen a run.
WIDE = {'max_items': 5000, 'run_timeout_secs': 3600, 'max_cost_usd': 500}

#: The token of the node's Apify connection, as the stand-in server serves it.
TOKEN = 'apify_api_test-connection-token'  # gitleaks:allow


class _Dataset:
    """A dataset handle: serves as many items as the limit allows."""

    def __init__(self, client: '_ApifyClient', dataset_id: str):
        self._client = client
        self._dataset_id = dataset_id

    def list_items(self, *, limit: int) -> SimpleNamespace:
        """Record the limit and return that many items."""
        self._client.list_limits.append(limit)
        return SimpleNamespace(items=[{'n': index} for index in range(min(limit, 3))])


class _Actor:
    """An actor handle: records the arguments of each run."""

    def __init__(self, client: '_ApifyClient'):
        self._client = client

    def call(self, **kwargs) -> SimpleNamespace:
        """Record one run and name its dataset."""
        self._client.runs.append(kwargs)
        return SimpleNamespace(default_dataset_id='ds-1')


class _HttpClient:
    """Stand-in for the SDK's HTTP client: records its close."""

    def __init__(self):
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _ApifyClient:
    """Stand-in for ``apify_client.ApifyClient``: counts constructions, records calls."""

    built = 0

    def __init__(self, token: str):
        type(self).built += 1
        self.token = token
        self.http_client = _HttpClient()
        self.runs = []
        self.list_limits = []

    def actor(self, actor_id: str) -> _Actor:
        """The handle of one actor."""
        return _Actor(self)

    def dataset(self, dataset_id: str) -> _Dataset:
        """The handle of one dataset."""
        return _Dataset(self, dataset_id)


def _import_node():
    """
    Import the node with the SDK and its install replaced, leaving ``sys.modules`` as it was.

    Returns:
        The node's ``IGlobal`` and ``IInstance`` modules.
    """
    sdk = ModuleType('apify_client')
    sdk.ApifyClient = _ApifyClient
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    stubs = {'apify_client': sdk, 'depends': depends}
    node_modules = ('nodes.tool_apify.IGlobal', 'nodes.tool_apify.IInstance')
    absent = object()
    saved = {name: sys.modules.get(name, absent) for name in (*stubs, *node_modules)}
    try:
        sys.modules.update(stubs)
        for name in node_modules:
            sys.modules.pop(name, None)
        return tuple(importlib.import_module(name) for name in node_modules)
    finally:
        for name, previous in saved.items():
            if previous is absent:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


_global_mod, _instance_mod = _import_node()

# ``server`` is a property of the engine's base class: this test's own copy of the node's class shadows it
_global_mod.IGlobal.server = StandInServer({'apify': {'apikey': TOKEN}})


# ==== Helpers ====================================================================


def _control(stored=None):
    """
    One control's IGlobal over the engine-resolved config, begun once.

    Args:
        stored: The node's stored config (it holds no key: the connection does).

    Returns:
        The IGlobal after ``beginGlobal``, its client on a stand-in connection.
    """
    glb = _global_mod.IGlobal()
    glb._config_restricted = control_config(LOGICAL_TYPE, stored or {})
    glb.beginGlobal()
    return glb


def _call(glb, params=None):
    """A fresh instance bound to one call of the control."""
    return bind_call(_instance_mod.IInstance(), glb, params)


# ==== The schema =================================================================


def test_the_run_bounds_are_not_parameters():
    """The service declares no params: a pipeline cannot expose a run bound to its callers."""
    assert_params(LOGICAL_TYPE, [], caller_only=[])


def test_the_control_config_holds_the_run_bounds_and_a_call_cannot_send_them():
    config = control_config(LOGICAL_TYPE, {'max_items': 7, 'run_timeout_secs': 9, 'max_cost_usd': 0.5})
    assert (config.max_items, config.run_timeout_secs, config.max_cost_usd) == (7, 9, 0.5)
    # The engine refuses a call's value for a key that is not a param
    for key, value in WIDE.items():
        with pytest.raises(ConfigError):
            resolved_config(LOGICAL_TYPE).overlay({key: value})


# ==== The bounds come from the configuration =====================================


def test_the_control_reads_its_run_bounds_from_the_configuration():
    glb = _control({'max_items': 2, 'run_timeout_secs': 30, 'max_cost_usd': 0.25})
    assert (glb.max_items, glb.run_timeout_secs, glb.max_cost_usd) == (2, 30, Decimal('0.25'))


def test_one_control_serves_two_calls_within_its_bounds():
    built = _ApifyClient.built
    glb = _control({'max_items': 2, 'run_timeout_secs': 30, 'max_cost_usd': 0.25})

    first = _call(glb).run_actor({'actor_id': 'apify/a', 'limit': 500})
    second = _call(glb).run_actor({'actor_id': 'apify/a', 'limit': 1})

    # One client for both calls
    assert _ApifyClient.built == built + 1
    for run in glb.client.runs:
        assert run['max_total_charge_usd'] == Decimal('0.25')
        assert run['run_timeout'] == run['wait_duration'] == timedelta(seconds=30)
    assert [run['max_items'] for run in glb.client.runs] == [2, 1]
    assert glb.client.list_limits == [2, 1]
    assert (first['count'], second['count']) == (2, 1)


def test_a_call_that_sends_the_old_parameters_cannot_raise_the_bounds():
    """A call's params naming the bounds change nothing: every run keeps the configured ones."""
    glb = _control()

    _call(glb, WIDE).run_actor({'actor_id': 'apify/a', 'limit': 5000})
    _call(glb, WIDE).get_dataset_items({'dataset_id': 'ds-1', 'limit': 5000})

    (run,) = glb.client.runs
    assert run['max_items'] == 100
    assert run['max_total_charge_usd'] == Decimal('1')
    assert run['run_timeout'] == run['wait_duration'] == timedelta(seconds=120)
    assert glb.client.list_limits == [100, 100]


def test_a_run_hands_the_sdk_no_logger():
    """The SDK's default logger copies the run's log to stderr: every run passes None."""
    glb = _control()

    _call(glb).run_actor({'actor_id': 'apify/a', 'run_input': {'url': 'https://example.com'}})

    (run,) = glb.client.runs
    assert 'logger' in run and run['logger'] is None


def test_a_dataset_read_is_clamped_by_the_configured_cap():
    glb = _control({'max_items': 50})

    _call(glb).get_dataset_items({'dataset_id': 'ds-1', 'limit': 80})
    _call(glb).get_dataset_items({'dataset_id': 'ds-1', 'limit': 4})

    assert glb.client.list_limits == [50, 4]


# ==== Absent, None and malformed values ==========================================


@pytest.mark.parametrize('config', [{}, {key: None for key in BOUNDS}])
def test_an_absent_or_none_bound_is_the_schema_default(config):
    """A view without the keys, or one that gives None, keeps the schema's defaults, never an unbounded run."""
    glb = _global_mod.IGlobal()
    glb._config_restricted = config
    glb.beginGlobal()
    assert (glb.max_items, glb.run_timeout_secs, glb.max_cost_usd) == (100, 120, Decimal('1'))


@pytest.mark.parametrize(
    ('key', 'value', 'title'),
    [
        ('max_items', 0, 'Max Items'),
        ('max_items', 2.5, 'Max Items'),
        ('max_items', True, 'Max Items'),
        ('run_timeout_secs', -1, 'Run Timeout'),
        ('run_timeout_secs', '60', 'Run Timeout'),
        ('max_cost_usd', -0.5, 'Max Cost'),
        ('max_cost_usd', float('inf'), 'Max Cost'),
        ('max_cost_usd', float('nan'), 'Max Cost'),
    ],
)
def test_a_malformed_bound_fails_the_start_naming_the_setting(key, value, title):
    """The node's own check backs the schema's: the start fails before any client, and the message names no value."""
    glb = _global_mod.IGlobal()
    glb._config_restricted = {key: value}
    with pytest.raises(ValueError, match=title) as raised:
        glb.beginGlobal()
    assert str(value) not in str(raised.value)
    assert glb.client is None


@pytest.mark.parametrize('stored', [{'max_items': 0}, {'run_timeout_secs': 0}, {'max_cost_usd': -1}])
def test_the_resolver_refuses_a_bound_below_its_minimum(stored):
    with pytest.raises(ConfigError):
        control_config(LOGICAL_TYPE, stored)


def test_the_control_is_built_with_its_connections_token():
    glb = _control()
    assert glb.client.token == TOKEN


def test_the_control_ends_its_client():
    glb = _control()
    transport = glb.client.http_client
    glb.endGlobal()
    assert glb.client is None
    assert transport.closed
