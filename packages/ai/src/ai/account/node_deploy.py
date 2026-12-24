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
import zipfile
from collections import OrderedDict
from xml.etree import ElementTree
from typing import Any, Dict, Iterable, List, Optional, Tuple

import json5
from rocketlib import warning

from ai.common.node_packages import (
    NodePackageInvalid,
    is_requirement_file,
    requirements_digest,
    zip_content_digest,
)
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
    ):
        raise NodePackageInvalid(f'The node id {node_id!r} must be {developer_id}.<name>, in lowercase')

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

    # Only the requirement and override files are read whole: the node's digest streams the rest
    requirements = {name: archive.read(entry) for name, entry in files.items() if is_requirement_file(name)}
    return {
        'nodeId': node_id,
        'module': module,
        # The digest of the node's files, the one an unpacked copy records
        'sha256': zip_content_digest(archive, module),
        'requirementsSha256': requirements_digest(requirements),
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


def summary_record(node: Dict[str, Any]) -> Dict[str, Any]:
    """
    The summary and the credential declaration of an uploaded node, for its rail row.

    Computed from the row's own ``services`` and ``icons``, as the engine expands the node's own definition
    (``ai.common.node_summary``). A blocking engine call.

    Args:
        node: The version's ``metadata.node`` (``inspect_package``'s result).

    Returns:
        ``{summary}``, with ``declaration`` when the definition's credentials block declares a form.

    Raises:
        NodePackageInvalid: The row holds no definition of the node's own protocol, or the engine refuses it.
    """
    from ai.common.node_summary import declaration_of, summary_from_definition

    definition = own_definition(node)
    if definition is None:
        raise NodePackageInvalid(f'The package defines no service of protocol {node.get("nodeId")}://')
    icons = node.get('icons') if isinstance(node.get('icons'), dict) else {}
    icon = definition.get('icon')
    icon_svg = icons.get(icon) if isinstance(icon, str) else None
    try:
        summary = summary_from_definition(definition, icon_svg if isinstance(icon_svg, str) else None)
    except Exception as e:  # noqa: BLE001 - the engine's sentence is the refusal
        raise NodePackageInvalid(f'The engine refuses the definition of {node.get("nodeId")}: {e}') from None
    record: Dict[str, Any] = {'summary': summary}
    declaration = declaration_of(definition)
    if declaration is not None:
        record['declaration'] = declaration
    return record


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
        NodePackageInvalid: The source is over the size limit, has a syntax
            error, holds bytes the compiler refuses, or nests deeper than the
            compiler can take.
    """
    # The size first, by the entry's declared size and again by what is read (a header may understate it)
    too_large = f'{name} is over the {MAX_PYTHON_SOURCE_BYTES // (1024 * 1024)} MiB limit for a Python source'
    if entry.file_size > MAX_PYTHON_SOURCE_BYTES:
        raise NodePackageInvalid(too_large)
    with archive.open(entry) as stream:
        source = stream.read(MAX_PYTHON_SOURCE_BYTES + 1)
    if len(source) > MAX_PYTHON_SOURCE_BYTES:
        raise NodePackageInvalid(too_large)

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
