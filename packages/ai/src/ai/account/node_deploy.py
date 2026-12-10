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

import io
import os
import re
import stat
import zipfile
from xml.etree import ElementTree
from typing import Any, Dict, Iterable, List, Optional

import json5

from ai.common.node_packages import NodePackageInvalid, content_digest, node_files
from ai.constants import CONST_NODES_CONTRACT

from .app_deploy import _ZIP_MAX_ZIPPED, _zip_guard
from .deployment_backend import artifact_content_dir
from .roots import KIND_ORG, format_root

PACKAGE_FILE = 'package.rrnode'

# Off unless set: a published node runs user code, which needs the per-run container
RAIL_ENV = 'RR_NODE_RAIL_ENABLED'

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
    if len({name.lower() for name in names}) != len(names):
        raise NodePackageInvalid('The package holds two entries with the same path')
    # depends imports every nodes/**/_depends_hooks.py it finds, also in runs this node is not published to
    if any(name.rsplit('/', 1)[-1].lower() == '_depends_hooks.py' for name in names):
        raise NodePackageInvalid('The package holds a _depends_hooks.py, which a node may not ship')
    # The engine's start-up scan also loads definitions from a folder named services.*json
    if any(part.lower().startswith('services.') for name in names for part in name.split('/')[1:-1]):
        raise NodePackageInvalid('The package holds a folder named services.*, which the engine reads definitions from')
    roots = {entry.filename.split('/')[0] for entry in entries}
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

    icons = {}
    for name, definition in services.items():
        _check_definition(name, definition, node_id, module)
        icon = definition.get('icon')
        if icon:
            if icon not in files:
                raise NodePackageInvalid(f'{name}: icon {icon!r} is not in the package')
            icons[icon] = _text(archive, files[icon], icon)
            _check_icon(f'{name}: icon {icon!r}', icons[icon])

    for name, entry in files.items():
        # A run solves the node's overrides.txt along with its requirements, the ones at its top only
        folder, _, base = name.rpartition('/')
        if re.fullmatch(r'(requirement[^/]*|overrides)\.txt', base, re.IGNORECASE):
            if folder:
                raise NodePackageInvalid(f'{name}: requirements go at the top of the node, where the run solves them')
            for line in _text(archive, entry, name).splitlines():
                if _UNSAFE_REQUIREMENT.search(line.split('#', 1)[0]):
                    raise NodePackageInvalid(f'{name}: {line.strip()!r} is not a package name')

    return {
        'nodeId': node_id,
        'module': module,
        # The digest of the node's files, the one an unpacked copy records
        'sha256': content_digest(node_files(archive, module)),
        'services': services,
        'icons': icons,
    }


def _text(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> str:
    """A file of the package as UTF-8 text."""
    try:
        return archive.read(entry).decode('utf-8')
    except UnicodeDecodeError:
        raise NodePackageInvalid(f'{name} is not UTF-8 text') from None


def _object(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, name: str) -> Dict[str, Any]:
    """A JSON object file of the package; comments are allowed, as in services.json."""
    try:
        value = json5.loads(_text(archive, entry, name))
    except ValueError as e:
        raise NodePackageInvalid(f'{name} is not valid JSON ({e})') from None
    if not isinstance(value, dict):
        raise NodePackageInvalid(f'{name} is not a JSON object')
    return value


def _is_services(name: str) -> bool:
    """A services*.json at the top of the node folder."""
    return '/' not in name and re.fullmatch(r'services.*\.json', name) is not None


def _check_icon(what: str, svg: str) -> None:
    """An icon is a plain drawing: listed elements, links inside itself, no handler, no script or outside URL."""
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
                local.startswith('on')
                or local == 'class'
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


async def read_package(node: Dict[str, Any]) -> bytes:
    """The stored package of a resolved node version (``resolve_nodes``)."""
    from ai.account.models import RequestContext
    from ai.account.store import Store

    # The package sits under its publisher org's id root, which anchors the read
    fs = Store.file_store(RequestContext.internal('node-deploy'), client_id=node['orgId'])
    return await fs.read(package_path(node['orgId'], node))


async def _published_to(account_info: Any) -> List[str]:
    """The ids of the nodes published to the caller: on @me, one of their teams or @org, and the store's."""
    from ai.account import account

    from .audience import PUBLIC_AUDIENCE, audience_fields, org_audience, team_audience, user_audience
    from .pipe_deploy import teams_to_probe

    org_id = str((getattr(account_info, 'organization', None) or {}).get('id') or '')
    if not org_id:
        return []
    user_id = str(getattr(account_info, 'userId', '') or '')
    slots = [user_audience(user_id)] if user_id else []
    slots += [team_audience(team) for team in teams_to_probe(account_info)] + [org_audience(org_id)]
    rows = await account.publish_list(org_id, 'node', [audience_fields(slot) for slot in slots])
    # The public rung of a SaaS server is listed under '' (every org), as the app store reads it
    public_org = '' if 'saas' in getattr(account, 'capabilities', ()) else org_id
    rows += await account.publish_list(public_org, 'node', [audience_fields(PUBLIC_AUDIENCE)])
    return sorted({str(row.get('projectId') or '').lower() for row in rows if row.get('projectId')})


async def resolve_nodes(account_info: Any, providers: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """
    The version of each published node among ``providers`` the caller's rungs serve.

    A published node's provider is its id, ``<developerId>.<name>``; a release node's holds no dot.

    Args:
        account_info: The caller.
        providers: The providers a pipeline names, in lower case; None for every node the caller is served.

    Returns:
        provider -> the version's ``metadata.node`` with its ``version``, ``orgId`` and ``artifactPath``;
        empty with the rail off and no published node named.

    Raises:
        PermissionError: No rung serves the caller one of them, the run has no caller, or the rail is off.
    """
    from ai.account import account

    from .pipe_deploy import resolve_pins

    if os.environ.get(RAIL_ENV) != '1':
        # A copy an earlier run unpacked stays in nodes/, so naming one is refused, never left to the scan
        named = sorted(p for p in providers or [] if '.' in p)
        if named:
            raise PermissionError(f'Node {named[0]} is not served: this server runs without {RAIL_ENV}=1')
        return {}
    # A key's endpoints scope names the pipelines it may call, never the nodes they use
    if getattr(account_info, 'endpoints', None) is not None:
        account_info = account_info.model_copy(update={'endpoints': None})
    listing = providers is None
    if listing:
        providers = await _published_to(account_info)
    nodes: Dict[str, Dict[str, Any]] = {}
    for provider in sorted(p for p in providers if '.' in p):
        pin = (await resolve_pins('node', account_info, provider)).first
        if pin is None:
            # A listed node no rung serves (withdrawn, in review) is left out; one a pipeline names is refused
            if listing:
                continue
            raise PermissionError(f'Node {provider} is not published to you')
        ref = pin.deployment
        entries = await account.deployments_versions(ref.org_id, ref.project_id)
        entry = next((e for e in entries if int(e.get('version', 0)) == pin.version), {})
        node = (entry.get('metadata') or {}).get('node')
        if not node:
            if listing:
                continue
            raise PermissionError(f'Node {provider} v{pin.version} has no package on the rail')
        nodes[provider] = {**node, 'version': pin.version, 'orgId': ref.org_id, 'artifactPath': entry['artifactPath']}
    return nodes
