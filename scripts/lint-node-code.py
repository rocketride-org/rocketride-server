#!/usr/bin/env python3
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
"""Lint a node package's Python against the node contract (plan 4.1, 4.3).

Static, deterministic, stdlib only: it parses every ``.py`` under a node
directory and never imports it. One check per rule of the contract:

  module-cache     a module-level mutable container written from function code,
                   a module global rebound from config, or an ``lru_cache`` /
                   ``cache`` function called with config-derived arguments.
                   Module scope holds constants, fixed tables and singletons
                   shared by every control; nothing per control lives there.
  bag-write        a write into the endpoint ``bag`` (item store or delete, or
                   a mutating method). A control's objects live on its IGlobal.
  class-mutable    a mutable container assigned in the class body of an
                   ``IGlobal`` / ``IInstance``: it is shared by every control
                   and every binding. Initialise it in ``__init__`` / ``begin*``.
  print-logging    ``print`` or the ``logging`` module in node code. Output goes
                   through rocketlib's ``debug`` / ``warning`` / ``error``.
  global-unclosed  ``beginGlobal`` stores a built object on ``self`` that
                   ``endGlobal`` never touches (best-effort pairing by attribute
                   name, following ``self.<method>()`` calls inside the class).
  param-in-global  ``beginGlobal`` reads a ``param``-flagged key through
                   ``self.config``: a parameter is per call (``self.settings``).
  caller-write     a class-level ``caller`` / ``_caller`` or any assignment to
                   ``.caller`` / ``._caller``: the engine binds the caller once.
  identity-persist a caller identity field (``self.caller.userId`` and the
                   other identity fields, or a name assigned from one) that
                   reaches a call, a container, an attribute or a return:
                   whatever a node keeps per owner lives in ``self.state`` /
                   ``self.files``, which the server keys by the binding's
                   owner (plan 5.7). Logging and the two doors are not sinks.
  introspection    ``gc``, ``inspect.stack`` or ``sys.modules`` of another
                   package: a node never reaches past its own objects.
  glb-pipetype     any ``.glb`` or ``.pipeType`` read: the node's identity is
                   ``self.config.node`` (plan 5.6.4).
  state-key        a state key the node names statically (a string literal, a
                   module constant spelled from literals, or the known start
                   of an f-string or a ``+``) in ``self.state.<op>(...)`` or
                   ``self.state.at(...).<op>(...)`` that does not start with
                   one of the node's own providers and a dot: every node of
                   a scope shares one pool of keys, so a key is named
                   ``<provider>.<key>``. A key built at run time is not checked.
  closing-hook     a node instance class defining ``closing``: the hook is
                   named ``flush`` (the engine reaches ``closing`` only as the
                   older name of the same hook).
  flush-release    a release inside a node's ``flush``, or in a method it calls
                   through ``self.<m>()``: closing a file, connection or client,
                   stopping a process or thread, deleting a temporary file or
                   folder, ``del self.<attr>``. ``flush`` may run more than once
                   per object; releases belong in ``close``, which always runs.
                   A line whose comment carries ``# flush-release-ok: <why>``,
                   with a reason, is exempt.
  close-unguarded  a release call in a node's ``close`` (or a method it calls
                   through ``self.<m>()``, or a local function it calls by
                   name) that no ``try``/``except`` guards: a ``close`` that
                   raises stops the close pass of every node after it, so each
                   release is guarded and its failure logged. A guard's handler
                   catches the release's failure (not only exceptions no
                   release raises, such as ``ValueError``) and raises nothing;
                   a ``try`` with ``except*`` guards nothing.

The checks are best-effort static analysis: they refuse the patterns, they do
not prove their absence. The runtime half is the two-replica test (plan 4.3).

Usage: lint-node-code.py <node-dir> [<node-dir> ...]
       lint-node-code.py --all nodes/src/nodes
"""

import ast
import json
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, Iterator, List, Optional, Set

# =============================================================================
# Vocabulary
# =============================================================================

#: Call names that build a mutable container.
MUTABLE_FACTORIES = {
    'dict',
    'list',
    'set',
    'bytearray',
    'defaultdict',
    'OrderedDict',
    'deque',
    'Counter',
    'ChainMap',
    'WeakValueDictionary',
    'WeakKeyDictionary',
    'WeakSet',
}

#: Methods that mutate a container in place.
MUTATORS = {
    'append',
    'appendleft',
    'extend',
    'extendleft',
    'insert',
    'add',
    'update',
    'setdefault',
    'pop',
    'popitem',
    'popleft',
    'remove',
    'discard',
    'clear',
    '__setitem__',
    '__delitem__',
}

#: Decorators that memoise a function on its arguments for the life of the process.
MEMO_DECORATORS = {'lru_cache', 'cache', 'cached'}

#: Names whose value is the node's configuration (the taint sources).
CONFIG_NAMES = {'config', 'settings', 'connConfig'}

#: The caller's identity fields (plan 4.1 rule 7): who a call is for. Whatever a
#: node persists by identity is keyed by the SERVER (self.state / self.files).
IDENTITY_FIELDS = {'userId', 'teamId', 'orgId', 'address', 'controlId'}

#: The two attributes the caller record is read through.
CALLER_NAMES = {'caller', '_caller'}

#: Calls that only convert, test or log a value: an identity passed to one persists nothing.
IDENTITY_SAFE_CALLS = {
    'str',
    'repr',
    'len',
    'bool',
    'format',
    'isinstance',
    'debug',
    'info',
    'warning',
    'error',
    'sendSSE',
}

#: The doors whose identity the server stamps (plan 5.7).
DOOR_NAMES = {'state', 'files'}

#: The ``self.state`` methods whose first argument is a state key.
STATE_KEY_METHODS = {'get', 'put', 'delete', 'incr', 'lock'}

#: Name words of a beginGlobal call that opens something (a connection, a client, a worker).
OPENER_WORDS = {
    'connect',
    'open',
    'start',
    'client',
    'session',
    'pool',
    'load',
    'spawn',
    'launch',
    'popen',
    'thread',
    'subscribe',
    'listen',
}

#: Capitalised callees that build a value, not a resource.
VALUE_TYPES = {
    'Decimal',
    'Fraction',
    'Path',
    'PurePath',
    'UUID',
    'Lock',
    'RLock',
    'Event',
    'Condition',
    'Semaphore',
    'BoundedSemaphore',
}

#: Class names whose body the class-mutable rule inspects.
NODE_CLASSES = ('IGlobal', 'IInstance')

#: Name endings of a node's instance class, or of the class it is built on, for
#: the flush and close rules (``IInstance``, a shared ``MediaInstance``, ``IInstanceBase``).
INSTANCE_CLASS_ENDINGS = ('Instance', 'InstanceBase')

#: Methods whose call releases what a node holds, on any receiver: a file, a
#: connection or a client, a process or a thread, a lock, a temporary file or folder.
RELEASE_METHODS = {
    'close',
    'disconnect',
    'shutdown',
    'terminate',
    'kill',
    'stop',
    'release',
    'unlink',
    'rmdir',
    'cleanup',
}

#: Functions that delete files or folders, read only on the module that owns
#: them (``os.remove``, never a list's ``remove``).
RELEASE_FUNCTIONS = {'os': {'remove', 'removedirs', 'rmdir', 'unlink'}, 'shutil': {'rmtree'}}

#: The same functions called by a bare imported name.
RELEASE_NAMES = {'rmtree'}

#: Built-in exceptions a release does not raise. An ``except`` naming only these
#: (``except ValueError``) lets a release's own failure (an ``OSError``, a driver's
#: error) through, so it guards nothing for close-unguarded.
NOT_RELEASE_FAILURES = frozenset(
    {
        'ArithmeticError',
        'AssertionError',
        'AttributeError',
        'FloatingPointError',
        'GeneratorExit',
        'ImportError',
        'IndexError',
        'KeyError',
        'KeyboardInterrupt',
        'LookupError',
        'ModuleNotFoundError',
        'NameError',
        'NotImplementedError',
        'OverflowError',
        'RecursionError',
        'StopAsyncIteration',
        'StopIteration',
        'SyntaxError',
        'SystemExit',
        'TypeError',
        'UnboundLocalError',
        'UnicodeDecodeError',
        'UnicodeEncodeError',
        'UnicodeError',
        'UnicodeTranslateError',
        'ValueError',
        'ZeroDivisionError',
    }
)

#: The comment that exempts one line from flush-release; a reason must follow it.
FLUSH_RELEASE_OK = '# flush-release-ok:'


# =============================================================================
# Findings
# =============================================================================


@dataclass(frozen=True)
class Finding:
    """One contract violation at one source line."""

    rule: str
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        """Render as ``path:line: [rule] message``."""
        return f'{self.path}:{self.line}: [{self.rule}] {self.message}'


# =============================================================================
# services*.json: param-flagged leaf names
# =============================================================================


def strip_jsonc(s: str) -> str:
    """Remove ``//`` comments and trailing commas from a JSONC document (never inside a string)."""
    out, i, n, instr = [], 0, len(s), False
    while i < n:
        c = s[i]
        if instr:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                instr = False
            i += 1
            continue
        if c == '"':
            instr = True
            out.append(c)
            i += 1
            continue
        if c == '/' and i + 1 < n and s[i + 1] == '/':
            while i < n and s[i] != '\n':
                i += 1
            continue
        out.append(c)
        i += 1
    return _drop_trailing_commas(''.join(out))


def _drop_trailing_commas(s: str) -> str:
    """Drop each comma that only whitespace separates from a closing brace or bracket, outside strings."""
    out, i, n, instr = [], 0, len(s), False
    while i < n:
        c = s[i]
        if instr:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                instr = False
            i += 1
            continue
        if c == '"':
            instr = True
        elif c == ',':
            j = i + 1
            while j < n and s[j].isspace():
                j += 1
            if j < n and s[j] in '}]':
                i += 1
                continue
        out.append(c)
        i += 1
    return ''.join(out)


def param_names(node_dir: Path) -> Set[str]:
    """
    Return the leaf names the node's services*.json flag ``param: true``.

    A leaf's name is its ``name`` when it carries one, else the last dotted
    segment of the definition key or the ``base`` it aliases (services-schema:
    the final property name is the last component of the reference).
    """
    names: Set[str] = set()

    def visit(value, key: Optional[str]) -> None:
        # Step 1: a dict flagged param contributes its leaf name.
        if isinstance(value, dict):
            if value.get('param') is True:
                name = value.get('name') or value.get('base') or key
                if isinstance(name, str) and name:
                    names.add(name.rsplit('.', 1)[-1])
            # Step 2: walk on; a propertyDefinitions entry is named by its key.
            for k, v in value.items():
                visit(v, k)
        elif isinstance(value, list):
            for v in value:
                visit(v, None)

    for f in sorted(node_dir.rglob('services*.json')):
        try:
            visit(json.loads(strip_jsonc(f.read_text(encoding='utf-8'))), None)
        except (OSError, ValueError):
            continue
    return names


def provider_names(node_dir: Path) -> Set[str]:
    """
    Return the providers the node's services*.json declare: each ``protocol`` up to its ``:``.

    The provider is how the engine names the node (``config.node.provider``),
    and a node package may declare several.
    """
    providers: Set[str] = set()
    for f in sorted(node_dir.rglob('services*.json')):
        # Step 1: one definition; an unreadable file declares nothing
        try:
            service = json.loads(strip_jsonc(f.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            continue

        # Step 2: its protocol, as the node store reads it ('anomaly_detector://' -> 'anomaly_detector')
        protocol = service.get('protocol') if isinstance(service, dict) else None
        if isinstance(protocol, str) and protocol.split(':', 1)[0]:
            providers.add(protocol.split(':', 1)[0])
    return providers


# =============================================================================
# AST helpers
# =============================================================================


def call_name(node: ast.AST) -> Optional[str]:
    """Return the called name of a Call (``f`` for ``f()`` and ``a.b.f()``)."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def root_name(node: ast.AST) -> Optional[str]:
    """Return the left-most Name of an attribute / subscript / call chain."""
    while True:
        if isinstance(node, ast.Attribute):
            node = node.value
        elif isinstance(node, ast.Subscript):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Name):
            return node.id
        else:
            return None


def is_mutable(expr: Optional[ast.AST]) -> bool:
    """True when ``expr`` builds a mutable container."""
    if isinstance(expr, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    return call_name(expr) in MUTABLE_FACTORIES


def mentions_config(expr: ast.AST, tainted: Set[str]) -> bool:
    """True when ``expr`` reads the node's configuration or a name derived from it."""
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Attribute) and sub.attr in CONFIG_NAMES:
            return True
        if isinstance(sub, ast.Name) and (sub.id in CONFIG_NAMES or sub.id in tainted):
            return True
    return False


def assigned_names(target: ast.AST) -> Iterator[str]:
    """Yield the plain names bound by an assignment target."""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from assigned_names(elt)


def flat_targets(target: ast.AST) -> Iterator[ast.AST]:
    """Yield each single target of an assignment target, descending into unpacking."""
    if isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from flat_targets(elt)
    elif isinstance(target, ast.Starred):
        yield from flat_targets(target.value)
    else:
        yield target


def write_targets(stmt: ast.AST) -> List[ast.AST]:
    """Return every single target a statement writes (an annotation without a value writes nothing)."""
    if isinstance(stmt, (ast.Assign, ast.Delete)):
        roots = stmt.targets
    elif isinstance(stmt, ast.AugAssign):
        roots = [stmt.target]
    elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        roots = [stmt.target]
    else:
        return []
    return [t for root in roots for t in flat_targets(root)]


def assigned_value(stmt: ast.AST) -> Optional[ast.AST]:
    """Return the value an Assign / AnnAssign stores, else None."""
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return stmt.value
    return None


def own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """Yield the nodes of ``scope``'s own body, never entering a nested function, lambda or class."""
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        sub = todo.pop()
        yield sub
        if not isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            todo.extend(ast.iter_child_nodes(sub))


def local_names(func: ast.AST) -> Set[str]:
    """Return the names ``func`` binds in its own scope: parameters, assignments, imports, defs, case captures."""
    # Step 1: its parameters
    names: Set[str] = set()
    args = func.args
    for a in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
        if a is not None:
            names.add(a.arg)

    # Step 2: every name its own body binds, a ``match`` pattern's captures included
    declared: Set[str] = set()
    for sub in own_nodes(func):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
            names.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split('.')[0] for a in sub.names)
        elif isinstance(sub, ast.match_case):
            names |= pattern_names(sub.pattern)
        elif isinstance(sub, ast.Global):
            declared.update(sub.names)

    # Step 3: a name declared global is the module's, not this scope's
    return names - declared


def global_names(func: ast.AST) -> Set[str]:
    """Return the names ``func`` declares ``global`` in its own scope."""
    return {n for sub in own_nodes(func) if isinstance(sub, ast.Global) for n in sub.names}


def function_scopes(node: ast.AST, enclosing: frozenset = frozenset()) -> Iterator[tuple]:
    """
    Yield ``(function, bound)`` for every function under ``node``.

    ``bound`` holds the names the function or an enclosing function binds: a
    name outside it resolves to the module. Class scopes are not enclosing.
    """
    for sub in own_nodes(node):
        if isinstance(sub, ast.ClassDef):
            yield from function_scopes(sub, enclosing)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            bound = (enclosing - global_names(sub)) | local_names(sub)
            yield sub, bound
            yield from function_scopes(sub, bound)


def function_taint(func: ast.AST) -> Set[str]:
    """Return the names of ``func`` assigned from config, iterated until no new name is tainted."""
    tainted: Set[str] = set()
    while True:
        before = len(tainted)
        for sub in ast.walk(func):
            value = assigned_value(sub)
            if value is not None and mentions_config(value, tainted):
                for t in write_targets(sub):
                    tainted.update(assigned_names(t))
            elif isinstance(sub, (ast.For, ast.comprehension)) and mentions_config(sub.iter, tainted):
                tainted.update(assigned_names(sub.target))
        if len(tainted) == before:
            return tainted


def is_caller_record(expr: ast.AST) -> bool:
    """True when ``expr`` is the caller record: ``<x>.caller``, ``<x>._caller`` or ``getattr(<x>, 'caller')``."""
    if isinstance(expr, ast.Attribute) and expr.attr in CALLER_NAMES:
        return True
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == 'getattr'
        and len(expr.args) >= 2
        and isinstance(expr.args[1], ast.Constant)
        and expr.args[1].value in CALLER_NAMES
    )


def names_identity_field(expr: ast.AST) -> bool:
    """True when ``expr`` is a string constant naming an identity field."""
    return isinstance(expr, ast.Constant) and expr.value in IDENTITY_FIELDS


def reads_identity(expr: ast.AST, tainted: Set[str]) -> bool:
    """
    True when ``expr`` reads a caller identity field, or a name assigned from one.

    The field may be read as an attribute (``self.caller.userId``), an item or
    a ``get`` of the record (``caller['userId']``, ``caller.get('userId')``)
    or through ``getattr(self.caller, 'userId')``.
    """
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Attribute) and sub.attr in IDENTITY_FIELDS and is_caller_record(sub.value):
            return True
        if isinstance(sub, ast.Subscript) and names_identity_field(sub.slice):
            if any(is_caller_record(s) for s in ast.walk(sub.value)):
                return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == 'get':
            if (
                sub.args
                and names_identity_field(sub.args[0])
                and any(is_caller_record(s) for s in ast.walk(sub.func.value))
            ):
                return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == 'getattr':
            if len(sub.args) >= 2 and names_identity_field(sub.args[1]):
                if any(is_caller_record(s) for s in ast.walk(sub.args[0])):
                    return True
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and sub.id in tainted:
            return True
    return False


def _own_walk(node: ast.AST) -> Iterator[ast.AST]:
    """Yield ``node`` and its descendants, never entering a nested function, lambda or class."""
    yield node
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
        yield from own_nodes(node)


def _bound_names(target: Optional[ast.AST]) -> Set[str]:
    """The plain names an assignment target binds, unpacking included."""
    if target is None:
        return set()
    return {name for t in flat_targets(target) for name in assigned_names(t)}


def pattern_names(pattern: ast.AST) -> Set[str]:
    """The names a ``match`` pattern binds: each capture (``case x``, ``case [*rest]``, ``case {**rest}``, ``as x``)."""
    names: Set[str] = set()
    for sub in ast.walk(pattern):
        # A capture or a starred capture binds one name; a mapping pattern's ``**rest`` binds the rest
        if isinstance(sub, (ast.MatchAs, ast.MatchStar)) and sub.name:
            names.add(sub.name)
        elif isinstance(sub, ast.MatchMapping) and sub.rest:
            names.add(sub.rest)
    return names


def identity_taint(func: ast.AST) -> Dict[int, FrozenSet[str]]:
    """
    The names holding a caller identity where each node of ``func`` runs, followed in statement order.

    An assignment from an identity taints the names it binds and any other
    assignment to a name clears it, so a name reused for something else is
    clean again. A branch keeps a name tainted when either way taints it, a
    loop body is followed until the taint at its head stops growing (a
    ``break`` skips the loop's ``else``), an exception handler sees every state
    its try body passed through, and a ``finally`` also every state an
    ``else`` or a handler passed through. A ``match`` case's captures are
    assigned from its subject. A ``try`` with ``except*`` is followed like one
    with ``except``: each handler starts from the states its body passed
    through, not from another handler's.

    Returns:
        The taint in effect BEFORE each node of the function's own statements
        runs, by ``id(node)``.
    """
    taint_of: Dict[int, FrozenSet[str]] = {}
    loops: List[Dict[str, Set[str]]] = []

    def mark(nodes: Iterable[Optional[ast.AST]], tainted: Set[str]) -> None:
        frozen = frozenset(tainted)
        for node in nodes:
            if node is None:
                continue
            for sub in _own_walk(node):
                taint_of[id(sub)] = taint_of.get(id(sub), frozenset()) | frozen

    def bind(names: Set[str], value: Optional[ast.AST], tainted: Set[str], keep: bool = False) -> Set[str]:
        if value is not None and reads_identity(value, tainted):
            return tainted | names
        return set(tainted) if keep else tainted - names

    def block(statements: List[ast.stmt], tainted: Set[str]) -> Set[str]:
        for stmt in statements:
            tainted = statement(stmt, tainted)
        return tainted

    def passed_through(statements: List[ast.stmt], start: Set[str], end: Set[str]) -> Set[str]:
        """Every state ``statements`` passed through: their start, the state before each node, their end."""
        states = set(start) | end
        for inner in statements:
            for sub in _own_walk(inner):
                states |= taint_of.get(id(sub), frozenset())
        return states

    def statement(stmt: ast.stmt, tainted: Set[str]) -> Set[str]:
        # Step 1: a nested definition is its own scope; it rebinds its name
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            mark(stmt.decorator_list, tainted)
            return tainted - {stmt.name}

        # Step 2: compound statements: their header runs before the body
        if isinstance(stmt, ast.If):
            mark([stmt.test], tainted)
            return block(stmt.body, set(tainted)) | block(stmt.orelse, set(tainted))
        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            # The loop head joins the entry with every pass's end (and every
            # continue) until that stops growing: a value carried round the
            # loop any number of times is seen (the set of names is finite, so
            # this ends). The else runs only when the loop is exhausted; a
            # break leaves past it and joins after it
            names = _bound_names(stmt.target) if isinstance(stmt, (ast.For, ast.AsyncFor)) else set()
            head = set(tainted)
            frame: Dict[str, Set[str]] = {'break': set(), 'continue': set()}
            loops.append(frame)
            try:
                while True:
                    if isinstance(stmt, ast.While):
                        mark([stmt.test], head)
                        end = block(stmt.body, set(head))
                    else:
                        mark([stmt.iter, stmt.target], head)
                        end = block(stmt.body, bind(names, stmt.iter, set(head)))
                    end |= frame['continue']
                    if end <= head:
                        break
                    head |= end
            finally:
                loops.pop()
            return block(stmt.orelse, head) | frame['break']
        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                mark([item.context_expr, item.optional_vars], tainted)
                tainted = bind(_bound_names(item.optional_vars), item.context_expr, tainted)
            return block(stmt.body, tainted)
        if isinstance(stmt, ast.Try) or type(stmt).__name__ == 'TryStar':
            body = block(stmt.body, set(tainted))
            # An exception can leave the body before any of its nodes: a
            # handler sees every state the body passed through, not just its
            # entry and its end
            raised = passed_through(stmt.body, tainted, body)
            orelse = block(stmt.orelse, set(body))
            merged = set(orelse)
            # A finally on an exception's path sees, besides those, every state
            # the else and each handler passed through (one can raise partway)
            exceptional = raised | passed_through(stmt.orelse, body, orelse)
            for handler in stmt.handlers:
                mark([handler.type], raised)
                start = raised - ({handler.name} if handler.name else set())
                end = block(handler.body, set(start))
                merged |= end
                exceptional |= passed_through(handler.body, start, end)
            if stmt.finalbody:
                block(stmt.finalbody, exceptional | merged)
            return block(stmt.finalbody, merged)
        if isinstance(stmt, ast.Match):
            # A case's pattern binds its captures from the subject, as an assignment would, before
            # its guard and body run; a capture stays bound when its guard fails, so a later case
            # and the exit with no case taken see it too
            mark([stmt.subject], tainted)
            merged = set()
            for case in stmt.cases:
                bound = bind(pattern_names(case.pattern), stmt.subject, set(tainted))
                mark([case.guard], bound)
                merged |= block(case.body, set(bound))
                tainted = tainted | bound
            return merged | tainted

        # Step 3: a simple statement runs with the taint before it, then binds;
        # a break or continue hands its state to its loop and ends the block
        mark([stmt], tainted)
        if isinstance(stmt, (ast.Break, ast.Continue)) and loops:
            loops[-1]['break' if isinstance(stmt, ast.Break) else 'continue'] |= tainted
            return set()
        if isinstance(stmt, ast.AugAssign):
            return bind(_bound_names(stmt.target), stmt.value, tainted, keep=True)
        if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Delete)):
            names = {name for t in write_targets(stmt) for name in assigned_names(t)}
            return bind(names, assigned_value(stmt), tainted)
        return tainted

    if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        block(func.body, set())
    return taint_of


def is_identity_safe_call(call: ast.Call) -> bool:
    """True for a call that only converts, tests or logs, and for a call on the node's own ``self.state`` / ``self.files``."""
    if call_name(call) in IDENTITY_SAFE_CALLS:
        return True
    receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
    return (
        isinstance(receiver, ast.Attribute)
        and receiver.attr in DOOR_NAMES
        and isinstance(receiver.value, ast.Name)
        and receiver.value.id == 'self'
    )


def paired_values(target: ast.AST, value: ast.AST) -> Iterator[tuple]:
    """
    Yield ``(name, value)`` for each plain name an assignment binds.

    A literal unpacking (``a, b = [], {}``) pairs each name with its own value;
    any other unpacking yields the names with the whole value, which is mutable
    only when the value itself is a container.
    """
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, (ast.Tuple, ast.List)):
        if (
            isinstance(value, (ast.Tuple, ast.List))
            and len(value.elts) == len(target.elts)
            and not any(isinstance(e, ast.Starred) for e in target.elts + value.elts)
        ):
            for t, v in zip(target.elts, value.elts):
                yield from paired_values(t, v)
        else:
            for name in assigned_names(target):
                yield name, None


def functions(tree: ast.AST) -> Iterator[ast.AST]:
    """Yield every function and method in a module, at any depth."""
    for sub in ast.walk(tree):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield sub


def reached_nodes(func: ast.AST) -> List[ast.AST]:
    """
    Return the nodes a function runs: its own body, plus the local functions it calls by name.

    A nested function that is defined but never called contributes nothing; one
    the body calls directly (``close_client()``) runs, and so does whatever it
    calls by name in turn.
    """
    reached: List[ast.AST] = []
    seen: Set[int] = set()
    todo = [func]
    while todo:
        scope = todo.pop()
        if id(scope) in seen:
            continue
        seen.add(id(scope))
        body = list(own_nodes(scope))
        reached.extend(body)
        local_defs = {sub.name: sub for sub in body if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))}
        called = {sub.func.id for sub in body if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)}
        todo.extend(local_defs[name] for name in sorted(called & set(local_defs)))
    return reached


def self_attrs(node: ast.AST) -> Set[str]:
    """Return every ``self.<attr>`` a method reaches (not an uncalled nested function's)."""
    return {
        sub.attr
        for sub in reached_nodes(node)
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name) and sub.value.id == 'self'
    }


def self_calls(node: ast.AST) -> Set[str]:
    """Return the names of the ``self.<method>(...)`` calls a method reaches."""
    return {
        sub.func.attr
        for sub in reached_nodes(node)
        if isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Attribute)
        and isinstance(sub.func.value, ast.Name)
        and sub.func.value.id == 'self'
    }


def method_closure(methods: Dict[str, ast.AST], start: str) -> List[ast.AST]:
    """Return ``start`` and every same-class method it reaches through ``self.<m>()``."""
    seen, order, todo = set(), [], [start]
    while todo:
        name = todo.pop()
        if name in seen or name not in methods:
            continue
        seen.add(name)
        order.append(methods[name])
        todo.extend(sorted(self_calls(methods[name]), reverse=True))
    return order


def alias_flow(
    body: List[ast.stmt], aliases: Set[str], is_source, scan, trace: Optional[List[Set[str]]] = None
) -> Set[str]:
    """
    Walk ``body`` in execution order, tracking the names that may alias a source; return the set after it.

    ``scan(expr, aliases)`` is called on every expression with the alias set
    that holds where it runs. Both arms of a branch are walked and their sets
    merged by union (a name aliases after the join if it may on any path); a
    loop is walked as zero or more passes, and a ``while`` condition is scanned
    again with what the body carries back; an exception handler starts from
    every state the ``try`` body passed through, and ``finally`` is scanned
    with those exceptional states as well as the normal exits, while only the
    normal exits flow past the ``try`` and an exception leaving it carries the
    state its ``finally`` left; a plain rebinding on the straight line ends
    the alias, and a ``match`` case's value patterns are read as it is tried
    and its captures bound from its subject as an assignment would bind them.
    Nested function and class bodies do not run here. ``trace``, when given,
    receives the set after every statement.

    Limits (a static pass, not an interpreter): only plain names alias; an
    alias stored in an attribute, a container or passed through a call is not
    followed, and an exception is assumed possible after any statement (in a
    ``finally``, after each of its own statements: one raised by its first
    statement before that statement binds is not modelled). A ``try`` with
    ``except*`` is walked like one with ``except``: each handler starts from
    the states its body passed through, not from another handler's.
    """
    # Step 1: a copy, so the caller's set is never changed under it
    aliases = set(aliases)

    def walk(stmts: List[ast.stmt], state: Set[str]) -> Set[str]:
        """Walk a nested block from ``state`` with this walk's source test, scan and trace."""
        return alias_flow(stmts, state, is_source, scan, trace)

    # Step 2: each statement in execution order; a nested definition runs nothing where it stands
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If):
            # A branch: its test runs first, and a name aliases after the join if either arm leaves it so
            scan(stmt.test, aliases)
            aliases = walk(stmt.body, aliases) | walk(stmt.orelse, aliases)
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            # A loop: its header runs once before the first pass, the body zero or more times, then the else
            is_for = isinstance(stmt, (ast.For, ast.AsyncFor))
            scan(stmt.iter if is_for else stmt.test, aliases)
            entry = set(aliases)
            for _ in range(2):  # a second pass carries what one iteration leaves into the next
                begin = set(entry)
                if is_for:
                    begin -= set(assigned_names(stmt.target))
                entry |= walk(stmt.body, begin)
            if not is_for:
                # The condition runs again after every iteration, with what the body left
                scan(stmt.test, entry)
            aliases = walk(stmt.orelse, entry)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            # A with: each context expression runs, and its target, bound to what entering returned, aliases nothing
            for item in stmt.items:
                scan(item.context_expr, aliases)
                if item.optional_vars is not None:
                    aliases -= set(assigned_names(item.optional_vars))
            aliases = walk(stmt.body, aliases)
        elif isinstance(stmt, (ast.Try, getattr(ast, 'TryStar', ast.Try))):
            # A handler may start from any point the body reached, not only its entry or end
            points: List[Set[str]] = [set(aliases)]
            after = alias_flow(stmt.body, aliases, is_source, scan, points)
            anywhere = set().union(after, *points)

            # A handler's type is evaluated as an exception reaches it: with any state the body passed through
            for handler in stmt.handlers:
                if handler.type is not None:
                    scan(handler.type, anywhere)

            # The else arm and the handlers can raise too: their points are exceptional states as well
            raised: List[Set[str]] = list(points)
            outs = [alias_flow(stmt.orelse, after, is_source, scan, raised)]
            outs += [alias_flow(h.body, set(anywhere), is_source, scan, raised) for h in stmt.handlers]
            normal = set().union(*outs)

            # finally runs on every exit: scan it with the normal and the exceptional states alike (one
            # pass over their union is exact: every transfer is a per-name gen/kill). An exception
            # leaves the try only after finally has run over it, so the enclosing trace gets the
            # states finally passes through and ends in, never the states before it. What flows past
            # the try comes from the normal continuations only (an exit by exception never reaches
            # the next statement).
            leaving: List[Set[str]] = []
            ended = alias_flow(stmt.finalbody, set().union(normal, *raised), is_source, scan, leaving)
            if trace is not None:
                trace.extend(leaving + [ended])
            aliases = walk(stmt.finalbody, normal)
        elif isinstance(stmt, ast.Match):
            # A match: its subject runs first. A case's pattern reads its value patterns (case cfg.mode)
            # as the case is tried, then binds its captures from the subject, as an assignment would (onto
            # the alias when the subject is a source, off it otherwise), before that case's guard and body
            # run; a capture stays bound when its guard fails, so a later case and the exit with no case
            # taken see it too. The state after it is any case's, or that exit's
            scan(stmt.subject, aliases)
            outs = []
            for case in stmt.cases:
                scan(case.pattern, aliases)
                captured = pattern_names(case.pattern)
                bound = (aliases | captured) if is_source(stmt.subject) else (aliases - captured)
                if case.guard is not None:
                    scan(case.guard, bound)
                outs.append(walk(case.body, bound))
                aliases = aliases | bound
            aliases = set().union(aliases, *outs)
        else:
            # A simple statement: its reads run before its bindings.
            scan(stmt, aliases)
            value = assigned_value(stmt)
            for t in write_targets(stmt):
                if isinstance(t, ast.Name):
                    # Assign and a value-bearing AnnAssign bind alike; write_targets skips a bare annotation
                    if value is not None and is_source(value):
                        aliases.add(t.id)
                    else:
                        aliases.discard(t.id)
        # The state after this statement, for a caller that traces every point
        if trace is not None:
            trace.append(set(aliases))

    # Step 3: what may alias a source once the block has run
    return aliases


def opens(value: ast.AST, tainted: Set[str]) -> bool:
    """
    True when an assigned value opens something: a constructed object or an opener call.

    A constructor (a capitalised callee other than a value type) or a callee whose
    name says it connects, opens, starts, loads or spawns. A call made on the
    configuration (``cfg.base_url.strip()``) computes a value and never opens.
    """
    if not isinstance(value, ast.Call):
        return False
    root = root_name(value.func)
    if root in CONFIG_NAMES or root in tainted:
        return False
    if isinstance(value.func, ast.Attribute):
        inner = value.func.value
        if isinstance(inner, ast.Attribute) and inner.attr in CONFIG_NAMES:
            return False
    name = call_name(value) or ''
    if name[:1].isupper():
        return name not in VALUE_TYPES
    words = {w.lower() for w in re.findall(r'[A-Z]?[a-z]+|[A-Z]+(?![a-z])', name)}
    return bool(words & OPENER_WORDS)


def is_instance_class(cls: ast.ClassDef) -> bool:
    """True for a node's instance class: named like one (``IInstance``) or built on one (``IInstanceBase``)."""
    # Step 1: the class's own name and the plain names of its bases
    names = [cls.name]
    for base in cls.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)

    # Step 2: any of them ending like an instance class makes this one
    return any(name.endswith(INSTANCE_CLASS_ENDINGS) for name in names)


def released(node: ast.AST, deletes: bool = True) -> Optional[str]:
    """
    Name the release ``node`` performs, or None.

    A call of a release method on any receiver (``f.close()``, ``proc.kill()``),
    of a deleting function on its module (``os.remove()``, ``shutil.rmtree()``)
    or by its bare imported name (``rmtree()``); with ``deletes``, also
    ``del self.<attr>``.
    """
    # Step 1: dropping one of the node's own attributes
    if isinstance(node, ast.Delete):
        if not deletes:
            return None
        for target in node.targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == 'self':
                return f'del self.{target.attr}'
        return None

    # Step 2: a call, judged by what it calls; a module function only on its own module
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        if func.attr in RELEASE_FUNCTIONS.get(owner, ()):
            return f'{owner}.{func.attr}()'
        if func.attr in RELEASE_METHODS:
            return f'.{func.attr}()'
    elif isinstance(func, ast.Name) and func.id in RELEASE_NAMES:
        return f'{func.id}()'
    return None


def line_comments(path: Path) -> Dict[int, str]:
    """The comment each line of a source file ends in, by line number; a ``#`` inside a string is no comment."""
    # Step 1: the file's own tokens, so a string that holds a ``#`` is read as the string it is
    with path.open(encoding='utf-8') as source:
        tokens = list(tokenize.generate_tokens(source.readline))

    # Step 2: each comment token, by the line it is on
    return {token.start[0]: token.string for token in tokens if token.type == tokenize.COMMENT}


def self_method_called(node: ast.AST, methods: Dict[str, ast.AST]) -> Optional[str]:
    """Return the same-class method ``node`` calls through ``self.<m>()``, else None."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == 'self'
        and node.func.attr in methods
    ):
        return node.func.attr
    return None


def handler_types(handler: ast.ExceptHandler) -> Optional[List[str]]:
    """The plain names of the exceptions ``handler`` catches (``psycopg2.Error`` gives ``Error``), None for all."""
    # Step 1: a bare ``except:`` catches everything
    if handler.type is None:
        return None

    # Step 2: one type or a tuple of them, each by its last name
    named = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    names = []
    for node in named:
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        else:
            return None  # a type computed at run time: it may catch anything
    return names


def guards_releases(handlers: List[ast.ExceptHandler]) -> bool:
    """
    Whether a ``try`` with ``handlers`` contains a release's failure raised in its body.

    A release's failure is of a type no static check can name (an ``OSError``,
    a driver's or an SDK's own error), so a handler may receive one unless
    every type it names is a built-in exception no release raises
    (``NOT_RELEASE_FAILURES``). Python hands an exception to the first
    handler that matches it, so the first handler that may receive the
    failure decides: it contains it when it raises nothing, and one with a
    ``raise`` in it, a re-raise included, lets the failure out of ``close``
    again whatever a later handler would have done.
    """
    for handler in handlers:
        # Step 1: a handler naming only exceptions no release raises never receives one; the next is tried
        names = handler_types(handler)
        if names is not None and all(name in NOT_RELEASE_FAILURES for name in names):
            continue

        # Step 2: the first handler that may receive the failure decides: it contains it unless it raises
        return not any(isinstance(sub, ast.Raise) for statement in handler.body for sub in _own_walk(statement))

    # Step 3: no handler may receive a release's failure, so it leaves the try
    return False


def local_functions(func: ast.AST) -> Dict[str, ast.AST]:
    """The functions ``func`` defines in its own body (not inside another function), by name."""
    # Step 1: own_nodes yields a nested def but never enters it, so its own locals stay its own
    return {sub.name: sub for sub in own_nodes(func) if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef))}


def unguarded_releases(method: ast.AST, methods: Dict[str, ast.AST]) -> Iterator[tuple]:
    """
    Yield ``(node, release, function name)`` for each release call ``method`` runs outside a guard.

    A guard is the body of a ``try`` whose first handler that may receive a
    release's failure contains it (``guards_releases``): nothing it runs, the
    functions it calls included, raises past it. That try's handlers (their
    types as well as their bodies), ``else`` and ``finally`` are not guarded,
    and neither is the body of a try whose handlers let the failure through,
    nor that of a try with ``except*``, whose handlers each take only their
    own part of an exception group. A ``match`` runs its subject and each
    case's guard where it stands. A ``self.<m>()`` call outside a guard is
    followed into that method of the class, and a call of a local function
    by its name (``drop()``, defined in ``close`` or in a function it
    reached) into that function, each once; the name is resolved where the
    call is, as Python resolves it (a parameter or a local of that name hides
    an enclosing function), and the function's own names where it is
    defined, not where it is called from. A local function nothing calls runs
    nothing. Removing an attribute (``del self.x``) is not a release that
    fails.
    """
    seen: Set[str] = {method.name}
    followed: Set[int] = set()
    defined_in: Dict[int, Dict[str, ast.AST]] = {}

    def scan(expr: ast.AST, owner: str, local: Dict[str, ast.AST]) -> Iterator[tuple]:
        """Yield the releases ``expr`` runs, following the self-calls and the local calls it makes."""
        # An expression runs whole: report its releases, follow its self-calls and its local calls
        for sub in _own_walk(expr):
            # A release made right here
            what = released(sub, deletes=False)
            if what is not None:
                yield sub, what, owner
            # A method of the class it calls, followed once, with the locals that method defines
            name = self_method_called(sub, methods)
            if name is not None and name not in seen:
                seen.add(name)
                yield from function(methods[name], name, {})
            # A local function it calls by name, followed once, with the names in scope where it is defined
            called = local.get(sub.func.id) if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) else None
            if called is not None and id(called) not in followed:
                followed.add(id(called))
                yield from function(called, called.name, defined_in[id(called)])

    def function(func: ast.AST, owner: str, enclosing: Dict[str, ast.AST]) -> Iterator[tuple]:
        """Yield the releases ``func``'s body runs, a name it calls resolved as Python resolves it."""
        # Step 1: the local functions of the functions around it, less every name it binds itself (a
        # parameter or a local named drop is not the enclosing drop), and the local functions it defines
        own = local_functions(func)
        hidden = local_names(func) | global_names(func)
        scope = {name: f for name, f in enclosing.items() if name not in hidden}
        scope.update(own)

        # Step 2: a local function it defines sees this scope wherever it is called from
        for defined in own.values():
            defined_in[id(defined)] = scope
        yield from block(func.body, owner, scope)

    def block(statements: List[ast.stmt], owner: str, local: Dict[str, ast.AST]) -> Iterator[tuple]:
        """Yield the releases ``statements`` run outside a guard, following the calls they make."""
        for stmt in statements:
            # Step 1: a nested definition runs nothing where it stands; a call of it is followed
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue

            # Step 2: a try whose first handler that may receive a release's failure contains it guards
            # its body; the rest of the try, and the body of a try whose handlers let the failure
            # through, are not guarded. A try with except* guards nothing: each of its handlers takes
            # only its own part of an exception group, and the rest leaves the try
            if isinstance(stmt, ast.Try) or type(stmt).__name__ == 'TryStar':
                if not isinstance(stmt, ast.Try) or not guards_releases(stmt.handlers):
                    yield from block(stmt.body, owner, local)
                for handler in stmt.handlers:
                    # A handler's type is evaluated as an exception reaches it, outside this try's guard
                    if handler.type is not None:
                        yield from scan(handler.type, owner, local)
                    yield from block(handler.body, owner, local)
                yield from block(stmt.orelse, owner, local)
                yield from block(stmt.finalbody, owner, local)
                continue

            # Step 3: a compound statement runs its header, then its bodies
            bodies = [
                getattr(stmt, field) for field in ('body', 'orelse') if isinstance(getattr(stmt, field, None), list)
            ]
            if isinstance(stmt, ast.Match):
                bodies += [case.body for case in stmt.cases]
            if bodies:
                for child in ast.iter_child_nodes(stmt):
                    # A case's guard runs as its case is tried (its pattern calls nothing); its body is a block
                    if isinstance(child, ast.match_case):
                        if child.guard is not None:
                            yield from scan(child.guard, owner, local)
                    elif not isinstance(child, ast.stmt):
                        yield from scan(child, owner, local)
                for body in bodies:
                    yield from block(body, owner, local)
                continue

            # Step 4: a simple statement runs whole
            yield from scan(stmt, owner, local)

    yield from function(method, method.name, {})


# =============================================================================
# The rules
# =============================================================================


def is_state_door(expr: ast.AST) -> bool:
    """True for ``self.state`` and for a scoped door of it, ``self.state.at(...)``."""
    # Step 1: a scoped door is a call of ``at`` on the door
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute) and expr.func.attr == 'at':
        expr = expr.func.value

    # Step 2: the door itself
    return (
        isinstance(expr, ast.Attribute)
        and expr.attr == 'state'
        and isinstance(expr.value, ast.Name)
        and expr.value.id == 'self'
    )


def module_bindings(stmt: ast.AST) -> Set[str]:
    """The names a module-level statement binds in the module's scope: assigned, imported, defined, caught or captured."""
    names: Set[str] = set()
    for sub in _own_walk(stmt):
        # Step 1: an assignment of any shape, a loop or ``with`` target, a walrus, a ``del``
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, (ast.Store, ast.Del)):
            names.add(sub.id)
        # Step 2: a def or class, an import, an ``except ... as`` name and a ``match`` pattern's captures
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split('.')[0] for a in sub.names)
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            names.add(sub.name)
        elif isinstance(sub, ast.match_case):
            names |= pattern_names(sub.pattern)
    return names


def module_strings(tree: ast.Module) -> Dict[str, str]:
    """
    The module-level names bound to a string known whole, the last binding winning.

    A string is known whole as ``static_text`` reads a key: a literal
    (``_LOADS_KEY = 'loads'``), a name already bound to one, or an f-string or
    a ``+`` of such pieces. A name the module binds any other way after it (a
    value not known whole, an unpacking, an augmented assignment, an import, a
    def, a binding inside an ``if``, a loop or a ``try``) is known only at
    run time from there on, so it is dropped rather than kept at its stale
    text. An annotation without a value (``KEY: str``) assigns nothing and
    keeps it.
    """
    bound: Dict[str, str] = {}
    for stmt in tree.body:
        # Step 1: a plain or annotated assignment to one name of a string known whole binds it to that text
        name, value = None, None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name, value = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            name, value = stmt.target.id, stmt.value
        text, whole = static_text(value, bound) if name is not None else ('', False)
        if name is not None and whole:
            bound[name] = text
            continue

        # Step 2: every name the statement binds any other way is no longer a known literal; a name
        # annotated without a value keeps its value, so only what its annotation binds is dropped
        runs: ast.AST = stmt
        if isinstance(stmt, ast.AnnAssign) and stmt.value is None and isinstance(stmt.target, ast.Name):
            runs = stmt.annotation
        for dropped in module_bindings(runs):
            bound.pop(dropped, None)
    return bound


def static_text(expr: Optional[ast.AST], constants: Dict[str, str]) -> 'tuple[str, bool]':
    """
    The text a key expression is known to start with, and whether that text is the whole key.

    A literal, and a module constant bound to one, is known whole. An
    f-string and a ``+`` are their pieces in order, each read the same way:
    the known text runs on to the first piece not known whole, and the key
    is whole when every piece is. ``('', False)`` for a key built at run
    time (a local, a call, an f-string that opens with one).
    """
    # Step 1: a literal, or a module constant bound to one
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value, True
    if isinstance(expr, ast.Name) and expr.id in constants:
        return constants[expr.id], True

    # Step 2: an f-string or a concatenation is its pieces in order; anything else is built at run time
    if isinstance(expr, ast.JoinedStr):
        pieces = list(expr.values)
    elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        pieces = [expr.left, expr.right]
    else:
        return '', False

    # Step 3: each piece's known text, up to the first piece not known whole; a formatted value is
    # its expression's text, unless a conversion or a format spec makes it something else
    text = ''
    for piece in pieces:
        value: Optional[ast.AST] = piece
        if isinstance(piece, ast.FormattedValue):
            value = piece.value if piece.conversion == -1 and piece.format_spec is None else None
        known, whole = static_text(value, constants)
        text += known
        if not whole:
            return text, False
    return text, True


class FileLint:
    """Run every rule over one parsed source file."""

    def __init__(self, path: Path, rel: str, tree: ast.Module, params: Set[str], providers: Set[str]):
        """Hold the file's tree, its display path, the node's param names and its providers."""
        self.path = path
        self.rel = rel
        self.tree = tree
        self.params = params
        self.providers = providers
        self.findings: List[Finding] = []

    def add(self, rule: str, node: ast.AST, message: str) -> None:
        """Record one finding at ``node``'s line."""
        self.findings.append(Finding(rule, self.rel, getattr(node, 'lineno', 0), message))

    def run(self) -> List[Finding]:
        """Run every rule; return the findings in line order."""
        self.module_cache()
        self.bag_write()
        self.class_mutable()
        self.print_logging()
        self.global_unclosed()
        self.param_in_global()
        self.caller_write()
        self.identity_persist()
        self.introspection()
        self.glb_pipetype()
        self.state_key()
        self.closing_hook()
        self.flush_release()
        self.close_unguarded()
        return sorted(self.findings, key=lambda f: (f.line, f.rule))

    # -------------------------------------------------------------------------
    # module-cache
    # -------------------------------------------------------------------------

    def module_cache(self) -> None:
        """Module-level containers written from functions, globals rebound from config, memoised config."""
        # Step 1: the module-level names bound to a mutable container.
        containers: Dict[str, ast.AST] = {}
        for stmt in self.tree.body:
            if isinstance(stmt, ast.Assign) and is_mutable(stmt.value):
                for t in stmt.targets:
                    for name in assigned_names(t):
                        containers[name] = stmt
            elif isinstance(stmt, ast.AnnAssign) and is_mutable(stmt.value):
                for name in assigned_names(stmt.target):
                    containers[name] = stmt

        # Step 2: any function that writes one of them keeps state at module scope.
        # A name the function (or an enclosing one) binds itself is not the module's.
        reported: Set[str] = set()
        for func, bound in function_scopes(self.tree):
            for sub in own_nodes(func):
                written = [
                    t.value.id
                    for t in write_targets(sub)
                    if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                ]
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr in MUTATORS
                    and isinstance(sub.func.value, ast.Name)
                ):
                    written.append(sub.func.value.id)
                for name in written:
                    if name in containers and name not in bound and name not in reported:
                        reported.add(name)
                        self.add(
                            'module-cache',
                            sub,
                            f'module-level container "{name}" is written from function code: module scope is '
                            'shared by every control; keep per-control objects on the IGlobal',
                        )

        # Step 3: a module global rebound from config inside a function.
        for func in functions(self.tree):
            if isinstance(func, ast.Lambda):
                continue
            declared = {n for s in ast.walk(func) if isinstance(s, ast.Global) for n in s.names}
            if not declared:
                continue
            tainted = function_taint(func)
            for sub in ast.walk(func):
                if isinstance(sub, ast.Assign) and mentions_config(sub.value, tainted):
                    for t in sub.targets:
                        for name in assigned_names(t):
                            if name in declared:
                                self.add(
                                    'module-cache',
                                    sub,
                                    f'module global "{name}" is built from config: it outlives the control; '
                                    'build it in beginGlobal and keep it on the IGlobal',
                                )

        # Step 4: a memoised function called with config-derived arguments.
        memo: Set[str] = set()
        for func in functions(self.tree):
            if isinstance(func, ast.Lambda):
                continue
            for dec in func.decorator_list:
                target = dec.func if isinstance(dec, ast.Call) else dec
                if (isinstance(target, ast.Name) and target.id in MEMO_DECORATORS) or (
                    isinstance(target, ast.Attribute) and target.attr in MEMO_DECORATORS
                ):
                    memo.add(func.name)
        if memo:
            for func in functions(self.tree):
                tainted = function_taint(func)
                for sub in ast.walk(func):
                    if call_name(sub) in memo:
                        args = list(sub.args) + [k.value for k in sub.keywords]
                        if any(mentions_config(a, tainted) for a in args):
                            self.add(
                                'module-cache',
                                sub,
                                f'"{call_name(sub)}" is memoised for the life of the process and called with '
                                'config: the cache is keyed across controls',
                            )

    # -------------------------------------------------------------------------
    # bag-write
    # -------------------------------------------------------------------------

    def bag_write(self) -> None:
        """Writes into the endpoint bag."""

        def is_bag(expr: ast.AST) -> bool:
            return (isinstance(expr, ast.Name) and expr.id == 'bag') or (
                isinstance(expr, ast.Attribute) and expr.attr == 'bag'
            )

        for sub in ast.walk(self.tree):
            for t in write_targets(sub):
                if isinstance(t, ast.Subscript) and is_bag(t.value):
                    self.add('bag-write', sub, 'write into the endpoint bag: keep the object on the IGlobal')
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in MUTATORS
                and is_bag(sub.func.value)
            ):
                self.add('bag-write', sub, 'write into the endpoint bag: keep the object on the IGlobal')

    # -------------------------------------------------------------------------
    # class-mutable
    # -------------------------------------------------------------------------

    def class_mutable(self) -> None:
        """Mutable containers in the class body of an IGlobal / IInstance."""
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef) or not cls.name.endswith(NODE_CLASSES):
                continue
            for stmt in cls.body:
                value = assigned_value(stmt)
                if value is None:
                    continue
                roots = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                for root in roots:
                    for name, item in paired_values(root, value):
                        if is_mutable(item):
                            self.add(
                                'class-mutable',
                                stmt,
                                f'{cls.name}.{name} is a class-level mutable shared by every control and binding: '
                                'initialise it in __init__ / begin*',
                            )

    # -------------------------------------------------------------------------
    # print-logging
    # -------------------------------------------------------------------------

    def print_logging(self) -> None:
        """``print`` calls and the ``logging`` module."""
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == 'print':
                self.add('print-logging', sub, 'print in node code: use rocketlib debug / warning / error')
            elif isinstance(sub, ast.Import) and any(a.name.split('.')[0] == 'logging' for a in sub.names):
                self.add('print-logging', sub, 'logging in node code: use rocketlib debug / warning / error')
            elif isinstance(sub, ast.ImportFrom) and (sub.module or '').split('.')[0] == 'logging' and not sub.level:
                self.add('print-logging', sub, 'logging in node code: use rocketlib debug / warning / error')

    # -------------------------------------------------------------------------
    # global-unclosed
    # -------------------------------------------------------------------------

    def global_unclosed(self) -> None:
        """Objects beginGlobal builds on self that endGlobal never touches."""
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'beginGlobal' not in methods:
                continue

            # Step 1: the attributes beginGlobal (and the methods it calls) build.
            built: Dict[str, ast.AST] = {}
            for method in method_closure(methods, 'beginGlobal'):
                tainted = function_taint(method)
                for sub in ast.walk(method):
                    value = assigned_value(sub)
                    if value is None or not opens(value, tainted):
                        continue
                    for t in write_targets(sub):
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self':
                            # The earliest build of an attribute is the one reported, whatever the visit order
                            if t.attr not in built or sub.lineno < built[t.attr].lineno:
                                built[t.attr] = sub
            if not built:
                continue

            # Step 2: what endGlobal (and the methods it calls) touches.
            touched: Set[str] = set()
            for method in method_closure(methods, 'endGlobal'):
                touched |= self_attrs(method)
            for attr, stmt in built.items():
                if attr not in touched:
                    self.add(
                        'global-unclosed',
                        stmt,
                        f'beginGlobal builds self.{attr} and endGlobal never closes or drops it',
                    )

    # -------------------------------------------------------------------------
    # param-in-global
    # -------------------------------------------------------------------------

    def param_in_global(self) -> None:
        """A param-flagged key read through self.config inside beginGlobal."""
        if not self.params:
            return
        for cls in ast.walk(self.tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) or method.name != 'beginGlobal':
                    continue

                def is_self_config(expr: ast.AST) -> bool:
                    return (
                        isinstance(expr, ast.Attribute)
                        and expr.attr == 'config'
                        and isinstance(expr.value, ast.Name)
                        and expr.value.id == 'self'
                    )

                # Each read is judged against the names that MAY alias self.config where it
                # runs: branches merge by union, a straight-line rebinding ends the alias.
                found: Dict[int, tuple] = {}

                def scan(expr: ast.AST, aliases: Set[str]) -> None:
                    def is_config(e: ast.AST) -> bool:
                        return is_self_config(e) or (isinstance(e, ast.Name) and e.id in aliases)

                    for sub in ast.walk(expr):
                        key = None
                        if isinstance(sub, ast.Attribute) and is_config(sub.value):
                            key = sub.attr
                        elif isinstance(sub, ast.Subscript) and is_config(sub.value):
                            if isinstance(sub.slice, ast.Constant) and isinstance(sub.slice.value, str):
                                key = sub.slice.value
                        elif (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Attribute)
                            and sub.func.attr == 'get'
                            and is_config(sub.func.value)
                            and sub.args
                            and isinstance(sub.args[0], ast.Constant)
                        ):
                            key = sub.args[0].value
                        if key in self.params:
                            found[id(sub)] = (sub, key)

                alias_flow(method.body, set(), is_self_config, scan)
                for sub, key in sorted(found.values(), key=lambda f: (f[0].lineno, f[0].col_offset)):
                    self.add(
                        'param-in-global',
                        sub,
                        f'"{key}" is a parameter: beginGlobal cannot know a per-call value; '
                        'read it from self.settings in IInstance',
                    )

    # -------------------------------------------------------------------------
    # caller-write
    # -------------------------------------------------------------------------

    def caller_write(self) -> None:
        """Class-level caller / _caller, and any assignment to .caller / ._caller."""
        names = ('caller', '_caller')
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.ClassDef):
                for stmt in sub.body:
                    if any(isinstance(t, ast.Name) and t.id in names for t in write_targets(stmt)):
                        self.add('caller-write', stmt, f'class-level caller on {sub.name}: the engine binds it')
            for t in write_targets(sub):
                if isinstance(sub, ast.Delete):
                    continue
                if isinstance(t, ast.Attribute) and t.attr in names:
                    self.add('caller-write', sub, f'assignment to .{t.attr}: the caller is bound once by the engine')
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id == 'setattr'
                and len(sub.args) >= 2
                and isinstance(sub.args[1], ast.Constant)
                and sub.args[1].value in names
            ):
                self.add('caller-write', sub, 'setattr of the caller: the caller is bound once by the engine')

    # -------------------------------------------------------------------------
    # identity-persist
    # -------------------------------------------------------------------------

    def identity_persist(self) -> None:
        """
        A caller identity that reaches anything a node keeps: a call, a container, an attribute, a return.

        Whose data a node keeps is decided by the SERVER from the binding
        (``self.state`` / ``self.files`` stamp the owner, plan 5.7); an identity
        the node reads off ``self.caller`` keys nothing. Best-effort, per
        function: names assigned from an identity field are followed in
        statement order (a reassignment to anything else clears them); logging
        and converting calls and calls on ``self.state`` / ``self.files`` are
        not sinks.
        """
        for func in functions(self.tree):
            taint_of = identity_taint(func)
            for sub in own_nodes(func):
                tainted = taint_of.get(id(sub), frozenset())
                if isinstance(sub, ast.Call) and not is_identity_safe_call(sub):
                    values = list(sub.args) + [k.value for k in sub.keywords]
                    if any(reads_identity(v, tainted) for v in values):
                        self.add(
                            'identity-persist',
                            sub,
                            f'caller identity passed to {call_name(sub) or "a call"}(): '
                            'keep per-owner data in self.state / self.files, which the server keys by owner',
                        )
                elif isinstance(sub, ast.Return) and sub.value is not None and reads_identity(sub.value, tainted):
                    self.add(
                        'identity-persist',
                        sub,
                        f'caller identity returned from {getattr(func, "name", "a lambda")}(): '
                        'a key built from self.caller is a key the node chose; use self.state / self.files',
                    )
                for target in write_targets(sub):
                    value = assigned_value(sub)
                    if isinstance(target, ast.Subscript) and (
                        reads_identity(target.slice, tainted) or (value is not None and reads_identity(value, tainted))
                    ):
                        self.add('identity-persist', sub, 'caller identity stored in a container: use self.state')
                    elif isinstance(target, ast.Attribute) and value is not None and reads_identity(value, tainted):
                        self.add(
                            'identity-persist',
                            sub,
                            f'caller identity stored on .{target.attr}: use self.state / self.files',
                        )

    # -------------------------------------------------------------------------
    # introspection
    # -------------------------------------------------------------------------

    def introspection(self) -> None:
        """gc, inspect.stack and sys.modules reaching another package."""

        def is_sys_modules(expr: ast.AST) -> bool:
            return (
                isinstance(expr, ast.Attribute)
                and expr.attr == 'modules'
                and isinstance(expr.value, ast.Name)
                and expr.value.id == 'sys'
            )

        def is_own_name(expr: Optional[ast.AST]) -> bool:
            return isinstance(expr, ast.Name) and expr.id == '__name__'

        # Step 1: sys.modules[__name__] and sys.modules.get(__name__) look up this module itself.
        own: Set[int] = set()
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Subscript) and is_sys_modules(sub.value) and is_own_name(sub.slice):
                own.add(id(sub.value))
            elif (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == 'get'
                and is_sys_modules(sub.func.value)
                and sub.args
                and is_own_name(sub.args[0])
            ):
                own.add(id(sub.func.value))

        # Step 2: everything else.
        for sub in ast.walk(self.tree):
            if isinstance(sub, ast.Import) and any(a.name == 'gc' for a in sub.names):
                self.add('introspection', sub, 'gc in node code: a node never walks other objects')
            elif isinstance(sub, ast.ImportFrom) and sub.module in ('gc',) and not sub.level:
                self.add('introspection', sub, 'gc in node code: a node never walks other objects')
            elif isinstance(sub, ast.ImportFrom) and sub.module == 'inspect' and not sub.level:
                if any(a.name == 'stack' for a in sub.names):
                    self.add('introspection', sub, 'inspect.stack in node code: a node never reads other frames')
            elif (
                isinstance(sub, ast.Attribute)
                and sub.attr == 'stack'
                and isinstance(sub.value, ast.Name)
                and sub.value.id == 'inspect'
            ):
                self.add('introspection', sub, 'inspect.stack in node code: a node never reads other frames')
            elif is_sys_modules(sub) and id(sub) not in own:
                self.add('introspection', sub, 'sys.modules in node code: a node never reaches another package')

    # -------------------------------------------------------------------------
    # glb-pipetype
    # -------------------------------------------------------------------------

    def glb_pipetype(self) -> None:
        """Any .glb or .pipeType read; a plain write or delete reads nothing, an augmented one does."""
        augmented = {id(sub.target) for sub in ast.walk(self.tree) if isinstance(sub, ast.AugAssign)}
        for sub in ast.walk(self.tree):
            if (
                isinstance(sub, ast.Attribute)
                and sub.attr in ('glb', 'pipeType')
                and (isinstance(sub.ctx, ast.Load) or id(sub) in augmented)
            ):
                self.add(
                    'glb-pipetype',
                    sub,
                    f'.{sub.attr} read: the node identity is self.config.node (id, name, provider, physicalType)',
                )

    # -------------------------------------------------------------------------
    # state-key
    # -------------------------------------------------------------------------

    def state_key(self) -> None:
        """A state key named statically that does not start with one of the node's providers and a dot."""
        # Step 1: nothing to check against for a node that declares no provider
        if not self.providers:
            return
        prefixes = sorted(f'{provider}.' for provider in self.providers)
        constants = module_strings(self.tree)

        # Step 2: each scope with the module constants its names still reach: a name the
        # function (or an enclosing one) binds, a parameter among them, is its own value,
        # known only at run time, so it is never read as the module's constant
        scopes = [(self.tree, frozenset())] + list(function_scopes(self.tree))
        for scope, bound in scopes:
            visible = {name: text for name, text in constants.items() if name not in bound}

            # Step 3: every call of a key method on the state door, scoped or not, and the key it names
            for call in own_nodes(scope):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                    continue
                if call.func.attr not in STATE_KEY_METHODS or not is_state_door(call.func.value):
                    continue
                key = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == 'key'), None)
                text, whole = static_text(key, visible)

                # Step 4: a known start that opens with a provider and a dot passes; so does a key
                # whose known start a provider's prefix can still follow (an unknown key's start is
                # empty). A key known whole is checked as it stands, the empty key included
                if any(text.startswith(prefix) for prefix in prefixes):
                    continue
                if not whole and any(prefix.startswith(text) for prefix in prefixes):
                    continue
                shown = text if whole else f'{text}...'
                self.add(
                    'state-key',
                    call,
                    f'state key "{shown}" does not start with this node\'s provider ({" or ".join(prefixes)}): '
                    'every node of a scope shares one pool of keys, so a key is named <provider>.<key>',
                )

    # -------------------------------------------------------------------------
    # closing-hook
    # -------------------------------------------------------------------------

    def closing_hook(self) -> None:
        """A node instance class that defines ``closing``: the flush hook is named ``flush``."""
        for cls in ast.walk(self.tree):
            # Step 1: only a node's instance class carries the hook
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue

            # Step 2: a method named closing in its own body is the hook under its older name
            for method in cls.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name == 'closing':
                    self.add(
                        'closing-hook',
                        method,
                        f'{cls.name}.closing: name the hook flush; it may run more than once per object '
                        'and releases nothing, which close does',
                    )

    # -------------------------------------------------------------------------
    # flush-release
    # -------------------------------------------------------------------------

    def flush_release(self) -> None:
        """A release in a node's ``flush``, or in a method it calls through ``self.<m>()``, unless its line's comment says why."""
        comments: Optional[Dict[int, str]] = None
        for cls in ast.walk(self.tree):
            # Step 1: a node instance class that defines flush
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'flush' not in methods:
                continue

            # Step 2: every release flush runs, in its own body or in a method it reaches
            for method in method_closure(methods, 'flush'):
                for sub in reached_nodes(method):
                    what = released(sub)
                    if what is None:
                        continue

                    # Step 3: a release whose line ends in a comment carrying the marker and a reason after
                    # it is exempt; the marker in a string, or with no reason, exempts nothing
                    if comments is None:
                        comments = line_comments(self.path)
                    if comments.get(sub.lineno, '').partition(FLUSH_RELEASE_OK)[2].strip():
                        continue
                    where = 'flush' if method.name == 'flush' else f'{method.name}, which flush calls'
                    self.add(
                        'flush-release',
                        sub,
                        f'{what} in {where}: flush may run more than once per object and releases nothing; '
                        'release in close, which always runs',
                    )

    # -------------------------------------------------------------------------
    # close-unguarded
    # -------------------------------------------------------------------------

    def close_unguarded(self) -> None:
        """A release call in a node's ``close`` that no ``try``/``except`` guards."""
        for cls in ast.walk(self.tree):
            # Step 1: a node instance class that defines close
            if not isinstance(cls, ast.ClassDef) or not is_instance_class(cls):
                continue
            methods = {m.name: m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if 'close' not in methods:
                continue

            # Step 2: each release close runs outside a guard, in its body or in a method it reaches
            for sub, what, owner in unguarded_releases(methods['close'], methods):
                where = 'close' if owner == 'close' else f'{owner}, which close calls'
                self.add(
                    'close-unguarded',
                    sub,
                    f'{what} in {where} is outside try/except: a close that raises stops the close pass '
                    'of every node after it; guard each release and log its failure',
                )


# =============================================================================
# Entry points
# =============================================================================


def node_sources(node_dir: Path) -> Iterable[Path]:
    """Yield the node's Python sources (never caches)."""
    for path in sorted(node_dir.rglob('*.py')):
        if '__pycache__' not in path.parts:
            yield path


def lint_node(node_dir: Path) -> List[Finding]:
    """Lint every Python source of one node package."""
    # Step 1: what the node's definitions declare: its param leaves and its providers
    node_dir = Path(node_dir)
    params = param_names(node_dir)
    providers = provider_names(node_dir)

    # Step 2: every source, parsed and linted; one that does not parse is a finding of its own
    findings: List[Finding] = []
    for path in node_sources(node_dir):
        rel = path.relative_to(node_dir.parent).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        except SyntaxError as e:
            findings.append(Finding('syntax', rel, e.lineno or 0, f'cannot parse: {e.msg}'))
            continue
        findings.extend(FileLint(path, rel, tree, params, providers).run())
    return findings


def node_dirs(root: Path) -> List[Path]:
    """Every node package under ``root``: a directory carrying Python sources."""
    return sorted(p for p in Path(root).iterdir() if p.is_dir() and p.name != '__pycache__' and any(node_sources(p)))


def main() -> None:
    """Lint the named node directories (or ``--all <root>``); exit 1 on any finding."""
    args = sys.argv[1:]
    if not args or (args[0] == '--all' and len(args) != 2):
        print(__doc__)
        sys.exit(2)
    roots = args[1:] if args[0] == '--all' else args
    missing = [a for a in roots if not Path(a).is_dir()]
    if missing:
        print(f'not a directory: {", ".join(missing)}', file=sys.stderr)
        sys.exit(2)
    dirs = node_dirs(Path(args[1])) if args[0] == '--all' else [Path(a) for a in args]

    total = 0
    for d in dirs:
        findings = lint_node(d)
        total += len(findings)
        for f in findings:
            print(f)
    print(f'\n{len(dirs)} node(s), {total} finding(s)')
    sys.exit(1 if total else 0)


if __name__ == '__main__':
    main()
