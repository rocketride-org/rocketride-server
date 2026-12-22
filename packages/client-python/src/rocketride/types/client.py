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
Client Type Definitions for RocketRide Client.

This module provides TypedDict classes and type aliases for type-safe client configuration,
DAP (Debug Adapter Protocol) messages, and callback signatures. These types improve code
completion, enable static type checking, and document expected data structures.

Types Defined:
    DAPMessage: Core message structure for client-server communication
    TransportCallbacks: Callback hooks for transport layer events
    ConnectionInfo: Connection configuration for server endpoints
    RocketRideClientConfig: Complete client configuration options
    EventCallback: Type alias for event handling callbacks
    ConnectCallback: Type alias for connection callbacks
    ConnectErrorCallback: Type alias for connection attempt failure callbacks
    DisconnectCallback: Type alias for disconnection callbacks
    TraceInfo: Stack trace information for debugging errors

These types are compatible with Python 3.10+ using native typing without extensions.

Usage:
    from rocketride.types import RocketRideClientConfig, EventCallback

    # Type-safe configuration
    config: RocketRideClientConfig = {
        'auth': 'your_api_key',
        'uri': 'wss://server.example.com',
        'onEvent': my_event_handler
    }

    # Type hints for callbacks
    async def handle_event(event: DAPMessage) -> None:
        print(f"Event: {event['event']}")
"""

from typing import Any, Callable, Awaitable, Literal, Optional, Union
import sys

if sys.version_info >= (3, 12):
    from typing import TypedDict
else:
    # SDK floor is 3.10: pydantic consumers (the engine's AccountInfo model)
    # refuse typing.TypedDict before 3.12; typing_extensions provides both.
    from typing_extensions import TypedDict

from typing_extensions import NotRequired


class TraceInfo(TypedDict):
    """
    Stack trace information attached to error responses.

    Attributes:
        file (str): The source file path where the error originated.
        lineno (int): The line number within that source file.
    """

    file: str
    lineno: int


class DAPMessage(TypedDict, total=False):
    """
    Core message structure for Debug Adapter Protocol (DAP) communication.

    Used for all client-server communication including requests, responses,
    and events. Supports both text and binary data transmission through
    the DAP protocol format.

    Note: Using total=False makes all fields optional by default.
    Required fields are documented in comments.
    """

    # Required fields (must be present in all messages)
    type: Literal['request', 'response', 'event']  # REQUIRED
    seq: int  # REQUIRED

    # Optional fields
    command: str  # Command name for requests (e.g., 'execute', 'terminate', 'rrext_ping')
    arguments: dict[str, Any]  # Command arguments and parameters
    body: dict[str, Any]  # Response body containing results and data
    success: bool  # Success flag for responses - true if operation succeeded
    message: str  # Error or status message
    request_seq: int  # Sequence number of the request this response corresponds to
    event: str  # Event type name for event messages
    token: str  # Task or pipeline token for operation context
    data: Union[bytes, str]  # Binary or text data payload
    trace: TraceInfo  # Stack trace information for errors


class TransportCallbacks(TypedDict, total=False):
    """
    Callback functions for transport layer events and debugging.

    These callbacks provide hooks for monitoring transport activity,
    debugging protocol messages, and handling connection lifecycle events.
    """

    onDebugMessage: Callable[[str], None]  # Called when debug messages are generated
    onDebugProtocol: Callable[[str], None]  # Called when protocol messages are sent/received for debugging
    onReceive: Callable[[DAPMessage], Awaitable[None]]  # Called when a message is received from the server
    onConnected: Callable[[Optional[str]], Awaitable[None]]  # Called when connection is established
    onDisconnected: Callable[
        [Optional[str], Optional[bool]], Awaitable[None]
    ]  # Called when connection is lost or closed


class ConnectionInfo(TypedDict):
    """
    Connection configuration for establishing server connections.

    Note: uri is required, auth is optional.
    """

    uri: str  # Server URI (WebSocket endpoint) - REQUIRED
    auth: Optional[str]  # Authentication token or API key - OPTIONAL


# =============================================================================
# CALLBACK TYPE ALIASES
# These Callable type aliases are not TypedDicts; they are simple type aliases
# used to annotate callback parameters and attributes across the SDK.
# =============================================================================

# Type aliases for callback functions
"""
Callback function for handling real-time events from the server.

Events include pipeline status updates, processing progress,
error notifications, and system alerts.
"""
EventCallback = Callable[[DAPMessage], None | Awaitable[None]]

"""Callback function for connection establishment events."""
ConnectCallback = Callable[[Optional[str]], None | Awaitable[None]]

"""Callback function for connection attempt failure (e.g. connect or reconnect failed). Sync or async."""
ConnectErrorCallback = Callable[[str], None | Awaitable[None]]

"""Callback function for disconnection events."""
DisconnectCallback = Callable[[Optional[str], Optional[bool]], None | Awaitable[None]]


class RocketRideClientConfig(TypedDict, total=False):
    """
    Configuration options for creating an RocketRideClient instance.

    Provides connection settings, authentication, and event handling
    configuration for establishing and managing server connections.

    All fields are optional.
    """

    # Connection
    auth: str  # API authentication key or token
    uri: str  # Server URI (will be converted to WebSocket URI automatically)

    # Environment variables for the client's own connection (ROCKETRIDE_URI,
    # ROCKETRIDE_APIKEY); nothing from it is sent to a run.
    # If not provided, uses os.environ and loads values from `.env`.
    env: dict[str, str]

    # Callbacks
    on_event: EventCallback  # Callback for handling real-time events from server
    on_connected: ConnectCallback  # Callback for connection establishment
    on_connect_error: ConnectErrorCallback  # Callback for connection attempt failure (persist mode)
    on_disconnected: DisconnectCallback  # Callback for disconnection events

    # Debug / logging
    on_protocol_message: Callable[[str], None]  # Optional function to output protocol messages
    on_debug_message: Callable[[str], None]  # Optional function to output debug messages
    module: str  # Client module name for debugging and identification

    # Connection behavior
    persist: bool  # Enable automatic reconnection with exponential backoff (default: False)
    request_timeout: float  # Default timeout in ms for individual requests (default: None/no timeout)
    max_retry_time: float  # Max total time in ms to keep retrying connections (default: None/forever)


# =============================================================================
# CONNECT RESULT — returned by connect() after successful authentication
# =============================================================================


class TeamInfo(TypedDict):
    """
    Information about a single team within an organisation.

    Attributes:
        id (str): Unique identifier for the team.
        name (str): Human-readable display name.
        permissions (list[str]): Permission strings granted to this team.
        audience (str): The team's audience as the server composes it
            (``=team/<tid>``): what a deploy verb's ``teamId`` takes for this
            team. Pass it unchanged; never build or parse one.
    """

    id: str
    name: str
    permissions: list[str]
    audience: NotRequired[str]


class OrgInfo(TypedDict):
    """
    Information about a single organisation the authenticated user belongs to.

    Attributes:
        id (str): Unique identifier for the organisation.
        name (str): Human-readable display name.
        developerId (str | None): Public developer slug — the organisation's app
            publisher identity ('<developerId>.<appName>'). None/absent until the
            organisation registers as a marketplace developer (always absent on OSS).
        permissions (list[str]): Permission strings granted at the org level.
        teams (list[TeamInfo]): Teams within this organisation that the user is a member of.
        audience (str): The org rung's audience as the server composes it
            (``=org/<oid>``): the target to pass back unchanged to publish to
            the organisation (org admins only). Never parse it.
    """

    id: str
    name: str
    developerId: NotRequired[str | None]
    permissions: list[str]
    teams: list[TeamInfo]
    audience: NotRequired[str]


class ConnectionUse(TypedDict):
    """
    One node of a version's pipelines that takes a connection, as the server recorded it when the version was created.

    The author never declares it and a client never sets it. A version created
    before the record existed carries no ``uses`` at all: read a missing
    ``uses`` as "not recorded", never as "uses nothing".

    Attributes:
        node (str): The node's id in its pipeline.
        title (str): The node's title: the component's name, else its service's title.
        provider (str): The node's provider, ``<namespace>.<name>``.
        type (str): The connection type the node declares.
        label (str): The type's label for people.
        name (str | None): The connection name the node gives; None when it gives none.
        settings (dict[str, Any]): Each setting the connection may narrow that
            the node stores, with its stored value.
        platformNode (bool): True for a node the platform ships (its provider
            is in the ``rocketride`` namespace).
        pipe (str): On an app version: the path of the pipeline file in the app's bundle.
    """

    node: str
    title: str
    provider: str
    type: str
    label: str
    name: Optional[str]
    settings: dict[str, Any]
    platformNode: bool
    pipe: NotRequired[str]


#: Why an audience lacks a connection a version uses: the code a start refuses the node with.
#: ``no_connection_name`` (the node names no connection), ``name_not_found`` (no connection of the node's type has
#: that name at the audience's levels), ``connection_disabled`` (the connection the name finds there is disabled),
#: ``sign_in_needed`` (it needs signing in again), ``admin_consent_needed`` (the connection is there, but the node is
#: not a platform node: a run with no person is refused until the connection's owner has allowed that node for this
#: agent).
UnavailableReason = Literal[
    'no_connection_name', 'name_not_found', 'connection_disabled', 'sign_in_needed', 'admin_consent_needed'
]


class UnavailableUse(ConnectionUse):
    """
    One use of a version that no connection at an audience's levels provides, or that a run with no person can make
    only once its connection's owner allowed it, and why.

    Attributes:
        reason (UnavailableReason): Why the audience's people lack it.
    """

    reason: UnavailableReason


class PublicationUses(TypedDict, total=False):
    """
    What a publish to an audience answers of the connections; ``deploy.uses()`` answers it before the publish.

    Attributes:
        uses (list[ConnectionUse]): What the version uses; absent for a version that records nothing.
        unavailable (list[UnavailableUse]): The entries of ``uses`` whose connection no level of the audience
            provides (a team: the team and the workspace; the workspace or the store: the workspace; a personal
            space: the publisher's own levels). Absent when the version records nothing or the server could not
            check.
    """

    uses: list[ConnectionUse]
    unavailable: list[UnavailableUse]


class AppManifestEntry(TypedDict, total=False):
    """
    A single app entry in the server-provided manifest.

    Same shape as the build-time apps.json entries, extended with
    optional pricing and visibility metadata for SaaS deployments.
    When returned as a desktop app in ConnectResult.apps, also includes
    subscription status fields.

    Every key the server puts on an entry is declared here: the engine's
    ``AccountInfo.apps`` validates its entries against this type, and a key
    it does not declare is dropped from the sign-in payload and from every
    pushed account update.

    Attributes:
        id (str): Unique app identifier (e.g. "rocketride.pipeBuilder").
        moduleId (str): Module Federation remote name.
        name (str): Human-readable app name.
        publisher (str): The publisher's developer id, derived by the
            server from the id's namespace (``acme`` for ``acme.reports``);
            never authored.
        publisherName (str): The publishing organization's display name, how
            a person is shown who published it. Absent when the organization
            has no name on record or the server could not read it: show
            ``publisher`` then.
        description (str): Short description.
        icon (str): URL path to the app's icon.
        readme (str): URL of the version's readme (``/apps/<id>/v<N>/...``,
            ``/pipelines/<id>/v<N>/...`` for an agent). Absent when the
            manifest declares none.
        categories (list[str]): Category tags for filtering.
        shells (list[str] | None): The shell editions the app serves
            (``'saas'``, ``'oss'``, ``'vscode'``). None or absent: every
            shell.
        mode (str): The app's monetization model: ``'free'``,
            ``'paywall'`` or ``'subscription'`` (absent = free). Distinct
            from ``appStatus``, which is this account's relationship to it.
        requiredPermissions (list[str]): The platform permissions a caller
            must hold, all of them, to be served the app (SaaS enforces
            them; empty = none).
        rung (str): The rung whose publication answers the caller:
            ``'personal'``, ``'team'``, ``'org'`` or ``'public'``.
        configuration (dict): Settings contribution in the VSCode
            ``contributes.configuration`` shape ({title, properties}). Preserved
            through ConnectResult so permission-gated desktop apps (which never
            appear in the public probe) still deliver their settings schema.
        entry (str): URL to the app's MF remote entry file — present ONLY
            for dev-overlay entries (a localhost dev server is not
            constructible from a number). Published versions carry
            ``registryVersion`` and clients construct
            ``/apps/<appId>/v<N>/remoteEntry.js``.
        registryVersion (int): Registry version number the entry resolves
            to (the scope-walk winner).
        version (str): Semver version string.
        ownerType (str): Visibility scope — "public", "org", "team", or "user".
        authenticated (bool): Whether the app UI requires auth to render.
        public (bool): Whether the app is visible to unauthenticated users.
        stripeProductId (str): Stripe product ID (SaaS paid apps only).
        stripePrices (list): Available pricing tiers (SaaS paid apps only).
        appStatus (str): App lifecycle status (auth|free|unsubscribed|subscribed|trialing|past_due|canceled).
        onDesktop (bool): Whether this app is on the user's desktop.
        seats (int): Total seats on the subscription.
        seatsUsed (int): Seats currently occupied in this org.
        features (list[str]): Feature flags enabled by the subscribed plan.
        kind (str): ``'pipe'`` on an agent entry: a published pipeline in
            the catalog or on the desktop. Absent on an app.
        pipe (str): An agent entry's address ``developerId.pipeId``; ``id``
            carries the same name. Absent on an app.
        hostAppId (str): The app an agent entry opens, bound to it with
            ``?pipe=<address>``; ``moduleId`` is that app's module. Absent
            on an app.
        tagline (str): An agent entry's one-line pitch from its store
            block. Absent on an app.
        tags (list[str]): An agent entry's search tags from its store
            block. Absent on an app.
        links (dict[str, str]): An agent entry's links from its store
            block, label to URL. Absent on an app.
        defaultSource (str): The source an agent entry's address names
            when it names none. Absent on an app.
        teamId (str): The answering team's id on a team-rung entry (the
            Desktop says 'In <team>'); may be ''. Absent otherwise.
        uses (list[ConnectionUse]): What the entry's version uses: one
            entry per node of its pipelines that takes a connection (an
            app's carry ``pipe``). Absent for a version that records
            nothing: read that as "not recorded", never as "uses nothing".
    """

    id: str
    moduleId: str
    name: str
    publisher: str
    publisherName: str
    description: str
    icon: str
    readme: str
    categories: list[str]
    shells: Optional[list[str]]
    mode: str
    requiredPermissions: list[str]
    rung: str
    configuration: dict[str, Any]
    entry: str
    registryVersion: int
    version: str
    ownerType: str
    authenticated: bool
    public: bool
    stripeProductId: str
    stripePrices: list[dict]
    appStatus: str
    onDesktop: bool
    seats: int
    seatsUsed: int
    features: list[str]
    kind: str
    pipe: str
    hostAppId: str
    tagline: str
    tags: list[str]
    links: dict[str, str]
    defaultSource: str
    teamId: str
    uses: list[ConnectionUse]


class DesktopGroupApp(TypedDict):
    """
    One app in a Desktop group.

    Attributes:
        id (str): The app's id.
        by (list[str]): Who put it there: ``'me'``, ``'team:<id>'`` or ``'org'``; an app can carry several.
    """

    id: str
    by: list[str]


class DesktopGroup(TypedDict):
    """
    One Desktop group. The first group of a layout has id ``'mine'``.

    Attributes:
        id (str): The group's id: 1 to 40 letters, digits, dashes or underscores.
        name (str): The group's name, 1 to 40 characters.
        collapsed (bool): Whether the group is drawn collapsed.
        apps (list[DesktopGroupApp]): The group's apps, in order; an app sits in one group only.
    """

    id: str
    name: str
    collapsed: bool
    apps: list[DesktopGroupApp]


class DesktopLayout(TypedDict):
    """
    The person's Desktop groups in the active organization.

    Pass ``rev`` back to ``client.account.set_desktop()``.

    Attributes:
        version (int): The document version, always 1.
        rev (int): The stored revision; a save names the one it was built from.
        groups (list[DesktopGroup]): The groups, ``'mine'`` first.
        push (bool): Set when team and workspace apps arrive by push; a Remove on their tiles then sticks.
    """

    version: Literal[1]
    rev: int
    groups: list[DesktopGroup]
    push: NotRequired[bool]


class DesktopLayoutUpdate(TypedDict):
    """
    The Desktop groups ``client.account.set_desktop()`` stores.

    A ``DesktopLayout`` from sign-in is one too: its ``rev`` and ``push`` are ignored.

    Attributes:
        version (int): The document version, always 1.
        groups (list[DesktopGroup]): The groups, ``'mine'`` first.
    """

    version: Literal[1]
    groups: list[DesktopGroup]


class ConnectResult(TypedDict, total=False):
    """
    Full identity payload returned by the server after a successful authentication handshake.

    All fields are optional (total=False) because older server versions may omit some.

    Attributes:
        userToken (str): A durable ``rr_`` prefixed token the SDK persists for reconnection.
        userId (str): Unique identifier of the authenticated user.
        displayName (str): Full display name (e.g. "Jane Smith").
        givenName (str): First / given name.
        familyName (str): Last / family name.
        preferredUsername (str): Preferred short username or handle.
        email (str): Primary email address.
        emailVerified (bool): True when the email address has been verified.
        phoneNumber (str): Primary phone number in E.164 format.
        phoneNumberVerified (bool): True when the phone number has been verified.
        locale (str): BCP-47 locale tag (e.g. "en-US").
        devTeam (str): The user's HOME team (the first of ``teamOrder``) — runs of pipelines you send bill to it and use its environment layer.
        teamOrder (list[str]): The user's team order in the active org: ``@team`` resolution walks it first to last.
        organization (OrgInfo | None): The organisation the user belongs to, or None.
        apps (list[AppManifestEntry]): Apps on the user's desktop — full manifest entries with subscription status.
        serverVersion (str): Version string of the server that handled the handshake; newer servers only.
        waitlisted (bool): True when authenticated but not yet granted full app access.
        endpoints (list[str] | None): The API key's task-address scope — patterns
            (``developerId.pipelineId.source`` or ``developerId.pipelineId.*``) the key may send
            to; None for an unscoped key. Enforced server-side where a task address is resolved.
        serverFeatures (list[str]): What this server does beyond the wire protocol's base, by name;
            absent from a server that names none. ``'process'``: a whole small request runs in one
            frame, and a request's SSE events reach the connection that opened it with no subscription.
    """

    userToken: str
    userId: str
    displayName: str
    givenName: str
    familyName: str
    preferredUsername: str
    email: str
    emailVerified: bool
    phoneNumber: str
    phoneNumberVerified: bool
    locale: str
    devTeam: str
    teamOrder: list[str]
    organization: OrgInfo
    capabilities: list[str]
    serverVersion: str
    sysPermissions: list[str]
    credits: dict
    # The org's platform plan: {'appId': the app that sells the plans, 'status': the subscription's
    # status or '' when the org has no plan, 'plan': the plan's name or None}. Absent from a server
    # that sells no plans (open source): nothing is gated on a plan there.
    platformPlan: dict
    # The person's Desktop groups in the active org. Absent from a server that does not store groups (open source).
    desktopLayout: DesktopLayout
    apps: list[AppManifestEntry]
    waitlisted: bool
    endpoints: list[str] | None
    serverFeatures: list[str]


class ServerInfoResult(TypedDict, total=False):
    """
    Server metadata returned by the pre-auth info probe.

    Obtained via :meth:`RocketRideClient.get_server_info` which sends an
    ``rrext_public_probe`` command on a public connection. The server
    responds without requiring credentials.

    Attributes:
        version (str): Server engine version string.
        capabilities (list[str]): Capability tags — ``['oss']`` for open-source,
            ``['saas']`` for cloud.
        platform (str): Server platform (e.g. ``'linux'``, ``'win32'``, ``'darwin'``).
        apps (list[AppManifestEntry]): Public apps visible without authentication.
        stripePublishableKey (str): Stripe publishable key (``pk_*``) configured
            on this server, so clients initialise Stripe Elements with the key
            matching the server's Stripe account (test vs live) instead of a
            build-time value. Absent on servers without billing (OSS).
        posthogPublishableKey (str): PostHog project token (``phc_*``)
            configured on this server, so the shell initialises product
            telemetry with the key matching this environment instead of a
            build-time value. Absent on servers without telemetry (OSS) —
            telemetry is then structurally off.
        posthogHost (str): The analytics ingestion address telemetry requests
            go to. Present exactly when ``posthogPublishableKey`` is: the
            server serves neither unless the operator configured both, so a
            self-hosted engine never sends its users' events to a host it did
            not choose.
        endpoints (ServerEndpoints): The server's public addresses, RESOLVED
            to absolute URLs by :meth:`RocketRideClient.get_server_info` —
            the server's ``'origin'`` sentinel ("the address you probed me
            at") is substituted client-side, and the block is manufactured
            when probing a pre-endpoints server. Consumers always receive
            both keys and never branch on presence.
        build (ServerBuild): The engine's build, whole, as the server reports
            it. The probe's ``version`` on the wire is this object -- the
            engine's ``getVersion()`` returns the version string, the build's
            hash and its stamp -- and ``version`` above is its ``version``
            member, the string this type has always declared. Absent when the
            server sends a plain version string instead of the object, which
            is what an older server does.
    """

    version: str
    capabilities: list[str]
    platform: str
    apps: list[AppManifestEntry]
    stripePublishableKey: str
    posthogPublishableKey: str
    posthogHost: str
    endpoints: 'ServerEndpoints'
    build: 'ServerBuild'


class ServerBuild(TypedDict):
    """
    The engine's build, as the pre-auth probe reports it.

    The wire sends this object as the probe's ``version``;
    :meth:`RocketRideClient.get_server_info` takes its ``version`` member out
    as the result's ``version`` string, which every released client declares,
    and keeps this whole for callers who want the rest.

    Attributes:
        version (str): The engine's version, the same string as
            :attr:`ServerInfoResult.version`.
        hash (str): The build's hash.
        stamp (str): The build's stamp.
    """

    version: str
    hash: str
    stamp: str


class ServerEndpoints(TypedDict):
    """
    The server's public addresses from the pre-auth probe, resolved.

    Attributes:
        api (str): Absolute URL clients connect the DAP WebSocket to.
        ui (str): Absolute URL of the environment's web UI (browser links,
            OAuth returns). Differs from ``api`` only on split deployments
            (e.g. a CDN-served UI with a direct API host).
    """

    api: str
    ui: str
