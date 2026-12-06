# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Masky node - global (shared) state.

Reads the resolved node configuration and creates the ``MaskyDriver`` that
serves the ``masky.*`` tools. The schema types, bounds and pins every setting;
this module keeps the semantic checks the schema cannot express (an https base
URL, a finite credit cap, a placeholder that was never filled), so a bad value
fails the pipeline at start rather than on the first record.

The API key chooses the mode:

* own key (the key is set, its own value or a ``${ROCKETRIDE_...}`` reference):
  the client sends the key to the base URL itself, exactly as before the
  connection existed; the node uses no connection.
* connection (the key is empty): the node holds no key. Its service declares a
  ``masky`` credential that applies only when the key is empty
  (``"when": {"apikey": [null]}``), so the server resolves the connection its
  caller's levels chose, and the client reaches Masky through the egress
  proxy, which writes the connection's key into each request.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any, Dict, List

from rocketlib import IGlobalBase, warning

from .masky_client import MaskyClient, normalize_base_url
from .masky_core import LIMITS
from .masky_driver import MaskyDriver

# Plain http is accepted only for these hosts (a local mock server), so the API
# key, sent as a Bearer header on every request, never crosses a network unencrypted.
LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')

# A ${NAME} the task did not fill, or the <REDACTED> the server substitutes
# for a non-ROCKETRIDE_ placeholder: neither is a key to send anywhere
_UNRESOLVED_CREDENTIAL = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}|<REDACTED>')

#: What a connection-mode node with no connection says. The server chose its connection from the
#: stored config, where the key read as set, so it gave none; the node reads it empty. Two causes read
#: that way: a ``${...}`` reference whose variable is empty (the server counts the reference as set),
#: and a key an older engine saved EMPTY and encrypted (the server never decrypts; saving the pipe
#: again leaves an empty value unencrypted). Choosing a connection fixes neither, so both remedies.
_SAVED_EMPTY = (
    'tool_masky: apikey is saved empty (or its variable is empty), so this pipe was given no connection: '
    'clear the variable reference to use a Masky connection, or give the variable a key; '
    'an apikey saved empty is fixed by saving the pipe again'
)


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
    if scheme == 'http' and host in LOCAL_HOSTS:
        return url
    raise ValueError(
        'baseUrl must start with https:// (plain http is allowed only for localhost, 127.0.0.1 or ::1), '
        'so the API key is never sent unencrypted.'
    )


def check_api_key(value: Any) -> str:
    """Return the stripped key; raise ValueError when it is blank or an unfilled placeholder."""
    key = str(value or '').strip()
    if not key:
        raise ValueError('Masky API key not configured. Get one at https://masky.ai/developer')
    match = _UNRESOLVED_CREDENTIAL.search(key)
    if match:
        raise ValueError(
            f'tool_masky.apikey is an unfilled placeholder ({match.group(0)}): save the variable it names '
            'under Environment Variables, or paste the key'
        )
    return key


def read_settings(cfg: Mapping) -> Dict[str, Any]:
    """Read one call's node settings from its resolved view; raise ValueError on a semantic problem.

    The resolver has already applied the defaults and checked every type, range
    and enum, so the view is read as is. What remains is the base URL scheme and
    a finite credit cap (JSON cannot carry one, a hand-built config can). The
    instance runs this on its settings (``IInstance._call_settings``).
    """
    max_credits = float(cfg['maxCreditsPerCall'])
    if not math.isfinite(max_credits) or max_credits < 0:
        raise ValueError('maxCreditsPerCall must be a finite number >= 0')

    return {
        'server_name': cfg['serverName'],
        'base_url': validate_base_url(cfg['baseUrl']),
        'max_credits_per_call': max_credits,
        'timeout_sec': cfg['timeoutSec'],
        'poll_interval_sec': cfg['pollIntervalSec'],
        'default_avatar': str(cfg['defaultAvatar'] or '').strip(),
        'default_look': str(cfg['defaultLook'] or '').strip(),
        'language': cfg['language'].strip(),
        'include_media_urls': cfg['includeMediaUrls'],
        # Permission switches for agent tools (all off by default). readOnly does not
        # affect the pipeline action; allowPublicSharing also applies to scene_video.
        'read_only': cfg['readOnly'],
        'allow_delete': cfg['allowDelete'],
        'allow_public_sharing': cfg['allowPublicSharing'],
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
        'share': cfg['share'],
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


def own_key(cfg: Mapping) -> str:
    """The node's own key as stored, stripped; ``''`` when it is empty, and the node then runs on its connection.

    Empty is what the server's ``"when": {"apikey": [null]}`` reads as empty:
    absent, null, blank or whitespace only. A ``${...}`` reference is set.
    """
    return str(cfg.get('apikey') or '').strip()


def account_of(connection: str) -> str:
    """The name a caller's node state gives the Masky account in connection mode: a digest of the connection's id.

    The connection's id (R377) is no secret, the same across the connection's
    edits and key rotations and another for another connection, so a caller
    keeps one live conversation per connection, as the key's digest keeps one
    per key in own-key mode. Tagged ``connection``, so it never equals an
    own-key account. A server that names no connection gives ``''``: then one
    name for every connection, within the caller's own state only.

    Args:
        connection: ``credential.connection``.

    Returns:
        16 hex digits.
    """
    return hashlib.sha256(json.dumps(['connection', connection]).encode('utf-8')).hexdigest()[:16]


def config_warnings(cfg: Mapping) -> List[str]:
    """Problems worth flagging in the editor; never raises."""
    found: List[str] = []
    # An empty key is the connection mode, not a problem; a set one is checked as before
    if own_key(cfg):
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

    Every setting but the key, the tool namespace and the base URL is each call's:
    the instance reads them with ``read_settings`` from its settings and works
    through a call view of the driver (``MaskyDriver.for_call``), which also holds
    everything the call makes (images, jobs, conversations).

    One IGlobal serves every caller whose resolved configuration is identical,
    possibly in different organizations. That is safe because what it keeps is
    the configuration's: the client is built from the configuration's own key and
    base URL, and the pricing is Masky's public rates, so both are the same for
    every caller that shares it, and no call writes anything here.
    """

    driver: MaskyDriver | None = None
    # Names the Masky account in a caller's node state (own key: a digest of the
    # key and the base URL; connection: of the connection's id), so a caller's
    # live conversation is kept per account
    account: str = ''

    def beginGlobal(self) -> None:
        """Build the account's client and driver, on the node's own key or its connection, and read the public pricing.

        Raises:
            ValueError: Own key: the key is an unfilled placeholder, or the base URL is not https.
            GatewayError: Connection mode, and this engine has no egress proxy.
            NoConnectionError: Connection mode, and the node has no connection: its key read as set
                where the connection was decided (:data:`_SAVED_EMPTY` says what to do).
        """
        from depends import load_depends

        load_depends(__file__)

        # Step 1: the resolved config: the key a secret (a ${ROCKETRIDE_MASKY_KEY}
        # reference resolved per call, no process-env fallback), the base URL an
        # endpoint (env), the tool namespace the control's
        cfg = self.config

        if own_key(cfg):
            client = self._own_key_client(cfg)
        else:
            client = self._connection_client(cfg)
        import rocketlib

        self.driver = MaskyDriver(
            server_name=cfg.serverName,
            client=client,
            is_cancelled=getattr(rocketlib, 'isCancelled', None),
        )
        # One free, unauthenticated pricing read per run, so every later estimate
        # uses Masky's live rates without a request at call time. Never fails start.
        self.driver.load_pricing()

    def _own_key_client(self, cfg: Mapping) -> MaskyClient:
        """Own-key mode, as before the connection existed: check the key and base URL, name the account, build the client."""
        try:
            # A ${ROCKETRIDE_...} placeholder with no saved value must not reach Masky as the key.
            api_key = check_api_key(cfg.apikey)
            base_url = validate_base_url(cfg.baseUrl)
        except ValueError as e:
            warning(str(e))
            raise

        # The account's name for a caller's state, hashed so the key never appears there; the
        # base URL normalized as the client normalizes it, so two spellings of one endpoint are one account
        endpoint = normalize_base_url(base_url)
        self.account = hashlib.sha256(json.dumps([endpoint, api_key]).encode('utf-8')).hexdigest()[:16]

        # The client every caller of this configuration works through
        return MaskyClient(api_key, base_url=base_url)

    def _connection_client(self, cfg: Mapping) -> MaskyClient:
        """Connection mode: the client on the node's connection at the egress proxy; the node holds no key."""
        # Imported here: the stubbed unit suite imports this module without the engine's packages
        from ai.egress.sdk import sdk_requests_session
        from rocketlib.gateway import NoConnectionError

        # The connection's URL and label at the proxy; no key is in either
        try:
            credential = self.server.credential()
        except NoConnectionError as e:
            raise NoConnectionError(_SAVED_EMPTY) from e

        # The base URL is the connection's (its Custom endpoint names another Masky); a
        # changed baseUrl is not read here, so say where it now goes
        if normalize_base_url(str(cfg.baseUrl or '')) != normalize_base_url(''):
            warning(
                "tool_masky: baseUrl is not used on a Masky connection; set the connection's Custom endpoint "
                'to reach another Masky deployment'
            )

        # The account's name for a caller's state, by the connection's stable id
        self.account = account_of(credential.connection)

        # The session sends only to the proxy, adds the label and the engine's token to each
        # request, and raises the proxy's refusal in its words; the proxy writes the key in
        return MaskyClient('', base_url=credential.url, session=sdk_requests_session(credential))

    def endGlobal(self) -> None:
        if self.driver is not None:
            self.driver.close()
        self.driver = None
