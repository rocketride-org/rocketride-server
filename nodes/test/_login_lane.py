# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The egress proxy's login lane faked at ``self.server``, for the database nodes' tests (E6a).

A database node whose service declares a ``postgres``, ``mysql`` or
``mariadb`` credential gets, under ``credential`` in its config, the login
the server resolved (:func:`login`), and its ``self.server`` is bound to it.
:func:`gateway` installs the real ``NodeGateway`` behind ``self.server`` for
an engine of one runtime, so a node's engine and raw connections are the
real ones; :func:`handed_to_the_driver` stops a connection at the driver's
``connect`` and returns what it was handed, so no database is needed.
:func:`converted` runs the real converter over one component, with the
node's schema resolved by the engine from the node's ``services*.json`` as
written in this tree.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import sys
import types
from pathlib import Path
from typing import Any, Dict, Iterator, Optional
from unittest.mock import MagicMock

import pytest

from .framework.discovery import _parse_service_json

#: The node packages' sources.
NODES_SRC = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: The control the tests' logins name: its id's 32 hex digits.
HEX = '0123456789abcdef0123456789abcdef'

#: The engine's per-launch token: the login password under spawn.
TOKEN = 'engine-token-for-login-tests'

#: The proxy's listener port per login protocol.
PORTS = {'postgres': 7481, 'mysql': 7482, 'mariadb': 7483}

#: The binding a request current in these tests names (its correlationId, R396).
BINDING = 'b' * 32


@contextlib.contextmanager
def request_current(binding: str = BINDING) -> Iterator[None]:
    """
    Make a request current: the engine's binding source answers ``binding``; removed after.

    Args:
        binding: The current request's correlationId.
    """
    from ai.egress.client import set_binding_source

    set_binding_source(lambda: binding)
    try:
        yield
    finally:
        set_binding_source(None)


def login(protocol: str = 'postgres', node: str = 'db_1') -> Dict[str, Any]:
    """
    A login type's resolved value, as the server's ``credential_value`` computes it.

    Args:
        protocol: ``postgres``, ``mysql`` or ``mariadb``; the type has the same name.
        node: The node's id.

    Returns:
        ``{node, control, url: '', host, port, user, verify: None, scopes, protocol, type}``.
    """
    return {
        'node': node,
        'control': f'=control/{HEX}',
        'url': '',
        'host': '127.0.0.1',
        'port': PORTS[protocol],
        'user': f'{protocol}/{HEX}~{node}~write',
        'verify': None,
        'scopes': ['write'],
        'protocol': protocol,
        'type': protocol,
    }


@contextlib.contextmanager
def gateway(runtime: str = 'spawn') -> Iterator[None]:
    """
    Install the real ``NodeGateway`` for an engine of ``runtime`` behind every ``self.server``; removed after.

    Args:
        runtime: ``spawn`` (the token is the password) or ``docker`` (no password).
    """
    from rocketlib.gateway import _test_gateway

    from ai.egress.client import NodeGateway, ProxyEndpoints

    section = {'runtime': runtime, 'host': '127.0.0.1', 'ports': {'http': 7480, **PORTS}, 'token': TOKEN}
    _test_gateway(NodeGateway(ProxyEndpoints.from_task_file(section)))
    try:
        yield
    finally:
        _test_gateway(None, unset=True)


class _Stop(Exception):
    """Raised by the stand-in driver ``connect``: nothing past it runs."""


def handed_to_the_driver(engine: Any) -> Dict[str, Any]:
    """
    Open a connection on ``engine`` and return what its driver's ``connect`` was handed.

    The dialect's ``connect`` is replaced on this engine only; the
    ``do_connect`` listeners run before it, so a password the token hook
    added is among what it sees.

    Args:
        engine: A SQLAlchemy engine.

    Returns:
        The keyword arguments.
    """
    seen: Dict[str, Any] = {}

    def connect(*cargs: Any, **cparams: Any) -> None:
        seen.update(cparams)
        raise _Stop

    engine.dialect.connect = connect
    with pytest.raises(_Stop):
        engine.connect()
    return seen


def service(node: str, file: str = 'services.json') -> Dict[str, Any]:
    """
    One of a node's service definitions, read as the node test framework reads it.

    Args:
        node: The node's folder.
        file: The services file in it.

    Returns:
        The definition.
    """
    definition = _parse_service_json(str(NODES_SRC / node / file))
    assert definition is not None, f'{node}/{file} does not parse'
    return definition


def load_module(node: str, name: str, package: str) -> types.ModuleType:
    """
    Load one of a node's modules under a synthetic package, ``depends`` stood in, and keep it loaded.

    Args:
        node: The node's folder.
        name: The module, without ``.py``.
        package: The synthetic package's name, so its relative imports resolve inside the node's folder.

    Returns:
        The module.
    """
    if package not in sys.modules:
        module = types.ModuleType(package)
        module.__path__ = [str(NODES_SRC / node)]
        sys.modules[package] = module
    saved = sys.modules.get('depends')
    sys.modules['depends'] = MagicMock()
    try:
        return importlib.import_module(f'{package}.{name}')
    finally:
        if saved is None:
            sys.modules.pop('depends', None)
        else:
            sys.modules['depends'] = saved


def bound(cls: type, logical_type: str, conn_config: Optional[Dict[str, Any]]) -> Any:
    """
    A node's IGlobal (or IValidator) whose control's config is ``conn_config``, as the engine sets ``glb``.

    Args:
        cls: The class.
        logical_type: The service's logical type, whose engine schema resolves ``self.config``.
        conn_config: The control's config, ``credential`` included when the server wrote one.

    Returns:
        The object; ``self.server`` is bound to the credential when there is one.
    """
    node = object.__new__(cls)
    node.glb = types.SimpleNamespace(
        connConfig=conn_config, logicalType=logical_type, id='db_1', name='db_1', controlId=''
    )
    return node


def converted(node: str, file: str, provider: str, config: Dict[str, Any]) -> Any:
    """
    Run the real converter over one component whose stored config is ``config``.

    The schema is the engine's resolution of the node's services file as it
    is in this tree, served as a custom definition under a probe name (its
    icon, test block and credentials block left out: none of them shapes the
    schema), so the converter sees exactly the fields the file declares.

    Args:
        node: The node's folder.
        file: The services file.
        provider: The component's provider, the one the lookup answers.
        config: The stored config.

    Returns:
        The ``ConvertResult``.
    """
    import rocketlib

    from ai.modules.task.task_convert import convert_pipeline

    # Step 1: the file's schema, resolved by the engine under a probe name
    raw = service(node, file)
    probe = {key: value for key, value in copy.deepcopy(raw).items() if key not in ('icon', 'test', 'credentials')}
    probe['protocol'] = f'{provider}_login_lane_probe://'
    schema = rocketlib.getServiceDefinitions([probe])['services'][f'{provider}_login_lane_probe']

    # Step 2: one component of that provider, converted with the file's own legacy block
    def lookup(name: str):
        return (schema, raw) if name == provider else (None, None)

    pipeline = {
        'name': 'p',
        'project_id': 'p',
        'components': [{'id': 'db_1', 'provider': provider, 'name': 'DB', 'config': config}],
    }
    return convert_pipeline(pipeline, lookup)
