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
"""Lint every node's connection form, and what a service file names, against the rules of the cut.

Static, deterministic, stdlib only: it reads the service files and never runs
the engine. A node that reaches an outside service declares its own credential
type in its service file's ``credentials`` block -- the form a person fills in
to add a connection -- instead of naming one in a central file. One check per
rule:

  parses               a service file is JSON with ``//`` comments and trailing
                       commas, as the engine's parser takes it.
  old-block            a ``credentials`` block with no ``properties``: the
                       proxy-era block, which names a type it does not carry.
  block-member         a member of the block that is not one of the form's
                       (BLOCK_MEMBERS), so a typo is not read as nothing.
                       ``oneOf`` is one: the engine refuses it as an unknown
                       member, and the ways in are credential modes.
  proxy-member         a member the egress proxy read (PROXY_MEMBERS). The
                       proxy is gone; what it decided is not the form's.
  label, description   both are required, non-empty, and a description says
                       nothing about a proxy: the Add connection form shows
                       them, and nothing else names the type for a person.
  undefined-property   a name the block lists, or a credential mode of the
                       form lists, that neither the file nor a shared
                       definitions file (core/services.common.*.json) defines.
  group                a form holds no group, once its base is followed: the
                       node and the server read a connection's fields at the
                       top level and in its credential mode only.
  credential-mode      a selector whose branches hold fields is the one named
                       ``credentialMode`` (MODE_FIELD), so a form has at most
                       one; a field of that name is such a selector, with at
                       least one mode, each an object.
  mode-field           a credential mode holds plain fields only: none of them
                       a group or a selector whose branches hold fields.
  mode-shadow          a credential mode's own field does not have the short
                       name of a field every mode shares, nor a mode the name
                       of one: the node reads them all by short name.
  credential-modes     the block's ``credentialModes``, the modes the node
                       takes, is a non-empty list of distinct names, each a
                       mode of its form's ``credentialMode`` selector.
  base-cycle           a listed field, or a mode's field, whose ``base`` leads
                       back to itself, or that leads back to a field it sits
                       in (a mode listing its own selector): neither resolves.
  duplicate-field      two listed names that resolve to the same field; two of
                       one mode's fields that do; a field every mode lists
                       that is also listed beside the selector.
  type-agrees          two files of one credential type must offer the same
                       form: the same label and description, the same fields
                       in the same order (the engine refuses two forms of
                       one type that differ in any way, and which file is
                       first differs between installs), and each field the same once resolved, compared whole,
                       its description included, as the engine compares two
                       forms of one type. The ``credentialMode`` selector is
                       compared with each mode's fields resolved, its modes
                       taken in the engine's order (by key) rather than as
                       written; each mode's fields keep their own order.
  secret               a field the committed list (lint-node-forms-secrets.json)
                       holds secret for its type is ``"secret": true`` in the
                       form, at the top level or in any credential mode, with
                       or without the central file.
  ca-role              a field holding the connection's own CA carries
                       ``"role": "ca"``, the marker the server finds its CA
                       fields by (its 64 KB and PEM check, at save and at
                       use). ``caCertificate`` and ``sslrootcert`` must carry
                       it; it sits only on a plain text field; and "ca" is the
                       only role. A mode's fields are checked as the others.
  missing-field        while the central file is still there, a field of the
                       type a person enters (its region too, where the type
                       has regions) that the form does not offer, at the top
                       level or in a mode.
  extra-field          ...and a field the form offers that the type has not,
                       a region on a type with no regions among them.
  shared-field         ...and a field that differs from the type's, both
                       resolved, apart from the sentence a form is expected
                       to reword.
  unresolved-property  a property name a service file names that does not
                       resolve without the central file. A name only that file
                       defines stops the engine at the first one it meets, so
                       every one of them is listed at once.
  env-variable         a field that declares ``"env"``: the variable a pipeline
                       was to read its value from (``${ROCKETRIDE_<NAME>}``). No
                       pipeline takes one: a secret is the node's connection's,
                       any other value is written in the node's setting.
  items-unresolved     an array field whose item is written ``"items"`` and names
                       properties. The engine resolves the names only under
                       ``"item"``, so under ``"items"`` they stay names and no
                       element of the array is checked at all.

The last rule is what the cut is gated on: the central file goes, and a name
resolves to the file's own ``propertyDefinitions`` or to the global name space,
which is the ``propertyDefinitions`` of every service file that names no
protocol (services.cpp, readSharedFile). ``type`` is exempt for a service file
alone: the engine defines it from that file's protocol before expanding its
properties, which is why nothing defines it anywhere.

A form's fields are resolved as the engine resolves them (services.cpp,
expandProperty and resolveCredentialType): every ``base`` followed, the name
shortened, a description written as lines joined, and a selector's branches
resolved in turn, a field listed the same in every branch once beside the
selector (its path is its name), any other under its branch
(``<mode>.<name>``). The rules judge the form as it stands once the central
file is gone, so a flag a central definition of the same name lends it today is
not counted as its own.

The checks that read the central file are skipped once it is gone, so the same
command runs before and after the cut. The secret rule reads the committed list
instead, which ``--write-secrets`` generates from the central file while it is
there.

Run:
    python scripts/lint-node-forms.py [<repository root>] [--rev <commit>] [--write-secrets]

``--rev`` reads the files from a commit through git instead of the working
tree, so a head can be linted without touching anyone's tree. The exit status
is 1 when anything was reported, so a gate reads the status rather than the
lines.
"""

from __future__ import annotations

import argparse
import copy
import glob
import json
import re
import subprocess
import sys

from pathlib import Path

#: Where the service files live, under the repository root.
NODES = 'nodes/src/nodes'

#: The one file that may declare shared credential types, and that the cut removes.
CENTRAL = 'core/services.credentials.json'

#: Every member a node's own ``credentials`` block may carry. ``type`` names the credential type,
#: ``label`` and ``description`` name it for a person, ``properties`` are the form's fields, and
#: ``scopes``, ``when``, ``needs`` and ``matches`` are read by the engine and by the server when it
#: decides which connection a control is served and what it may reach. ``credentialModes`` names
#: the credential modes of the type the node takes a connection in (services.cpp, checkCredentialsBlock).
BLOCK_MEMBERS = ('type', 'label', 'description', 'properties', 'scopes', 'when', 'needs', 'matches', 'credentialModes')

#: The one selector a connection's form may hold: its value is the credential mode the connection states and
#: stores, and each of its branches holds the fields of that mode alone (services.cpp, ModeField)
MODE_FIELD = 'credentialMode'

#: Members the egress proxy read: where a request went, what it was signed with, what it was allowed
#: to reach and how it was metered. The proxy is gone, and a node's form carries none of them.
PROXY_MEMBERS = (
    'origin',
    'auth',
    'allow',
    'deny',
    'tls',
    'regions',
    'signers',
    'flows',
    'listing',
    'usage',
    'test',
    'placements',
    'transport',
    'grpcServices',
    'bodyTargets',
    'clientBase',
    'timeouts',
)

#: The name the engine defines for every service file, so no file defines it: a constant holding that
#: file's own protocol, put into the file's own name space before its properties are expanded.
ENGINE_DEFINES = ('type',)

#: The marker a form's field carries when it holds the connection's own CA (ai.connections.catalogue.CA_ROLE)
CA_ROLE = 'ca'

#: The names every CA field so far has: each must carry the marker. A new CA field under another name carries
#: it too, and the server finds it by the marker, not by this list
CA_FIELD_NAMES = ('caCertificate', 'sslrootcert')

#: The one member of a field a form is expected to rewrite against the central file's, since the
#: proxy came out of every sentence that described it. Everything else of a field must still match
#: it, and between two forms of one type nothing is exempt: the engine compares the whole field.
REWORDED = 'description'

#: The committed list of the fields each credential type holds secret, next to this script.
SECRETS = Path(__file__).resolve().with_name('lint-node-forms-secrets.json')

#: What a shared definition says of a field no person enters: the proxy minted it, and nothing mints
#: one now, so a form that leaves it out is right rather than short of a field.
NEVER_ENTERED = 'never entered'


class Finding:
    """
    One thing reported: which rule, which file, and the sentence a person reads.

    A plain class, not a dataclass: this file is loaded from its path by its own tests, and a
    dataclass built in a module that is not in ``sys.modules`` fails on some Python versions.
    """

    __slots__ = ('rule', 'file', 'detail')

    def __init__(self, rule: str, file: str, detail: str) -> None:
        self.rule, self.file, self.detail = rule, file, detail

    def __str__(self) -> str:
        return f'{self.file}: {self.detail} [{self.rule}]'

    def __repr__(self) -> str:
        return f'Finding({self.rule!r}, {self.file!r}, {self.detail!r})'


def without_comments(text: str) -> str:
    """
    The JSON of a service file: its ``//`` comments dropped and its trailing commas removed.

    Strings are left alone, so a URL keeps its ``//`` and a sentence its ``,}``.

    Args:
        text: The file's text.

    Returns:
        Text that ``json.loads`` takes.
    """
    out: list[str] = []
    index, inside = 0, False
    while index < len(text):
        char = text[index]
        if inside:
            out.append(char)
            if char == '\\':
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                inside = False
            index += 1
            continue
        if char == '"':
            inside = True
            out.append(char)
            index += 1
            continue
        if text.startswith('//', index):
            while index < len(text) and text[index] != '\n':
                index += 1
            continue
        if char == ',' and _closes_next(text, index + 1):
            index += 1
            continue
        out.append(char)
        index += 1
    return ''.join(out)


def _closes_next(text: str, index: int) -> bool:
    """Whether the next thing from ``index``, past white space and ``//`` comments, closes an object or a list."""
    while index < len(text):
        if text[index].isspace():
            index += 1
        elif text.startswith('//', index):
            while index < len(text) and text[index] != '\n':
                index += 1
        else:
            return text[index] in '}]'
    return False


def service_files(root: Path, rev: str | None) -> list[tuple[str, str]]:
    """
    Every service file one level under the nodes directory, as the engine's walk reads them.

    Args:
        root: The repository root.
        rev: A commit to read the files from, or None for the working tree.

    Returns:
        ``[(name, text)]``, the name being ``<folder>/<file>`` as the report names it.

    Raises:
        SystemExit: git could not list the revision's files or read one of them.
    """
    if rev is None:
        found = sorted(Path(path) for path in glob.glob(f'{root}/{NODES}/*/services*.json'))
        return [('/'.join(path.parts[-2:]), path.read_text(encoding='utf-8')) for path in found]

    listed = subprocess.run(
        ['git', '-C', str(root), 'ls-tree', '-r', '--name-only', rev, f'{NODES}/'],
        capture_output=True,
        encoding='utf-8',
        errors='replace',
        check=False,
    )
    if listed.returncode != 0:
        raise SystemExit(f'git could not list {NODES}/ at {rev}: {listed.stderr.strip()}')
    wanted = re.compile(rf'{NODES}/[^/]+/services[^/]*\.json')
    out = []
    for path in sorted(line for line in listed.stdout.splitlines() if wanted.fullmatch(line)):
        shown = subprocess.run(
            ['git', '-C', str(root), 'show', f'{rev}:{path}'],
            capture_output=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )
        if shown.returncode != 0:
            raise SystemExit(f'git could not read {path} at {rev}: {shown.stderr.strip()}')
        out.append(('/'.join(path.split('/')[-2:]), shown.stdout))
    return out


def names_named(node, where: str, out: list[tuple[str, str]]) -> None:
    """
    Collect every property name a service file names, wherever it names one.

    The engine takes a property specifier -- in any ``properties`` array, or as an array's ``item``
    -- as a bare string naming a definition, as ``{"base": "<name>", ...overrides}`` naming one with
    members merged on top, or as a fully inline object carrying its own ``name``. Specifiers nest:
    inside a grouped subsection, inside a selector's branches and inside the definitions themselves.
    So the whole parsed file is walked, rather than the places a node is expected to put them.

    Args:
        node: The parsed file, or any part of it.
        where: The member path walked so far, for the report.
        out: Collects ``(name, where)``.
    """
    if isinstance(node, dict):
        if isinstance(node.get('base'), str):
            out.append((node['base'], where or 'the file'))
        for member, value in node.items():
            under = f'{where}.{member}' if where else member
            if member in ('properties', 'item'):
                for one in value if isinstance(value, list) else [value]:
                    if isinstance(one, str):
                        out.append((one, under))
                    else:
                        names_named(one, under, out)
            else:
                names_named(value, under, out)
    elif isinstance(node, list):
        for one in node:
            names_named(one, where, out)


def _definitions(service: dict) -> dict:
    """The ``propertyDefinitions`` of a parsed service file, or nothing."""
    found = service.get('propertyDefinitions')
    return found if isinstance(found, dict) else {}


def _without_text(field) -> dict:
    """A resolved field without the one sentence a form may rewrite."""
    return {key: value for key, value in (field or {}).items() if key != REWORDED}


def merged(under, over):
    """
    ``over`` laid on ``under`` as the engine's ``json::Value::merge`` does it.

    An object is merged member by member, at any depth, ``over`` winning; anything else in ``over``
    (text, a number, a list) replaces what was there.

    Args:
        under: The value laid on; not changed.
        over: The value that wins.

    Returns:
        A new value.
    """
    if not isinstance(over, dict):
        return copy.deepcopy(over)
    out = copy.deepcopy(under) if isinstance(under, dict) else {}
    for key, value in over.items():
        out[key] = merged(out.get(key), value)
    return out


class SelfReference(LookupError):
    """
    A ``base`` that leads back to a name already followed, or a field that lists one it sits in: it never resolves.

    Attributes:
        held: True when the name is a field this one sits in (a selector a mode of it lists, an array its item
            names), not a ``base`` of its own.
    """

    def __init__(self, name: str, held: bool = False) -> None:
        super().__init__(name)
        self.held = held

    def said(self) -> str:
        """What the report says of the field: where its resolution leads back to."""
        if self.held:
            return f'which leads back to {self}, a field it sits in'
        return f'whose base {self} leads back to itself'


def _lookup(name: str, local: dict, shared: dict):
    """
    A definition by name: the file's own laid over the global one of the same name, as the engine looks one up.

    Raises:
        LookupError: Neither defines it.
    """
    if name in local:
        if name in shared and isinstance(shared[name], dict) and isinstance(local[name], dict):
            return merged(shared[name], local[name])
        return copy.deepcopy(local[name])
    if name in shared:
        return copy.deepcopy(shared[name])
    raise LookupError(name)


def _spec_name(spec) -> str:
    """A property specifier as a report names it: its name, its base, or the object written out."""
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        for member in ('base', 'name'):
            if isinstance(spec.get(member), str):
                return spec[member]
    return repr(spec)


def _resolve_branches(
    selector: str, branches: dict, local: dict, shared: dict, prefix: str, problems, chain: tuple = ()
) -> dict:
    """
    A selector's branches resolved as the engine expands them (services.cpp, expandBranches).

    A specifier listed, the same, in every branch is resolved once at the selector's own level, so its
    path is its name, as a field's beside the selector; every other is resolved under its branch
    (``<mode>.<name>``). A branch with no ``properties`` lists nothing, so nothing is hoisted past it.
    A branch that is not an object is kept as written (the credential-mode rule reports it).

    Args:
        selector: The selector's short name, for ``problems``.
        branches: The selector's ``enum`` object, as written.
        local: The file's own property definitions.
        shared: The global ones.
        prefix: The path the selector sits under.
        problems: Collects ``(selector, branch, specifier, error)`` for a branch's specifier that does not
            resolve, or None to leave it out unsaid.
        chain: The names being resolved around the branches, the selector's own among them, so a
            branch that lists one of them is a cycle (:func:`resolve_field`).

    Returns:
        The branches, each one's ``properties`` resolved; a specifier that does not resolve is left out.
    """
    listed = [
        branch['properties'] if isinstance(branch, dict) and isinstance(branch.get('properties'), list) else []
        for branch in branches.values()
    ]
    hoisted = [spec for spec in (listed[0] if listed else []) if all(spec in other for other in listed[1:])]
    out: dict = {}
    for mode, branch in branches.items():
        if not isinstance(branch, dict) or not isinstance(branch.get('properties'), list):
            out[mode] = copy.deepcopy(branch)
            continue
        children = []
        for spec in branch['properties']:
            under = prefix if spec in hoisted else (f'{prefix}.{mode}' if prefix else str(mode))
            try:
                children.append(resolve_field(spec, local, shared, under, problems, chain))
            except LookupError as error:
                if problems is not None:
                    problems.append((selector, mode, spec, error))
        out[mode] = dict(branch, properties=children)
    return out


def resolve_field(
    spec, local: dict, shared: dict, prefix: str = '', problems: list | None = None, chain: tuple = ()
) -> dict:
    """
    One property specifier resolved as the engine resolves a form's field (services.cpp, expandProperty).

    A bare name, ``{"base": name, ...overrides}`` or an inline definition; every ``base`` is followed
    with the overrides of each layer winning, the name is shortened to its last dotted part, a
    description written as a list of lines is joined, the field gets its ``path``, ``param`` and
    ``tool`` are dropped, an array's ``item`` is resolved in turn, and so is each branch of a selector
    (an ``enum`` object): the fields of a credential mode. The result is what the engine compares
    between two forms of one type.

    Args:
        spec: The specifier.
        local: The file's own property definitions.
        shared: The global ones.
        prefix: The path the field sits under (an array item's, a selector branch's).
        problems: Collects what in a selector's branches does not resolve (:func:`_resolve_branches`),
            or None to leave it out unsaid.
        chain: The names of the fields being resolved around this one (a selector one of whose modes lists
            it, an array whose item it is), each with the names its base led through. One of them met
            again is a field that holds itself, which never resolves.

    Returns:
        The resolved field.

    Raises:
        LookupError: A name, or a base, that nothing defines.
        SelfReference: A base that leads back to itself, or a name that leads back to a field it sits in.
    """
    original = None
    if isinstance(spec, str):
        original = spec
    elif isinstance(spec, dict) and isinstance(spec.get('base'), str):
        original = spec['base']
    if original in chain:
        raise SelfReference(original, held=True)

    if isinstance(spec, str):
        field = _lookup(spec, local, shared)
    elif not isinstance(spec, dict):
        raise LookupError(repr(spec))
    elif original is not None:
        field = merged(_lookup(original, local, shared), {k: v for k, v in spec.items() if k != 'base'})
    else:
        field = copy.deepcopy(spec)
    if not isinstance(field, dict):
        raise LookupError(original or repr(spec))

    followed = [original] if original else []
    while isinstance(field.get('base'), str):
        alias = field['base']
        if alias in followed:
            raise SelfReference(alias)
        if alias in chain:
            raise SelfReference(alias, held=True)
        followed.append(alias)
        field = merged(_lookup(alias, local, shared), {k: v for k, v in field.items() if k != 'base'})

    if 'name' not in field and original:
        field['name'] = original
    if isinstance(field.get('name'), str):
        field['name'] = field['name'].split('.')[-1]
    if isinstance(field.get('description'), list):
        field['description'] = ''.join(line for line in field['description'] if isinstance(line, str))
    group = isinstance(field.get('properties'), list) and 'enum' not in field
    if not group and isinstance(field.get('name'), str):
        field['path'] = f'{prefix}.{field["name"]}' if prefix else field['name']
    field.pop('param', None)
    field.pop('tool', None)
    around = chain + tuple(followed)
    if 'item' in field:
        field['item'] = resolve_field(
            field['item'], local, shared, f'{field.get("path", "")}[]', problems=problems, chain=around
        )
    if isinstance(field.get('enum'), dict):
        field['enum'] = _resolve_branches(
            str(field.get('name', '')), field['enum'], local, shared, prefix, problems, around
        )
    return field


def holds_fields(field: dict) -> bool:
    """Whether a resolved field is a selector whose branches hold fields (services.cpp, holdsFields)."""
    branches = field.get('enum')
    return isinstance(branches, dict) and any(
        isinstance(branch, dict) and 'properties' in branch for branch in branches.values()
    )


def _engine_order(mode) -> str:
    """
    A credential mode's name as the engine orders a selector's modes.

    The engine holds an object's members in a map ordered by key, compared with A-Z lowered and nothing
    else (jsonCpp.cpp, CZString::operator<; apLib NoCase), and expands the branches in that order
    (services.cpp, expandBranches), whatever order the file writes them in.
    """
    return ''.join(chr(ord(char) + 32) if 'A' <= char <= 'Z' else char for char in str(mode))


def every_field(fields, engine_order: bool = False) -> list[tuple[dict, str | None]]:
    """
    Every field of a resolved form with the credential mode it is the own field of.

    The top-level fields, and under the ``credentialMode`` selector each mode's fields, as the server
    reads a form (credential_types.form_fields): a field every mode lists is resolved once beside the
    selector (its path is its name) and belongs to no mode; it is listed once.

    Args:
        fields: The form's top-level fields, resolved.
        engine_order: Take the modes in the order the engine holds them (:func:`_engine_order`) rather
            than as written, so two forms that differ only in the order their modes are written in are
            one; each mode's fields keep their own order, which the engine keeps.

    Returns:
        ``(field, mode)`` pairs in the form's order, ``mode`` None for a field every mode shares.
    """
    found: list[tuple[dict, str | None]] = []
    seen: set = set()

    def add(field, mode) -> None:
        key = _key(field)
        if key not in seen:
            seen.add(key)
            found.append((field, mode))

    for field in fields:
        add(field, None)
        if field.get('name') != MODE_FIELD or not isinstance(field.get('enum'), dict):
            continue
        branches = field['enum'].items()
        for mode, branch in sorted(branches, key=lambda one: _engine_order(one[0])) if engine_order else branches:
            children = branch.get('properties') if isinstance(branch, dict) else None
            for child in children if isinstance(children, list) else []:
                if isinstance(child, dict):
                    own = str(child.get('path', '')).startswith(f'{mode}.')
                    add(child, str(mode) if own else None)
    return found


def _flat(fields: dict) -> dict:
    """
    A resolved form as two forms of one type are compared: every field by its key, in the form's order.

    The ``credentialMode`` selector keeps its modes, each listing its fields' keys, so a mode's field
    is compared once, on its own, rather than again inside the selector. The modes are taken in the
    engine's order, not as written: the engine does not tell two orders apart.

    Args:
        fields: The form's top-level fields, resolved, by key.

    Returns:
        ``{key: field}``, the shared fields and every mode's own.
    """
    out: dict = {}
    for field, _mode in every_field(fields.values(), engine_order=True):
        if field.get('name') == MODE_FIELD and isinstance(field.get('enum'), dict):
            field = dict(field)
            field['enum'] = {
                mode: dict(branch, properties=[_key(child) for child in branch['properties']])
                if isinstance(branch, dict) and isinstance(branch.get('properties'), list)
                else branch
                for mode, branch in field['enum'].items()
            }
        out[_key(field)] = field
    return out


def _key(field: dict) -> str:
    """What the engine keys a form's field by when it compares two forms: its path, else its name."""
    return str(field.get('path') or field.get('name') or '')


def resolve_form(listed: list, local: dict, shared: dict) -> dict:
    """
    A form's fields resolved, by key; a name that does not resolve is left out (another rule reports it).

    Args:
        listed: The block's ``properties``.
        local: The file's own property definitions.
        shared: The global ones.

    Returns:
        ``{key: resolved field}``, in the form's order.
    """
    out: dict = {}
    for one in listed:
        try:
            field = resolve_field(one, local, shared)
        except LookupError:
            continue
        out[_key(field)] = field
    return out


def global_definitions(parsed: dict, with_central: bool) -> dict:
    """
    The global name space: the ``propertyDefinitions`` of every service file that names no protocol.

    Args:
        parsed: ``{name: parsed file}``.
        with_central: Whether the central file's definitions are in it (as they are until the cut).

    Returns:
        ``{name: definition}``.
    """
    out: dict = {}
    for name, service in parsed.items():
        if 'protocol' in service or (name == CENTRAL and not with_central):
            continue
        out.update(_definitions(service))
    return out


def central_types(parsed: dict) -> dict:
    """
    The credential types of the central file, resolved as the engine resolves a type no node declares.

    The fields are resolved against the whole global name space, and a type with ``regions`` gets the
    ``region`` field the engine adds for it: the region ids as its choices, the first the default
    (services.cpp, settleCredentialTypes).

    Args:
        parsed: ``{name: parsed file}``.

    Returns:
        ``{type: {short name: resolved field}}``, or nothing once the central file is gone.
    """
    central = parsed.get(CENTRAL)
    if not isinstance(central, dict) or not isinstance(central.get('credentials'), dict):
        return {}
    shared = global_definitions(parsed, with_central=True)
    out: dict = {}
    for kind, entry in central['credentials'].items():
        if not isinstance(entry, dict):
            continue
        fields = {
            field['name']: field
            for field in resolve_form(entry.get('properties') or [], {}, shared).values()
            if isinstance(field.get('name'), str)
        }
        regions = entry.get('regions')
        if isinstance(regions, list) and regions:
            fields['region'] = {
                'name': 'region',
                'path': 'region',
                'type': 'string',
                'title': 'Region',
                'enum': [[region.get('id'), region.get('label')] for region in regions if isinstance(region, dict)],
                'default': regions[0].get('id') if isinstance(regions[0], dict) else None,
            }
        out[kind] = fields
    return out


def secrets_from(parsed: dict) -> dict:
    """
    For every credential type of the central file, the short names of its fields that are secret.

    What ``--write-secrets`` commits, so the secret rule holds once the central file is gone.

    Args:
        parsed: ``{name: parsed file}``, the central file among them.

    Returns:
        ``{type: [short name, ...]}``, sorted, each type with at least one.
    """
    out = {}
    for kind, fields in sorted(central_types(parsed).items()):
        names = sorted(name for name, field in fields.items() if field.get('secret') is True)
        if names:
            out[kind] = names
    return out


def load_secrets(path: Path = SECRETS) -> dict:
    """
    The committed list of the fields each credential type holds secret.

    Args:
        path: The data file.

    Returns:
        ``{type: [short name, ...]}``.
    """
    return json.loads(path.read_text(encoding='utf-8'))['types']


def write_secrets(parsed: dict, path: Path = SECRETS) -> int:
    """
    Generate the committed list from the central file and write it.

    Args:
        parsed: ``{name: parsed file}``, the central file among them.
        path: The data file.

    Returns:
        How many secret fields it lists.

    Raises:
        SystemExit: The central file is not there to generate it from.
    """
    if CENTRAL not in parsed:
        raise SystemExit(f'{CENTRAL} is gone: the committed list can only be edited by hand now')
    types = secrets_from(parsed)
    data = {
        'description': (
            'The fields of each credential type that must be "secret": true in every connection form of that type, '
            'generated from the shared credential types by lint-node-forms.py --write-secrets. '
            'The lint reads this list, so the rule holds once that file is gone.'
        ),
        'types': types,
    }
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    return sum(len(names) for names in types.values())


class Context:
    """
    What every form is checked against, read once for the whole tree.

    Attributes:
        types: The credential types the central file declares, as authored, or nothing once it is gone.
        central: The same types resolved, ``{type: {short name: field}}``.
        survives: The global name space the cut leaves: every service file but the central one.
        whole: The global name space as it is, the central file's definitions included while it is there.
        secrets: ``{type: [short name, ...]}``, the fields each type holds secret.
    """

    __slots__ = ('types', 'central', 'survives', 'whole', 'secrets')

    def __init__(self, parsed: dict, secrets: dict) -> None:
        holder = parsed.get(CENTRAL, {})
        self.types = holder.get('credentials', {}) if isinstance(holder.get('credentials'), dict) else {}
        self.central = central_types(parsed)
        self.survives = global_definitions(parsed, with_central=False)
        self.whole = global_definitions(parsed, with_central=True)
        self.secrets = secrets


def _differs(one: dict, other: dict) -> list[str]:
    """The members two resolved fields differ in, sorted."""
    return sorted(key for key in set(one) | set(other) if one.get(key) != other.get(key))


def mode_findings(name: str, kind: str, after: dict) -> list[Finding]:
    """
    What the engine refuses in a form's credential modes (services.cpp, resolveCredentialType).

    The ``credentialMode`` selector has at least one mode, each an object; each mode holds plain fields
    only; a mode's own field does not have the short name of a field every mode shares, and a mode is not
    named as one (the engine keeps the modes in the fields' own name space); a field every mode lists
    is one beside the selector, so it is no other top-level field's name either; and a mode names each
    of its fields once.

    Args:
        name: The file, as the report names it.
        kind: The credential type.
        after: The form's top-level fields, resolved.

    Returns:
        What is wrong with them.
    """
    out: list[Finding] = []
    top = [field.get('name') for field in after.values()]
    beside: set = set()
    for field in after.values():
        if field.get('name') != MODE_FIELD or not isinstance(field.get('enum'), dict):
            continue
        if not field['enum']:
            out.append(Finding('credential-mode', name, f'its {kind} {MODE_FIELD} selector has no credential mode'))
        for mode, branch in field['enum'].items():
            if not isinstance(branch, dict):
                out.append(Finding('credential-mode', name, f'its {kind} credential mode {mode} is not an object'))
                continue
            if mode in top:
                out.append(
                    Finding(
                        'mode-shadow',
                        name,
                        f'its {kind} credential mode {mode} has the name of a field every mode shares: '
                        'the modes and the fields share one name space',
                    )
                )
            seen: set = set()
            children = branch.get('properties')
            for child in children if isinstance(children, list) else []:
                short = child.get('name')
                if short in seen:
                    out.append(
                        Finding('duplicate-field', name, f'its {kind} credential mode {mode} lists {short} twice')
                    )
                seen.add(short)
                if 'properties' in child or holds_fields(child):
                    out.append(
                        Finding(
                            'mode-field',
                            name,
                            f'its {kind} credential mode {mode} holds {short}, which is a group or a selector '
                            'holding fields: a mode holds plain fields only',
                        )
                    )
                if short not in top:
                    continue
                if child.get('path') == short:
                    # Listed in every mode, so said once rather than once a mode
                    if short in beside:
                        continue
                    beside.add(short)
                    out.append(
                        Finding(
                            'duplicate-field',
                            name,
                            f'its {kind} form lists {short} in every credential mode and beside the {MODE_FIELD} '
                            f'selector, which are both the field {short}',
                        )
                    )
                else:
                    out.append(
                        Finding(
                            'mode-shadow',
                            name,
                            f'its {kind} credential mode {mode} holds {short}, which is also a field every mode '
                            'shares: a node reads each by its short name',
                        )
                    )
    return out


def credential_modes_findings(name: str, kind: str, block: dict, after: dict) -> list[Finding]:
    """
    What is wrong with a block's ``credentialModes``: the modes of its type the node takes a connection in.

    The engine checks the shape (services.cpp, checkCredentialModes), and the server that each is a mode
    of the type (task_credentials._read_modes); the lint sees the form, so it checks both.

    Args:
        name: The file, as the report names it.
        kind: The credential type.
        block: The node's ``credentials`` block.
        after: The form's top-level fields, resolved.

    Returns:
        What is wrong with it.
    """
    if 'credentialModes' not in block:
        return []
    raw = block['credentialModes']
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(mode, str) and mode for mode in raw)
        or len(set(raw)) != len(raw)
    ):
        return [
            Finding(
                'credential-modes',
                name,
                f'its {kind} block has "credentialModes" that are not a list of credential mode names, each once',
            )
        ]
    selector = next(
        (field for field in after.values() if field.get('name') == MODE_FIELD and isinstance(field.get('enum'), dict)),
        None,
    )
    known = [str(mode) for mode in selector['enum']] if selector else []
    if not known:
        return [
            Finding(
                'credential-modes',
                name,
                f'its {kind} block lists "credentialModes", but the form has no {MODE_FIELD} selector to take them from',
            )
        ]
    unknown = [mode for mode in raw if mode not in known]
    if unknown:
        return [
            Finding(
                'credential-modes',
                name,
                f'its {kind} block lists "credentialModes" {", ".join(unknown)}, which are no credential mode of '
                f'the form: {", ".join(known)}',
            )
        ]
    return []


def check_form(name: str, service: dict, context: Context, forms: dict) -> list[Finding]:
    """
    Check one node's connection form: its block, its two sentences, and its fields.

    Args:
        name: The file, as the report names it.
        service: The parsed file.
        context: What every form is checked against.
        forms: ``{type: (file, form)}`` of the forms already checked, for the agreement rule;
            this call adds its own.

    Returns:
        What is wrong with it.
    """
    out: list[Finding] = []
    block = service.get('credentials')
    if not isinstance(block, dict) or 'type' not in block:
        return out
    kind = block['type']

    if 'properties' not in block:
        out.append(Finding('old-block', name, f'its {kind} block names a type it does not carry'))
        return out

    listed = block['properties']
    if not isinstance(listed, list) or not listed or not all(isinstance(one, str) for one in listed):
        out.append(Finding('block-member', name, '"properties" is not a list of definition names'))
        return out

    for member in sorted(set(block) - set(BLOCK_MEMBERS)):
        rule = 'proxy-member' if member in PROXY_MEMBERS else 'block-member'
        said = "is the proxy's, which is gone" if rule == 'proxy-member' else 'is not a member of a form'
        if member == 'oneOf':
            said = f'is not a member of a form: the ways a connection signs in are the modes of a {MODE_FIELD} selector'
        out.append(Finding(rule, name, f'its block carries "{member}", which {said}'))

    for member, rule in (('label', 'label'), ('description', 'description')):
        said = block.get(member)
        if not isinstance(said, str) or not said.strip():
            out.append(Finding(rule, name, f'its {kind} block has no {member}, which the Add connection form shows'))
        elif member == 'description' and 'proxy' in said.lower():
            out.append(Finding(rule, name, f'its {kind} description still describes a proxy'))

    own = _definitions(service)
    # A name a shared definitions file defines (core/services.common.*.json) is defined for every form that lists
    # it: the nodes of one kind of key list the same shared fields, so their forms are one
    missing = [one for one in listed if one not in own and one not in context.survives]
    if missing:
        out.append(Finding('undefined-property', name, f'lists {", ".join(missing)}, which the file does not define'))
    # ...and each is a field, once every base is followed. A form's fields are its top-level fields
    # and the fields of each credential mode, under the one selector named credentialMode: the node
    # and the server read those two places only, so a group, or a selector of another name whose
    # branches hold fields, is one neither would see. A base that leads back to itself never
    # resolves; two names that resolve to one field would have one hide the other, and the engine
    # refuses them.
    keys: dict = {}
    unresolved: list = []
    for one in listed:
        try:
            definition = resolve_field(one, own, context.survives, problems=unresolved)
        except SelfReference as error:
            out.append(Finding('base-cycle', name, f'lists {one}, {error.said()}'))
            continue
        except LookupError:
            continue  # a name nothing defines: the rule above and unresolved-property report it
        key = _key(definition)
        if key in keys:
            out.append(Finding('duplicate-field', name, f'lists {keys[key]} and {one}, which are both the field {key}'))
        keys.setdefault(key, one)
        short = definition.get('name')
        if 'properties' in definition:
            out.append(Finding('group', name, f'lists {one}, which is a group: a form holds none'))
        elif short == MODE_FIELD and not isinstance(definition.get('enum'), dict):
            out.append(
                Finding(
                    'credential-mode',
                    name,
                    f'lists {one}, a {MODE_FIELD} field that is not a selector: its values are the '
                    "type's credential modes, each with its fields",
                )
            )
        elif short != MODE_FIELD and holds_fields(definition):
            out.append(
                Finding(
                    'credential-mode',
                    name,
                    f'lists {one}, a selector whose branches hold fields: only the selector named {MODE_FIELD} '
                    'holds fields',
                )
            )
    # A mode's own field that does not resolve: the engine stops at it as at a listed one
    for selector, mode, spec, error in unresolved:
        if selector != MODE_FIELD:
            continue  # another selector holding fields is refused whole, above
        said = _spec_name(spec)
        if isinstance(error, SelfReference):
            out.append(Finding('base-cycle', name, f'its credential mode {mode} lists {said}, {error.said()}'))
        else:
            out.append(
                Finding(
                    'undefined-property',
                    name,
                    f'its credential mode {mode} lists {said}, which the file does not define',
                )
            )

    # The form's fields as they stand once the central file is gone: what every rule below judges,
    # so a flag a central definition of the same name lends today is not counted as the form's own
    after = resolve_form(listed, own, context.survives)
    out.extend(mode_findings(name, kind, after))
    out.extend(credential_modes_findings(name, kind, block, after))

    # Every field a connection may hold, the shared ones and each mode's own: the rules below judge a
    # mode's field as a top-level one, since the node is handed it by the same short name
    fields_all = [field for field, _mode in every_field(after.values())]
    by_name = {field.get('name'): field for field in fields_all}

    # A field the committed list holds secret must say so, with or without the central file, in every mode
    for one in context.secrets.get(kind, []):
        for field in fields_all:
            if field.get('name') == one and field.get('secret') is not True:
                out.append(Finding('secret', name, f'its {kind} field {_key(field)} is not "secret": true'))

    # A CA field carries the marker the server's check finds it by, and the marker sits only on plain text
    for field in fields_all:
        short, role, said = field.get('name'), field.get('role'), _key(field)
        if role is not None and role != CA_ROLE:
            out.append(Finding('ca-role', name, f'its {kind} field {said} has the role {role!r}: "ca" is the only one'))
        elif role == CA_ROLE and (field.get('secret') is True or field.get('type') != 'string'):
            out.append(
                Finding('ca-role', name, f'its {kind} field {said} is marked "role": "ca" but is not plain text')
            )
        elif role is None and short in CA_FIELD_NAMES:
            out.append(Finding('ca-role', name, f'its {kind} field {said} holds a CA and is not marked "role": "ca"'))

    fields = context.central.get(kind)
    if context.types and kind not in context.types:
        out.append(Finding('block-member', name, f'names the type {kind}, which the central file does not declare'))
    elif fields is not None:
        # Every field of the type a person enters must be in the form, its region too where the type
        # has regions. One the proxy minted is not: nothing mints it now, so the node signs in with
        # what the person did enter.
        wanted = {one for one, field in fields.items() if NEVER_ENTERED not in str(field.get('description', ''))}
        got = set(by_name)
        lost = sorted(wanted - got)
        if lost:
            out.append(
                Finding('missing-field', name, f'the {kind} type has {", ".join(lost)}, which it does not offer')
            )
        added = sorted(str(one) for one in got - set(fields))
        if added:
            out.append(Finding('extra-field', name, f'offers {", ".join(added)}, which the {kind} type has not'))

        # ...and each field agrees with the type's, resolved on both sides, on everything but its sentence
        for one, field in by_name.items():
            if one not in fields:
                continue
            differs = _differs(_without_text(field), _without_text(fields[one]))
            if differs:
                out.append(
                    Finding(
                        'shared-field', name, f'its field {one} differs from the {kind} type in {", ".join(differs)}'
                    )
                )

    # Two files of one type must offer the same form. The engine refuses two forms of one type that
    # differ in any way (the fields, each compared whole once resolved, its description included,
    # their order, the credential modes and each mode's fields, the label, the description), and a
    # pair on disk stops its start; this rule says so before a build does, file by file. Each field is
    # compared as it resolves today (the central file's definitions laid under the file's own) and
    # as it will once that file is gone; a mode's field is compared on its own, by its path. What a
    # node asks of its own connection is not the form: "scopes" is what that node reaches, "needs"
    # what its database must hold, "when" and "matches" when it is served one, "credentialModes"
    # which of the type's modes it takes, and two nodes on one type differ in those by design
    # (store_postgres needs pgvector where db_postgres does not); the engine does not compare them either.
    form = {
        'label': block.get('label'),
        'description': block.get('description'),
        'fields': (_flat(after), _flat(resolve_form(listed, own, context.whole))),
    }
    first, earlier = forms.setdefault(kind, (name, form))
    if earlier is not form:
        differs = [member for member in ('label', 'description') if earlier[member] != form[member]]
        if set(earlier['fields'][0]) != set(form['fields'][0]):
            differs.append('the fields it offers')
        elif list(earlier['fields'][0]) != list(form['fields'][0]):
            # The engine refuses another order, as it refuses any other difference
            differs.append('the order of its fields')
        for theirs, mine in zip(earlier['fields'], form['fields']):
            for key in theirs:
                if key in mine and theirs[key] != mine[key]:
                    said = f'the field {key} ({", ".join(_differs(theirs[key], mine[key]))})'
                    if said not in differs:
                        differs.append(said)
        if differs:
            out.append(Finding('type-agrees', name, f'its {kind} form differs from {first} in {"; ".join(differs)}'))
    return out


def unresolved_properties(parsed: dict) -> list[Finding]:
    """
    Every property name a service file names that would not resolve with the central file gone.

    A name resolves to the file's own ``propertyDefinitions`` first, then to the global name space:
    the definitions of every service file that names no protocol. The cut takes the central file out
    of that space, and the engine stops at the first name it cannot resolve, so all of them are
    reported at once.

    Args:
        parsed: ``{name: parsed file}``.

    Returns:
        One finding per unresolved name.
    """
    survives: dict = {}
    central: dict = {}
    for name, service in parsed.items():
        if 'protocol' in service:
            continue
        (central if name == CENTRAL else survives).update(_definitions(service))

    out: list[Finding] = []
    for name in sorted(parsed):
        if name == CENTRAL:
            # The file the cut removes: what it names goes with it
            continue
        named: list[tuple[str, str]] = []
        names_named(parsed[name], '', named)
        own = set(_definitions(parsed[name]))
        if 'protocol' in parsed[name]:
            own |= set(ENGINE_DEFINES)
        for one, where in named:
            if one in own or one in survives:
                continue
            source = f'only {CENTRAL}' if one in central else 'nothing that survives the cut'
            out.append(Finding('unresolved-property', name, f'"{one}" ({where}) is defined by {source}'))
    return out


def env_declarations(parsed: dict) -> list[Finding]:
    """
    Every ``"env"`` a service file declares on a field, anywhere in it.

    A field's ``"env"`` named the variable a pipeline was to fill it from, as ``${ROCKETRIDE_<NAME>}``; the node
    form offered the placeholder and the integrations catalog wrote it into pipelines. Nothing fills a
    placeholder, so no field declares one.

    Args:
        parsed: ``{name: parsed file}``.

    Returns:
        One finding per declaration, naming where it is and the variable.
    """
    out: list[Finding] = []

    def walk(node, where: str, name: str, names: bool = False) -> None:
        """
        Report every ``"env"`` in one node of a service file, then walk its members.

        Args:
            node: The node to search: a dict, a list, or a scalar (ignored).
            where: The node's dotted path in the file, for the finding.
            name: The service file's name, for the finding.
            names: True when ``node`` is a map whose keys are names, not field metadata: a selector's ``enum``
                map (branch names) or ``propertyDefinitions`` (definition names).
        """
        if isinstance(node, dict):
            value = node.get('env')
            if isinstance(value, str):
                out.append(
                    Finding(
                        'env-variable',
                        name,
                        f'{where or "the file"} declares "env": "{value}": nothing fills a variable; a secret '
                        "is the node's connection's, or, for a node with no credentials block, a setting marked "
                        '"secret": true; any other value is written in the node\'s setting',
                    )
                )
            for key, child in node.items():
                # A field's default is a value the node receives, not field metadata: an "env" in it is the
                # application's own (an MCP server's environment map may hold {"env": "production"}). A key
                # of a selector's enum map is a branch name, and one of propertyDefinitions a definition's name,
                # so a branch or a definition called "default" is still walked
                if key == 'default' and not names:
                    continue
                walk(child, f'{where}.{key}' if where else str(key), name, key in ('enum', 'propertyDefinitions'))
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f'{where}[{index}]', name)

    for name in sorted(parsed):
        walk(parsed[name], '', name)
    return out


def unresolved_items(parsed: dict) -> list[Finding]:
    """
    Every array field whose item is written ``"items"`` and names properties, which the engine leaves unresolved.

    The engine expands an array's ``"item"`` (services.cpp, expandChildren) and nothing under ``"items"``, so names
    written there reach the resolver as names, and the resolver, finding no fields, checks no element: ``[5]`` passed
    for a list of objects. An ``"items"`` holding one inline scalar descriptor (``{"type": "string"}``) names nothing
    and is read the same under either key, so it is left alone.

    Args:
        parsed: ``{name: parsed file}``.

    Returns:
        One finding per such field, naming it.
    """
    out: list[Finding] = []

    def walk(node, where: str, name: str, names: bool = False) -> None:
        # names: the node is a map whose keys are names, not field metadata (a selector's enum map, or
        # propertyDefinitions), so a branch or definition called "items" or "default" is walked as one
        if isinstance(node, dict):
            items = node.get('items')
            if not names and isinstance(items, dict) and isinstance(items.get('properties'), list):
                out.append(
                    Finding(
                        'items-unresolved',
                        name,
                        f'{where or "a field"} names its item\'s properties under "items", which the engine does not '
                        'resolve, so no element is checked: write "item": {"name": "entry", "properties": [...]}',
                    )
                )
            for key, child in node.items():
                if key == 'default' and not names:
                    continue
                walk(
                    child,
                    key if where in ('', 'propertyDefinitions') else f'{where}.{key}',
                    name,
                    not names and key in ('enum', 'propertyDefinitions'),
                )
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f'{where}[{index}]', name)

    for name in sorted(parsed):
        walk(parsed[name], '', name)
    return out


def parse_all(root, rev: str | None = None, problems: list | None = None) -> dict:
    """
    Every service file under one repository root, parsed.

    Args:
        root: The repository root (the nodes directory is read under it).
        rev: A commit to read the files from, or None for the working tree.
        problems: Collects a ``parses`` finding for each file that does not parse, when given.

    Returns:
        ``{name: parsed file}``.
    """
    parsed: dict = {}
    for name, text in service_files(Path(root), rev):
        try:
            parsed[name] = json.loads(without_comments(text))
        except json.JSONDecodeError as problem:
            if problems is not None:
                problems.append(Finding('parses', name, f'does not parse: {problem}'))
    return parsed


def lint(root, rev: str | None = None, secrets: dict | None = None) -> list[Finding]:
    """
    Lint every node's form and every property name named, under one repository root.

    Args:
        root: The repository root (the nodes directory is read under it).
        rev: A commit to read the files from, or None for the working tree.
        secrets: ``{type: [short name, ...]}`` in place of the committed list, or None to read it.

    Returns:
        Everything reported, file by file.
    """
    out: list[Finding] = []
    parsed = parse_all(root, rev, out)
    context = Context(parsed, load_secrets() if secrets is None else secrets)

    forms: dict = {}
    for name, service in parsed.items():
        if name == CENTRAL:
            continue
        out.extend(check_form(name, service, context, forms))
    out.extend(unresolved_properties(parsed))
    out.extend(env_declarations(parsed))
    out.extend(unresolved_items(parsed))
    return out


def main(argv=None) -> int:
    """Lint, print what was found, and return 1 when anything was; or, with ``--write-secrets``, regenerate the list."""
    here = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description='Lint every node connection form')
    parser.add_argument('root', nargs='?', default=str(here), help='the repository root')
    parser.add_argument('--rev', default=None, help='read the files from this commit instead of the working tree')
    parser.add_argument('--quiet', action='store_true', help='print nothing but the count')
    parser.add_argument(
        '--write-secrets',
        action='store_true',
        help=f'regenerate {SECRETS.name} from the central file, then lint',
    )
    args = parser.parse_args(argv)

    if args.write_secrets:
        count = write_secrets(parse_all(args.root, args.rev))
        print(f'{count} secret field(s) written to {SECRETS.name}')

    found = lint(args.root, args.rev)
    where = f'at {args.rev}' if args.rev else 'in the working tree'
    if not args.quiet:
        for finding in found:
            print(f'  ! {finding}')
    print(f'{len(found)} problem(s) in the node connection forms {where}')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
