# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Nodes on the deploy rail (``kind: 'node'``).

``rrext_deploy add`` with ``kind: 'node'`` checks an uploaded ``.rrnode`` and
stores it as the next registry version of ``<developerId>.<name>``. Publishing
a version to a rung is the rail's pointer move, as for any other kind.
"""

import asyncio
import contextvars
import io
import json
import os
import re
import stat
import tokenize
import unicodedata
import zipfile
from collections import OrderedDict
from xml.etree import ElementTree
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

import json5
from rocketlib import warning

from ai.common.node_packages import NodePackageInvalid, is_requirement_file, zip_content_digest
from ai.common.node_summary import ScanResistantCacheIndex
from ai.constants import CONST_NODES_CONTRACT

from .app_deploy import _ZIP_MAX_ZIPPED, _zip_guard
from .deployment_backend import DEFAULT_REVIEW_STATE, artifact_content_dir
from .roots import KIND_ORG, format_root
from .store import fold_path

PACKAGE_FILE = 'package.rrnode'

# The largest Python source of a package the upload compiles. Compiling builds the source's whole syntax
# tree in the server's memory, many times the source's size, so a larger file is refused unread; a node's
# hand-written sources are far below it
MAX_PYTHON_SOURCE_BYTES = 1024 * 1024

# The most Python source the upload reads for imports, all of a package's .py files together (the modules the
# engine imports are read whatever their total): the time it takes grows with the size, and a helper past it is
# not read. The largest node the build ships holds under 0.4 MiB
MAX_PACKAGE_PYTHON_BYTES = 4 * 1024 * 1024

# The longest line of a module the engine imports, and of a helper the upload reads for imports (a helper with a
# longer line is not read): it bounds the time the scan takes per line. The longest line of the repo's own Python
# is under 1 KiB
MAX_PYTHON_LINE_BYTES = 16 * 1024

# The most braces inside f-strings a module the engine imports may hold: each replacement field (``{...}``) opens
# one, and so does a dict or set written inside a field. A limit on what the compile check works through, which
# bounds the time it takes (a module at the 1 MiB limit compiles in under a second at the cap). The most any .py
# file of the build's nodes holds is 108
MAX_PYTHON_FSTRING_FIELDS = 2000

# The largest SVG icon an uploaded node may ship (matches pipe_bundle.MAX_PIPE_ICON_BYTES):
# ElementTree builds a Python object per XML element, so an uncapped multi-megabyte SVG can
# hold the GIL and spike server memory before _check_icon rejects it.
MAX_ICON_BYTES = 256 * 1024

# The node's IInstance, as a module or as a package: the engine imports nodes.<module>.IInstance for every instance
_INSTANCE_MODULES = ('IInstance.py', 'IInstance/__init__.py')

# The sources the engine imports by name for a node, by path inside it: the node's package, its global, its
# instance, its endpoint and its validator. The engine imports each by its dotted name (nodes.<module>.IGlobal),
# which a module file and a package folder both answer, so both forms of each are here. Only these are compiled
# and size-limited at upload: any other .py (a helper, a fixture, a template) is imported, if ever, by the
# node's own code
_ENGINE_IMPORTED_MODULES = frozenset(
    {'__init__.py', *_INSTANCE_MODULES}
    | {form for name in ('IGlobal', 'IEndpoint', 'IValidator') for form in (f'{name}.py', f'{name}/__init__.py')}
)

# A requirement line that names an index, a direct reference (name @ ...), a URL or a local path, instead of a package
_UNSAFE_REQUIREMENT = re.compile(r'^\s*[-.~]|[/\\@]|\bfile:', re.IGNORECASE)

# The drawing an icon may hold; the canvas inlines it, so nothing that runs, loads or styles the page
_SVG_ELEMENTS = {
    'svg',
    'g',
    'defs',
    'symbol',
    'use',
    'title',
    'desc',
    'path',
    'rect',
    'circle',
    'ellipse',
    'line',
    'polyline',
    'polygon',
    'text',
    'tspan',
    'lineargradient',
    'radialgradient',
    'stop',
    'clippath',
    'mask',
    'pattern',
    'image',
}
_ICON_IMAGE = re.compile(r'data:image/(png|jpeg|gif|webp);base64,', re.IGNORECASE)
# What an icon's style may set: how it draws, never where it sits or how big it is
_ICON_STYLE = {
    'fill',
    'fill-opacity',
    'fill-rule',
    'clip-rule',
    'stroke',
    'stroke-width',
    'stroke-opacity',
    'stroke-linecap',
    'stroke-linejoin',
    'stroke-miterlimit',
    'stroke-dasharray',
    'stroke-dashoffset',
    'opacity',
    'stop-color',
    'stop-opacity',
    'color',
    'font-family',
    'font-size',
    'font-weight',
    'text-anchor',
}
# Attributes an icon element may carry: drawing (_ICON_STYLE), geometry, paint servers and refs.
# Excludes layout/overflow/interaction presentation attributes (overflow, cursor, pointer-events,
# display, visibility, filter, ...). transform is rejected on <svg> itself in _check_icon so the
# root element cannot scale or move its clipped viewport over the page.
_SVG_ATTRIBUTES = _ICON_STYLE | {
    'id',
    'style',
    'href',
    'version',
    'role',
    'aria-label',
    'aria-hidden',
    'space',
    'viewbox',
    'preserveaspectratio',
    'd',
    'x',
    'y',
    'x1',
    'y1',
    'x2',
    'y2',
    'cx',
    'cy',
    'r',
    'rx',
    'ry',
    'dx',
    'dy',
    'width',
    'height',
    'points',
    'pathlength',
    'offset',
    'fx',
    'fy',
    'fr',
    'transform',
    'gradientunits',
    'gradienttransform',
    'spreadmethod',
    'patternunits',
    'patterncontentunits',
    'patterntransform',
    'clippathunits',
    'maskunits',
    'maskcontentunits',
    'clip-path',
    'mask',
    'font-style',
    'dominant-baseline',
    'letter-spacing',
}


def module_of(node_id: str) -> str:
    """The Python module of a published node: acme.my_node imports as nodes.acme__my_node."""
    return node_id.replace('.', '__')


def inspect_package(data: bytes, developer_id: Optional[str]) -> Dict[str, Any]:
    """
    Check an uploaded ``.rrnode`` and return what the rail records about it.

    Args:
        data: The package bytes.
        developer_id: The caller org's developer id; a node id must start with it.

    Returns:
        dict: ``nodeId``, ``module``, ``sha256``, ``services`` ({file: definition})
        and ``icons`` ({file: svg}).

    Raises:
        NodePackageInvalid: The package breaks a rule; the message names it.
    """
    if len(data) > _ZIP_MAX_ZIPPED:
        raise NodePackageInvalid(f'The package is over the {_ZIP_MAX_ZIPPED // (1024 * 1024)} MB limit')
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise NodePackageInvalid('The package is not a zip') from None
    problem = _zip_guard(archive)
    if problem:
        raise NodePackageInvalid(problem)

    entries = archive.infolist()
    if any(stat.S_ISLNK(entry.external_attr >> 16) for entry in entries):
        raise NodePackageInvalid('The package holds a symlink')
    # Windows unpacks <>"|?* as "_", so "echo?.svg" would land on a checked "echo_.svg"
    if any(char in entry.filename for entry in entries for char in '\\:<>"|?*'):
        raise NodePackageInvalid('The package holds a path with one of \\ : < > " | ? *')
    # A "." or empty segment unpacks onto another entry's path, past the checks that read the first
    names = [entry.filename.rstrip('/') for entry in entries]
    if any(part in ('', '.', '..') for name in names for part in name.split('/')):
        raise NodePackageInvalid('The package holds a path with an empty, "." or ".." segment')
    # A name or a path no file system takes would fail every run's unpack of the node, naming the server's folders
    problem = _unwritable_entry(names)
    if problem:
        raise NodePackageInvalid(problem)
    # Windows drops a trailing dot or space when it unpacks, so "services.json." lands on "services.json"
    if any(part != part.rstrip('. ') for name in names for part in name.split('/')):
        raise NodePackageInvalid('The package holds a path whose name ends in "." or a space')
    if len({fold_path(name) for name in names}) != len(names):
        raise NodePackageInvalid('The package holds two entries with the same path')
    # depends imports every nodes/**/_depends_hooks.py it finds, also in runs this node is not published to
    if any(fold_path(name.rsplit('/', 1)[-1]) == '_depends_hooks.py' for name in names):
        raise NodePackageInvalid('The package holds a _depends_hooks.py, which a node may not ship')
    # The engine's start-up scan also loads definitions from a folder named services.*json
    if any(fold_path(part).startswith('services.') for name in names for part in name.split('/')[1:-1]):
        raise NodePackageInvalid('The package holds a folder named services.*, which the engine reads definitions from')
    roots = {entry.filename.split('/')[0] for entry in entries}
    if '__MACOSX' in roots:
        raise NodePackageInvalid(
            'The package holds macOS Finder metadata (__MACOSX/); re-zip without it '
            '(e.g. "zip -r <node>.rrnode <folder> -x \'__MACOSX/*\'" or "ditto -c -k --norsrc --keepParent")'
        )
    if len(roots) != 1:
        raise NodePackageInvalid('The package must hold one folder, the node')
    module = roots.pop()
    node_id = module.replace('__', '.', 1)

    if not developer_id:
        raise NodePackageInvalid('Uploading a node requires a registered developer id')
    # Lowercase only: the catalogue keys a node by its lowercased id, and some file systems ignore case
    if (
        not re.fullmatch(r'[a-z][a-z0-9_]*', module)
        or module_of(node_id) != module
        or not node_id.startswith(f'{developer_id}.')
        # The name, what follows the developer id: there, and starting with a letter as every shipped node's does
        or not re.fullmatch(r'[a-z][a-z0-9_]*', node_id[len(developer_id) + 1 :])
    ):
        raise NodePackageInvalid(
            f'The node id {node_id!r} must be {developer_id}.<name>, in lowercase: '
            'the name a letter, then letters, digits and "_"'
        )
    # A node the platform provides keeps its name, also one it never seeds: the rail would serve the upload for it
    if developer_id == PLATFORM_NAMESPACE and _platform_provides(node_id):
        raise NodePackageInvalid(
            f'{node_id} is a node the platform provides: an upload may not take its name. '
            'Choose another name for the node.'
        )

    files = {entry.filename[len(module) + 1 :]: entry for entry in entries if not entry.is_dir()}
    if '.rrnode' not in files:
        raise NodePackageInvalid('The package has no .rrnode marker')
    marker = _object(archive, files['.rrnode'], '.rrnode')
    if marker.get('contract') != CONST_NODES_CONTRACT:
        raise NodePackageInvalid(f'The package was built for node contract {marker.get("contract")!r}')

    services = {name: _object(archive, entry, name) for name, entry in files.items() if _is_services(name)}
    if not services:
        raise NodePackageInvalid('The package has no services.json')
    # Every services file must name the node's own type (_check_definition), and the engine refuses a
    # folder that defines one type twice: a second file would keep the node from ever loading
    if len(services) > 1:
        raise NodePackageInvalid(
            f'The package holds {len(services)} services files ({", ".join(sorted(services))}), each defining '
            f'{node_id}: a node has one services file'
        )

    # The engine imports nodes.<module>.IInstance for every instance of the node: without it at the
    # node's top (a module or a package), no pipeline could ever use the node
    if not any(name in files for name in _INSTANCE_MODULES):
        raise NodePackageInvalid('The package has no IInstance.py (or IInstance/__init__.py) at the top of the node')
    # A run holds only the nodes its pipeline names: a node that imports another one could never load
    problem = _foreign_import(archive, files, module)
    if problem:
        raise NodePackageInvalid(problem)

    icons = {}
    for name, definition in services.items():
        _check_definition(name, definition, node_id, module)
        icon = definition.get('icon')
        if icon:
            if icon not in files:
                raise NodePackageInvalid(f'{name}: icon {icon!r} is not in the package')
            icons[icon] = _read_icon_text(archive, files[icon], f'{name}: icon {icon!r}')
            _check_icon(f'{name}: icon {icon!r}', icons[icon])

    for name, entry in files.items():
        # A run solves the node's overrides.txt along with its requirements, the ones at its top only
        folder, _, base = name.rpartition('/')
        if re.fullmatch(r'(requirement[^/]*|overrides)\.txt', base, re.IGNORECASE):
            if folder:
                raise NodePackageInvalid(f'{name}: requirements go at the top of the node, where the run solves them')
            text = _text(archive, entry, name)
            if text.startswith('\ufeff'):
                text = text[1:]
            for line in text.splitlines():
                if '\ufeff' in line or _UNSAFE_REQUIREMENT.search(line.split('#', 1)[0]):
                    raise NodePackageInvalid(f'{name}: {line.strip()!r} is not a package name')
        # A module the engine imports by name that does not compile fails every run: compiled here, never run
        elif name in _ENGINE_IMPORTED_MODULES:
            _check_compiles(archive, entry, name)

    return {
        'nodeId': node_id,
        'module': module,
        # The digest of the node's files, the one an unpacked copy records
        'sha256': zip_content_digest(archive, module),
        'services': services,
        'icons': icons,
    }


def own_definition(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The definition of an uploaded node's own service: the one whose protocol is the node's id.

    Args:
        node: The version's ``metadata.node`` (``inspect_package``'s result): ``nodeId``, ``services``.

    Returns:
        The definition as authored, or None when the row holds none of that protocol.
    """
    node_id = str(node.get('nodeId') or '').lower()
    services = node.get('services') if isinstance(node.get('services'), dict) else {}
    for name in sorted(services):
        definition = services[name]
        if isinstance(definition, dict) and str(definition.get('protocol', '')).split(':')[0].lower() == node_id:
            return definition
    return None


def summary_record(node: Dict[str, Any], upload: bool = False) -> Dict[str, Any]:
    """
    The summary and the credential declaration of an uploaded node, for its rail row.

    Computed from the row's own ``services`` and ``icons``, as the engine expands the node's own definition
    (``ai.common.node_summary``). With ``upload``, that same expansion is also held to the rules every validate and
    start apply (:func:`_check_upload_rules`): the upload door asks for them, a listing of stored rows does not, so
    a stored row never drops out of the list. A blocking engine call.

    Args:
        node: The version's ``metadata.node`` (``inspect_package``'s result).
        upload: The version is being uploaded: refuse a definition the server would refuse at every validate
            and start.

    Returns:
        ``{summary}``, with ``declaration`` when the definition's credentials block declares a form.

    Raises:
        NodePackageInvalid: The row holds no definition of the node's own protocol, the engine refuses it, or
            (with ``upload``) it breaks one of the upload rules.
    """
    from ai.common.node_summary import declaration_of, engine_entry, summary_of

    node_id = node.get('nodeId')
    definition = own_definition(node)
    if definition is None:
        raise NodePackageInvalid(f'The package defines no service of protocol {node.get("nodeId")}://')
    icons = node.get('icons') if isinstance(node.get('icons'), dict) else {}
    icon = definition.get('icon')
    icon_svg = icons.get(icon) if isinstance(icon, str) else None
    try:
        entry = engine_entry({key: value for key, value in definition.items() if key != 'icon'})
        summary = summary_of(entry, icon_svg if isinstance(icon_svg, str) else None)
    except Exception as e:  # noqa: BLE001 - the engine's sentence is the refusal
        raise NodePackageInvalid(f'The engine refuses the definition of {node_id}: {e}') from None
    if upload:
        name = next(key for key, value in node['services'].items() if value is definition)
        checked = _checked_as(definition, 'upload')
        if checked is not definition:
            # The engine lists its own entry for a node it has: the upload's own definition is expanded under its
            # stand-in name, so the rules read what was uploaded
            try:
                entry = engine_entry({key: value for key, value in checked.items() if key != 'icon'})
            except Exception as e:  # noqa: BLE001 - the engine's sentence is the refusal
                raise NodePackageInvalid(f'The engine refuses the definition of {node_id}: {e}') from None
        _check_upload_rules(name, str(node_id or ''), checked, entry)
    record: Dict[str, Any] = {'summary': summary}
    declaration = declaration_of(definition)
    if declaration is not None:
        record['declaration'] = declaration
    return record


class CredentialFormDiffers(NodePackageInvalid):
    """The engine refuses a declared credential form: a node the server serves declares its type otherwise."""


#: Added to validate's refusal of a type no node the server serves declares, where an audience is pointed at a
#: version that declares it: how such a type comes in
NEW_TYPE_HINT = (
    '. A new credential type comes in only when a version that declares it is pointed at `@public` on the '
    "platform's organization: upload it with no target, or with deployTo '@public', and point `@public` at it first"
)


async def upload_record(node: Dict[str, Any]) -> Dict[str, Any]:
    """
    :func:`summary_record` for an upload, with the platform's declarations read as a validate reads them.

    The rail is read first for a type the server does not hold (:func:`read_credential_types`). A form that differs
    from the one held is compared again after one more read: another server may have changed the platform's form
    of the type since this one read it. That read shares the bound of an unknown type's
    (``node_store.read_again``), so a differing form reads the rail at most once in ``UNKNOWN_TYPE_READ_SECONDS``;
    a form that matches reads nothing. The engine calls run on a worker thread.

    Args:
        node: The version's ``metadata.node`` (``inspect_package``'s result).

    Returns:
        As :func:`summary_record`.

    Raises:
        NodePackageInvalid: As :func:`summary_record` with ``upload``.
    """
    from ai.modules.task import node_store

    await read_credential_types(own_definition(node))
    try:
        return await asyncio.to_thread(summary_record, node, True)
    except CredentialFormDiffers:
        if not await node_store.read_again(f'an uploaded credential form of {node.get("nodeId")} differs'):
            raise
    return await asyncio.to_thread(summary_record, node, True)


async def read_credential_types(definition: Optional[Dict[str, Any]]) -> None:
    """
    Before a node's credential type is checked, read the platform's declarations again when the type the definition
    names is not one the server holds.

    A seed or another server may have written a platform node of the type since this server read the rail: a
    request that resolves such a node reads it again, and so does the upload and the pointing of an audience at a
    version, the same way (``node_store._learn_types``: requests that meet a type together share one read, at most
    one in ``UNKNOWN_TYPE_READ_SECONDS``, and none before the server's first read). After a read that failed, the
    declarations held may be stale, and a form is compared only with ones read since (:func:`_check_credentials`):
    a definition that declares one reads the rail now, so a check made once the rail answers again is made.
    Never raises.

    Args:
        definition: The node's own definition (``own_definition``), or its version's ``declaration``.
    """
    from ai.common.node_summary import declaration_of
    from ai.modules.task import node_store

    if definition is None or 'credentials' not in definition:
        return
    if node_store.unavailable() and declaration_of(definition) is not None:
        await node_store.refresh_declarations()
        return
    nodes = [{'definition': definition, 'entry': None}]
    try:
        # The server's table may ask the engine: off the event loop, as the upload's other engine calls are
        unknown = await asyncio.to_thread(node_store._unknown_types, nodes)
    except Exception:  # noqa: BLE001 - the caller's own check of the type answers for it
        return
    if unknown:
        await node_store._learn_types(nodes)


def _checked_as(definition: Dict[str, Any], suffix: str) -> Dict[str, Any]:
    """
    The definition as the engine is handed it to check: under ``<provider>.<suffix>`` when the engine has the node
    itself (one started ``--nodes=<folder>``), which refuses a custom service of a registered provider and lists
    its own entry for it. Under that name it is held to the registered node's form of its type, as any other node
    is; otherwise the definition itself.
    """
    from rocketlib import getServiceDefinition

    from ai.common.node_summary import provider_of

    provider = provider_of(definition)
    if not provider or getServiceDefinition(provider) is None:
        return definition
    return {**definition, 'protocol': f'{provider}.{suffix}://'}


async def check_credential_audience(node: Any, version: Optional[int], public: bool) -> None:
    """
    Refuse pointing an audience at a node version whose credential form that audience's validate would not read.

    Validate, start and the connections API serve the credential types the platform's public nodes declare, for
    every caller (``credential_types``), and a binding to ``@public`` on the platform's org makes the server read
    them again. So:

    - ``public`` (``@public`` on the platform's org): the version's form is compared with the other platform
      nodes' of its type, as it will be served beside them; the node's own public form gives way to it, and a type
      no other node declares comes in.
    - any other audience: the type is one the server already serves, and the version's form is the one served,
      the node's own public version's included (``<node>.public`` in the engine's sentence).

    A version whose credentials block declares no form (none, or a reference) is not checked here. The rail is read
    first for a type the server does not hold, and a form that differs is compared again after one bounded read,
    as at upload (:func:`upload_record`).

    Args:
        node: The version's ``metadata.node`` (its ``declaration``).
        version: The version, or None for one an upload is about to store.
        public: The audience is ``@public`` on the platform's org.

    Raises:
        NodePackageInvalid: The audience's validate would refuse the version's type or read another form of it.
    """
    from ai.modules.task import node_store

    declaration = node.get('declaration') if isinstance(node, dict) else None
    if not isinstance(declaration, dict) or not isinstance(declaration.get('credentials'), dict):
        return
    node_id = str(node.get('nodeId') or '')
    label = node_id if version is None else f'{node_id} v{version}'
    await read_credential_types(declaration)
    try:
        await asyncio.to_thread(_check_audience, node_id, label, declaration, public)
        return
    except CredentialFormDiffers:
        if not await node_store.read_again(f'the credential form of {label} differs'):
            raise
    await asyncio.to_thread(_check_audience, node_id, label, declaration, public)


def _check_audience(node_id: str, label: str, declaration: Dict[str, Any], public: bool) -> None:
    """:func:`check_credential_audience`'s blocking part, against the declarations as last read."""
    from rocketlib import getCredentialTypes

    from ai.common.node_summary import provider_of
    from ai.credentials.credential_types import credential_types
    from ai.modules.task import node_store
    from ai.modules.task.task_credentials import credential_decl, declared_wrongly

    known, served = node_store.declarations()
    if not known or node_store.unavailable():
        reason = node_store.unavailable() or 'they have not been read yet'
        raise NodePackageInvalid(
            f"The credential form of {label} cannot be checked: the server's node credential types are not known "
            f'({reason}); try again later'
        )
    kind = declaration['credentials'].get('type')
    same = [
        other
        for other in served
        if isinstance(other.get('credentials'), dict) and other['credentials'].get('type') == kind
    ]
    own = [other for other in same if provider_of(other) == node_id.lower()]
    compared = [other for other in same if other not in own]
    # The node's own public version: the form this one replaces on @public; anywhere else still the form every
    # validate reads, so compared as another node, under a name of its own
    named = f'{node_id}.public'
    if own and not public:
        compared.append({**own[0], 'protocol': f'{named}://'})
    try:
        getCredentialTypes(compared + [_checked_as(declaration, 'version')])
    except Exception as e:  # noqa: BLE001 - the engine's sentence names both nodes and how they differ
        public_one = (
            f' ({named} is its version on `@public`, whose form every validate reads)' if named in str(e) else ''
        )
        raise CredentialFormDiffers(f'The engine refuses the credential form of {label}: {e}{public_one}') from None
    if public:
        return
    # Validate's own refusal of a type the server does not serve
    try:
        credential_decl({'credentials': {'type': kind}}, None)
    except ValueError as e:
        message = declared_wrongly(node_id, e)
        table = credential_types()
        # A type no node the server serves declares (not one the engine left out of the table for a reason)
        if kind not in table and table.refusal(kind) is None:
            message += NEW_TYPE_HINT
        raise NodePackageInvalid(message) from None


# The longest pattern a refusal may show in place of a sentence, as the node tests hold every shipped node to it
# (nodes/test/test_schema_patterns.py): past it, a leaf says its form in words with patternDescription
PATTERN_READABLE_LENGTH = 80


def _check_upload_rules(name: str, node_id: str, definition: Dict[str, Any], entry: Dict[str, Any]) -> None:
    """
    Refuse an uploaded node whose own definition the server would refuse at every validate and start.

    An uploaded node has no build and runs no node test, so the upload holds its definition to what those hold a
    shipped node to: each field's ``pattern`` compiles, one over ``PATTERN_READABLE_LENGTH`` characters has a
    ``patternDescription``, and a field's ``reserved`` rule has its values and its sentence; a credentials block
    keeps the loader's rules that need the node's schema (``task_credentials.credential_decl``: what ``when``
    names, the scopes, ``needs``, ``matches``), and a form it declares is the one the platform's other nodes of its
    type declare, which the engine compares. Which audience may serve its type is checked when one is pointed at
    the version (:func:`check_credential_audience`).

    Args:
        name: The services file the definition is in.
        node_id: The node's id.
        definition: The definition of the node's own protocol (``own_definition``), under its stand-in name where
            the engine has the node itself (:func:`_checked_as`).
        entry: That definition as the engine expanded it, for the rules read against the node's schema.

    Raises:
        NodePackageInvalid: The definition breaks one of these rules; the message names it.
    """
    _check_field_rules(name, entry)
    if 'credentials' in definition:
        schema = {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}
        _check_credentials(node_id, definition, schema)


def _check_field_rules(name: str, entry: Dict[str, Any]) -> None:
    """
    Refuse a field rule that would check nothing, or answer with a wall of regex (``_check_upload_rules``).

    Each rule is read on the fields as the engine resolved them (``entry``), where every validate reads one
    (``rocketlib.reserved_problems``, a field's ``pattern``): a field declared in place in ``properties`` has one, a
    field takes the rules of its ``base`` merged with its own, and the fields of the credential form are fields too.
    A value that only looks like a rule (a list setting's default, a test case's config) is none.
    """
    from rocketlib.config import _reserved_rule

    for key, descriptor in _field_descriptors(entry):
        pattern = descriptor.get('pattern')
        if isinstance(pattern, str):
            try:
                re.compile(pattern)
            # Past Python's own limits (a repeat count over its maximum, groups nested past the recursion limit,
            # flags that exclude each other) the compiler raises other errors than re.error: refused all the same
            except (re.error, ValueError, OverflowError, RecursionError) as e:
                raise NodePackageInvalid(
                    f'{name}: the pattern on "{key}" does not compile ({e}), so it would check nothing'
                ) from None
            says = descriptor.get('patternDescription')
            if len(pattern) > PATTERN_READABLE_LENGTH and not (isinstance(says, str) and says):
                raise NodePackageInvalid(
                    f'{name}: the pattern on "{key}" is {len(pattern)} characters, which a refusal would quote '
                    'whole: give the leaf a patternDescription saying its form in words ("must be ...")'
                )
        # With rocketlib's predicate: an enum value may be named "reserved"
        if 'reserved' in descriptor and _reserved_rule(descriptor) is None:
            raise NodePackageInvalid(
                f'{name}: the reserved rule on "{key}" needs "values" (the values it may not take) and "message" '
                '(the sentence that says so), or it checks nothing'
            )


def _field_descriptors(entry: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """
    Every field of a definition as the engine resolved it, as (key, descriptor): its ``properties`` and its
    credential form's, and in each the fields of its ``item``/``items``, of its ``properties`` and of its enum's
    branches. An enum's mapping and its branches are values, not fields, and so is a ``default``; a field with no
    name of its own is named by the one that holds it.
    """
    found: List[Tuple[str, Dict[str, Any]]] = []

    def fields(holder: Any, key: str) -> None:
        if isinstance(holder, dict):
            for member, descriptor in holder.items():
                field(str(member), descriptor)
        elif isinstance(holder, list):
            for descriptor in holder:
                field(key, descriptor)

    def field(key: str, descriptor: Any) -> None:
        if not isinstance(descriptor, dict):
            return
        key = str(descriptor.get('name') or key)
        found.append((key, descriptor))
        for member in ('item', 'items'):
            item = descriptor.get(member)
            if isinstance(item, dict):
                field(key, item)
            else:
                fields(item, key)
        fields(descriptor.get('properties'), key)
        enum = descriptor.get('enum')
        for branch in enum.values() if isinstance(enum, dict) else ():
            if isinstance(branch, dict):
                fields(branch.get('properties'), key)

    fields(entry.get('properties'), '')
    credentials = entry.get('credentials')
    if isinstance(credentials, dict):
        fields(credentials.get('properties'), '')
    return found


def _check_credentials(node_id: str, definition: Dict[str, Any], schema: Dict[str, Any]) -> None:
    """
    Refuse a credentials block the server's loader rules or the platform's other forms of its type refuse.

    A form the block declares is compared with the platform's other nodes of its type, as it would be served beside
    them; the node's own public version is left out, since a version pointed at ``@public`` replaces it, and is
    compared when another audience is pointed at the version (:func:`check_credential_audience`). The loader's
    rules then read the type as that comparison resolved it, so a type only this node declares is stored, and is
    refused only where an audience would not serve it.
    """
    from rocketlib import IJson, getCredentialTypes

    from ai.common.node_summary import declaration_of, provider_of
    from ai.credentials.credential_types import CredentialTypes
    from ai.modules.task import node_store
    from ai.modules.task.task_credentials import credential_decl, declared_wrongly

    # A form the block declares: the type's form as the platform's nodes of it declare it, with this one among
    # them, as a run will read it. The server's engine has none of those nodes, so they are passed to it
    types: Optional[CredentialTypes] = None
    schemas: Optional[Dict[str, Any]] = None
    declaration = declaration_of(definition)
    if declaration is not None:
        known, served = node_store.declarations()
        # Also after a read that failed: the declarations held are those of an earlier read, and a platform node
        # written since would not be compared. A node that declares no form reads none, and is not held back
        if not known or node_store.unavailable():
            reason = node_store.unavailable() or 'they have not been read yet'
            raise NodePackageInvalid(
                f"The credential form of {node_id} cannot be checked: the server's node credential types are not "
                f'known ({reason}); upload it again later'
            )
        kind = definition['credentials'].get('type')
        same = [
            other
            for other in served
            if isinstance(other.get('credentials'), dict)
            and other['credentials'].get('type') == kind
            and provider_of(other) != node_id.lower()
        ]
        try:
            found = getCredentialTypes(same + [declaration])
        except Exception as e:  # noqa: BLE001 - the engine's sentence names both nodes and how they differ
            raise CredentialFormDiffers(f'The engine refuses the credential form of {node_id}: {e}') from None
        schemas = IJson.toDict(found)
        types = CredentialTypes.from_mapping(schemas)
    # A reference: against the types the server serves, as every validate and start reads them
    try:
        credential_decl(definition, schema, types, schemas)
    except ValueError as e:
        raise NodePackageInvalid(declared_wrongly(node_id, e)) from None


def _text(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> str:
    """A file of the package as UTF-8 text."""
    try:
        return archive.read(entry).decode('utf-8')
    except UnicodeDecodeError:
        raise NodePackageInvalid(f'{name} is not UTF-8 text') from None


def _object(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> Dict[str, Any]:
    """A JSON object file of the package; comments are allowed, as in services.json."""
    text = _text(archive, entry, name)
    if text.startswith('\ufeff'):
        raise NodePackageInvalid(f'{name} starts with a UTF-8 BOM; save it as UTF-8 without BOM')
    try:
        value = json5.loads(text)
    except ValueError as e:
        raise NodePackageInvalid(f'{name} is not valid JSON ({e})') from None
    if not isinstance(value, dict):
        raise NodePackageInvalid(f'{name} is not a JSON object')
    return value


def _check_compiles(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> None:
    """
    Refuse a Python source of the package that does not compile.

    The source is compiled to a code object and dropped: nothing in it is
    imported or run. The server compiles with the interpreter its runs use, so
    a source refused here would fail its import in every run. A source over
    ``MAX_PYTHON_SOURCE_BYTES`` is refused before it is read or compiled.

    Args:
        archive: The package.
        entry: The source's entry in it.
        name: The source's path inside the node, for the refusal.

    Raises:
        NodePackageInvalid: The source is over the size limit, holds a line
            over ``MAX_PYTHON_LINE_BYTES``, has a syntax error, holds bytes the
            compiler refuses, or nests deeper than the compiler can take.
    """
    # The size first, by the entry's declared size and again by what is read (a header may understate it)
    too_large = f'{name} is over the {MAX_PYTHON_SOURCE_BYTES // (1024 * 1024)} MiB limit for a Python source'
    if entry.file_size > MAX_PYTHON_SOURCE_BYTES:
        raise NodePackageInvalid(too_large)
    with archive.open(entry) as stream:
        source = stream.read(MAX_PYTHON_SOURCE_BYTES + 1)
    if len(source) > MAX_PYTHON_SOURCE_BYTES:
        raise NodePackageInvalid(too_large)

    problem = _long_line(_python_lines(source), name)
    if problem:
        raise NodePackageInvalid(problem)

    # Compiled and dropped; every way the compiler refuses a source is the package's fault
    try:
        compile(source, name, 'exec', dont_inherit=True)
    except SyntaxError as e:
        raise NodePackageInvalid(f'{name} does not compile: {e.msg} (line {e.lineno})') from None
    except ValueError as e:
        # A null byte in the source
        raise NodePackageInvalid(f'{name} does not compile: {e}') from None
    except (RecursionError, MemoryError):
        # Expressions nested deeper than the parser's stack or the compiler's recursion limit
        raise NodePackageInvalid(f'{name} does not compile: it nests deeper than the compiler can take') from None


def _is_services(name: str) -> bool:
    """A services*.json at the top of the node folder."""
    return '/' not in name and re.fullmatch(r'services.*\.json', fold_path(name)) is not None


def _read_icon_text(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, what: str) -> str:
    """Read an icon entry as UTF-8 text, refusing any file over ``MAX_ICON_BYTES`` before parsing."""
    too_large = f'{what} is over the {MAX_ICON_BYTES // 1024} KiB limit'
    if entry.file_size > MAX_ICON_BYTES:
        raise NodePackageInvalid(too_large)
    with archive.open(entry) as stream:
        raw = stream.read(MAX_ICON_BYTES + 1)
    if len(raw) > MAX_ICON_BYTES:
        raise NodePackageInvalid(too_large)
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise NodePackageInvalid(f'{what} is not valid UTF-8') from None


def _check_icon(what: str, svg: str) -> None:
    """An icon is a plain drawing: listed elements and attributes, links inside itself, no script or outside URL."""
    body = re.sub(r'^\s*<\?xml[^>]*\?>', '', svg)
    # What the canvas's HTML parsing could turn into markup: a processing instruction, a DTD, CDATA, a comment
    if re.search(r'<\?|<!DOCTYPE|<!ENTITY|<!\[CDATA\[|<!--', body, re.IGNORECASE):
        raise NodePackageInvalid(f'{what} holds markup other than SVG elements')
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as e:
        raise NodePackageInvalid(f'{what} is not SVG ({e})') from None
    for element in root.iter():
        tag = element.tag.rsplit('}', 1)[-1].lower()
        if tag not in _SVG_ELEMENTS:
            raise NodePackageInvalid(f'{what} holds <{tag}>, which an icon may not')
        for attribute, value in element.attrib.items():
            local = attribute.rsplit('}', 1)[-1].lower()
            inside = value.startswith('#') or (tag == 'image' and _ICON_IMAGE.match(value))
            if (
                local not in _SVG_ATTRIBUTES
                or (local == 'transform' and tag == 'svg')
                or (local == 'href' and not inside)
                or (local == 'style' and not _drawing_style(value))
                # A backslash is a CSS escape, which could spell url( past the check below
                or '\\' in value
                or 'javascript:' in value.lower()
                or re.search(r'url\((?!\s*[\'"]?\s*#)', value, re.IGNORECASE)
            ):
                raise NodePackageInvalid(f'{what} sets {local}="{value[:40]}", which an icon may not')


def _drawing_style(style: str) -> bool:
    """Whether every declaration of a style attribute sets a property in _ICON_STYLE."""
    declarations = [d for d in style.split(';') if d.strip()]
    return all(':' in d and d.split(':', 1)[0].strip().lower() in _ICON_STYLE for d in declarations)


def _check_definition(name: str, definition: Dict[str, Any], node_id: str, module: str) -> None:
    """One definition must be a Python node that names itself."""
    if definition.get('node') == 'cpp':
        raise NodePackageInvalid(f'{name}: a C++ node cannot be uploaded')
    if str(definition.get('protocol', '')).split(':')[0] != node_id:
        raise NodePackageInvalid(f'{name}: protocol must be {node_id}://')
    if definition.get('path') != f'nodes.{module}':
        raise NodePackageInvalid(f'{name}: path must be nodes.{module}')
    icon = definition.get('icon')
    if icon and (os.path.isabs(icon) or '..' in re.split(r'[\\/]', icon)):
        raise NodePackageInvalid(f'{name}: icon {icon!r} must be a file inside the node')


# The longest file or folder name most file systems take (ext4, APFS, NTFS), in UTF-8 bytes
MAX_ENTRY_NAME_BYTES = 255

# The longest path of an entry of a package, its node folder included, in UTF-8 bytes. A run unpacks the package
# below a folder of its own (<server>/envs/<pid>/<launch>/nodes/.rrnode-staging-<random>/), and macOS takes a path
# of at most 1,024 bytes: half of that is left to the run's folder
MAX_ENTRY_PATH_BYTES = 512

# A run installs a node beside a lock file named after its folder (``.rrnode-lock-<folder>``, ``ai/node.py``),
# which is held to the same name limit: the node's folder name leaves room for the prefix
_NODE_LOCK_PREFIX = '.rrnode-lock-'
MAX_NODE_FOLDER_BYTES = MAX_ENTRY_NAME_BYTES - len(_NODE_LOCK_PREFIX)


def _unwritable_entry(names: Iterable[str]) -> Optional[str]:
    """
    The refusal of a package entry whose name or path is too long to unpack, or None.

    Args:
        names: The package's entry paths, without a trailing "/".

    Returns:
        The sentence naming the first such entry (cut short), or None when every entry can be written.
    """
    for name in names:
        shown = name if len(name) <= 60 else f'{name[:60]}...'
        if any(len(part.encode('utf-8', 'surrogatepass')) > MAX_ENTRY_NAME_BYTES for part in name.split('/')):
            return f'The package holds a name over {MAX_ENTRY_NAME_BYTES} bytes ({shown!r}), which no file system takes'
        folder = name.split('/', 1)[0]
        if len(folder.encode('utf-8', 'surrogatepass')) > MAX_NODE_FOLDER_BYTES:
            shown = folder if len(folder) <= 60 else f'{folder[:60]}...'
            return (
                f'The node folder {shown!r} is over {MAX_NODE_FOLDER_BYTES} bytes: a run installs the node beside a '
                f'lock file named {_NODE_LOCK_PREFIX}<folder>, which no file system takes over '
                f'{MAX_ENTRY_NAME_BYTES} bytes'
            )
        if len(name.encode('utf-8', 'surrogatepass')) > MAX_ENTRY_PATH_BYTES:
            return (
                f'The package holds a path over {MAX_ENTRY_PATH_BYTES} bytes ({shown!r}), the most a node may hold, '
                "leaving room under every file system's path limit for the folder a run unpacks into"
            )
    return None


# The folders of the shared core: every node may import nodes.core, and no upload may take its name
_SHARED_FOLDERS = ('core',)


def _platform_provides(node_id: str) -> bool:
    """
    Whether a node id of the platform's namespace names a node the platform provides, seeded or not.

    The platform provides every service the engine defines itself (the shared core's filesys, null and zip, and
    the test nodes), every node of the build's seed manifest (also one not seeded yet), and the shared core's
    own name. A Python node of the folder a server is started ``--nodes`` with, in a folder of its own and not a
    test node, is the developer's: they publish it this way to run it in a task container.

    Args:
        node_id: The node's id, ``rocketride.<name>``.

    Returns:
        True when an upload may not take the name.

    Raises:
        NodePackageInvalid: The build's seed manifest is there but cannot be read (unreadable, in a folder the
            server may not enter, a link to nothing, not UTF-8, not JSON, or not an object with a ``nodes``
            list): which names it reserves is unknown, so none is taken.
    """
    from rocketlib import getServiceDefinition

    from .seed_nodes import seed_root

    if node_id.partition('.')[2] in _SHARED_FOLDERS:
        return True
    service = getServiceDefinition(node_id)
    if service is not None and not _developer_source_node(node_id, service):
        return True
    unreadable = NodePackageInvalid(
        f"The server's seed manifest cannot be read, so whether the platform provides {node_id} cannot be "
        'checked: an upload under the platform namespace waits until the manifest is repaired'
    )
    # Read here, not through the seed loader: it reports a manifest in a folder it may not enter as not found,
    # and one without a node list as empty, where the build always writes {"nodes": [...]}
    path = os.path.join(seed_root(), 'nodes.json')
    try:
        with open(path, 'rb') as handle:
            data = json.loads(handle.read().decode('utf-8'))
    except FileNotFoundError:
        # Only a manifest that is truly absent means the server seeds nothing (the seeded versions' own check
        # covers the rest); a link to nothing, or a path that cannot be looked at, is a manifest not read
        if not _absent(path):
            raise unreadable from None
        return False
    except (OSError, ValueError):
        raise unreadable from None
    entries = data.get('nodes') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise unreadable
    return any(isinstance(entry, dict) and str(entry.get('id') or '').lower() == node_id for entry in entries)


def _developer_source_node(node_id: str, service: Any) -> bool:
    """
    Whether a service the engine defines is a node of the server's ``--nodes`` folder that an upload may take.

    True for a Python node the folder defines in a folder other than the shared core's, which is not a test
    node (``CONST_TEST_NODE_CAPABILITIES``): the developer publishes it to run it in a task container
    (``task-containers.md``). The shared core's filesys, null and zip, a test node and a C++ node stay the
    platform's; a node the build ships is still refused by the seed manifest.

    Args:
        node_id: The node's id, ``rocketride.<name>``.
        service: Its definition, as the engine holds it.
    """
    from rocketlib import nodesSourceDir

    from ai.modules.task import node_store
    from ai.modules.task.task_engine import CONST_TEST_NODE_CAPABILITIES, _service_capabilities

    sources = nodesSourceDir()
    if not sources:
        return False
    folder = node_store._source_module(sources, node_id)
    if folder is None or folder in _SHARED_FOLDERS:
        return False
    return not CONST_TEST_NODE_CAPABILITIES <= set(_service_capabilities(service))


def _absent(path: str) -> bool:
    """Whether nothing is at ``path``: False when a file is there or the path cannot be looked at."""
    try:
        # Not following a link: a link to nothing is there
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


# How tokenizing a source Python could not import ends (a bad encoding, an unclosed bracket or string, ...); the
# engine's Python 3.12 also raises SystemError on some malformed sources (a NUL after a dedent, a broken f-string)
_TOKENIZE_ERRORS = (tokenize.TokenError, SyntaxError, UnicodeDecodeError, LookupError, ValueError, SystemError)


class _UnreadableSource(Exception):
    """A source Python cannot tokenize; the message says why."""


class _TooManyFields(Exception):
    """A source with more than ``MAX_PYTHON_FSTRING_FIELDS`` braces inside f-strings; the message is the count."""


# The tokens that open and close an f-string (Python 3.12 on); none before
_FSTRING_START = getattr(tokenize, 'FSTRING_START', -1)
_FSTRING_END = getattr(tokenize, 'FSTRING_END', -1)


def _python_lines(source: bytes) -> bytes:
    """The source with its line ends as Python reads them: ``\\r\\n`` and ``\\r`` become ``\\n``."""
    return source.replace(b'\r\n', b'\n').replace(b'\r', b'\n')


def _long_line(source: bytes, name: str) -> Optional[str]:
    """
    The refusal of a Python source with a line over ``MAX_PYTHON_LINE_BYTES``, or None.

    Args:
        source: The source, its line ends already ``\\n`` (``_python_lines``).
        name: The source's path inside the node, for the refusal.
    """
    if max(map(len, source.split(b'\n'))) > MAX_PYTHON_LINE_BYTES:
        return f"{name} has a line over {MAX_PYTHON_LINE_BYTES // 1024} KiB, the longest a node's Python may hold"
    return None


class _Tokens:
    """
    A Python source's tokens, read one at a time: ``(kind, text)``.

    The kind is ``NAME`` (the text normalised as Python normalises an identifier), ``OP``, or ``''`` for any
    other token (a string, a number, the end of a statement); comments and line breaks inside brackets are
    dropped. A source Python cannot tokenize ends where its tokens stop, and ``failure`` says why. ``fields``
    counts the braces inside f-strings of every token read (a field's and those of a literal in it).

    A module the engine imports is read as its compile check reads it, in the encoding its coding cookie names.
    Any other file is read as UTF-8 (a byte that is not is replaced), whatever its cookie: a cookie such as
    ``punycode`` makes decoding take time that grows faster than the file.
    """

    _DROPPED = (tokenize.COMMENT, tokenize.NL, tokenize.ENCODING)

    def __init__(self, source: bytes, compiled: bool) -> None:
        self.fields = 0
        if compiled:
            tokens = tokenize.tokenize(io.BytesIO(source).readline)
        else:
            tokens = tokenize.generate_tokens(io.StringIO(source.decode('utf-8-sig', 'replace')).readline)
        self._tokens = self._counted(tokens)
        self._ahead: Optional[Tuple[str, str]] = None
        self.failure: Optional[str] = None

    def _counted(self, tokens: Iterator[tokenize.TokenInfo]) -> Iterator[tokenize.TokenInfo]:
        """The tokens, counting each ``{`` inside an f-string (a brace of a literal in a field counts too)."""
        depth = 0
        for token in tokens:
            if token.type == _FSTRING_START:
                depth += 1
            elif token.type == _FSTRING_END:
                depth -= 1
            elif depth and token.type == tokenize.OP and token.string == '{':
                self.fields += 1
            yield token

    def _failed(self, error: Exception) -> None:
        # Its text is never shown (SystemError's is the interpreter's own): such a file is passed over, and the
        # compile check refuses a module the engine imports, naming its line
        self.failure = type(error).__name__

    def _read(self) -> Tuple[str, str]:
        while True:
            try:
                token = next(self._tokens)
            except StopIteration:
                return ('', '')
            except _TOKENIZE_ERRORS as e:
                self._failed(e)
                return ('', '')
            if token.type in self._DROPPED:
                continue
            if token.type == tokenize.NAME:
                name = token.string
                return ('NAME', name if name.isascii() else unicodedata.normalize('NFKC', name))
            if token.type == tokenize.OP:
                return ('OP', token.string)
            if token.type == tokenize.ENDMARKER:
                return ('', '')
            return ('', ' ')

    def peek(self) -> Tuple[str, str]:
        if self._ahead is None:
            self._ahead = self._read()
        return self._ahead

    def take(self) -> Tuple[str, str]:
        token = self.peek()
        self._ahead = None
        return token

    def next_keyword(self) -> Optional[str]:
        """Move past the next ``import`` or ``from`` keyword and name it; None at the end of the source."""
        ahead, self._ahead = self._ahead, None
        if ahead in (('NAME', 'import'), ('NAME', 'from')):
            return ahead[1]
        # The tokens between two keywords are only passed over: a keyword is spelled in ASCII
        try:
            for token in self._tokens:
                if token.type == tokenize.NAME and token.string in ('import', 'from'):
                    return token.string
        except _TOKENIZE_ERRORS as e:
            self._failed(e)
        return None

    def dotted_name(self) -> List[str]:
        """The parts of a dotted name (``a.b.c``) at this point, taken; none when no name starts here."""
        parts: List[str] = []
        while self.peek()[0] == 'NAME':
            parts.append(self.take()[1])
            if self.peek() != ('OP', '.'):
                break
            self.take()
        return parts

    def skip_alias(self) -> None:
        if self.peek() == ('NAME', 'as'):
            self.take()
            self.take()


def _imports_of(source: bytes, depth: int, compiled: bool = False) -> Tuple[List[str], bool]:
    """
    The folders of nodes/ a Python source imports, and whether a relative import climbs above nodes/.

    The source is read token by token as Python reads it (its line ends made ``\\n`` first), never compiled
    or run: ``import`` and ``from`` are keywords, so every import statement anywhere in the file is seen, and a
    string or a comment is not. A source that tokenizes but does not parse is read the same way.

    Args:
        source: The file's bytes.
        depth: The number of folders between the node's folder and the file.
        compiled: The engine imports the file, so the compile check compiles it: it is read in the encoding its
            coding cookie names and held to ``MAX_PYTHON_FSTRING_FIELDS``.

    Returns:
        The folder names (``*`` for a star import from nodes/), and True when an import climbs above nodes/.

    Raises:
        _TooManyFields: A compiled source holds more than ``MAX_PYTHON_FSTRING_FIELDS`` braces inside f-strings,
            counted up to where its tokens stop.
        _UnreadableSource: Python cannot tokenize the source.
    """
    found: List[str] = []
    above = False
    tokens = _Tokens(_python_lines(source), compiled)
    while True:
        keyword = tokens.next_keyword()
        if keyword is None:
            break
        if keyword == 'import':
            # import a.b [as x], c.d [as y]
            while True:
                parts = tokens.dotted_name()
                if parts[:1] == ['nodes'] and len(parts) > 1:
                    found.append(parts[1])
                tokens.skip_alias()
                if not parts or tokens.peek() != ('OP', ','):
                    break
                tokens.take()
        else:
            # from [dots][a.b] import (x [as y], z) | *; "yield from" and "raise ... from" have no import after
            level = 0
            while tokens.peek()[0] == 'OP' and tokens.peek()[1].strip('.') == '':
                level += len(tokens.take()[1])
            # "from .. import x" names no module: the keyword is not one
            parts = [] if tokens.peek() == ('NAME', 'import') else tokens.dotted_name()
            if tokens.peek() != ('NAME', 'import'):
                continue
            tokens.take()
            if tokens.peek() == ('OP', '('):
                tokens.take()
            names: List[str] = []
            while True:
                if tokens.peek() == ('OP', '*'):
                    names.append(tokens.take()[1])
                    break
                if tokens.peek()[0] != 'NAME':
                    break
                names.append(tokens.take()[1])
                tokens.skip_alias()
                if tokens.peek() != ('OP', ','):
                    break
                tokens.take()
            # A file's package is its folder inside the node: one dot more than its depth reaches nodes/ itself
            if level > depth + 2:
                above = True
            elif level == depth + 2 or (level == 0 and parts[:1] == ['nodes']):
                rest = parts[1:] if level == 0 else parts
                found.extend(rest[:1] or names)
    # The count first: the compiler works through the fields before the point where the tokens stop
    if compiled and tokens.fields > MAX_PYTHON_FSTRING_FIELDS:
        raise _TooManyFields(tokens.fields)
    if tokens.failure:
        raise _UnreadableSource(tokens.failure)
    return found, above


def _foreign_import(archive: zipfile.ZipFile, files: Dict[str, zipfile.ZipInfo], module: str) -> Optional[str]:
    """
    The refusal of a Python file of the package that imports another node, or None.

    A run unpacks only the nodes its pipeline names, so a node may import its own folder and the shared core
    alone, as the build requires of the nodes it ships (``nodes/scripts/tasks.js``). The ``.py`` files are read
    for their import statements (``_imports_of``), ``nodes.<other>`` and a relative import that climbs out of the
    node's folder; nothing is compiled or run. An early warning, not a guarantee: an import made at run time
    (``importlib``) is not seen, and a file the scan cannot read in bounded time is passed over, not refused.

    The modules the engine imports are read first, each within the compile check's limits; one over them, or
    one Python cannot tokenize, is passed over here and refused by the compile check, which names its line. A
    module the engine imports with more than ``MAX_PYTHON_FSTRING_FIELDS`` braces inside f-strings is refused
    here, before any module is compiled. Then the other ``.py`` files, by name, while what is read stays within
    ``MAX_PACKAGE_PYTHON_BYTES``; a helper past that, with a line over ``MAX_PYTHON_LINE_BYTES``, or that Python
    cannot tokenize (Python could not import it either) is passed over.

    Args:
        archive: The package.
        files: Path inside the node -> its entry.
        module: The node's folder name.

    Returns:
        The sentence naming the first such file and what it imports, or None.
    """
    allowed = (module, *_SHARED_FOLDERS)
    sources = sorted(
        (name for name in files if name.endswith('.py')),
        key=lambda name: (name not in _ENGINE_IMPORTED_MODULES, name),
    )
    budget = MAX_PACKAGE_PYTHON_BYTES
    for name in sources:
        entry = files[name]
        compiled = name in _ENGINE_IMPORTED_MODULES
        # By the sizes the entries declare: reading an entry never returns more than its entry declares
        if entry.file_size > (MAX_PYTHON_SOURCE_BYTES if compiled else budget):
            continue
        budget = max(0, budget - entry.file_size)
        source = _python_lines(archive.read(entry))
        if _long_line(source, name):
            continue
        try:
            found, above = _imports_of(source, name.count('/'), compiled)
        except _UnreadableSource:
            continue
        except _TooManyFields as e:
            return (
                f'{name} holds {e} braces inside f-strings (each replacement field opens one, as does a dict or set in '
                f'a field), over the {MAX_PYTHON_FSTRING_FIELDS} a module the engine imports may hold: a limit that '
                'bounds the time the compile check takes'
            )
        if above:
            return f'{name} imports from above the nodes folder: a node may import only its own folder and nodes.core'
        for other in found:
            if other not in allowed:
                return (
                    f'{name} imports another node (nodes.{other}): a run holds only the nodes its pipeline names. '
                    'A node may import only its own folder and nodes.core'
                )
    return None


def package_path(org_id: str, entry: Dict[str, Any]) -> str:
    """The Store path of a node version's package: beside its artifact, outside the public store dir."""
    content_root = artifact_content_dir(str(entry.get('artifactPath') or ''))
    org_prefix = f'orgs/{org_id}/files/'
    if not content_root.startswith(org_prefix):
        raise ValueError(f'registry entry carries no usable artifactPath ({content_root!r})')
    return format_root(KIND_ORG, org_id, by_id=True, rest=f'{content_root[len(org_prefix) :]}/{PACKAGE_FILE}')


async def write_package(org_id: str, user_id: str, entry: Dict[str, Any], data: bytes) -> None:
    """Store a node version's package; a failure raises for the door to flip the version 'failed'."""
    from ai.account.models import RequestContext
    from ai.account.store import Store

    fs = Store.file_store(RequestContext.internal('node-deploy'), client_id=user_id)
    await fs.write(package_path(org_id, entry), data)


def _read_requirement_files(data: bytes, module: str) -> Dict[str, bytes]:
    """Read only ``requirement*.txt`` / ``overrides.txt`` entries under ``<module>/`` from a zip."""
    prefix = f'{module}/'
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            info.filename[len(prefix) :]: archive.read(info)
            for info in archive.infolist()
            if info.filename.startswith(prefix)
            and not info.is_dir()
            and is_requirement_file(info.filename[len(prefix) :])
        }


async def write_requirement_files(entry: Dict[str, Any], module: str, data: bytes) -> None:
    """
    Store an uploaded node version's requirement and override files apart from its package.

    They go under the version's ``dist/`` folder, each under its path inside the node and with its bytes
    unchanged, as a seeded version's do (``seed_nodes.served_files``): the server reads them from there
    for a run's task file (``node_store.requirement_files``) without opening the package.

    Args:
        entry: The version's registry entry (its ``artifactPath`` names where).
        module: The node's folder name, the root of the package (``inspect_package``).
        data: The package bytes, already checked by ``inspect_package``.

    Raises:
        Exception: The store refuses a write: the door flips the version 'failed', as for the package.
    """
    from ai.account.store import Store

    files = await asyncio.to_thread(_read_requirement_files, data, module)
    dest_root = f'{artifact_content_dir(str(entry.get("artifactPath") or ""))}/dist'
    store = Store.instance()._store
    for rel in sorted(files):
        await store.write_bytes(f'{dest_root}/{rel}', files[rel])


async def write_definition_file(entry: Dict[str, Any], name: str, definition: Dict[str, Any]) -> None:
    """Store an uploaded node version's authored services.json under ``dist/`` (as seeded nodes do)."""
    from ai.account.store import Store

    dest_root = f'{artifact_content_dir(str(entry.get("artifactPath") or ""))}/dist'
    payload = json.dumps(definition, separators=(',', ':')).encode('utf-8')
    await Store.instance()._store.write_bytes(f'{dest_root}/{name}', payload)


async def read_package(node: Dict[str, Any]) -> bytes:
    """The stored package of a resolved node version (``resolve_nodes``)."""
    from ai.account.models import RequestContext
    from ai.account.store import Store

    # The package sits under its publisher org's id root, which anchors the read
    fs = Store.file_store(RequestContext.internal('node-deploy'), client_id=node['orgId'])
    return await fs.read(package_path(node['orgId'], node))


#: The artifact kind of a node on the rail
KIND_NODE = 'node'

#: The developer id the seeded nodes are seeded under (``seed_nodes``): a seeded node is ``rocketride.<type>``,
#: on the rail, in a pipeline and in the engine
PLATFORM_NAMESPACE = 'rocketride'


# The rail rows the request being served has read, by caller and node id, or None outside ``begin_rail_reads``.
# One request asks the rail the same question more than once (a start checks its plans, then builds its
# spec): within the request the first answer stands, so each node's rows are read once
_rail_reads: contextvars.ContextVar[Optional[Dict[Tuple[Any, ...], Optional[Dict[str, Any]]]]] = contextvars.ContextVar(
    'node_rail_reads', default=None
)


def begin_rail_reads() -> contextvars.Token:
    """
    Start keeping, for the request being served, the rail rows it reads for its nodes.

    Until ``end_rail_reads``, a node resolved again for the same caller is answered from the row read the
    first time. Nothing is kept beyond the request: the next one reads the rail anew.

    Returns:
        The token ``end_rail_reads`` takes.
    """
    return _rail_reads.set({})


def end_rail_reads(token: contextvars.Token) -> None:
    """
    Forget the rail rows the request kept (``begin_rail_reads``).

    Args:
        token: What ``begin_rail_reads`` returned.
    """
    _rail_reads.reset(token)


def _caller_key(account_info: Any) -> Tuple[Any, ...]:
    """What decides which rows serve a caller: their org, namespace, user and team order; ``()`` for no caller."""
    from .pipe_deploy import _org_of, teams_to_probe

    if account_info is None:
        return ()
    org_id, developer_id = _org_of(account_info)
    return (org_id, developer_id, str(getattr(account_info, 'userId', '') or ''), tuple(teams_to_probe(account_info)))


async def _served_row(account_info: Any, node_id: str) -> Optional[Dict[str, Any]]:
    """
    The publish row of one node that serves the caller, as the request being served first read it.

    Args:
        account_info: The caller, or None for no caller.
        node_id: The node's rail id, ``<developerId>.<name>``.

    Returns:
        The serving row (``_read_served_row``), or None when no rung serves the caller.
    """
    kept = _rail_reads.get()
    if kept is None:
        return await _read_served_row(account_info, node_id)
    key = (_caller_key(account_info), node_id.lower())
    if key not in kept:
        kept[key] = await _read_served_row(account_info, node_id)
    return kept[key]


async def _read_served_row(account_info: Any, node_id: str) -> Optional[Dict[str, Any]]:
    """
    The publish row of one node that serves the caller, with its version's node record on it.

    The rungs are read in the order ``pipe_deploy.resolve_pins`` reads them: ``@me``, the caller's teams in
    ``teams_to_probe`` order and ``@org``, all rows of the caller's own org and only for an id in the
    caller's own developer namespace; then ``@public``, the row of the org that owns the id's namespace. A
    row serves when ``pipe_serving_block_of`` finds nothing in its way (a public one needs its version
    ``ready``) and its version's build, when it records one, is 'ok' (``build_incomplete``).

    The node's rows are read ONCE (``publish_of_app``: every binding of the node, each carrying its
    version's node record), and once more only when another org publishes the node. Nothing else is read:
    the version, its store path and its node record are on the row.

    Args:
        account_info: The caller, or None for no caller: the platform org's public row alone.
        node_id: The node's rail id, ``<developerId>.<name>``.

    Returns:
        The serving row, or None when no rung serves the caller.
    """
    from ai.account import account

    from .audience import PUBLIC_AUDIENCE, audience_of_fields, org_audience, team_audience, user_audience
    from .pipe_deploy import _org_of, build_incomplete, pipe_serving_block_of, teams_to_probe

    def serving(rows: List[Dict[str, Any]], slot: str, public: bool) -> Optional[Dict[str, Any]]:
        for row in rows:
            if audience_of_fields(row.get('audience') or {}) != slot or not isinstance(row.get('version'), int):
                continue
            artifact_state = str(row.get('artifactState') or DEFAULT_REVIEW_STATE)
            if pipe_serving_block_of(str(row.get('state') or ''), artifact_state, public):
                continue
            # A version whose seed did not store all its files has no package to serve: the next rung serves
            if build_incomplete(str(row.get('artifactBuild') or '')):
                continue
            return row
        return None

    namespace = node_id.partition('.')[0]
    if account_info is None:
        # No caller: a seeded node's public row; nobody else's node is served to no one
        if namespace.lower() != PLATFORM_NAMESPACE:
            return None
        rows = await _node_rows(account.platform_org_id(), node_id)
        return serving(rows or [], PUBLIC_AUDIENCE, True)

    # A key's endpoints scope names the pipelines it may call, never the nodes they use
    if getattr(account_info, 'endpoints', None) is not None:
        account_info = account_info.model_copy(update={'endpoints': None})
    org_id, developer_id = _org_of(account_info)
    own = bool(developer_id) and namespace == developer_id and bool(org_id)
    rows = await _node_rows(org_id, node_id) if own else []
    if own:
        user_id = str(getattr(account_info, 'userId', '') or '')
        slots = [user_audience(user_id)] if user_id else []
        slots += [team_audience(team) for team in teams_to_probe(account_info)]
        slots.append(org_audience(org_id))
        for slot in slots:
            row = serving(rows, slot, False)
            if row is not None:
                return row
    publisher = org_id if own else await account.get_org_of_developer_id(namespace)
    if not publisher:
        return None
    if not own:
        rows = await _node_rows(publisher, node_id)
    return serving(rows, PUBLIC_AUDIENCE, True)


# The reads of a node's rows under way, by org and node id
_row_reads: Dict[Tuple[str, str], 'asyncio.Future[List[Dict[str, Any]]]'] = {}


async def _node_rows(org_id: str, node_id: str) -> List[Dict[str, Any]]:
    """
    Every live publish row of one node in one org, each carrying its version's node record.

    Requests that ask for one node at the same moment share ONE read of its rows: many runs started
    together name the same nodes, and each would otherwise read the same record. Nothing is kept once the
    read has answered: the next request reads the rail anew.

    Args:
        org_id: The org whose rows are read.
        node_id: The node's rail id.

    Returns:
        The rows (publish_of_app); empty when the node has none.
    """
    from ai.account import account

    key = (org_id, node_id.lower())
    reading = _row_reads.get(key)
    if reading is None:
        reading = asyncio.ensure_future(account.publish_of_app(org_id, KIND_NODE, node_id))
        _row_reads[key] = reading
        reading.add_done_callback(lambda done: _row_reads.pop(key, None))
    # Shielded: one request that is cancelled does not take the read from the others waiting on it
    return (await asyncio.shield(reading)) or []


def _node_of_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    A serving publish row as a resolved node: its version's node record with where the version is.

    Args:
        row: A publish row of kind ``node`` (``_served_row``).

    Returns:
        The node record with ``version``, ``orgId``, ``artifactPath`` and ``audience`` (the level the row serves
        from: ``=user/<uid>``, ``=team/<tid>``, ``=org/<oid>`` or ``@public``), or None for a row whose version
        records no node or no store path.
    """
    from .audience import audience_of_fields

    node = row.get('node')
    if not isinstance(node, dict) or not row.get('artifactPath'):
        return None
    return {
        **node,
        'version': int(row['version']),
        'orgId': str(row.get('orgId') or ''),
        'artifactPath': str(row['artifactPath']),
        'audience': audience_of_fields(row.get('audience') or {}),
    }


#: How many summaries computed for uploaded rows that hold none are kept, by content digest
SUMMARY_CACHE_SIZE = 2048

# Content digest -> the summary computed for an uploaded row that holds none (``summary_record``); a version
# never changes, so an entry is never stale
_summaries: 'OrderedDict[str, Dict[str, Any]]' = OrderedDict()
_summary_index: 'ScanResistantCacheIndex[str, Dict[str, Any]]' = ScanResistantCacheIndex()
_summarizing: Dict[str, 'asyncio.Future[Optional[Dict[str, Any]]]'] = {}


async def _compute_summary(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        return (await asyncio.to_thread(summary_record, node))['summary']
    except Exception as e:  # noqa: BLE001 - one node that cannot be summarized is left out, named
        warning(f'NODE_SUMMARY_UNAVAILABLE: {node.get("nodeId")} is not listed: {e}')
        return None


def _keep_summary(digest: str, done: 'asyncio.Future[Optional[Dict[str, Any]]]') -> None:
    _summarizing.pop(digest, None)
    if done.cancelled() or done.exception() is not None:
        return
    summary = done.result()
    if summary is not None:
        _summary_index.put(_summaries, digest, summary, SUMMARY_CACHE_SIZE)


async def _summary_of_row(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The summary a node version's row holds; for an uploaded row that holds none, computed from its definition.

    Args:
        node: The version's ``metadata.node``.

    Returns:
        The summary, or None when the row holds none and none can be computed (logged).
    """
    summary = node.get('summary')
    if isinstance(summary, dict):
        return summary
    if not isinstance(node.get('services'), dict):
        return None
    digest = str(node.get('sha256') or '')
    if digest:
        cached = _summary_index.get(_summaries, digest, SUMMARY_CACHE_SIZE)
        if cached is not None:
            return cached
        pending = _summarizing.get(digest)
        if pending is None:
            pending = asyncio.ensure_future(_compute_summary(node))
            _summarizing[digest] = pending
            pending.add_done_callback(lambda done, d=digest: _keep_summary(d, done))
        return await asyncio.shield(pending)
    return await _compute_summary(node)


# In-flight list_nodes() reads keyed by caller node-resolution scope so concurrent
# get_services() calls share one rail read without caching past completion.
_list_reads: Dict[Tuple[Any, ...], 'asyncio.Future[Dict[str, Dict[str, Any]]]'] = {}


async def list_nodes(account_info: Any) -> Dict[str, Dict[str, Any]]:
    """
    Every node the rail serves the caller, from the publish rows and their versions' node records alone.

    The rows are picked by the rules ``pipe_deploy.resolve_pins`` applies to one name: ``@me``, the caller's
    teams in ``teams_to_probe`` order (the first team with a serving row answers), and ``@org`` are the
    caller's own org's rows, for ids in the caller's own developer namespace; ``@public`` is the row of the
    org that owns the id's namespace. A row serves when ``pipe_serving_block_of`` finds nothing in its way
    (a public one needs its version ``ready``) and its version's build, when it records one, is 'ok'. Per id
    the first rung in that order answers. No definition file is read: each row carries its version's
    ``metadata.node`` (``publish_list``).

    Args:
        account_info: The caller, or None for no caller: the platform org's public rows only.

    Returns:
        provider (the node's id, the name a pipeline uses, in lower case) -> ``{nodeId, module,
        sha256, version, orgId, artifactPath, definition, summary, declaration, rung}``, and an uploaded
        node's ``services`` and ``icons``. A row with no node record, and an uploaded one with no summary
        that cannot be computed, are left out.
    """
    from ai.account import account

    from .pipe_deploy import _org_of, teams_to_probe

    # A key's endpoints scope names the pipelines it may call, never the nodes they use
    if account_info is not None and getattr(account_info, 'endpoints', None) is not None:
        account_info = account_info.model_copy(update={'endpoints': None})

    org_id, developer_id = _org_of(account_info) if account_info is not None else ('', '')
    user_id = str(getattr(account_info, 'userId', '') or '') if account_info is not None else ''
    probe = tuple(teams_to_probe(account_info)) if (org_id and developer_id) else ()
    platform_org = account.platform_org_id()
    saas = 'saas' in tuple(getattr(account, 'capabilities', ()) or ())

    key: Tuple[Any, ...] = (
        id(account),
        account_info is None,
        org_id,
        developer_id,
        user_id,
        probe,
        platform_org,
        saas,
    )
    reading = _list_reads.get(key)
    if reading is None:
        reading = asyncio.ensure_future(
            _list_nodes_uncached(account, account_info, org_id, developer_id, user_id, probe, platform_org, saas)
        )
        _list_reads[key] = reading

        def _cleanup(done: 'asyncio.Future[Dict[str, Dict[str, Any]]]') -> None:
            _list_reads.pop(key, None)
            if not done.cancelled():
                done.exception()

        reading.add_done_callback(_cleanup)
    result = await asyncio.shield(reading)
    return {k: dict(v) for k, v in result.items()}


async def _list_nodes_uncached(
    account: Any,
    account_info: Any,
    org_id: str,
    developer_id: str,
    user_id: str,
    probe: Tuple[str, ...],
    platform_org: str,
    saas: bool,
) -> Dict[str, Dict[str, Any]]:
    from .audience import PUBLIC_AUDIENCE, audience_fields, audience_of_fields, org_audience, team_audience
    from .audience import user_audience
    from .pipe_deploy import build_incomplete, pipe_serving_block_of

    def serves(row: Dict[str, Any], public: bool) -> bool:
        state = str(row.get('state') or '')
        artifact_state = str(row.get('artifactState') or DEFAULT_REVIEW_STATE)
        if not isinstance(row.get('version'), int) or pipe_serving_block_of(state, artifact_state, public):
            return False
        # As a run reads it (_read_served_row): a seed that did not store all its files serves nothing
        return not build_incomplete(str(row.get('artifactBuild') or ''))

    # node id (lower case) -> (rung, row): the first rung that serves it
    picked: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    public_org = '' if saas else (org_id or platform_org)
    combined_public = bool(org_id and developer_id and not saas and public_org == org_id)
    public_rows: Optional[List[Dict[str, Any]]] = None

    # Step 1: @me, the teams in order, @org: the caller's own org, the caller's own namespace.
    # On standalone OSS (public_org == org_id), include @public in the same publish_list call
    # to avoid scanning every project's meta.json twice.
    if org_id and developer_id:
        slots = [('me', user_audience(user_id))] if user_id else []
        slots += [('team', team_audience(team)) for team in probe]
        slots.append(('org', org_audience(org_id)))
        audiences = [audience_fields(slot) for _, slot in slots]
        if combined_public:
            audiences.append(audience_fields(PUBLIC_AUDIENCE))
        rows = await account.publish_list(org_id, KIND_NODE, audiences)
        by_slot: Dict[str, Dict[str, Dict[str, Any]]] = {}
        if combined_public:
            public_rows = []
        for row in rows or []:
            slot_key = audience_of_fields(row.get('audience') or {})
            if combined_public and slot_key == PUBLIC_AUDIENCE:
                public_rows.append(row)
                continue
            node_id = str(row.get('projectId') or '')
            if str(row.get('orgId') or org_id) != org_id or node_id.partition('.')[0] != developer_id:
                continue
            if serves(row, public=False):
                by_slot.setdefault(slot_key, {}).setdefault(node_id.lower(), row)
        for rung, slot in slots:
            for node_id, row in by_slot.get(slot, {}).items():
                picked.setdefault(node_id, (rung, row))

    # Step 2: @public, the row of the org that owns the id's namespace. A SaaS server lists every org's
    # public rows under '' (the store is global); a standalone one reuses the combined scan above.
    if public_rows is None:
        public_rows = await account.publish_list(public_org, KIND_NODE, [audience_fields(PUBLIC_AUDIENCE)])
    owners: Dict[str, Optional[str]] = {}
    for row in public_rows or []:
        node_id = str(row.get('projectId') or '')
        if not node_id or node_id.lower() in picked or not serves(row, public=True):
            continue
        namespace = node_id.partition('.')[0]
        if account_info is None:
            owner: Optional[str] = platform_org
        else:
            if namespace not in owners:
                own = bool(developer_id) and namespace == developer_id and bool(org_id)
                owners[namespace] = org_id if own else await account.get_org_of_developer_id(namespace)
            owner = owners[namespace]
        if owner and str(row.get('orgId') or public_org) == owner:
            picked[node_id.lower()] = ('public', row)

    # Step 3: each picked row's version, as its node record holds it
    nodes: Dict[str, Dict[str, Any]] = {}
    for node_id, (rung, row) in sorted(picked.items()):
        node = row.get('node')
        if not isinstance(node, dict):
            continue
        summary = await _summary_of_row(node)
        if summary is None:
            continue
        provider = str(row.get('projectId') or node_id).lower()
        nodes[provider] = {
            **node,
            'definition': node.get('definition'),
            'summary': summary,
            'declaration': node.get('declaration'),
            'version': int(row['version']),
            'orgId': str(row.get('orgId') or ''),
            'artifactPath': str(row.get('artifactPath') or ''),
            'rung': rung,
        }
    return nodes


async def resolve_nodes(account_info: Any, providers: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """
    The version of each node among ``providers`` the caller's rungs serve.

    A provider is the node's id, ``<developerId>.<name>``: a seeded node's (``rocketride.webhook``) and an
    uploaded one's alike. Each is resolved through the caller's rungs in order (``@me``, a team, ``@org``,
    ``@public``), so the caller is handed the version they are served and no other. A run with no caller is
    served the platform's public rows.

    A node of the platform's namespace that no rung serves is left out, not refused: it is one the engine
    has on disk (the shared core, a node of its node sources) or one that does not exist, which the engine
    says when it loads the pipeline.

    Args:
        account_info: The caller, or None for a run with no caller.
        providers: The providers a pipeline names, in lower case.

    Returns:
        provider -> the version's ``metadata.node`` (``module``, ``sha256``, ``summary`` ..., and an uploaded
        node's ``services`` and ``icons``) with its ``version``, ``orgId``, ``artifactPath`` and ``audience``
        (:func:`_node_of_row`): the shape ``read_package`` takes.

    Raises:
        PermissionError: No rung serves the caller a node outside the platform's namespace, or the run has
            no caller.
    """
    nodes: Dict[str, Dict[str, Any]] = {}
    for provider in sorted({str(p) for p in providers or [] if p}):
        platform = provider.partition('.')[0] == PLATFORM_NAMESPACE
        row = await _served_row(account_info, provider)
        node = _node_of_row(row) if row is not None else None
        if node is not None:
            nodes[provider] = node
        elif platform:
            continue
        elif row is None:
            raise PermissionError(f'Node {provider} is not published to you')
        else:
            raise PermissionError(f'Node {provider} v{row.get("version")} has no package on the rail')
    return nodes


def is_uploaded(node: Dict[str, Any]) -> bool:
    """
    Whether a resolved node's version was uploaded as a package, not seeded from the build.

    New uploaded versions carry ``uploaded: True`` and store their definition file under ``dist/``
    (``definition``); legacy uploaded versions carried their definitions inline (``services``).

    Args:
        node: A resolved node (``resolve_nodes``).

    Returns:
        True for an uploaded version.
    """
    return bool(node.get('uploaded')) or isinstance(node.get('services'), dict)
