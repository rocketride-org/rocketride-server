# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Masky node - global (shared) state.

Reads the resolved node configuration and creates the ``MaskyDriver`` that
serves the ``masky.*`` tools. The schema types, bounds and pins every setting
and requires the API key; this module keeps the semantic checks the schema
cannot express (an https base URL, a finite credit cap, a placeholder that was
never filled), so a bad value fails the pipeline at start rather than on the
first record.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any, Dict, List

from ai.common.utils import key_in_clear
from rocketlib import IGlobalBase, warning

from .masky_client import MaskyClient, normalize_base_url
from .masky_core import LIMITS, MASKY_BASE_URL
from .masky_driver import MaskyDriver

# A ${NAME} placeholder, which no pipeline takes, or the <REDACTED> put in
# place of one: neither is a key to send anywhere
_UNRESOLVED_CREDENTIAL = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}|<REDACTED>')

#: The credential type a node with no API key of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'masky'


def validate_base_url(raw: str) -> str:
    """Return the base URL if it is https, or http to a loopback host; raise ValueError otherwise."""
    url = (raw or '').strip()
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or '').lower()
    except ValueError:
        parts, host = None, ''
    scheme = parts.scheme.lower() if parts else ''
    if scheme == 'https' and host:
        return url
    # Plain http only to a host on this machine (a local mock server), decided where every node decides it
    # (ai.common.utils.key_in_clear): the API key, sent as a Bearer header on every request, never crosses a
    # network unencrypted
    if scheme == 'http' and host and not key_in_clear(url):
        return url
    raise ValueError(
        'baseUrl must start with https:// (plain http is allowed only for localhost, 127.0.0.1 or ::1), '
        'so the API key is never sent unencrypted.'
    )


def _endpoint_of(base_url: str) -> tuple:
    """
    The endpoint a base URL names, for comparing two spellings: scheme and host in any case, the default port as
    none, the path without its trailing slash; empty is Masky's own API (``normalize_base_url``).
    """
    url = normalize_base_url(base_url)
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return (url,)
    scheme = parts.scheme.lower()
    if port == {'https': 443, 'http': 80}.get(scheme):
        port = None
    return (scheme, (parts.hostname or '').lower(), port, parts.path.rstrip('/'))


def check_api_key(value: Any, *, connection: bool = False) -> str:
    """
    Return the stripped key; raise ValueError when it is blank or holds a placeholder.

    Args:
        value: The key as configured.
        connection: The key is the Masky connection's, not the node's API Key setting; the message names where it
            is written, never the key.
    """
    key = str(value or '').strip()
    if not key:
        raise ValueError('Masky API key not configured. Get one at https://masky.ai/developer')
    if _UNRESOLVED_CREDENTIAL.search(key):
        if connection:
            raise ValueError(
                "tool_masky: the Masky connection's API key holds a placeholder no pipeline takes; write the key "
                'itself in the connection (Settings > Agent Connections)'
            )
        raise ValueError(
            "tool_masky: the node's API Key setting holds a placeholder no pipeline takes; write the key itself in "
            'it, or leave it empty to use a Masky connection'
        )
    return key


#: The credit cap when the configuration gives none (the schema's default).
DEFAULT_MAX_CREDITS_PER_CALL = 1.0

#: Who may open a scene video's share page, in the schema's order.
SHARE_CHOICES = ('private', 'public')


def read_control_settings(cfg: Mapping) -> Dict[str, Any]:
    """Read the settings that widen what a call may do with the account's key; raise ValueError on a bad one.

    Read-only mode, deletion, public sharing, the credit cap and the scene video
    share page are the node's configuration: ``IGlobal.beginGlobal`` reads them
    once from the control's configuration, so no call can widen them. Read-only
    mode is off only when ``readOnly`` reads exactly false, and deletion and
    public sharing are on only when theirs read exactly true. At start the
    configuration is the resolved view, which gives a setting the stored config
    leaves absent or None the schema's default: ``readOnly`` false (writes
    allowed), ``allowDelete`` and ``allowPublicSharing`` false, the cap 1 credit
    and the share page private. The exact comparisons and the None branches
    below keep a non-boolean switch closed and guard a direct caller that passes
    a plain mapping. A value the node refuses names the setting, never the value.

    Args:
        cfg: The control's configuration (the resolved view at start).

    Returns:
        ``read_only``, ``allow_delete``, ``allow_public_sharing``, ``max_credits_per_call`` and ``share``.

    Raises:
        ValueError: The credit cap is not a finite number >= 0, or the share page is not one of its choices.
    """
    raw = cfg.get('maxCreditsPerCall')
    if raw is None:
        max_credits = DEFAULT_MAX_CREDITS_PER_CALL
    elif isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
        raise ValueError('maxCreditsPerCall must be a finite number >= 0')
    else:
        max_credits = float(raw)

    share = cfg.get('share')
    if share is None:
        share = 'private'
    elif share not in SHARE_CHOICES:
        raise ValueError(f'share must be one of: {", ".join(SHARE_CHOICES)}')

    return {
        'max_credits_per_call': max_credits,
        # Permission switches for agent tools: by default writes are allowed (readOnly false)
        # and deletion and public sharing are off. readOnly does not affect the pipeline
        # action; allowPublicSharing also applies to scene_video.
        'read_only': cfg.get('readOnly') is not False,
        'allow_delete': cfg.get('allowDelete') is True,
        'allow_public_sharing': cfg.get('allowPublicSharing') is True,
        'share': share,
    }


def read_call_settings(cfg: Mapping) -> Dict[str, Any]:
    """Read one call's own node settings from its resolved view; raise ValueError on a semantic problem.

    The resolver has already applied the defaults and checked every type, range
    and enum, so the view is read as is. What remains is the base URL scheme.
    The instance runs this on its settings (``IInstance._call_settings``) and
    adds its control's settings (``read_control_settings``) over them.
    """
    return {
        'server_name': cfg['serverName'],
        'base_url': validate_base_url(cfg['baseUrl']),
        'timeout_sec': cfg['timeoutSec'],
        'poll_interval_sec': cfg['pollIntervalSec'],
        'default_avatar': str(cfg['defaultAvatar'] or '').strip(),
        'default_look': str(cfg['defaultLook'] or '').strip(),
        'language': cfg['language'].strip(),
        'include_media_urls': cfg['includeMediaUrls'],
        'action': cfg['action'],
        # talking_head
        'output': cfg['output'],
        'text_mode': cfg['textMode'],
        # scene_video
        'quality': cfg['quality'],
        'aspect_ratio': cfg['aspectRatio'],
        'fps': cfg['fps'],
        'duration_sec': cfg['durationSec'],
        'seed': cfg['seed'],
        'silent': cfg['silent'],
        'expand_prompt': cfg['expandPrompt'],
        'source_image_url': str(cfg['sourceImageUrl'] or '').strip(),
        'speech_line': str(cfg['speechLine'] or '').strip(),
        # image
        'engine': cfg['engine'],
        'edit_engine': cfg['editEngine'],
        # live
        'conversation': str(cfg['conversation'] or '').strip(),
        'turn_mode': cfg['turnMode'],
        'turn_output': cfg['turnOutput'],
        'wait_for_turn': cfg['waitForTurn'],
    }


def read_settings(cfg: Mapping) -> Dict[str, Any]:
    """Every node setting from one full resolved view: the call's own and the control's, for the editor's checks."""
    return {**read_call_settings(cfg), **read_control_settings(cfg)}


def config_warnings(cfg: Mapping) -> List[str]:
    """Problems worth flagging in the editor; never raises."""
    found: List[str] = []
    # An empty key is the connection mode (the server checks the node has a connection); a key set must be usable
    if str(cfg['apikey'] or '').strip():
        try:
            check_api_key(cfg['apikey'])
        except ValueError as e:
            found.append(str(e))
    try:
        settings = read_settings(cfg)
    except ValueError as e:
        found.append(str(e))
        return found
    if settings['action'] == 'scene_video' and settings['share'] == 'public' and not settings['allow_public_sharing']:
        found.append(
            "Scene video Share Page is Public, but 'allowPublicSharing' is off, so every render will be refused. Enable Allow Public Sharing or set Share Page to Private."
        )
    url = settings['source_image_url']
    if settings['action'] in ('scene_video', 'image') and url and not url.lower().startswith(('http://', 'https://')):
        found.append('Source image URL must be a public http(s) URL; Masky cannot read uploaded or local files')
    if len(settings['speech_line']) > LIMITS['video_speech_chars']:
        found.append(
            f'Speech line is {len(settings["speech_line"])} characters; Masky accepts {LIMITS["video_speech_chars"]}'
        )
    return found


class IGlobal(IGlobalBase):
    """Global state for tool_masky: the account client and the pricing cache.

    Read-only mode, deletion, public sharing, the credit cap and the scene video
    share page widen what a call may do with the key, so they are the node's
    configuration, read here once (``read_control_settings``). Every other setting
    but the key, the tool namespace and the base URL is each call's: the instance
    reads them with ``read_call_settings`` from its settings, adds this control's,
    and works through a call view of the driver (``MaskyDriver.for_call``), which also holds
    everything the call makes (images, jobs, conversations).

    One IGlobal serves every caller whose resolved configuration is identical,
    possibly in different organizations. That is safe because what it keeps is
    the configuration's: the client is built from the configuration's own key and
    base URL, and the pricing is Masky's public rates, so both are the same for
    every caller that shares it, and no call writes anything here.
    """

    driver: MaskyDriver | None = None
    #: Whether every agent tool that changes or spends anything is hidden (the node's setting); on until the start reads it
    read_only: bool = True
    #: Whether the agent may delete conversations, turns and agent bindings (the node's setting)
    allow_delete: bool = False
    #: Whether anything may be made public, a public scene video share page included (the node's setting)
    allow_public_sharing: bool = False
    #: The most credits one render may cost; 0 turns the guard off (the node's setting)
    max_credits_per_call: float = DEFAULT_MAX_CREDITS_PER_CALL
    #: Who may open a scene video's share page (the node's setting)
    share: str = 'private'
    # Names the Masky account in a caller's node state (a digest of the key and
    # the base URL), so a caller's live conversation is kept per account
    account: str = ''

    def beginGlobal(self) -> None:
        """Check the key and base URL, build the account's client and driver, and read the public pricing."""
        from depends import load_depends

        load_depends(__file__)

        # Step 1: the resolved config: the key a secret written in the node's API Key
        # setting or, left empty, its Masky connection's (no process-env fallback);
        # the base URL the node's hidden API base URL setting (Masky's API unless set)
        # beside its own key, or the connection's endpoint beside the connection's key;
        # the tool namespace and the control settings the node's own
        cfg = self.config

        # The node's settings, not params: a call cannot widen them. A value the node
        # refuses fails the start, naming the setting
        control = read_control_settings(cfg)
        self.read_only = control['read_only']
        self.allow_delete = control['allow_delete']
        self.allow_public_sharing = control['allow_public_sharing']
        self.max_credits_per_call = control['max_credits_per_call']
        self.share = control['share']

        try:
            if str(cfg.apikey or '').strip():
                # A ${...} placeholder, which no pipeline takes, must not reach Masky as the key.
                api_key = check_api_key(cfg.apikey)
                base_url = validate_base_url(cfg.baseUrl)
            else:
                # No key of the node's own: the key and endpoint of its Masky connection, held by this instance
                api_key, base_url = self._fetch_connection(cfg.baseUrl)
        except ValueError as e:
            warning(str(e))
            raise

        # Step 2: the account's name for a caller's state, hashed so the key never appears there; the
        # base URL normalized as the client normalizes it, so two spellings of one endpoint are one account
        endpoint = normalize_base_url(base_url)
        self.account = hashlib.sha256(json.dumps([endpoint, api_key]).encode('utf-8')).hexdigest()[:16]

        # Step 3: the client and the driver every caller of this configuration works through
        client = MaskyClient(api_key, base_url=base_url)
        import rocketlib

        self.driver = MaskyDriver(
            server_name=cfg.serverName,
            client=client,
            is_cancelled=getattr(rocketlib, 'isCancelled', None),
        )
        # One free, unauthenticated pricing read per run, so every later estimate
        # uses Masky's live rates without a request at call time. Never fails start.
        self.driver.load_pricing()

    def _fetch_connection(self, node_base_url: Any) -> tuple:
        """
        The Masky connection's API key and endpoint, fetched from the server for this control.

        The key goes only to the connection's endpoint (Masky's own API when it names none): the client, the
        account's name for a caller's state and every call are built on it. A base URL set on the node beside a
        connection is refused rather than either one silently deciding where the key goes; the node's default
        (Masky's own API) is no setting of its own.

        Args:
            node_base_url: The node's base URL as resolved (its hidden default when unset).

        Returns:
            ``(api_key, base_url)``.

        Raises:
            ValueError: A node base URL beside the connection, no connection to be had (the server's words, and what
                to do), or a connection whose key is blank or a placeholder, or whose endpoint is not https (or http
                to a loopback host). Never quotes the key.
        """
        if _endpoint_of(str(node_base_url or '').strip()) != _endpoint_of(MASKY_BASE_URL):
            raise ValueError(
                "tool_masky runs on a Masky connection, so its endpoint is the connection's; clear the node's base "
                'URL, and set a custom endpoint on the connection instead'
            )
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_masky has no API key of its own, and no Masky connection could be had ({e}); set its API key, '
                'or choose a connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        api_key = check_api_key(fields.get('apikey'), connection=True)
        base_url = validate_base_url(str(fields.get('endpoint') or '').strip() or MASKY_BASE_URL)
        return api_key, base_url

    def endGlobal(self) -> None:
        if self.driver is not None:
            self.driver.close()
        self.driver = None
