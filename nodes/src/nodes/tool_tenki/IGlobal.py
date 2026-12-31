# =============================================================================
# RocketRide Engine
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

"""Luxor Sandbox tool node: config, and one request's hold on the caller's session, with its recovery.

The session is the caller's working area: its id is kept in the caller's node
state, and each request reconnects to it (resuming it when Luxor paused it),
creates it when it is gone, and holds it for that request only (``CallerSession``).
Luxor's max_duration and pause retention end a session its caller stopped using.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from typing import Iterator

from rocketlib import IGlobalBase, debug, warning
from rocketlib.doors import STATE_LOCK_LEASE

from depends import depends

# luxor_ai is imported at module scope, so the requirements are installed before
# that happens. This module is only imported on the run path (config mode runs
# the framework's own validator), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from luxor_ai import (
    Client,
    CommandTimeoutError,
    FileNotFoundError as TenkiFileNotFoundError,
    InvalidStateError,
    PauseFailedError,
    PermissionDeniedError,
    QuotaExceededError,
    ResumeWaitTimeoutError,
    Sandbox,
    SandboxError,
    SessionNotFoundError,
    SessionTerminatedError,
    TemplateRuntimeFailedError,
    WaitReadyFailedError,
)

from .sdk_shims import bound_file_calls, calls_until, control_plane_rpc, reset_data_plane, stop_keeping_output

# The deadline of every control-plane and file call; git clones share it, so it never drops below the exec timeout.
_MIN_RPC_TIMEOUT_SECS = 60
# Seconds of a path lock's lease its file calls leave unused: the lease runs on the server from the grant, which this
# side can only bound by when it asked for the lock, and a call's answer takes time to come back.
_LEASE_MARGIN_SECS = 5.0
_READY_WAIT_SECS = 180  # the SDK's own readiness budget
_PAUSE_WAIT_SECS = 180  # the SDK's own budget for a pause in flight to land
# Measured 2026-10-05 and 2026-10-09: after a pause Luxor refuses a resume for up to about 48 s ("paused source is still
# being torn down", "snapshot not yet durable"), so a refused resume is asked again while the session still waits.
_RESUME_RETRY_SECS = 120
_RESUME_RETRY_PAUSE_SECS = 5
_WARM_UP_TIMEOUT_SECS = 10
_WARM_UP_WAIT_SECS = 40
# The home directory depends on the session's base image. The file API accepts only paths under the session's own home.
LEGACY_HOME = '/home/tenki'  # base image v1
SANDBOX_HOME = '/home/sandbox'  # base image v2, the default for newer workspaces
# USER_SHUTDOWN is not in Luxor's documented lifecycle, but it is in the protocol.
_GONE_STATES = frozenset({'TERMINATING', 'TERMINATED', 'USER_SHUTDOWN'})
TOOL_GROUPS = frozenset({'execution', 'filesystem', 'git'})
# The longest node state keeps a value: the saved session id lives no longer, whatever the session's own lifetime.
_STATE_MAX_TTL_SECS = 7 * 24 * 3600

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'tenki'

# Luxor's API: a connection's API URL when it names none; what Tenki's API host is read as, and named in warnings.
_DEFAULT_BASE_URL = 'https://api.luxor.ai'
# Tenki's API host, which Luxor serves as api.luxor.ai until it stops answering on 2027-01-01.
_TENKI_API_HOST = 'api.tenki.cloud'


def _host_of(base_url: str) -> str:
    """base_url's host in lower case, or '' when it is not a URL (building the SDK's client reports that)."""
    url = base_url
    if '://' not in url:
        url = f'https://{url}'
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:  # a stray [ or ], or a bracketed host that is not an IP address
        return ''
    return parts.hostname or ''  # hostname is already lower case


def _effective_base_url(base_url: str) -> str:
    """The URL the node connects to: Tenki's API host is read as Luxor's, the same service, which outlives it."""
    if _host_of(base_url) == _TENKI_API_HOST:
        return _DEFAULT_BASE_URL
    return base_url


def _retired_names(apikey: str, base_url: str) -> list[str]:
    """A warning for each Tenki-era name the connection holds: Luxor retires tk_ keys and tenki.cloud hosts in 2027."""
    # TODO(#3411): once 2027-01-01 has passed, drop the tk_ handling and the dated warnings. Keep
    # _effective_base_url's swap: connections saved with api.tenki.cloud need it most once that host stops answering.
    retired = []
    if apikey.startswith('tk_'):
        retired.append(
            "the Luxor Sandbox connection's API key is a Tenki key (tk_), which stops working on 2027-01-01: create "
            'a Luxor key (lx_) in the Luxor dashboard and put it in the connection instead'
        )
    host = _host_of(base_url)
    effective = _effective_base_url(base_url)
    if effective != base_url:
        retired.append(
            f"the Luxor Sandbox connection's API URL points at {host}, which stops working on 2027-01-01, so the "
            f"node connects to {effective}, the same service, instead: set the connection's API URL to {effective} "
            'to drop this warning'
        )
    elif host == 'tenki.cloud' or host.endswith('.tenki.cloud'):
        retired.append(
            f"the Luxor Sandbox connection's API URL points at {host}, which stops working on 2027-01-01: set it to "
            f'{_DEFAULT_BASE_URL}'
        )
    return retired


def _gateway_problem(gateway_url: str) -> str | None:
    """
    Why the connection's sandbox gateway is not a gateway address, or None when it is one or is left blank.

    A local shape check only, nothing is dialled: luxor-ai reaches its gateway over a websocket, so the value must
    be a ws:// or wss:// URL with a host. The value is never repeated in the sentence, since a URL can carry a
    credential in its user part.

    Args:
        gateway_url: The connection's stripped sandbox gateway URL; blank means derived from its API URL.

    Returns:
        A sentence naming the field and what it needs, or None.
    """
    if not gateway_url:
        return None
    try:
        parts = urllib.parse.urlsplit(gateway_url)
        _ = parts.port  # raises ValueError for a port that is not a number in range
        well_formed = parts.scheme.lower() in ('ws', 'wss') and bool(parts.hostname)
    except ValueError:  # a stray [ or ], or a bad port
        well_formed = False
    if well_formed:
        return None
    return (
        "the Luxor Sandbox connection's sandbox gateway URL is not a sandbox gateway address: it needs a wss:// (or "
        'ws://) URL with a host, such as wss://sandbox-gateway.luxor.ai; leave it blank to derive it from the '
        "connection's API URL"
    )


def _gateway_url(base_url: str) -> str:
    """
    The sandbox gateway luxor-ai derives from the API URL when none is given, derived here so it never reads one.

    luxor-ai 1.5.2's resolve_gateway_url (tenki_sandbox/_transport.py:61-82) takes an explicit gateway, else
    LUXORAI_SANDBOX_GATEWAY_URL / TENKI_SANDBOX_GATEWAY_URL from the environment, else this: the API host with
    its "api." or "app." label replaced by "sandbox-gateway." (or that label prefixed), the port kept, over wss
    (ws for an http API). Passing it makes the environment step unreachable; the address is the same one the SDK
    reaches when no variable is set.

    Args:
        base_url: The connection's effective API URL (scheme optional, as the SDK reads it).

    Returns:
        The gateway URL, such as ``wss://sandbox-gateway.luxor.ai`` for ``https://api.luxor.ai``.

    Raises:
        Exception: base_url is not a URL (the SDK would refuse it too, in its own words).
    """
    text = base_url.strip()
    try:
        parsed = urllib.parse.urlparse(text if '://' in text else f'https://{text}')
        host = parsed.hostname or parsed.netloc or parsed.path
        port = parsed.port
    except ValueError:
        raise Exception("tool_tenki: the Luxor Sandbox connection's API URL is not a valid URL: check it") from None
    if parsed.hostname is None:
        host = host.split('/', 1)[0]
        if ':' in host:
            maybe_host, maybe_port = host.rsplit(':', 1)
            if maybe_port.isdigit():
                host, port = maybe_host, int(maybe_port)
    for label in ('api.', 'app.'):
        if host.startswith(label):
            host = host.removeprefix(label)
            break
    host = f'sandbox-gateway.{host}' + (f':{port}' if port is not None else '')
    return f'{"ws" if parsed.scheme == "http" else "wss"}://{host}'


class SessionUnavailableError(SandboxError):
    """No usable session could be had; a SandboxError, so every tool returns it to the agent as an error result."""


class SessionEndedError(SandboxError):
    """The session ended, and the call is one a fresh, empty session could not serve."""

    def __init__(self) -> None:
        super().__init__(
            'the sandbox session has ended, so its files are gone; the next command or file write '
            'starts a fresh, empty sandbox'
        )


class CommandNotStartedError(SandboxError):
    """The sandbox never confirmed a command's start, so it was cancelled (not the command timing out)."""


class FileLockExpiredError(SandboxError):
    """A file call was not sent: the lock on its file had too little of its lease left for the call to end inside it."""

    def __init__(self, path: str, call: str) -> None:
        """Say which file and which call, and that nothing of the call reached the sandbox."""
        # Step 1: the agent's message: what was not sent, why, and what to do before trying again
        super().__init__(
            f'the change to {path} was stopped before its {call} call was sent: the calls before it held the lock '
            'on the file for most of the time the lock lasts, and a call that ran past it could overwrite a change '
            'another request made meanwhile. Nothing more was sent. Check the file with read_file, then try again.'
        )


# Measured on a paused session: "failed to read vsock CONNECT response ... failed to connect to vsock at
# .../rootfs.img.vsock: connect: no such file or directory", which the SDK classes as a missing file.
_VM_LINK_DOWN = re.compile(r'failed to (?:connect to|read) vsock')


def about_the_vm_link(error: Exception) -> bool:
    """Whether a "no such file" error is about Luxor's socket to the VM rather than a path inside it."""
    return isinstance(error, TenkiFileNotFoundError) and _VM_LINK_DOWN.search(str(error)) is not None


def _may_be_paused(error: Exception) -> bool:
    """Whether a failure says too little to rule out a paused or ended session, so the session's state is read."""
    # The SDK maps every unattributed NOT_FOUND and FAILED_PRECONDITION to the first two classes, and a pause has been
    # measured to arrive as an unclassified error, as a vsock "missing file" and as a start that never came.
    return (
        isinstance(error, (SessionNotFoundError, SessionTerminatedError, InvalidStateError, CommandNotStartedError))
        or type(error) is SandboxError
        or about_the_vm_link(error)
        or (isinstance(error, (RuntimeError, TimeoutError)) and not isinstance(error, SandboxError))
    )


def _numbered_names(raw, field: str) -> list[tuple[int, str]]:
    """The distinct, non-empty entries of a list setting, each with its place in the list as configured.

    The place counts every entry, the blank and the repeated ones too, so an error that names "entry 4"
    points at the fourth line the operator wrote.
    """
    # Any other shape is refused: an allowlist misread as empty would leave the sandbox's network open.
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError(f'tenki.{field} must be a list of names, not a {type(raw).__name__}')
    numbered, seen = [], set()
    for position, entry in enumerate(raw, 1):
        if not isinstance(entry, str):
            raise ValueError(f'tenki.{field}: entry {position} is a {type(entry).__name__}, not text')
        name = entry.strip()
        if name and name not in seen:
            seen.add(name)
            numbered.append((position, name))
    return numbered


def _names(raw, field: str) -> list[str]:
    """The distinct, non-empty entries of a list setting (the schema types it as an array of strings)."""
    return [name for _, name in _numbered_names(raw, field)]


# Luxor's rule (measured 2026-10-09): RFC 1123 hostname labels, optionally after one leading "*.".
_DOMAIN = re.compile(r'^(\*\.)?[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$')
_MAX_DOMAINS = 256
_MAX_DOMAIN_CHARS = 253


# An address whose last part is hexadecimal (0x7f000001, 127.0.0.0x1). inet_aton reads some of these differently by
# platform (macOS takes 0x100000000 and an empty 0x before the last part, glibc refuses both), so their shape decides,
# on every platform, as the setting's pattern does.
_HEX_ADDRESS = re.compile(r'(([0-9]+|0x[0-9a-f]*)\.){0,3}0x[0-9a-f]+')


def _is_ip_address(host: str) -> bool:
    """Whether host is an IPv4 address in any form inet_aton reads (0x7f000001, 127.1), or ends in an all-digit label."""
    if host.rsplit('.', 1)[-1].isdigit() or _HEX_ADDRESS.fullmatch(host.lower()):
        return True
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    return True


def _allowed_domains(raw) -> list[str]:
    """The outbound allowlist, lowercase and without a trailing dot as Luxor stores it; any refused entry raises."""
    domains, refused, positions, addresses, address_positions = [], [], [], [], []
    for position, name in _numbered_names(raw, 'allow_domains'):
        domain = name.lower().rstrip('.')
        # ASCII is checked before lowercasing could make it so (the Kelvin sign lowercases to "k").
        if not name.isascii() or len(domain) > _MAX_DOMAIN_CHARS or not _DOMAIN.match(domain):
            # An entry with an "@" may be a URL that carries credentials: say where it is, not what it says.
            refused.append(f'entry {position} (not shown: it may hold a credential)' if '@' in name else name)
            positions.append(str(position))
        elif _is_ip_address(domain.removeprefix('*.')):  # the wildcard label hides an address from inet_aton
            addresses.append(domain)  # passes the label rule and the API takes it, but never matches any traffic
            address_positions.append(str(position))
        elif domain not in domains:
            domains.append(domain)
    # One error names every kind of refusal, every rule before any entry: the engine cuts a startup error at its
    # first asterisk, and entries of both kinds may hold one.
    rules, lists = [], []
    if refused:
        one = len(positions) == 1
        rules.append(
            f'tenki.allow_domains has {"an entry" if one else "entries"} Luxor refuses '
            f'({"entry" if one else "entries"} {", ".join(positions)}). Use bare hostnames such as pypi.org, '
            'optionally starting with one wildcard label (an asterisk and a dot), with no scheme, path or port.'
        )
        lists.append(f'Refused: {", ".join(refused)}')
    if addresses:
        if len(addresses) > 1:
            noun, entry, label = 'IP addresses', 'entries', 'IP addresses'
        else:
            noun, entry, label = 'an IP address', 'entry', 'IP address'
        if refused:
            opening = 'It also lists'
        else:
            opening, label = 'tenki.allow_domains lists', 'Refused'
        rules.append(
            f"{opening} {noun} ({entry} {', '.join(address_positions)}), which the sandbox's egress filter never "
            'matches: it matches hostnames only, so list the hostname instead.'
        )
        lists.append(f'{label}: {", ".join(addresses)}')
    if rules:
        raise ValueError(f'{" ".join(rules)} {"; ".join(lists)}')
    if len(domains) > _MAX_DOMAINS:
        raise ValueError(f'tenki.allow_domains lists {len(domains)} hosts, and Luxor accepts up to {_MAX_DOMAINS}')
    return domains


def _secret_settings(cfg) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The secret policies to attach and the outbound allowlist; policies without an allowlist raise."""
    policies = tuple(_names(cfg.get('secret_policies'), 'secret_policies'))
    domains = tuple(_allowed_domains(cfg.get('allow_domains')))
    if policies and not domains:
        raise ValueError(
            'tenki.secret_policies is set but tenki.allow_domains is empty. With no allowlist a sandbox can '
            'reach any host on any port, and one that can use a secret must not: list the hosts it needs in '
            'tenki.allow_domains (github.com, for example).'
        )
    return policies, domains


# The name Luxor reads after "secrets://" (luxor-ai 1.5.2); any other name would never be substituted.
_SECRET_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,127}')
# How GitHub, GitLab and Slack tokens begin: no secret's name does.
_TOKEN_PREFIXES = ('ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'glpat-', 'xoxb-', 'xoxp-')
# How Luxor, Tenki, Anthropic, OpenAI and AWS keys begin, but names can too (lx_github_basic), so length and a digit
# decide.
_SHARED_PREFIXES = ('lx_', 'tk_', 'sk-', 'AKIA')


def _looks_like_a_credential(value: str) -> bool:
    """Whether ``value`` reads as an issued token rather than a secret's name."""
    if value.startswith(_TOKEN_PREFIXES):
        return True
    return value.startswith(_SHARED_PREFIXES) and len(value) >= 20 and any(c.isdigit() for c in value)


# The characters git leaves as they are when it normalizes a URL's path, so the node and git read one prefix.
_PREFIX_PATH = re.compile(r'/[A-Za-z0-9._~/-]*')
_DEFAULT_GIT_AUTH_URL = 'https://github.com/'


def _git_auth_url(raw: str) -> str:
    """The private-repository prefix as git matches it: lowercase https scheme and host, ending in a slash."""
    # The slash keeps https://github.com/acme from also covering https://github.com/acme-evil.
    parsed = urllib.parse.urlsplit(raw)
    try:
        port = parsed.port
    except ValueError:
        port = -1
    host = parsed.hostname or ''
    path = parsed.path or '/'
    segments = path.split('/')
    if (
        not raw.isascii()
        or any(character.isspace() for character in raw)
        or parsed.scheme.lower() != 'https'
        or '@' in parsed.netloc
        or port is not None
        or '?' in raw
        or '#' in raw
        or not host
        or host.startswith('*')
        or not _DOMAIN.match(host)
        or not _PREFIX_PATH.fullmatch(path)
        or '.' in segments
        or '..' in segments
    ):
        raise ValueError(
            'tenki.git_auth_url must be an https URL with a host and, optionally, a path, such as '
            'https://github.com/acme/, with no credentials, port, query or fragment (the value is not shown: '
            'it may hold a credential)'
        )
    if _is_ip_address(host):
        raise ValueError(
            f"tenki.git_auth_url is on {host}, an IP address, which tenki.allow_domains cannot list: the sandbox's "
            "egress filter matches hostnames only, so use the git server's hostname"
        )
    return f'https://{host}{path if path.endswith("/") else path + "/"}'


def _git_auth_settings(cfg, policies: tuple[str, ...], domains: tuple[str, ...]) -> tuple[str, str]:
    """The URL prefix git_clone authenticates under and the Luxor secret it names, or ('', '') when off."""
    secret = cfg.get('git_auth_secret')
    if secret is None or (isinstance(secret, str) and not secret.strip()):
        return '', ''
    if isinstance(secret, str) and _looks_like_a_credential(secret.strip()):
        raise ValueError(
            'tenki.git_auth_secret looks like a credential value (it begins the way issued tokens do), not the name '
            'of a Luxor secret. The node never holds a secret value: create the secret in Luxor '
            'and put its name here. If this is the name of a secret, rename the secret.'
        )
    if not isinstance(secret, str) or not _SECRET_NAME.fullmatch(secret.strip()):
        raise ValueError(
            'tenki.git_auth_secret must be the name of a Luxor secret, as a placeholder names it: a letter or '
            'underscore, then up to 127 letters, digits, underscores and hyphens'
        )
    raw = cfg.get('git_auth_url')
    if raw is not None and not isinstance(raw, str):
        raise ValueError('tenki.git_auth_url must be a URL such as https://github.com/acme/')
    prefix = _git_auth_url((raw or '').strip() or _DEFAULT_GIT_AUTH_URL)
    if not policies:
        raise ValueError(
            'tenki.git_auth_secret is set but tenki.secret_policies is empty. Luxor adds the secret only to '
            'requests an attached policy allows: name the policy that covers the repositories under '
            f'{prefix} in tenki.secret_policies.'
        )
    host = urllib.parse.urlsplit(prefix).hostname
    # Luxor documents that a wildcard entry matches exactly one label: *.example.com covers api.example.com only.
    if not any(
        domain == host or (domain.startswith('*.') and host.partition('.')[2] == domain[2:]) for domain in domains
    ):
        raise ValueError(
            f'tenki.git_auth_url is on {host}, which tenki.allow_domains does not list, so the sandbox could '
            f'not reach it: add {host} to tenki.allow_domains.'
        )
    return prefix, secret.strip()


def _outlives_the_session(exec_timeout_secs: int, max_duration_minutes: int) -> str | None:
    """The warning for a command allowed to run as long as the session lives, or None."""
    if exec_timeout_secs < max_duration_minutes * 60:
        return None
    return (
        f'tool_tenki: exec_timeout_secs ({exec_timeout_secs}s) is not shorter than max_duration_minutes '
        f'({max_duration_minutes} min). Luxor pauses the session at max_duration and the pause cuts a running '
        'command off, so a command that needs the full execution timeout can never finish. Raise '
        'max_duration_minutes or lower exec_timeout_secs.'
    )


# The characters measured to work in a session name (rocketride-tool-tenki-<hex>).
_LABEL = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')


def _label(cfg) -> str:
    """``tenki.label``, stamped on the session's name and metadata to tell several instances' sessions apart."""
    label = str(cfg.get('label') or '').strip()
    if label and not _LABEL.fullmatch(label):
        # The rule before the value: the engine cuts a startup error at its first asterisk.
        raise ValueError(
            'tenki.label must be 1 to 32 lowercase letters, digits or "-", starting with a letter or digit, or be '
            f'left empty; it is {label!r}'
        )
    return label


def _tool_groups(raw) -> frozenset:
    """The tool groups to publish: all when none is named or "all" is, else the named ones.

    The schema pins every entry to the groups this node implements (or "all"), so
    an unknown name never reaches here.
    """
    names = {name.lower() for name in _names(raw, 'toolGroups')}
    if not names or 'all' in names:
        return TOOL_GROUPS
    return frozenset(names & TOOL_GROUPS)


def _size(value: int, key: str, lo: int, hi: int) -> int:
    """A sizing field: 0 leaves it to Luxor or the image, anything else must be in the SDK's range.

    The schema caps the value at ``hi`` and admits 0; the floor between is
    what the SDK refuses before sending, so it is checked here.
    """
    if value and value < lo:
        raise ValueError(f'tenki.{key} must be 0 (leave it to Luxor) or between {lo} and {hi}; it is {value}')
    return value


class IGlobal(IGlobalBase):
    """Global state for tool_tenki: the client and the session shape this configuration determines.

    It holds no session: a session is the caller's working area, held by the
    request through a ``CallerSession``.
    """

    client: Client | None = None
    # Names this configuration's session in a caller's node state: a digest of
    # the account and every creation argument, so a caller's pipelines with the
    # same settings share one session and different settings never do
    area: str = ''

    rpc_timeout_secs: int = 120
    image: str = ''
    label: str = ''
    secret_policies: tuple[str, ...] = ()
    allow_domains: tuple[str, ...] = ()
    git_auth_url: str = ''
    git_auth_secret: str = ''
    # 0 means not sent (see _size).
    cpu_cores: int = 0
    memory_mb: int = 0
    disk_size_gb: int = 0
    max_duration_minutes: int = 60
    pause_retention_hours: int = 24
    exec_timeout_secs: int = 120
    max_output_chars: int = 50000
    tool_groups: frozenset = TOOL_GROUPS

    def beginGlobal(self) -> None:
        """Read and check the resolved config and build the client; no session is created here."""
        # Step 1: the resolved config: every integer typed and ranged by the schema. What the schema cannot express
        # (the allowlist grammar, the secret wiring, the label, the sizing floors) is checked below.
        cfg = self.config
        # The key, API URL and gateway of the node's Luxor Sandbox connection; the client built on them below is held
        # on this instance and closed in endGlobal. The fetch refuses an empty key, so the key is never empty past
        # here: given one the SDK would fall back to LUXORAI_API_KEY, TENKI_API_KEY and the like, letting the engine
        # host's environment decide which workspace is billed
        apikey, base_url, gateway_url = self._fetch_connection()
        if not apikey.startswith(('lx_', 'tk_')):
            warning(
                "tool_tenki: the Luxor Sandbox connection's API key must be a Luxor workspace API key, which starts "
                'with lx_'
            )

        # Step 2: the tools, the session's shape and its lifetime settings
        self.tool_groups = _tool_groups(cfg.toolGroups)
        self.image = str(cfg.image or '').strip()
        self.label = _label(cfg)
        self.secret_policies, self.allow_domains = _secret_settings(cfg)
        self.git_auth_url, self.git_auth_secret = _git_auth_settings(cfg, self.secret_policies, self.allow_domains)
        self.cpu_cores = _size(cfg.cpu_cores, 'cpu_cores', 1, 16)
        memory_mb = _size(cfg.memory_mb, 'memory_mb', 512, 65536)
        self.memory_mb = memory_mb - memory_mb % 2  # Luxor requires an even size; both bounds are even
        self.disk_size_gb = _size(cfg.disk_size_gb, 'disk_size_gb', 5, 100)
        self.exec_timeout_secs = cfg.exec_timeout_secs
        self.max_duration_minutes = cfg.max_duration_minutes
        # Luxor refuses 0 and accepted a minute to a year (measured 2026-10-09); its own default is seven days.
        self.pause_retention_hours = cfg.pause_retention_hours
        self.max_output_chars = cfg.max_output_chars
        outlives = _outlives_the_session(self.exec_timeout_secs, self.max_duration_minutes)
        if outlives:
            warning(outlives)
        self.rpc_timeout_secs = max(self.exec_timeout_secs, _MIN_RPC_TIMEOUT_SECS)

        # Step 3: the endpoint, the connection's: never empty (Luxor's public API when the connection names none), so
        # the SDK never reads LUXORAI_API_ENDPOINT, TENKI_API_ENDPOINT and the like from the engine host's environment
        for retired in _retired_names(apikey, base_url):
            warning(f'tool_tenki: {retired}')
        # Swapped, not only warned about: a deployed pipeline shows nobody the warning, and would break on 2027-01-01.
        base_url = _effective_base_url(base_url)

        # Step 4: the sandbox gateway, always passed: given none, luxor-ai reads LUXORAI_SANDBOX_GATEWAY_URL /
        # TENKI_SANDBOX_GATEWAY_URL from the engine host's environment before deriving it from base_url. The
        # connection's gateway is where those variables' values go; blank takes the SDK's own derivation. The
        # derivation runs either way, so an unparseable API URL is still refused naming it.
        derived_gateway = _gateway_url(base_url)
        problem = _gateway_problem(gateway_url)
        if problem:
            # Warned, not refused: luxor-ai 1.5.2 dials the gateway only for SSH, which this node never opens, so a
            # malformed value stops nothing the node does
            warning(f'tool_tenki: {problem}')

        # Step 5: the client, and the name a caller's session of this configuration is kept under, hashed so
        # no key appears in the caller's state. The control-plane connection, which carries the key, is built by
        # the node so it can follow no proxy from the engine host's environment; the SDK's data-plane channel
        # cannot be configured, and is not covered (see control_plane_rpc).
        rpc = control_plane_rpc(auth_token=apikey, base_url=base_url, timeout=self.rpc_timeout_secs)
        try:
            self.client = Client(
                auth_token=apikey,
                base_url=base_url,
                gateway_url=gateway_url or derived_gateway,
                timeout=self.rpc_timeout_secs,
                rpc=rpc,
            )
        except BaseException:
            # The client refused its URLs after the channel was opened: the engine calls no endGlobal after a
            # failed start, so the channel, which carries the key, is closed here. A close that fails is logged by
            # its type alone, so the Client's own error is the one that goes up
            try:
                rpc.close()
            except Exception as close_error:
                warning(f'Closing the Tenki control-plane connection failed: {type(close_error).__name__}')
            raise
        # The gateway is left out of the digest: it changes where a session is reached, not which sessions the
        # account holds (they live behind base_url and the key), so changing it must not strand a caller's session
        shape = [apikey, base_url, self.create_kwargs()]
        self.area = hashlib.sha256(json.dumps(shape, sort_keys=True).encode('utf-8')).hexdigest()[:16]

    def _fetch_connection(self) -> tuple[str, str, str]:
        """
        The Luxor Sandbox connection's API key, API URL and sandbox gateway, fetched from the server for this control.

        The key goes only to the connection's API URL (Luxor's public API when it names none) and its gateway (the one
        derived from that API URL when it names none).

        Returns:
            ``(apikey, base_url, gateway_url)``, each stripped; the API URL Luxor's public API and the gateway empty
            when the connection names none.

        Raises:
            ValueError: No connection to be had (the server's words, and what to do), or a connection whose key is
                empty. Never quotes the key.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_tenki works on a Luxor Sandbox connection, but none could be had ({e}); choose a connection for '
                'this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        apikey = str(fields.get('apikey') or '').strip()
        if not apikey:
            raise ValueError("tool_tenki: the Luxor Sandbox connection's API key is empty")
        base_url = str(fields.get('base_url') or '').strip() or _DEFAULT_BASE_URL
        return apikey, base_url, str(fields.get('gateway_url') or '').strip()

    def create_kwargs(self) -> dict:
        """The arguments a caller's new session is created with, all of them this configuration's."""
        # Step 1: the sizing, sent only when set: with an image Luxor keeps the image's disk unless one is sent
        # (luxor-ai 1.5.2)
        sizing = {'cpu_cores': self.cpu_cores, 'memory_mb': self.memory_mb, 'disk_size_gb': self.disk_size_gb}
        create_kwargs = {
            **{key: value for key, value in sizing.items() if value},
            # Luxor has no idle timeout, so this is what stops a session nothing uses any more: Luxor pauses it
            # then. sticky stays False: a sticky session discards max_duration.
            'max_duration': self.max_duration_minutes * 60,
            'pause_retention': self.pause_retention_hours * 3600,
            'allow_inbound': False,
            # Explicit: with outbound off Luxor ignores allow_domains, so a changed SDK default would change both.
            'allow_outbound': True,
            'tags': ['rocketride'],
            'metadata': {
                'created_by': 'rocketride',
                'node': 'tool_tenki',
                **({'label': self.label} if self.label else {}),
            },
        }

        # Step 2: the image, and policy names only: never secret_files or secret_overrides, which would put the
        # value inside the VM
        if self.image:
            create_kwargs['image'] = self.image
        if self.secret_policies:
            create_kwargs['secret_policies'] = list(self.secret_policies)
        if self.allow_domains:
            create_kwargs['allow_domains'] = list(self.allow_domains)
        return create_kwargs

    def session_ttl(self) -> int:
        """Seconds a caller's saved session id is kept: one running stretch plus the pause retention, at most a week.

        A session runs until max_duration after its creation or resume, then Luxor pauses it and keeps it for the
        pause retention; every request that uses it, and every resume, saves the id again, so this outlasts the
        session's own end by at most one running stretch.
        """
        return min(self.max_duration_minutes * 60 + self.pause_retention_hours * 3600, _STATE_MAX_TTL_SECS)

    def endGlobal(self) -> None:
        """Close the client; callers' sessions stay on Luxor for their next request, ended by Luxor's limits."""
        # Step 1: no request uses the client once its configuration's global ends; a failed close is only logged
        if self.client is not None:
            try:
                self.client.close()
            except Exception as e:
                warning(f'tool_tenki: client close failed: {e}')
            finally:
                self.client = None


class CallerSession:
    """One request's hold on the caller's Luxor session: found again by its id, resumed, recovered or created.

    The session is the caller's working area and outlives the request: its id
    is kept in the caller's node state, and each request reconnects to it.
    Everything here (the handle, the resume bookkeeping) lives for one
    request, so nothing a caller does stays on the shared IGlobal; the locks
    that keep two changes of one file apart are the caller's node-state locks
    (``path_lock``), shared by every request of the caller.
    """

    def __init__(self, glb: IGlobal, state, key: str) -> None:
        """Hold nothing yet: the first call that needs the session finds or creates it.

        Args:
            glb: The configuration's IGlobal: its client and the session shape.
            state: The request's node state door (the caller's).
            key: The state key the caller's session id is kept under.
        """
        # Step 1: what the configuration gives, and where the caller's session id is kept
        self._glb = glb
        self._state = state
        self._key = key

        # Step 2: this request's handle, and the lock that serializes creating, warming up, recovering and
        # dropping it: agents send tool calls in parallel. Reentrant, so finding the session holds it through the
        # recovery that finding starts
        self.session: Sandbox | None = None
        self._session_lock = threading.RLock()

        # Step 3: how many resumes the node has done, so a call that failed in the same pause as another sees
        # that the other already resumed the session; the (session id, resume count) of the pause whose resume
        # budget was spent, so calls queued behind it ask once instead of each waiting out a budget of their
        # own; and the session whose home we looked up since its create or last resume (see _warm_up)
        self._resumes = 0
        self._given_up: tuple | None = None
        self._warm_id: str | None = None
        self._home = LEGACY_HOME

        # Step 4: the refusals this request already logged
        self._secrets_refusal_logged = False
        self._quota_refusal_logged = False

    @contextmanager
    def path_lock(self, session: Sandbox, path: str) -> Iterator[None]:
        """Hold one file of ``session`` for a change: every request of the caller on that session waits its turn.

        Two requests of one caller reconnect to the one Luxor session, each
        with a CallerSession of its own, so a lock of this request alone
        would not keep another request's edit of the same file from
        interleaving with this one (both read, both write, the later write
        drops the earlier change). The lock is the caller's node-state lock,
        named by the session and the normalized path, so every request on any
        engine that reaches the caller's state takes the same one; nothing is
        stored under the name, and a lock counts against no key pool.

        The state door grants the lock for ``STATE_LOCK_LEASE`` seconds and
        never renews it, while a file call may take longer. A holder still
        calling when the lease runs out would no longer hold the lock, and a
        write it sent then could overwrite a change the next holder made
        after this one read the file. So every file call this thread makes
        inside the block is sent with a deadline that ends before the lease
        does, and a call with too little of the lease left is not sent at
        all (``FileLockExpiredError``).

        Args:
            session: The session the file is in.
            path: The normalized path.
        """
        # Step 1: the lock's name, hashed so no path appears in the caller's state
        digest = hashlib.sha256(f'{session.id}\0{path}'.encode('utf-8')).hexdigest()[:32]

        # Step 2: the lease starts when the server grants the lock, so counting it from before the lock is asked
        # for never overstates what is left; the margin covers the answers on their way back
        asked = time.monotonic()
        with self._state.lock(f'tool_tenki.file.{digest}'):
            # Step 3: held for the whole change, read and write alike, each file call ending inside the lease
            with calls_until(
                session, asked, STATE_LOCK_LEASE - _LEASE_MARGIN_SECS, lambda call: FileLockExpiredError(path, call)
            ):
                yield

    def release(self) -> None:
        """Let go of this request's handle: free its local data plane; the session keeps running on Luxor."""
        # Step 1: take the handle; a request that never needed the session holds none
        session, self.session = self.session, None
        if session is None:
            return

        # Step 2: release it, not close it: closing would end the caller's session for their next request
        try:
            session.release()
        except Exception as e:
            warning(f'tool_tenki: could not release the handle on session {session.id}: {e}')

    def call_with_session(self, fn, events: list, *, replace: bool = True, once=None):
        """``fn(session, home)``, retried once after a recovery; ``events`` gets created, resumed, replaced or ended."""
        # Step 1: the call; a SandboxError reaches the tool as it is, a plain SDK failure as a SandboxError
        try:
            return self._call(fn, events, replace, once)
        except SandboxError:
            raise  # including the SDK errors that are also a plain RuntimeError or TimeoutError (luxor-ai 1.5.2)
        except (RuntimeError, TimeoutError) as e:
            # A few SDK failures are plain exceptions (Sandbox.start when the data plane is unreachable).
            warning(f'tool_tenki: sandbox call failed with {type(e).__name__}: {e}')
            raise SessionUnavailableError(str(e)) from e

    def _call(self, fn, events: list, replace: bool, once):
        """Each event is what this call saw; once ``once.done``, its stop_on recoveries or a failed one end the call."""
        # Step 1: the call on the caller's session, warmed up once per create or resume
        session = self._get_session(events)
        resumes = self._resumes
        try:
            resumes, home = self._warm(session)
            return fn(session, home)
        except Exception as error:
            # Step 2: a failure that may be a pause or an end is recovered by the session's real state
            if not _may_be_paused(error):
                raise
            try:
                event = self._recover(session, resumes, replace)
            except SessionEndedError:
                events.append('ended')
                raise
            except (SandboxError, RuntimeError, TimeoutError) as failure:
                if once is not None and once.done:
                    raise once.error(failure) from failure
                if isinstance(failure, (CommandTimeoutError, ResumeWaitTimeoutError)):
                    # The look at the session, or its resume, ran past its deadline: not this call's own timeout.
                    raise SessionUnavailableError(
                        f'the call failed, and recovering the sandbox ran past the deadline: {failure}'
                    ) from failure
                raise
            # Step 3: a call already sent is not sent again; one the recovery did not explain fails as it did
            if once is not None and once.done and (event is None or event in once.stop_on):
                if event is not None:
                    # A dropped session is not replaced for a call that stops here.
                    events.append('ended' if event == 'replaced' else event)
                raise once.error(event or error) from error
            if event is None:
                raise error
            events.append(event)

        # Step 4: the one retry, on the resumed session or a fresh one
        if event == 'replaced':
            session = self._get_session([])
        _, home = self._warm(session)
        return fn(session, home)

    def _get_session(self, events: list) -> Sandbox:
        """The caller's session: the one their state names when Luxor still has it, else a new one, saved."""
        with self._session_lock:
            # Step 1: a request that already holds its session keeps it
            if self.session is not None:
                return self.session

            # Step 2: reconnect by the id the caller's state keeps; the id is remembered even when its session
            # is gone, so the claim below knows which saved id it may replace
            seen = self._state.get(self._key)
            session = self._reconnect(seen) if seen else None

            # Step 3: none to reconnect to, so create one and save its id; a claim that fails before the id is
            # saved closes the new session, so it never keeps running and billing unowned
            if session is None:
                created = self._create_session()
                try:
                    session = self._claim(created, seen, events)
                except Exception:
                    self._close_unclaimed(created)
                    raise
            self.session = session

            # Step 4: a session Luxor paused at max_duration is resumed now, one it is still pausing is resumed once
            # the pause lands, and one another request of the caller is resuming is waited for, all through the
            # recovery every failed call takes, rather than after a warm-up command that cannot start on it. Still
            # under the lock, so a parallel call of this request waits at step 1 instead of warming up the session
            # before it runs. Any call may be served by a new session here, as when the reconnect finds the session
            # ended: this request has used nothing of it yet
            if session.state in ('PAUSING', 'PAUSED', 'RESUMING'):
                event = self._recover(session, self._resumes, True)
                if event is not None:
                    events.append(event)
                if event == 'replaced':
                    return self._get_session(events)
            return session

    def _reconnect(self, session_id: str, *, locked: bool = False) -> Sandbox | None:
        """The session ``session_id`` names when Luxor still has it, with its file calls bounded; else None.

        Args:
            session_id: The saved id to reconnect to.
            locked: True when the caller already holds the key's state lock (the claim does), so the
                renewal of the saved id runs inside that read-modify-write instead of taking the lock again.
        """
        # Step 1: look it up by id; a session Luxor discarded, or one ending, is no working area
        try:
            session = self._glb.client.get(session_id)
        except SessionNotFoundError:
            return None
        if session.state in _GONE_STATES:
            return None

        # Step 2: every file call gets the deadline, as on a session this node created; a handle this request will
        # not use is released, the session itself running on
        try:
            bound_file_calls(session, self._glb.rpc_timeout_secs)
        except AttributeError as e:
            self._release_kept(session)
            raise SessionUnavailableError(
                'tool_tenki cannot put a deadline on file calls with this version of the Luxor SDK, '
                f"so the caller's sandbox session is not used ({e})"
            ) from e

        # Step 3: the caller uses it again, so its saved id is kept for another lifetime; a renewal that fails
        # fails the lookup, and the handle it found is released
        try:
            self._renew(session.id, locked)
        except Exception:
            self._release_kept(session)
            raise
        debug(f'tool_tenki: reconnected to session {session.id} ({session.state})')
        return session

    def _renew(self, session_id: str, locked: bool) -> None:
        """Keep the saved id for another lifetime, only while it still names ``session_id``.

        The check and the write are one read-modify-write under the key's
        lock, the one the claim takes, so a renewal that ran late never
        writes back an id a concurrent request of the caller replaced with
        its new session's. Called on a reconnect and after a resume; the
        claim, which reconnects holding that lock already, does not take it
        twice.
        """
        # Step 1: inside the claim's own read-modify-write, the id was just read: the write alone
        ttl = self._glb.session_ttl()
        if locked:
            self._state.put(self._key, session_id, ttl=ttl)
            return

        # Step 2: otherwise under the lock, and only while the saved id is still this session's
        with self._state.lock(self._key):
            if self._state.get(self._key) == session_id:
                self._state.put(self._key, session_id, ttl=ttl)

    def _close_unclaimed(self, created: Sandbox) -> None:
        """Close a session this request created and could not claim, unless its id was saved after all.

        A save that raised may still have stored the id (the write went
        through and its answer was lost), and then another request of the
        caller may already use the session: it is kept. When the saved id
        cannot be read either, nothing can tell, so the session is left to
        its own lifetime. A session left running is not this request's to
        use (the call failed), so its local handle is released either way.
        """
        # Step 1: the id the caller's state names now; unreadable, the session ends by its lifetime
        try:
            saved = self._state.get(self._key)
        except Exception as e:
            warning(
                f'tool_tenki: session {created.id} was created but could not be saved for the caller, and whether '
                f'it was cannot be read ({e}); it ends at the end of its lifetime'
            )
            self._release_kept(created)
            return

        # Step 2: the save landed: the session is the caller's, and stays, without this request's handle on it;
        # otherwise it is closed now
        if saved == created.id:
            self._release_kept(created)
        else:
            self._close(created, f'session {created.id}, never saved')

    @staticmethod
    def _release_kept(session: Sandbox) -> None:
        """Free this request's local handle on a session that keeps running: its data plane and credential renewal."""
        # Step 1: release, not close: closing would end a session the caller may still use; a failure is only logged
        try:
            session.release()
        except Exception as e:
            warning(f'tool_tenki: could not release the handle on session {session.id}: {e}')

    def _claim(self, created: Sandbox, seen: str | None, events: list) -> Sandbox:
        """Save ``created`` as the caller's session, unless a concurrent request of the caller saved one first.

        The create runs outside the state lock (it waits for the VM to be ready, longer than the lock's lease),
        so two first requests of one caller can each create a session. The one saved first wins; the other
        request uses it and closes its own, so the caller has one session billing.
        """
        with self._state.lock(self._key):
            # Step 1: an id saved since this request looked, and not by it, is a concurrent request's
            saved = self._state.get(self._key)
            other = self._reconnect(saved, locked=True) if saved and saved not in (seen, created.id) else None

            # Step 2: no live winner: this request's session becomes the caller's
            if other is None:
                self._state.put(self._key, created.id, ttl=self._glb.session_ttl())
                debug(f'tool_tenki: created session {created.id}')
                events.append('created')
                return created

        # Step 3: the other request won: use its session and close this one, so it never bills
        self._close(created, f'session {created.id}, created alongside {other.id}')
        return other

    def _warm(self, session: Sandbox) -> tuple[int, str]:
        """Look up the home once per create or resume; take it and the resume count together."""
        # Step 1: under the lock, so parallel first calls warm it up once
        with self._session_lock:
            if self.session is not session:
                # Recover before checking a path against a home this handle no longer holds.
                raise SessionNotFoundError('another call dropped this session')
            if self._warm_id != session.id:
                self._home = self._warm_up(session)
                self._warm_id = session.id
                # A resume of this session given up on has landed after all (it runs): a new running stretch
                # that no recovery saw, so the id is saved again here, as _wait_resumed saves it (R97)
                if self._given_up is not None and self._given_up[0] == session.id:
                    try:
                        self._renew(session.id, False)
                    except Exception as e:
                        warning(
                            f'tool_tenki: could not keep the id of resumed session {session.id} for its new '
                            f'lifetime: {e}'
                        )
                self._given_up = None  # it runs, however it got there, so a later pause gets a budget of its own
            return self._resumes, self._home

    @staticmethod
    def _warm_up(session: Sandbox) -> str:
        """Read HOME with a bounded start and wait, so the data plane is marked serving."""
        # Before a file call the SDK otherwise checks the data plane with a request of its own that has no deadline
        # (ensure_serving); a command's first answer marks the plane serving without that check.
        # luxor-ai 1.5.2 does not report the session's base image. Ask the guest, not a login shell.
        process = session.start('printenv', 'HOME', timeout=_WARM_UP_TIMEOUT_SECS)
        try:
            try:
                process.close_stdin()
            except SandboxError:
                raise
            except TimeoutError as e:
                process.kill()
                raise CommandNotStartedError(
                    "the sandbox did not start the node's first command in time, so it was cancelled"
                ) from e
            try:
                result = process.wait(timeout=_WARM_UP_WAIT_SECS)
                if result.timed_out:
                    raise SandboxError('the sandbox did not report its home directory in time')
                # A custom image may have a different HOME, or no printenv. Keep its previous path limit
                # without refusing commands that do not use it. Only a confirmed v2 home changes the root.
                if result.exit_code == 0 and result.stdout_text.rstrip('\n') == SANDBOX_HOME:
                    return SANDBOX_HOME
                return LEGACY_HOME
            except SandboxError:
                raise
            except TimeoutError as e:
                raise SandboxError("the sandbox did not finish the node's first command in time") from e
        finally:
            stop_keeping_output(process)

    def _recover(self, session: Sandbox, resumes: int, replace: bool) -> str | None:
        """Resume, wait for or drop a session by its real state: 'resumed', 'replaced', or None (another cause)."""
        with self._session_lock:
            # Step 1: another call of this request may have recovered it already
            if self.session is not session:
                return self._replaced(replace)  # another call dropped it
            if self._resumes != resumes:
                return 'resumed'  # another call resumed it while this one failed

            # Step 2: the state decides: a pause in flight is waited for and the session then resumed (a pause that
            # reverts leaves it running, so the call is tried again on it), a resume in flight is waited for, a paused
            # session is resumed, an ended one dropped
            state = self._state_of(session)
            if state == 'PAUSING':
                state = self._wait_paused(session)
                if state == 'RUNNING':
                    # Counted as a resume is, so a parallel call that failed in the same pause sees it at step 1
                    # and is sent again too
                    self._resumes += 1
                    return 'resumed'
            if state == 'RESUMING' or (state == 'RUNNING' and self._given_up == (session.id, resumes)):
                # Another request of the caller is resuming it, or the ask given up on was carried out after all.
                # The SDK resets a handle's data plane only after a resume that returns on that handle, so this one
                # connects afresh and warms up again, as after such a resume.
                self._warm_id = None
                reset_data_plane(session)
                return self._wait_resumed(session, replace)
            if state == 'PAUSED':
                # A pause keeps memory and the home directory, so a paused session is resumed, never replaced.
                spent = self._given_up == (session.id, resumes)
                state = self._resume(session, 0 if spent else _RESUME_RETRY_SECS)
                if state == 'RUNNING':
                    return self._wait_resumed(session, replace)
            if state is None or state in _GONE_STATES:
                return self._drop(session, state, replace)
            return None

    def _wait_paused(self, session: Sandbox) -> str | None:
        """Wait for the pause Luxor is putting ``session`` through; return 'PAUSED', 'RUNNING' (it reverted) or the gone state.

        Luxor pauses a session when its max_duration runs out, and a call that lands during the pause fails. The
        pause keeps memory and the home directory, so it is waited for and the session resumed, as one found paused is.

        Raises:
            SessionUnavailableError: The session was still pausing when the SDK's wait ran out.
        """
        # Step 1: the SDK's own wait for a durable pause; a pause that reverts leaves the session running
        try:
            session.wait_paused(timeout=_PAUSE_WAIT_SECS)
            return 'PAUSED'
        except PauseFailedError:
            return 'RUNNING'
        except (SandboxError, RuntimeError, TimeoutError) as e:
            # Step 2: the SDK's plain errors for "went terminal while waiting" and "never paused": the state decides
            state = self._state_of(session)
            if state == 'PAUSING':
                raise SessionUnavailableError(
                    f'session {session.id} was still pausing after {_PAUSE_WAIT_SECS}s: {e}'
                ) from e
            return state

    def _resume(self, session: Sandbox, budget: float) -> str | None:
        """Ask Luxor to resume ``session`` until it takes; return 'RUNNING', or the gone state (None: unknown)."""
        # Step 1: ask until it takes or the budget is spent; each refusal is judged by the session's state
        self._warm_id = None  # a resume replaces the SDK's data-plane connection
        deadline = time.monotonic() + budget
        while True:
            try:
                session.resume()
                return 'RUNNING'
            except SandboxError as e:
                refusal = e
                if isinstance(e, ResumeWaitTimeoutError):
                    reset_data_plane(session)  # the resume may still land, and the SDK skipped its own reset
            # A refusal does not say whether it is temporary, so the state decides.
            try:
                state = self._state_of(session)
            except SandboxError:
                raise refusal
            if state == 'RUNNING' or state is None or state in _GONE_STATES:
                return state
            if state not in ('PAUSED', 'RESUMING') or time.monotonic() + _RESUME_RETRY_PAUSE_SECS >= deadline:
                self._given_up = (session.id, self._resumes)
                warning(
                    f'tool_tenki: resume of {session.id} refused ({type(refusal).__name__}: {refusal}) and the '
                    f'session is {state}, so it is not asked again'
                )
                raise refusal
            debug(f'tool_tenki: resume of {session.id} refused ({refusal}); it is still {state}, asking again')
            time.sleep(_RESUME_RETRY_PAUSE_SECS)

    def _wait_resumed(self, session: Sandbox, replace: bool) -> str:
        """Wait until a resumed session runs, keep its saved id for a lifetime from now, and return 'resumed'."""
        # Step 1: count the resume first, so calls that failed in this pause see it; an end while waiting drops it
        self._resumes += 1
        try:
            session.wait_ready(timeout=_READY_WAIT_SECS)
        except SandboxError:
            raise
        except (RuntimeError, TimeoutError) as e:
            # The SDK's plain errors for "went terminal while waiting" and "never got to RUNNING".
            if session.state in _GONE_STATES:
                return self._drop(session, session.state, replace)
            raise SessionUnavailableError(f'session {session.id} did not finish resuming: {e}') from e
        debug(f'tool_tenki: resumed paused session {session.id}')

        # Step 2: a resume starts a new running stretch, which would outlive an id last saved when the request began,
        # so the id is saved again now, only while it still names this session. Every resume passes here: this
        # request's own, another request's it waited for, and one given up on that a recovery finds landed (one the
        # next call's warm-up finds running is saved in _warm). A failed save leaves the earlier expiry and the
        # session in use, so it is logged rather than failing the call
        try:
            self._renew(session.id, False)
        except Exception as e:
            warning(f'tool_tenki: could not keep the id of resumed session {session.id} for its new lifetime: {e}')
        return 'resumed'

    @staticmethod
    def _state_of(session: Sandbox) -> str | None:
        """The session's state now, or None if Luxor no longer knows it."""
        try:
            return session.refresh().state
        except SessionNotFoundError:
            return None

    def _drop(self, session: Sandbox, state: str | None, replace: bool) -> str:
        """Forget an ended session so the next call creates a fresh one (and saves its id in place of this one's)."""
        # Step 1: closed even when reported not found: that report can be wrong, and a running VM would bill on.
        try:
            session.close_if_open()
        except Exception as e:
            debug(f'tool_tenki: could not close dropped session {session.id}: {e}')

        # Step 2: this request lets go of it; the next call reconnects, finds it gone and creates another
        self.session = None
        warning(f'tool_tenki: session {session.id} is {state or "gone"}; the next call starts a new, empty session')
        return self._replaced(replace)

    @staticmethod
    def _replaced(replace: bool) -> str:
        """'replaced' for a call a fresh session can serve; raise SessionEndedError for one it cannot."""
        if not replace:
            raise SessionEndedError()
        return 'replaced'

    @staticmethod
    def _close(session: Sandbox, what: str) -> None:
        """Close (terminate) ``session``; a failure is logged, since nothing more can be done about it here."""
        try:
            session.close()
        except Exception as e:
            warning(f'tool_tenki: could not close {what}: {e}')

    def _create_session(self) -> Sandbox:
        """Create a session of the configuration's shape for the caller, its file calls bounded."""
        # Step 1: the create, with a fresh name; the refusals an operator has to act on are explained to the agent
        # and logged once per request
        glb = self._glb
        create_kwargs = glb.create_kwargs()
        create_kwargs['name'] = f'rocketride-tool-tenki-{glb.label + "-" if glb.label else ""}{uuid.uuid4().hex[:8]}'
        try:
            session = glb.client.create(**create_kwargs)
        except PermissionDeniedError as e:
            # Measured (tenki 1.4.0): "API key requires Secrets access; ..." for a key created without it.
            if not glb.secret_policies or 'Secrets access' not in str(e):
                raise
            if not self._secrets_refusal_logged:
                self._secrets_refusal_logged = True
                warning(
                    'tool_tenki: Luxor refused to attach tenki.secret_policies: the API key needs Secrets access, '
                    f'which is chosen when the key is created ({e})'
                )
            raise SessionUnavailableError(
                f'Luxor refused to attach the secret policies named in tenki.secret_policies: {e}. The Luxor '
                'API key this pipeline uses needs Secrets access, which only its operator can grant; '
                'repeating the call will not help.'
            ) from e
        except QuotaExceededError as e:
            # Measured 2026-10-11: "max concurrent jobs reached (limit: 5)", a limit of the whole workspace.
            if not self._quota_refusal_logged:
                self._quota_refusal_logged = True
                warning(
                    f"tool_tenki: Luxor refused to create a sandbox session at the workspace's limit ({e}). Every "
                    'running session in the workspace counts against it, whichever pipeline started it.'
                )
            raise SessionUnavailableError(
                f'Luxor refused to create a sandbox session: {e}. That is a limit of the Luxor workspace this '
                'pipeline uses, not of this call: a call works again once another session in the workspace has '
                'ended, and the operator can raise the limit with Luxor.'
            ) from e
        except (WaitReadyFailedError, TemplateRuntimeFailedError) as e:
            self._close_left_running(e)
            raise
        except SandboxError:
            raise
        except (RuntimeError, TimeoutError) as e:
            # The readiness wait's plain error for a new sandbox that went straight to a terminal state.
            raise SessionUnavailableError(f'the new sandbox session did not start: {e}') from e

        # Step 2: every file call gets a deadline; a session whose SDK changed shape could hang for good, so it is
        # closed unused
        try:
            bound_file_calls(session, glb.rpc_timeout_secs)
        except AttributeError as e:
            message = (
                'tool_tenki cannot put a deadline on file calls with this version of the Luxor SDK, '
                'so the new sandbox session was closed without being used'
            )
            warning(f'tool_tenki: {message} ({e})')
            self._close(session, 'that session')
            raise SessionUnavailableError(message) from e
        return session

    def _close_left_running(self, error: Exception) -> None:
        """Close the sandbox a failed create left running, so it stops billing."""
        # Step 1: WaitReadyFailedError carries the live handle; TemplateRuntimeFailedError only the info record,
        # or nothing
        carried = getattr(error, 'sandbox', None)
        if carried is None:
            return

        # Step 2: close the handle, or one fetched by the record's id; a failure is only logged
        try:
            if callable(getattr(carried, 'close', None)):
                carried.close()
            elif getattr(carried, 'id', '') and getattr(carried, 'state', '') not in _GONE_STATES:
                self._glb.client.get(carried.id).close()
        except Exception as e:
            warning(f'tool_tenki: could not close the sandbox a failed create left running: {e}')
