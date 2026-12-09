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

"""Hotdata node - global (shared) state.

Reads config and builds a REST client: what this configuration determines,
shared by every caller whose resolved configuration is the same.

The node holds no key: its service declares a ``hotdata`` credential, which
the node fetches when the pipeline starts. The client sends the connection's
key and workspace with each request to its Hotdata API
(``https://api.hotdata.dev``, or its Custom endpoint). The bytes of an upload
go straight to the storage host Hotdata names, with no key.

The global keeps the client (no network at construction) and the
shape of the database a caller gets: an existing one the configuration names
(``database_id``, attached, the same for every caller), or a scratch database
of the configured lifetime (``ttl``). A scratch database is the caller's
working area and never lives here: the instance keeps its id in the caller's
node state, finds it again on the caller's next request, and creates it on the
first tool call that needs one (creating one costs money and a pipeline may
never invoke the node). The two gates - raw SQL and destructive loads - are
the node's settings too, held here so a call cannot turn them on. Everything
else a call decides - the table, the description, the caps and the time
budgets - is a parameter the instance reads from its settings, and the record
of appends already loaded is the caller's node state too.

Every scratch database carries a TTL, and the TTL is what deletes it: nothing
tells the node a caller has left. Hotdata documents expiry as best-effort - the
database will not be deleted *before* ``expires_at``, but cleanup may lag.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, Optional

import httpx
from rocketlib import IGlobalBase, debug

from .hotdata_client import DEFAULT_BASE_URL, HotdataClient

#: Seconds each ``ttl`` choice keeps a scratch database alive after its creation
TTL_SECONDS = {'1h': 3600, '24h': 24 * 3600, '7d': 7 * 24 * 3600}


class IGlobal(IGlobalBase):
    """Global state for db_hotdata: the client and the database shape this configuration determines."""

    client: Optional[HotdataClient] = None

    database_id: str = ''
    attached: bool = False
    ttl: str = '24h'
    # Names this configuration's scratch database in a caller's node state: a
    # digest of the connection and the lifetime, so a caller's pipelines on the
    # same connection and lifetime share one database and different ones never do
    area: str = ''

    #: Whether the execute tool may run raw SQL (the node's setting)
    allow_execute: bool = False
    #: Whether load_data may use replace, update or delete (the node's setting)
    allow_destructive_load: bool = False

    def beginGlobal(self) -> None:
        """Fetch the node's Hotdata connection and build the REST client from it; no database is created here.

        What builds the client and the database is read here, and the two
        gates, which are the node's settings: every other setting is a
        per-call parameter.
        """
        # deferred: engine-path imports; a client one caller shares keeps no cookies, and trusts the usual
        # roots, the server's outbound CA and the connection's own CA
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs, httpx_kwargs

        cfg = self.config

        # Step 1: the database: an existing one to attach to, or the lifetime
        # of each caller's scratch database
        self.database_id = cfg.database_id.strip()
        self.attached = bool(self.database_id)
        self.ttl = cfg.ttl

        # The gates are the node's settings, not params: a call cannot turn them on. Fail safe:
        # only an explicit true turns one on; an absent or None value (a config the schema's
        # default did not fill) keeps it off
        self.allow_execute = getattr(cfg, 'allow_execute', None) is True
        self.allow_destructive_load = getattr(cfg, 'allow_destructive_load', None) is True

        # Step 2: the node's Hotdata connection: its key and workspace, and for
        # one of Hotdata's alternate environments its address and private CA
        creds = self.server.credentials('hotdata')
        fields = creds.fields
        # No environment, and the operator's outbound proxy. A connection that names its own CA trusts it and the
        # server's outbound CA only; one naming none trusts the usual roots (certifi's, which httpx otherwise
        # uses) and the server's outbound CA
        ca = str(fields.get('caCertificate') or '')
        api_url = (fields.get('customEndpoint') or DEFAULT_BASE_URL).rstrip('/')
        key = fields['apikey'].strip()
        if key:
            # Every request carries the key as a Bearer header; refused before the client holding it is built
            # when it would cross a network unencrypted, a Hotdata API on this machine excepted
            refuse_key_in_clear(
                api_url, sender='This Hotdata connection', secret='its API key', field='custom endpoint'
            )

        # Step 3: the clients. The API client sends the key and workspace to
        # the connection's Hotdata API; the upload client PUTs to the storage
        # URL an upload names, which carries its own auth, so it sends no key.
        # The retry budget stays the client's default here; a call's own
        # budget (its job_timeout_secs) rides a per-call view
        self.client = HotdataClient(
            http=httpx.Client(
                **connection_httpx_kwargs(ca, base='certifi', pinned=True),
                cookies=no_cookies(),
                base_url=api_url,
                headers={
                    'Authorization': f'Bearer {key}',
                    'X-Workspace-Id': fields['workspace'].strip(),
                },
            ),
            # The storage URL an upload names goes out the same way: the operator's proxy and roots
            uploads=httpx.Client(**httpx_kwargs(), cookies=no_cookies()),
        )

        # Step 4: the name a caller's scratch database of this configuration is
        # kept under: the key, the workspace, the API and the lifetime, hashed
        # so no key appears in the caller's state. A saved database Hotdata
        # says is gone is replaced on use (IInstance._on_database)
        shape = [key, fields['workspace'].strip(), api_url, self.ttl]
        self.area = hashlib.sha256(json.dumps(shape).encode('utf-8')).hexdigest()[:16]

    def attached_database(self) -> Dict[str, Any]:
        """The existing database the configuration names; the same for every caller and never deleted."""
        return {'id': self.database_id, 'default_schema': 'main', 'attached': True}

    def create_database(self) -> Dict[str, Any]:
        """Create a scratch database for a caller, with the configured lifetime.

        Always carries a TTL: it is what deletes the database once its caller
        stops using it, and an engine crash cannot leave it billing forever.
        """
        # Step 1: a fresh name, and the TTL the API applies from now
        name = f'rocketride-{uuid.uuid4().hex[:12]}'
        database = self.client.create_database(name=name, expires_at=self.ttl)

        # Step 2: say which one, for the run's log
        debug(f'db_hotdata: created database {database.get("id", "?")} (ttl {self.ttl})')
        return database

    def endGlobal(self) -> None:
        """Close the control's two clients and let them go; callers' scratch databases end by their own TTL."""
        client, self.client = self.client, None
        if client is not None:
            for transport in (getattr(client, 'http', None), getattr(client, 'uploads', None)):
                if transport is not None:
                    transport.close()
