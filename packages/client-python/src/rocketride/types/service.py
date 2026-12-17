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
Protocol capability flags for service drivers.

Each flag is a single bit in a uint32 bitmask describing what a service
driver supports. Values are returned by the engine in the ``capabilities``
field of a service definition and can be tested with bitwise AND.

Usage:
    from rocketride.types import PROTOCOL_CAPS

    services = await client.get_services()
    svc = services['services']['my_driver']
    if svc['capabilities'] & PROTOCOL_CAPS.GPU:
        print('Driver requires a GPU')
"""

from enum import Flag
from typing import Any, Dict, List, Literal, Optional, TypedDict, Union


# ============================================================================
# Service Definition Types
# ============================================================================


class SERVICE_SECTION(TypedDict):
    """JSON Schema / UI schema pair for a configuration section of a service driver."""

    schema: Dict[str, Any]  # JSON Schema describing the section's configurable properties
    ui: Dict[str, Any]  # UI schema hints for rendering in the pipeline editor


class SERVICE_INVOKE_SLOT(TypedDict, total=False):
    """Invoke slot descriptor for a service that supports control-plane invoke."""

    description: str  # Human-readable description of what this slot expects
    min: int  # Minimum number of connections required (0 = optional)
    max: int  # Maximum number of connections allowed (omitted = unlimited)


class SERVICE_INPUT_LANE(TypedDict, total=False):
    """Describes one input lane and its possible output lanes."""

    lane: str  # The input lane name
    output: List[Dict[str, str]]  # Output lanes this input can produce


class SERVICE_CREDENTIALS(TypedDict, total=False):
    """
    The credential a node runs on: its resolved ``credentials`` block.

    A node with one takes its key from a connection of that credential
    type, chosen for the node per pipeline, never from its own config.
    ``type`` is always present.
    """

    type: str  # The credential type a connection must be of (e.g. "postgres")
    label: str  # The type's display name
    # What a connection of the type must allow for this node, as the node authored it: fixed
    # scope names and {"field": ...} entries naming the config setting whose value is the target
    scopes: List[Union[str, Dict[str, Any]]]


class SERVICE_SECRET_FIELD(TypedDict):
    """One setting of a node's own config that holds a secret (a property flagged ``"secret": true``), never its value."""

    path: str  # Where the setting sits in the node's config (the property's resolved path)
    title: str  # The setting's title; its name when it has none
    required: bool  # Whether the node needs it; False for a setting inside each row of a list


class SERVICE_SUMMARY(TypedDict, total=False):
    """
    A service SUMMARY as returned per-entry by the list form of
    ``rrext_services`` (``get_services()``): the display fields a client
    needs to render the canvas / node palette. The node's icon is
    referenced by id into the response's deduplicated ``icons`` table.
    Configuration schema is NOT included — fetch the full
    SERVICE_DEFINITION via ``get_service()`` when configuring a node.
    ``credentials`` and ``secrets`` say, for the whole catalog from the
    list alone, which nodes need a credential and of which type.

    Usage:
        services = await client.get_services()
        ocr = services['services']['rocketride.ocr']
        print(ocr['title'], ocr['classType'])
    """

    title: str  # Human-readable display name
    protocol: str  # Protocol URI scheme (e.g. "rocketride.filesys://", "rocketride.agent_rocketride://")
    prefix: str  # URL prefix used for default URL mapping
    plans: Optional[List[str]]  # Account plans this driver is available for (None = all plans)
    capabilities: int  # Bitmask of PROTOCOL_CAPS flags
    classType: List[str]  # Categorisation tags (e.g. ["source"], ["agent", "tool"])
    actions: int  # Bitmask of supported UI actions (deletion, export, download)
    description: str  # Human-readable description of the driver
    lanes: Dict[str, List[str]]  # Lane mapping: input lane name -> list of output lane names
    input: List[SERVICE_INPUT_LANE]  # Structured input/output lane definitions
    invoke: Dict[str, SERVICE_INVOKE_SLOT]  # Control-plane invoke slot definitions
    sourceKind: Literal['request', 'listener', 'scan']  # How work reaches a source (sources only; none = 'scan')
    permission: Literal['read', 'write', 'destructive']  # Most the node can do with any settings (none = destructive)
    tile: Dict[str, Any]  # Tile/card rendering hint for the pipeline editor
    icon: str  # Opaque id into the response's 'icons' table (absent = no icon)
    documentation: str  # External documentation URL
    credentials: SERVICE_CREDENTIALS  # The credential the node runs on (only a node with a credentials block)
    # The settings of the node's own config that hold a secret (only a node with no credentials
    # block that has such settings)
    secrets: List[SERVICE_SECRET_FIELD]
    # The digest of the node version the server serves this caller: for a node the rail serves, its publish row's
    # digest; for a node the engine serves itself, a digest of its full definition, so an edited definition gives
    # another digest. A client that keeps definitions (the workspace catalog sync) asks again only for a node whose
    # digest changed. A server that predates it sends none
    sha256: str


class SERVICE_DEFINITION(SERVICE_SUMMARY, total=False):
    """
    A FULL service definition, returned by ``get_service()``.

    Extends the summary with the resolved configuration: ``properties``
    (every leaf with its dotted ``path``) and ``params`` (the
    param-flagged property descriptors, in schema order). TypedDict does
    not declare these keys; read them with ``definition.get('properties')``
    and ``definition.get('params')``.

    ``sha256`` on this answer is the digest of the version the answer is,
    which can be newer than the list's when a node was published between
    the two requests. It describes the answer and is not part of the
    definition: the workspace catalog sync records it and writes the
    definition without it. A server that predates it sends none.
    """


class SERVICES_RESPONSE(TypedDict, total=False):
    """
    Response from ``get_services()``: service summaries plus the
    deduplicated icon table their ``icon`` ids point into.
    """

    services: Dict[str, SERVICE_SUMMARY]
    icons: Dict[str, str]  # Icon id -> raw SVG text (sanitize before DOM use)
    version: int  # Engine services version


# ============================================================================
# Validation Types
# ============================================================================


class VALIDATION_ERROR(TypedDict, total=False):
    """A single validation error or warning from pipeline validation."""

    message: str  # Human-readable error/warning message
    id: str  # Component ID that caused the issue (if applicable)


#: Why a node's credential is not bound, or was not looked up. Not bound: ``none_chosen`` (a
#: connection of the type is open to the caller, none is chosen for the node),
#: ``no_connection_of_type`` (none of the type is open to them), ``disabled`` (the chosen one is
#: disabled or was deleted), ``chosen_unusable`` (it moved level, changed type, or names an address
#: its type no longer takes), ``no_keyring`` (the server keeps no connections), ``connection_mismatch`` (the
#: chosen connection is for another account than the node's config names; with level and connection),
#: ``lists_no_target`` (a per-call node's chosen connection lists no target of its own to choose from
#: per call; with level and connection).
#: Not looked up:
#: ``no_project_id``, ``single_component``, ``signed_out``, ``keyring_silent``, ``session_changed``,
#: ``pipeline_key_too_long``, ``node_error`` (the node's own credential settings are refused in
#: ``errors``).
CREDENTIAL_BINDING_REASON = Literal[
    'none_chosen',
    'no_connection_of_type',
    'disabled',
    'chosen_unusable',
    'no_keyring',
    'connection_mismatch',
    'lists_no_target',
    'no_project_id',
    'single_component',
    'signed_out',
    'keyring_silent',
    'session_changed',
    'pipeline_key_too_long',
    'node_error',
]


class CREDENTIAL_CONNECTION(TypedDict):
    """The connection a node is bound to."""

    id: str  # The connection's id
    name: str  # The name its owner gave it


class CREDENTIAL_BINDING(TypedDict, total=False):
    """
    Whether one node that needs a credential has one bound for the caller, as ``validate()`` found it.

    The lookup a start makes, stopped before any secret is opened. ``status``
    is ``bound`` (a connection is chosen and allows what the node asks for),
    ``insufficient`` (one is chosen but does not allow all the node needs,
    ``missing``; a connection the caller cannot view that lists no target for
    a per-call node is reported so too), ``unbound`` (none
    is usable, ``reason``) or ``unchecked`` (not looked up, ``reason``).
    """

    id: str  # The node's id
    provider: str  # The node's provider
    type: str  # The credential type it needs
    status: Literal['bound', 'unbound', 'insufficient', 'unchecked']
    level: Literal[
        'user', 'team', 'org'
    ]  # Whose connection it is: bound, insufficient, connection_mismatch, lists_no_target
    connection: CREDENTIAL_CONNECTION  # The connection: as level, except at a team the caller's list does not reach (then level alone)
    # What the node still needs, when insufficient: what its connection lacks when
    # the connection is named (connection present), otherwise everything the node needs
    missing: List[str]
    reason: CREDENTIAL_BINDING_REASON  # Why: when unbound or unchecked
    message: str  # A sentence saying why: with reason


class VALIDATION_RESULT(TypedDict, total=False):
    """
    Result of a pipeline validation via ``validate()``.

    The engine checks required fields and component references, then the
    pipeline against the services it names: providers, control entries and
    lanes. The result contains any errors and warnings found.
    """

    errors: List[VALIDATION_ERROR]  # Validation errors — a run can start despite a wiring error
    warnings: List[VALIDATION_ERROR]  # Validation warnings — pipeline may still execute
    # Each node that needs a credential, bound or not for the caller, in the pipeline's order: when
    # any node needs one. The errors say the same of each unbound node, word for word
    credentials: List[CREDENTIAL_BINDING]


# ============================================================================
# Protocol Capability Flags
# ============================================================================


class PROTOCOL_CAPS(Flag):
    """Protocol capability bitmask flags for service drivers."""

    NONE = 0

    SECURITY = 1 << 0  # Supports the file permissions interface
    FILESYSTEM = 1 << 1  # Is a filesystem interface
    SUBSTREAM = 1 << 2  # Supports the substream interface
    NETWORK = 1 << 3  # Uses a network interface
    DATANET = 1 << 4  # Uses datanet or streamnet interfaces
    SYNC = 1 << 5  # Uses delta queries to track changes
    INTERNAL = 1 << 6  # Internal — will not be returned in services.json
    CATALOG = 1 << 7  # Supports data catalog operations
    NOMONITOR = 1 << 8  # Do not monitor for excessive failures
    NOINCLUDE = 1 << 9  # Source endpoint does not use include
    INVOKE = 1 << 10  # Driver supports the invoke function
    REMOTING = 1 << 11  # Driver supports remoting execution
    GPU = 1 << 12  # Driver requires a GPU
    NOSAAS = 1 << 13  # Driver is not SaaS compatible
    FOCUS = 1 << 14  # Focus on this driver
    DEPRECATED = 1 << 15  # Driver is deprecated
    EXPERIMENTAL = 1 << 16  # Driver is experimental
    MULTITENANT = 1 << 17  # Retired: the server sets it on no node and reads it nowhere (engines share by shape)
