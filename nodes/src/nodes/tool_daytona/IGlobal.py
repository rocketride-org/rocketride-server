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

"""
Daytona tool node - global (shared) state.

Reads the Daytona API key from the resolved node config, or, with none of the
node's own, from its Daytona connection, and creates a Daytona client (held on
the instance): what this configuration determines, shared by every caller whose
resolved configuration is the same. The sandbox is never kept here. It is the
caller's working area: the instance finds it again by the id kept in the
caller's node state, or creates it on the first tool call that needs one, and
holds it for one request. Daytona deletes it once it has been idle for the
auto-stop interval. Tool logic lives on IInstance via @tool_function.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.parse

from rocketlib import IGlobalBase, debug

from ai.common.utils import refuse_key_in_clear, refuse_url_userinfo
from depends import depends

# daytona is imported at module scope, so the requirements are installed before
# that happens. This module is only imported on the run path (config mode
# imports the validator alone), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from daytona import CreateSandboxFromSnapshotParams, Daytona, DaytonaConfig, DaytonaNotFoundError, Sandbox
from daytona.code_toolbox.sandbox_js_code_toolbox import SandboxJsCodeToolbox
from daytona.code_toolbox.sandbox_python_code_toolbox import SandboxPythonCodeToolbox
from daytona.code_toolbox.sandbox_ts_code_toolbox import SandboxTsCodeToolbox

# The SDK's command builder for each sandbox language. A sandbox found again by
# id comes back with the Python one whatever its language (Daytona.get, SDK
# 0.140.0), so run_code builds its command from the configured language instead.
_TOOLBOXES = {
    'python': SandboxPythonCodeToolbox,
    'javascript': SandboxJsCodeToolbox,
    'typescript': SandboxTsCodeToolbox,
}

#: Daytona's cloud API, the SDK's own default endpoint (daytona/_sync/daytona.py, SDK 0.140.0).
DEFAULT_API_URL = 'https://app.daytona.io/api'

#: The credential type a node with no API key of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'daytona'


def _endpoint_of(api_url: str) -> tuple:
    """
    The API a URL names, for comparing two spellings: scheme (https when none) and host in any case, the default port
    as none, the path without its trailing slash; empty is Daytona's cloud API.
    """
    url = api_url.strip() or DEFAULT_API_URL
    if '://' not in url:
        url = f'https://{url}'
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return (url,)
    scheme = parts.scheme.lower()
    if port == {'https': 443, 'http': 80}.get(scheme):
        port = None
    return (scheme, (parts.hostname or '').lower(), port, parts.path.rstrip('/'))


class IGlobal(IGlobalBase):
    """Global state for tool_daytona: the client and the sandbox shape this configuration determines."""

    client: Daytona | None = None
    # The creation arguments of a caller's sandbox; the schema supplies the
    # defaults and the ranges, so the values arrive validated. The
    # per-execution bounds (exec_timeout_secs, max_output_chars) are
    # parameters: the instance reads them from self.settings on every call.
    snapshot: str = ''
    language: str = 'python'
    auto_stop_minutes: int = 5
    # Builds the run_code command for the configured language
    toolbox: object | None = None
    # Names this configuration's sandbox in a caller's node state: a digest of
    # the account and the sandbox shape, so a caller's pipelines with the same
    # Daytona settings share one sandbox and different settings never do
    area: str = ''

    def beginGlobal(self) -> None:
        """
        Read the resolved config and build the client; no sandbox is created here.

        Raises:
            ValueError: The node has no API key and no Daytona connection could be had (the server's words), the
                connection's key is empty, or an API URL or Target Region of the node's own disagrees with the
                connection. Never quotes the key.
            CleartextCredentialError: The API URL is http:// to a server that is not this machine; no client is built.
            ValueError: The API URL carries a user name or password before its host; no client is built.
        """
        cfg = self.config

        # Step 1: the key, the endpoint and the region: the node's own, or, with no key of its own (empty once
        # resolved, as the services.json "when" reads it), its Daytona connection's. The client built on them
        # below is held on this instance and dropped in endGlobal
        apikey = str(cfg.apikey or '').strip()
        api_url = str(cfg.api_url or '').strip()
        target = str(cfg.target or '').strip()
        on_connection = not apikey
        if on_connection:
            apikey, api_url, target = self._fetch_connection(api_url, target)

        # Step 2: the sandbox's creation arguments
        self.snapshot = str(cfg.snapshot or '').strip()
        self.language = cfg.language
        # auto_stop_interval=0 would disable the inactivity stop entirely; the
        # schema minimum of 1 minute keeps an abandoned sandbox shutting down.
        self.auto_stop_minutes = cfg.auto_stop_minutes

        # Step 3: the client, always given the endpoint: the node's, or Daytona's own
        # cloud API when it is blank, since an SDK given no endpoint reads it from
        # DAYTONA_API_URL or DAYTONA_SERVER_URL. The region goes only when configured:
        # the SDK has no default region, and none means the organization's default.
        # With no region the SDK still opens its environment fallback (SDK 0.140.0,
        # _sync/daytona.py:132-152), but the node's key and endpoint win there, so
        # only DAYTONA_TARGET can reach it, and only when the operator passes it to
        # tasks (RR_SUBPROCESS_ENV). Its .env and .env.local reads load nothing:
        # environs' read_env loads through python-dotenv's load_dotenv, which returns
        # at once under PYTHON_DOTENV_DISABLED, set for every task (task_engine's
        # CONST_DOTENV_DISABLED_ENV)
        config_kwargs = {'api_key': apikey, 'api_url': api_url or DEFAULT_API_URL}
        # The SDK sends the key with every request: over plain http:// it is readable in transit, so only a
        # Daytona on this machine (how the node is run in development) may take it unencrypted. Checked here,
        # before the SDK is handed the key; a connection's API URL as the node's own
        sender = 'This Daytona connection' if on_connection else 'The Daytona node'
        # A login written into the API URL (https://user:pass@host) would be sent and printed with it: refused, on
        # either path
        refuse_url_userinfo(config_kwargs['api_url'], sender=sender, field='API URL')
        refuse_key_in_clear(config_kwargs['api_url'], sender=sender, secret='its API key', field='API URL')
        if target:
            config_kwargs['target'] = target
        self.client = Daytona(DaytonaConfig(**config_kwargs))

        # Step 4: the run_code command builder, and the name a caller's sandbox
        # of this configuration is kept under: the account and every creation
        # argument, hashed, so no key or URL appears in the caller's state
        self.toolbox = _TOOLBOXES[self.language]()
        shape = [apikey, api_url, target, self.snapshot, self.language, self.auto_stop_minutes]
        self.area = hashlib.sha256(json.dumps(shape).encode('utf-8')).hexdigest()[:16]

    def _fetch_connection(self, node_api_url: str, node_target: str) -> tuple[str, str, str]:
        """
        The Daytona connection's API key, API URL and region, fetched from the server for this control.

        The key goes only to the connection's API URL (Daytona's cloud API when it names none). An API URL set on the
        node beside a connection is refused rather than either one silently deciding where the key goes; the node's
        default (blank, or Daytona's cloud API in any spelling) is no setting of its own. The region is the
        connection's when it names one (a key scoped to a region), the node's own Target Region otherwise; a node
        Target Region that differs from the connection's is refused, as neither may silently decide where the
        sandboxes run.

        Args:
            node_api_url: The node's API URL as resolved, stripped.
            node_target: The node's Target Region as resolved, stripped.

        Returns:
            ``(apikey, api_url, target)``, each stripped; the API URL empty when the connection names none (the
            client is then given Daytona's cloud API), the region empty when neither names one.

        Raises:
            ValueError: An API URL of the node's own beside the connection, no connection to be had (the server's
                words, and what to do), a connection whose key is empty, or a node Target Region other than the
                connection's. Never quotes the key.
        """
        # Step 1: where the key goes is the connection's to say
        if _endpoint_of(node_api_url) != _endpoint_of(DEFAULT_API_URL):
            raise ValueError(
                "Daytona runs on a Daytona connection, so its API URL is the connection's; clear the node's API URL "
                'and set it on the connection instead'
            )

        # Step 2: the connection, refused in the server's words with what to do
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f"Daytona has no API key of its own, and no Daytona connection could be had ({e}); set the node's API "
                'key, or choose a connection for this node in its settings, or add one under Settings > Agent '
                'Connections'
            ) from None
        apikey = str(fields.get('apikey') or '').strip()
        if not apikey:
            raise ValueError("Daytona: the Daytona connection's API key is empty")

        # Step 3: the region: a key scoped to one runs its sandboxes there and nowhere else
        target = str(fields.get('target') or '').strip()
        if target and node_target and target.lower() != node_target.lower():
            raise ValueError(
                "Daytona runs on a Daytona connection whose key is scoped to a region of its own, and the node's "
                "Target Region is another; clear the node's Target Region or set it to the connection's"
            )
        return apikey, str(fields.get('api_url') or '').strip(), target or node_target

    def create_sandbox(self) -> Sandbox:
        """Create a sandbox of this configuration's shape, for a caller.

        Ephemeral with auto-stop: Daytona stops it after ``auto_stop_minutes``
        idle and, being ephemeral, deletes it then. That is what ends a
        caller's sandbox: nothing tells the node a caller has left.
        """
        # Step 1: the creation arguments; the snapshot only when one is configured
        params_kwargs = {
            'ephemeral': True,
            'auto_stop_interval': self.auto_stop_minutes,
            'language': self.language,
        }
        if self.snapshot:
            params_kwargs['snapshot'] = self.snapshot

        # Step 2: create it and say which one, for the run's log
        sandbox = self.client.create(CreateSandboxFromSnapshotParams(**params_kwargs))
        debug(f'tool_daytona: created sandbox {getattr(sandbox, "id", "?")}')
        return sandbox

    def find_sandbox(self, sandbox_id: str) -> Sandbox | None:
        """The sandbox ``sandbox_id`` names when it is still running, else None.

        A sandbox in any other state is treated as gone: an ephemeral sandbox
        that stopped is being deleted, and one that failed is no working area.
        """
        # Step 1: look it up by id; Daytona answers not found once it is deleted
        try:
            sandbox = self.client.get(sandbox_id)
        except DaytonaNotFoundError:
            return None

        # Step 2: only a started sandbox is reused
        return sandbox if getattr(sandbox, 'state', None) == 'started' else None

    def endGlobal(self) -> None:
        """Drop the client; callers' sandboxes are not this configuration's to delete."""
        self.client = None
        self.toolbox = None
