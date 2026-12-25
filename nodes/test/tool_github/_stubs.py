# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Module stubs shared by the tool_github unit tests.

The node imports ``rocketlib`` and ``ai.common.*``, which are only present inside
the engine. ``scoped_stubs`` installs light stand-ins for them, forces a clean
import of ``tool_github.*`` bound to the given node config, and on exit restores
every module it touched, including the ``tool_github.*`` modules another test file
imported earlier, so file order does not matter.

``ai.common.utils.decode_data_url`` and the tool-argument validators the node uses
(``normalize_tool_input``, ``require_str``, ``require_int``, ``optional_str``,
``optional_int``, ``optional_bool``, ``int_arg``) are the real helpers loaded from source: the node's PEM handling and input validation must match
what the engine does, not a copy of it. So are ``no_cookie_session`` and ``ConnectionOrigin`` (with its error),
the rule the connection's API URL is checked by.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

from .._real_utils import real_utils

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES_SRC = _REPO_ROOT / 'nodes' / 'src' / 'nodes'
_FILE_UTILS = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'file_utils.py'
_TOOL_ARGS = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'tool_args.py'
_TOOL_ARG_HELPERS = (
    'normalize_tool_input',
    'require_str',
    'require_int',
    'optional_str',
    'optional_int',
    'optional_bool',
    'int_arg',
    'require_str_list',
)

STUB_MODULE_NAMES = ('rocketlib', 'ai', 'ai.common', 'ai.common.utils')

#: The GitHub connection's fields as the node is handed them: its API URL, its credential mode and the
#: mode's own fields. A flat test config naming any of them names the connection.
CONNECTION_FIELDS = ('apiUrl', 'credentialMode', 'pat', 'appId', 'privateKey', 'installationId')

#: The API URL a GitHub connection's form starts with: GitHub.com's REST API.
GITHUB_COM = 'https://api.github.com'

#: The stored config the current ``install_stubs`` call bound; ``conn_config()`` reads it.
_CURRENT_CONN_CONFIG: dict = {}

#: The connection fields the current ``install_stubs`` call bound; ``connection_fields()`` reads them.
_CURRENT_CONNECTION: dict = {}


def to_conn_config(flat: dict | None) -> dict:
    """The node's stored config from a flat test config: every key but the connection's fields."""
    return {key: value for key, value in (flat or {}).items() if key not in CONNECTION_FIELDS}


def connection(**fields) -> dict:
    """
    A GitHub connection's fields as the server hands them to the node.

    The form's defaults stand for what ``fields`` leave out: GitHub.com's API URL and the
    ``pat`` credential mode, as a connection saved without changing them holds. A test of
    a GitHub App names ``credentialMode='app'`` (``_fake_github.app_config`` does).
    """
    return {'apiUrl': GITHUB_COM, 'credentialMode': 'pat', **fields}


def to_connection(flat: dict | None) -> dict:
    """The GitHub connection a flat test config names (``connection``); empty when it names no field of one."""
    named = {key: value for key, value in (flat or {}).items() if key in CONNECTION_FIELDS}
    return connection(**named) if named else {}


def conn_config() -> dict:
    """The stored config bound by the enclosing ``scoped_stubs``, for ``glb.connConfig``."""
    return dict(_CURRENT_CONN_CONFIG)


def connection_fields() -> dict:
    """The connection fields bound by the enclosing ``scoped_stubs``; empty when the config named none."""
    return dict(_CURRENT_CONNECTION)


# What the schema's defaults give every option the node's readers touch.
_OPTION_DEFAULTS = {
    'readOnly': False,
    'tools': [],
    'graphqlAllowMutations': False,
    'graphqlMaxResponseBytes': 4194304,
    'rateLimitBudgetSeconds': 60,
    'rateLimitMaxRetries': 3,
}


class FlatConfig(Mapping):
    """A flat test config read the way the node reads its ``ConfigView``: by item and attribute.

    For the reader-level tests: a value the schema refuses (a ``defaultRepo`` that is not
    text, say) never reaches the node through the resolver. These tests check the node's own
    readers (``node_config``), so they hand them the config directly, defaults applied.
    """

    def __init__(self, flat: dict | None) -> None:
        self._values = {**_OPTION_DEFAULTS, **(flat or {})}

    def __getitem__(self, key):
        return self._values[key]

    def __getattr__(self, name):
        if name.startswith('_') or name not in self._values:
            raise AttributeError(name)
        return self._values[name]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def flat_config(flat: dict | None) -> FlatConfig:
    """``flat`` as the node's readers see a config, defaults applied."""
    return FlatConfig(flat)


def call_options(github_client, **overrides) -> types.SimpleNamespace:
    """
    A call's options as ``IInstance._options`` builds them from the schema defaults, with ``overrides``.

    For the tests that wire a stand-in IGlobal: the options are what a call gathers from its control and its settings,
    so such a test sets them on the instance (``inst._call_options``).

    Args:
        github_client: The node's ``github_client`` module the test imported.
        **overrides: Option values to replace (``default_repo``, ``read_only``, ``tools``, ...).

    Returns:
        The options namespace.
    """
    values = {
        'default_repo': '',
        'read_only': False,
        'tools': frozenset(),
        'graphql_max_bytes': github_client.DEFAULT_GRAPHQL_MAX_BYTES,
        'graphql_allow_mutations': False,
        'retry_policy': github_client.RetryPolicy(),
    }
    values.update(overrides)
    return types.SimpleNamespace(**values)


if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))


def _load_real_decode_data_url():
    # file_utils imports ``filetype`` for guess_filename only; stand it in when absent.
    placeholder = None
    if importlib.util.find_spec('filetype') is None:
        placeholder = types.ModuleType('filetype')
        sys.modules['filetype'] = placeholder
    try:
        spec = importlib.util.spec_from_file_location('_tool_github_test_file_utils', _FILE_UTILS)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if placeholder is not None:
            sys.modules.pop('filetype', None)
    return module.decode_data_url


decode_data_url = _load_real_decode_data_url()


def _load_real_tool_args():
    """Load the engine's validators from source; ``rocketlib`` must already be stubbed."""
    spec = importlib.util.spec_from_file_location('_tool_github_test_tool_args', _TOOL_ARGS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_real_no_env_http():
    """Load the engine's HTTP helpers from source, with the utils module they import (``_real_utils``)."""
    return real_utils('no_env_http')


def install_stubs(node_config: dict | None = None) -> None:
    """Bind ``node_config`` (flat leaves) as the stored config and the connection, and stub the node's engine-only deps.

    The connection's fields (``CONNECTION_FIELDS``) are bound apart from the node's own
    settings. The stub ``rocketlib`` keeps the REAL ``IGlobalBase`` so ``self.config``
    resolves through the engine's schema for tool_github; ``warning`` is a Mock the tests
    inspect.
    """
    global _CURRENT_CONN_CONFIG, _CURRENT_CONNECTION
    _CURRENT_CONN_CONFIG = to_conn_config(node_config)
    _CURRENT_CONNECTION = to_connection(node_config)

    mod_rl = types.ModuleType('rocketlib')
    # The real submodules by their sys.modules entries, so a leaked stub parent cannot hide them.
    mod_rl.engine = importlib.import_module('rocketlib.engine')
    mod_rl.config = importlib.import_module('rocketlib.config')
    # Package-shaped: the stub searches the real package's directory, so a submodule
    # nobody imported yet (``rocketlib.process``, which IGlobalBase's begin/end hook
    # imports) loads the real one instead of failing with "'rocketlib' is not a package".
    mod_rl.__path__ = [str(Path(mod_rl.engine.__file__).parent)]
    mod_rl.__package__ = 'rocketlib'
    # The real self.server errors, by their class
    gateway = importlib.import_module('rocketlib.server')
    mod_rl.GatewayError = gateway.GatewayError
    mod_rl.NoConnectionError = gateway.NoConnectionError

    def mock_tool_function(*, input_schema=None, description=None, output_schema=None):
        # Stamp the metadata like rocketlib does, so the node's tool list is the real one.
        def decorator(fn):
            fn.__tool_meta__ = {
                'input_schema': input_schema,
                'description': description,
                'output_schema': output_schema,
            }
            return fn

        return decorator

    mod_rl.tool_function = mock_tool_function

    class IInstanceBase:
        @property
        def settings(self):
            """A call with no params of its own: the control's stored values (the full resolved view)."""
            return self.IGlobal._resolved()

        def _collect_tool_methods(self):
            # Same walk as rocketlib's IInstanceBase: every @tool_function method by name.
            return {
                name: getattr(self, name)
                for name in dir(type(self))
                if hasattr(getattr(type(self), name, None), '__tool_meta__')
            }

    # The real base: its ``config`` property resolves self.glb.connConfig against
    # the engine's schema for tool_github (rocketlib.filters is never stubbed).
    from rocketlib.filters import IGlobalBase, IValidatorBase

    mod_rl.IInstanceBase = IInstanceBase
    mod_rl.IGlobalBase = IGlobalBase
    mod_rl.IValidatorBase = IValidatorBase
    mod_rl.warning = Mock()
    sys.modules['rocketlib'] = mod_rl

    sys.modules['ai'] = types.ModuleType('ai')
    sys.modules['ai.common'] = types.ModuleType('ai.common')

    mod_ai_common_utils = types.ModuleType('ai.common.utils')
    tool_args = _load_real_tool_args()
    for name in _TOOL_ARG_HELPERS:
        setattr(mod_ai_common_utils, name, getattr(tool_args, name))
    mod_ai_common_utils.decode_data_url = decode_data_url
    # The REAL session helper, loaded from its own file like the validators above: a stand-in
    # returning a plain session would read the environment and carry a cookie through a redirect,
    # which is what the node moved off, so the tests of that would pass on the old behaviour
    mod_ai_common_utils.no_cookie_session = _load_real_no_env_http().no_cookie_session
    # The REAL connection-URL rule: the API URL check builds its result with it, so a stand-in would
    # decide which addresses the token may go to
    connection_origin = real_utils('connection_origin')
    mod_ai_common_utils.ConnectionOrigin = connection_origin.ConnectionOrigin
    mod_ai_common_utils.ConnectionOriginError = connection_origin.ConnectionOriginError
    sys.modules['ai.common.utils'] = mod_ai_common_utils


def _tool_github_modules() -> list[str]:
    return [k for k in sys.modules if k == 'tool_github' or k.startswith('tool_github.')]


@contextmanager
def scoped_stubs(node_config: dict | None = None, *, keep_modules: bool = False) -> Iterator[None]:
    """Install fresh stubs bound to ``node_config`` and re-import ``tool_github.*`` inside.

    Everything that touches ``tool_github.*`` (imports, patches, assertions) must happen
    inside this context. On exit the stubs are removed and the ``tool_github.*`` modules
    present before (another test file's module-level imports) are put back, so
    ``@patch('tool_github....')`` targets in that file keep pointing at its own modules.

    ``keep_modules=True`` is for a module-level import: the ``tool_github.*`` modules
    imported inside stay in ``sys.modules`` so the file's ``@patch`` targets resolve to them.
    """
    saved = {name: sys.modules.get(name) for name in (*STUB_MODULE_NAMES, *_tool_github_modules())}
    for name in _tool_github_modules():
        del sys.modules[name]
    install_stubs(node_config)
    try:
        yield
    finally:
        if not keep_modules:
            for name in _tool_github_modules():
                del sys.modules[name]
        for name, module in saved.items():
            if module is None:
                if not keep_modules or not name.startswith('tool_github'):
                    sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
