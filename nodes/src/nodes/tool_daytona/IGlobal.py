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

Reads the Daytona API key from the resolved node config and creates a Daytona
client: what this configuration determines, shared by every caller whose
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

from rocketlib import IGlobalBase, debug

from ai.common.utils import refuse_key_in_clear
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
            Exception: The node has no API key.
            CleartextCredentialError: The API URL is http:// to a server that is not this machine; no client is built.
        """
        cfg = self.config

        # Step 1: the key reaches the node through its config (a
        # ${ROCKETRIDE_DAYTONA_APIKEY} reference resolved per call); the schema
        # marks it required
        apikey = str(cfg.apikey or '').strip()
        if not apikey:
            raise Exception("Daytona: no API key: set the node's API key.")

        # Step 2: the endpoint and region, and the sandbox's creation arguments
        api_url = str(cfg.api_url or '').strip()
        target = str(cfg.target or '').strip()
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
        # before the SDK is handed the key
        refuse_key_in_clear(config_kwargs['api_url'], sender='The Daytona node', secret='its API key', field='API URL')
        if target:
            config_kwargs['target'] = target
        self.client = Daytona(DaytonaConfig(**config_kwargs))

        # Step 4: the run_code command builder, and the name a caller's sandbox
        # of this configuration is kept under: the account and every creation
        # argument, hashed, so no key or URL appears in the caller's state
        self.toolbox = _TOOLBOXES[self.language]()
        shape = [apikey, api_url, target, self.snapshot, self.language, self.auto_stop_minutes]
        self.area = hashlib.sha256(json.dumps(shape).encode('utf-8')).hexdigest()[:16]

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
