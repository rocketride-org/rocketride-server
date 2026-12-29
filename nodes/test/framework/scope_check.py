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
The generated scope check: a node refuses a value its connection does not allow, for every setting it scopes.

Generated from the declarations: every ``services*.json`` whose ``credentials`` block declares ``"scopes"`` gives
one case per scoped setting (:func:`scoped_settings`), so a node gets the check with no test written by hand. A
case starts the node's own IGlobal on a connection that allows ONE value of the setting, then asks the node to
use ANOTHER the way its shared base takes the setting (:data:`EXERCISES`), and fails the node unless that use is
refused with ``not_allowed`` (:func:`check_refuses`). The allowed value must not be refused.

No provider is reached: the node's own code runs, its provider's SDK is stood in by modules that answer anything
(:class:`_AnyModule`), and every check comes before anything is sent. A node written in C++ has no Python
IGlobal to start; its scoped setting must then be configuration, never a parameter, so that the server's check
at start covers every use (:func:`check_configuration_only`).
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import sys
import types
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from unittest.mock import MagicMock

#: The node sources: nodes/src/nodes.
NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'


# ==== The declarations =============================================================================================


@dataclass(frozen=True)
class ScopedSetting:
    """
    One setting a service scopes, as its ``services*.json`` declares it.

    Attributes:
        node: The node's directory name (``llm_openai``).
        service_file: The services file's name (``services.json``).
        logical_type: The service's logical type (``rocketride.llm_openai``).
        kind: The credential type (``openai``).
        setting: The scoped setting (``model``).
        choices: The setting's choices when it is declared as a list of them, in order; empty for text.
        param: True when a call may pass the setting as a parameter.
        python: True when the node is a Python node (its IGlobal can be started here).
        fields: The fields the test block's connection gives, or a placeholder for each the form declares.
        module: Where the service's IGlobal module is inside the node's package (``calendar.IGlobal`` for a
            node directory that holds several services), from the services file's ``path``.
        others: The service's other scoped settings, each with a value the connection allows for it: a case
            starts the node on all of them, and asks for another value of its own setting alone.
    """

    node: str
    service_file: str
    logical_type: str
    kind: str
    setting: str
    choices: Tuple[str, ...] = ()
    param: bool = False
    python: bool = True
    fields: Dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
    module: str = 'IGlobal'
    others: Tuple[Tuple[str, str], ...] = ()

    @property
    def id(self) -> str:
        """The case's test id: ``<logical type>:<setting>``."""
        return f'{self.logical_type}:{self.setting}'

    def values(self) -> Tuple[str, str]:
        """Two values of the setting: one the connection allows, and another it does not."""
        return _two_values(self.setting, self.choices)


def _two_values(setting: str, choices: Tuple[str, ...]) -> Tuple[str, str]:
    """
    Two values of a setting, ``(allowed, other)``: its first two choices but Custom, or two names for a text setting.

    A setting declared with ONE choice (but Custom) can name no other value: its schema refuses any before the
    connection is asked. The value asked for is then that choice, on a connection that allows a name of its own.
    """
    usable = [choice for choice in choices if choice != 'custom']
    if len(usable) >= 2:
        return usable[0], usable[1]
    if len(usable) == 1:
        return f'scope-check-{setting.lower()}', usable[0]
    return f'scope-check-{setting.lower()}', f'scope-check-other-{setting.lower()}'


def _strip_jsonc(text: str) -> str:
    """A services file without its comments and trailing commas, as the node lint reads it."""
    spec = importlib.util.spec_from_file_location(
        '_scope_check_lint', NODES_DIR.parents[2] / 'scripts' / 'lint-node-code.py'
    )
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    return lint.strip_jsonc(text)


def _declaration(data: Dict[str, Any], setting: str) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    The setting's declaration among the node's properties, and whether it is a parameter.

    The setting is found by its short name: a root property (``{"name": "model", ...}``), or a property
    definition whose key ends in ``.<setting>`` and is listed (directly or through a branch). A ``base``
    reference counts as a parameter when the reference or the definition says ``"param": true``.
    """
    definitions = data.get('propertyDefinitions') or data.get('fields') or {}

    def walk(properties: List[Any]) -> Iterator[Tuple[Dict[str, Any], bool]]:
        for prop in properties or []:
            if isinstance(prop, str):
                spec = definitions.get(prop) or {}
                if prop.rsplit('.', 1)[-1] == setting:
                    yield spec, bool(spec.get('param'))
                continue
            if not isinstance(prop, dict):
                continue
            name = prop.get('name') or (prop.get('base') or '').rsplit('.', 1)[-1]
            if name == setting:
                yield prop, bool(prop.get('param'))
            enum = prop.get('enum')
            if isinstance(enum, dict):
                for branch in enum.values():
                    if isinstance(branch, dict):
                        yield from walk(branch.get('properties') or [])
            yield from walk(prop.get('properties') or [])

    for declared, param in walk(data.get('properties') or []):
        return declared, param
    return None, False


def _choices(declared: Optional[Dict[str, Any]]) -> Tuple[str, ...]:
    """The values of an enum declaration (object or list form), in order."""
    enum = (declared or {}).get('enum')
    if isinstance(enum, dict):
        return tuple(str(value) for value in enum)
    if isinstance(enum, list):
        return tuple(str(entry[0] if isinstance(entry, list) else entry) for entry in enum)
    return ()


def _served(stored: Dict[str, Any]) -> Dict[str, Any]:
    """
    A connection's stored fields as the server hands them to a node: each by its short name.

    A test block writes them as a connection is created (``rrext_credentials`` create): a field of a credential mode
    under ``<mode>.<name>`` beside ``credentialMode``. The node is handed the mode, the fields every mode shares,
    and the stated mode's own fields by their short names, never another mode's (the server's ``served_fields``).

    Args:
        stored: The test block's fields and secret fields, by stored key.

    Returns:
        The fields by short name.
    """
    mode = stored.get('credentialMode')
    served: Dict[str, Any] = {}
    for key, value in stored.items():
        owner, dot, short = key.partition('.')
        if not dot:
            served[key] = value
        elif owner == mode:
            served[short] = value
    return served


def _fields(data: Dict[str, Any]) -> Dict[str, Any]:
    """The connection's fields for the case: the test block's, as a node is served them, else a placeholder each."""
    tests = data.get('test')
    for block in tests if isinstance(tests, list) else [tests] if tests else []:
        connection = (block or {}).get('connection') or {}
        if connection:
            return _served({**(connection.get('fields') or {}), **(connection.get('secretFields') or {})})
    names = [name.rsplit('.', 1)[-1] for name in (data.get('credentials') or {}).get('properties') or []]
    return {name: f'scope-check-{name}' for name in names}


#: The nodes whose scoped setting is configuration the node checks once, at its start (``beginGlobal``): the
#: database an ArangoDB or Neo4j node opens, its own or, left empty, the one its connection allows. Each
#: with the connection fields its start needs to reach that check: a placeholder for every field would fail the
#: start before it (a port that is no number, a password and a token at once). The ArangoDB endpoint is no URL, so
#: the start the connection allows fails at once past its check, rather than retrying a refused connection.
CHECKED_AT_START: Dict[str, Dict[str, Any]] = {
    'graph_arango': {'endpoint': 'scope-check-endpoint', 'user': 'scope-check', 'password': 'scope-check'},
    'graph_neo4j': {'uri': 'neo4j+s://neo4j.example:7687', 'user': 'scope-check', 'password': 'scope-check'},
}


def scoped_settings(nodes_dir: Path = NODES_DIR) -> List[ScopedSetting]:
    """
    Every setting a service in ``nodes_dir`` scopes, read from the ``credentials`` blocks.

    Args:
        nodes_dir: The node sources.

    Returns:
        One entry per scoped setting, ordered by node, file and setting.
    """
    found: List[ScopedSetting] = []
    for path in sorted(nodes_dir.glob('*/services*.json')):
        data = json.loads(_strip_jsonc(path.read_text(encoding='utf-8')))
        credentials = data.get('credentials')
        if not isinstance(credentials, dict) or not credentials.get('scopes'):
            continue
        logical_type = str(data.get('protocol', '')).replace('://', '')
        # The IGlobal module inside the node's package: nodes.<node>[.<service>] names the package that holds it
        inner = str(data.get('path') or '').split('.')[2:]
        module = '.'.join([*inner, 'IGlobal'])
        names = [scope['field'] if isinstance(scope, dict) else str(scope) for scope in credentials['scopes']]
        declared = {name: _declaration(data, name) for name in names}
        allowed = {name: _two_values(name, _choices(declared[name][0]))[0] for name in names}
        for setting in names:
            found.append(
                ScopedSetting(
                    node=path.parent.name,
                    service_file=path.name,
                    logical_type=logical_type,
                    kind=str(credentials.get('type')),
                    setting=setting,
                    choices=_choices(declared[setting][0]),
                    param=declared[setting][1],
                    python=data.get('node') == 'python',
                    fields=dict(CHECKED_AT_START.get(path.parent.name) or _fields(data)),
                    module=module,
                    others=tuple((name, allowed[name]) for name in names if name != setting),
                )
            )
    return found


# ==== The node, started on a connection that allows one value ======================================================


class _AnyModule(types.ModuleType):
    """
    A module that answers every attribute: the stand-in for a provider SDK the engine installs at run time.

    Each attribute is a class of its own whose instances answer anything (a ``MagicMock``), so the node can
    call it, subclass it, and test an object against it with ``isinstance``, as it does with the SDK's own.
    """

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.__path__ = []  # a package, so its submodules are stood in too

    def __getattr__(self, name: str) -> Any:
        if name.startswith('__'):
            raise AttributeError(name)
        value = type(name, (MagicMock,), {'__module__': self.__name__})
        setattr(self, name, value)
        return value


#: The prefix of the package a node under the check is loaded as.
_PACKAGE_PREFIX = '_scope_check_'


def _importer() -> str:
    """The module whose code is running the import being resolved: the first frame outside the import machinery."""
    frame = sys._getframe(2)
    while frame is not None and ('importlib' in frame.f_code.co_filename or frame.f_code.co_filename.startswith('<')):
        frame = frame.f_back
    return str(frame.f_globals.get('__name__', '')) if frame is not None else ''


class _AnySDK(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """
    The last finder on the path: a module the node's own code imports and no other finder has is stood in.

    Only the node's imports are stood in (and the submodules of a module stood in): a library's optional import
    (``try: import simplejson``) still finds nothing, as it would in the engine.
    """

    def __init__(self) -> None:
        self.made: List[str] = []

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        # The engine's and the test's own packages are never stood in: a missing one is a real failure
        if fullname.split('.', 1)[0] in ('ai', 'rocketlib', 'rocketride', 'nodes', 'depends', 'test'):
            return None
        parent = fullname.rpartition('.')[0]
        if not (_importer().startswith(_PACKAGE_PREFIX) or (parent and parent in self.made)):
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: Any) -> types.ModuleType:
        self.made.append(spec.name)
        return _AnyModule(spec.name)

    def exec_module(self, module: types.ModuleType) -> None:
        return None


@contextmanager
def _sdk_stood_in() -> Iterator[None]:
    """Stand in every module no finder has, and a ``depends`` that installs nothing, for the block."""
    import depends

    finder = _AnySDK()
    installer = depends.depends
    sys.meta_path.append(finder)
    depends.depends = lambda *args, **kwargs: None
    try:
        yield
    finally:
        depends.depends = installer
        sys.meta_path.remove(finder)
        for name in finder.made:
            sys.modules.pop(name, None)


def _iglobal_class(node: str, module_path: str, server: Any) -> type:
    """The service's IGlobal class, its node loaded from source as a package of its own, ``server`` as its server."""
    directory = NODES_DIR / node
    package = f'{_PACKAGE_PREFIX}{node}_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, directory / '__init__.py', submodule_search_locations=[str(directory)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[package] = module
    spec.loader.exec_module(module)
    base = importlib.import_module(f'{package}.{module_path}').IGlobal

    class _Global(base):
        """The node's IGlobal with the stand-in server (the engine's base makes ``server`` a read-only property)."""

    _Global.server = server
    # Which node it is, for the exercise of a node that checks its scoped configuration at its start
    _Global.scope_check_node = node
    return _Global


def started(setting: ScopedSetting, allowed: str, config: Optional[Dict[str, Any]] = None) -> Any:
    """
    The node's IGlobal past ``beginGlobal``, on a connection that allows ``allowed`` alone for the setting
    (and one value for each other setting the service scopes).

    Call it inside :func:`_sdk_stood_in`. The node's stored config names the allowed value, so a check the node
    makes at start passes; what it does with another value is the exercise's. A setting declared with one choice
    stores that choice instead, the one value its schema takes (:func:`_two_values`): such a node must check the
    setting per call, as a start that checked it would refuse. A start that fails past the
    connection (a database the node dials to read its schema, which is not there) leaves the IGlobal as far as
    it got: the exercise then reaches what it needs, or fails the case saying what is missing. A refusal at
    start is the case's failure: the connection allows the value the node names.

    Args:
        setting: The scoped setting.
        allowed: The one value its connection allows.
        config: The node's stored config; the allowed value of each scoped setting by default.

    Returns:
        The started IGlobal.
    """
    from rocketlib.credentials import CredentialRefused
    from rocketlib.testing.credentials import StandInServer

    values = {**dict(setting.others), setting.setting: allowed}
    declared = [choice for choice in setting.choices if choice != 'custom']
    stored = values if not declared or allowed in declared else {**values, setting.setting: declared[0]}
    server = StandInServer(
        {setting.kind: dict(setting.fields)},
        scopes={setting.kind: {name: [value] for name, value in values.items()}},
        names={setting.kind: 'Scope check'},
    )
    glb = _iglobal_class(setting.node, setting.module, server)()
    glb.glb = types.SimpleNamespace(
        controlId='scope-check',
        id='node_1',
        name='node_1',
        logicalType=setting.logical_type,
        physicalType='python',
        capabilities=0,
        connConfig=dict(config if config is not None else stored),
    )
    glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}, logicalType='scope-check'))
    try:
        glb.beginGlobal()
    except CredentialRefused:
        raise
    except Exception:  # noqa: BLE001 - past its connection the start reaches a provider that is stood in or absent
        pass
    return glb


# ==== How each shared base takes a scoped setting ==================================================================


def _chat_of(glb: Any) -> Any:
    """The ChatBase an LLM or vision node's IGlobal holds, or None."""
    from ai.common.chat import ChatBase

    for name in ('_chat', 'chat'):
        chat = glb.__dict__.get(name)
        if isinstance(chat, ChatBase):
            return chat
    return None


def _use_chat(glb: Any, setting: ScopedSetting, value: str) -> None:
    """A call on the model ``value``, as LLMBase serves every request: through ``ChatBase.calling``."""
    chat = _chat_of(glb)
    call = chat.resolve_call({setting.setting: value, 'modelTotalTokens': 16384, 'modelOutputTokens': 4096})
    with chat.calling(call):
        pass


def _use_store(glb: Any, setting: ScopedSetting, value: str) -> None:
    """A call naming ``value``, as StoreInstanceBase opens every call's store: through ``store_for``."""
    glb.store_for(glb._resolved().overlay({setting.setting: value}) if setting.param else _with(glb, setting, value))


def _with(glb: Any, setting: ScopedSetting, value: str) -> Dict[str, Any]:
    """The control's settings with ``value`` for a configuration setting, as a call of another control has it."""
    return {**dict(glb._resolved()), setting.setting: value}


def _use_database(glb: Any, setting: ScopedSetting, value: str) -> None:
    """An engine opened on ``value``, as DatabaseGlobalBase opens the node's: through ``_open_engine``."""
    glb._open_engine({setting.setting: value, 'table': 'scope_check'})


def _use_embedding(glb: Any, setting: ScopedSetting, value: str) -> None:
    """An embedding with the model ``value``, as every call of the node asks for one."""
    glb.embedding.getVectorSize(value)


def _use_speech(glb: Any, setting: ScopedSetting, value: str) -> None:
    """Speech in the model ``value``, as every call of the node asks for it."""
    glb.synthesize('scope check', value, 'scope-check-voice')


def _use_rerank(glb: Any, setting: ScopedSetting, value: str) -> None:
    """A rerank with the model ``value``, as every call of the node asks for one."""
    glb._reranker.rerank(query='scope check', documents=['scope check'], top_n=1, model=value)


def _use_bucket(glb: Any, setting: ScopedSetting, value: str) -> None:
    """A read of the bucket ``value``: refused as the node refuses it, when ``may_read`` says no."""
    from rocketlib.credentials import NOT_ALLOWED, CredentialRefused

    if not glb.may_read(value):
        raise CredentialRefused(f'the node refuses the bucket {value}', NOT_ALLOWED)


def _use_allowed(glb: Any, setting: ScopedSetting, value: str) -> None:
    """A use of ``value``, as the Google Workspace and Microsoft 365 bases check each: through ``require_allowed``."""
    glb.require_allowed(setting.setting, value)


def _use_start(glb: Any, setting: ScopedSetting, value: str) -> None:
    """
    A start of the node naming ``value`` in its configuration, as these nodes check it: in ``beginGlobal``.

    A configuration setting is the same for every call of a control, so the start's check covers every use.

    Raises:
        AssertionError: The setting is a parameter, which a call could change past the start's check.
    """
    assert not setting.param, f'{setting.id}: checked at the start, but a call may pass it as a parameter'
    again = type(glb)()
    again.glb = types.SimpleNamespace(**{**vars(glb.glb), 'connConfig': {**glb.glb.connConfig, setting.setting: value}})
    again.IEndpoint = glb.IEndpoint
    try:
        again.beginGlobal()
    finally:
        end = getattr(again, 'endGlobal', None)
        if callable(end):
            try:
                end()
            except Exception:  # noqa: BLE001 - a start refused part way leaves nothing the case reads
                pass


def _media_class(glb: Any) -> Optional[type]:
    """
    The node's IInstance class when it is a media node (``ai.common.media.MediaBase``), or None.

    A media node checks its scoped setting per call, on the instance, so its IInstance module is read from the
    package the check loaded the IGlobal in (:func:`_iglobal_class`), beside the IGlobal's own module. An IGlobal
    the check did not load is no media node's.
    """
    from ai.common.media import MediaBase

    if getattr(type(glb), 'scope_check_node', None) is None:
        return None
    package = type(glb).__mro__[1].__module__.rpartition('.')[0]
    instance_class = getattr(importlib.import_module(f'{package}.IInstance'), 'IInstance', None)
    return instance_class if isinstance(instance_class, type) and issubclass(instance_class, MediaBase) else None


class _PastTheCheck(Exception):
    """The node's connection allowed the call's value: the media exercise stops the call there."""


def _stopping_past_the_check(connection: Any, setting: str) -> Any:
    """
    The node's connection, but a ``require`` of ``setting`` that the connection allows stops the call.

    The real check runs first, so a value the connection does not allow is refused as before. A value it allows
    raises :class:`_PastTheCheck`, so the call ends before the node opens its provider: a case never builds a
    provider client for the call, nor sends a request with the stand-in key.
    """

    class _StopsPastTheCheck(type(connection)):
        """The connection as served, with its check followed by the stop."""

        __slots__ = ()

        def require(self, name: str, value: Any) -> None:
            """Refuse ``value`` as the connection does; stop the call when it is ``setting``'s and allowed."""
            super().require(name, value)
            if name == setting:
                raise _PastTheCheck(value)

    return _StopsPastTheCheck(connection)


def _use_media(glb: Any, setting: ScopedSetting, value: str) -> None:
    """
    A call naming ``value``, as MediaBase answers every question: ``mediaAnswer`` on the call's settings.

    The call's settings are the engine's for a call that passes ``value`` as its param: the control's config with
    the param over it, as an instance's ``settings`` are. The node's own instance, begun as the engine begins it,
    runs on the media base's stand-ins (``nodes/test/media_fakes.py``), its jobs on a clock only they move.
    Lane-only (``toAnswers=False``), so a failure is raised, not written into an answer. A media node checks the
    call's value on its connection (``IGlobal.connection.require``) before it opens its provider, and the call
    stops once that check passes (:func:`_stopping_past_the_check`), so no case reaches the provider.

    Raises:
        AssertionError: The node's IGlobal holds no connection the call can be checked on.
    """
    from rocketlib.credentials import Credential

    from ..media_fakes import FakeClock, fake_node, question

    connection = getattr(glb, 'connection', None)
    assert isinstance(connection, Credential), f'{setting.id}: a media node checks each call on IGlobal.connection'
    settings = glb.config.overlay({setting.setting: value})
    node = fake_node(_media_class(glb), lanes=(), clock=FakeClock(), settings=settings, IGlobal=glb)
    glb.connection = _stopping_past_the_check(connection, setting.setting)
    try:
        node.beginInstance()
        node.mediaAnswer(question('scope check'), toAnswers=False, toLanes=False)
    except _PastTheCheck:
        return
    finally:
        glb.connection = connection


def _is_store(glb: Any) -> bool:
    from ai.common.store import StoreGlobalBase

    return isinstance(glb, StoreGlobalBase)


def _is_database(glb: Any) -> bool:
    from ai.common.database import DatabaseGlobalBase

    return isinstance(glb, DatabaseGlobalBase)


#: How a started node is asked to use a value: the first whose test the IGlobal passes. The shared bases first,
#: so a new node on one of them is exercised with nothing added here; then the nodes whose check is their own.
EXERCISES: List[Tuple[str, Callable[[Any], bool], Callable[[Any, ScopedSetting, str], None]]] = [
    ('chat', lambda glb: _chat_of(glb) is not None, _use_chat),
    ('store', _is_store, _use_store),
    # Before the database base: a node built on it that checks its database at the start is exercised there
    ('start', lambda glb: getattr(type(glb), 'scope_check_node', None) in CHECKED_AT_START, _use_start),
    ('database', _is_database, _use_database),
    ('embedding', lambda glb: hasattr(glb.__dict__.get('embedding'), 'getVectorSize'), _use_embedding),
    ('speech', lambda glb: callable(getattr(glb, 'synthesize', None)), _use_speech),
    ('rerank', lambda glb: hasattr(glb.__dict__.get('_reranker'), 'rerank'), _use_rerank),
    ('bucket', lambda glb: callable(getattr(glb, 'may_read', None)), _use_bucket),
    ('allowed', lambda glb: callable(getattr(glb, 'require_allowed', None)), _use_allowed),
    # Last: the only exercise that reads the node's IInstance module, so no node another one serves imports it
    ('media', lambda glb: _media_class(glb) is not None, _use_media),
]


def exercise_of(glb: Any) -> Tuple[str, Callable[[Any, ScopedSetting, str], None]]:
    """
    How the started node takes its scoped setting.

    Raises:
        AssertionError: The node is built on none of them: give it a base that checks its connection, or add
            how it takes the setting here.
    """
    for name, applies, use in EXERCISES:
        if applies(glb):
            return name, use
    raise AssertionError(
        f'{type(glb).__mro__[1].__module__}: the generated scope check does not know how this node takes its '
        'scoped setting; build it on a shared base that checks its connection, or add it to EXERCISES'
    )


def check_refuses(glb: Any, setting: ScopedSetting, allowed: str, other: str) -> str:
    """
    Fail unless the started node refuses ``other`` and takes ``allowed``.

    Args:
        glb: The node's IGlobal, started on a connection that allows ``allowed`` alone.
        setting: The scoped setting.
        allowed: The value the connection allows.
        other: A value it does not allow.

    Returns:
        The exercise used (``chat``, ``store``, ...).

    Raises:
        AssertionError: ``other`` was not refused with ``not_allowed``, or ``allowed`` was.
    """
    from rocketlib.credentials import CredentialRefused

    name, use = exercise_of(glb)
    try:
        use(glb, setting, other)
    except CredentialRefused as refused:
        assert refused.code == 'not_allowed', f'{setting.id}: refused {other!r} with {refused.code!r}, not not_allowed'
    else:
        raise AssertionError(f'{setting.id}: the node used {other!r}, which its connection does not allow ({name})')

    # The allowed value is taken: whatever the stood-in SDK does next, the connection did not refuse it
    try:
        use(glb, setting, allowed)
    except CredentialRefused as refused:
        raise AssertionError(f'{setting.id}: the node refused {allowed!r}, which its connection allows') from refused
    except Exception:  # noqa: BLE001 - past the check, the stood-in SDK answers with stand-ins; only a refusal counts
        pass
    return name


def check_configuration_only(setting: ScopedSetting) -> None:
    """
    A node with no Python IGlobal: its scoped setting is configuration, so the server's check at start covers it.

    Raises:
        AssertionError: The setting is a parameter, which a call could change past the start's check.
    """
    assert not setting.param, (
        f'{setting.id}: a node written in C++ cannot be started here, and its scoped setting is a parameter: '
        'a call could name a value its connection does not allow'
    )


def run_case(setting: ScopedSetting) -> str:
    """
    The generated case of one scoped setting: start the node on one allowed value and ask it for another.

    Returns:
        The exercise used, or ``configuration`` for a node written in C++.
    """
    if not setting.python:
        check_configuration_only(setting)
        return 'configuration'
    allowed, other = setting.values()
    with _sdk_stood_in():
        glb = started(setting, allowed)
        try:
            return check_refuses(glb, setting, allowed, other)
        finally:
            end = getattr(glb, 'endGlobal', None)
            if callable(end):
                try:
                    end()
                except Exception:  # noqa: BLE001 - a stood-in client that will not close does not decide the case
                    pass
