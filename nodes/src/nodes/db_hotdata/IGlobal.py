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

The node holds no key: its service declares a ``hotdata`` credential, so the
server resolves the connection the caller's levels chose, and the client
reaches Hotdata through the egress proxy, which writes the connection's key
and workspace into each request and sends it to the connection's origin
(``https://api.hotdata.dev``, or its Custom endpoint). The bytes of an upload
go to the storage host Hotdata names through the proxy's open-egress
listener, labelled with this control, so the org's open-egress policy applies.

The global keeps the client (no network at construction) and the
shape of the database a caller gets: an existing one the configuration names
(``database_id``, attached, the same for every caller), or a scratch database
of the configured lifetime (``ttl``). A scratch database is the caller's
working area and never lives here: the instance keeps its id in the caller's
node state, finds it again on the caller's next request, and creates it on the
first tool call that needs one (creating one costs money and a pipeline may
never invoke the node). Everything a call decides - the table, the
description, the gates, the caps and the time budgets - is a parameter the
instance reads from its settings, and the record of appends already loaded is
the caller's node state too.

Every scratch database carries a TTL, and the TTL is what deletes it: nothing
tells the node a caller has left. Hotdata documents expiry as best-effort - the
database will not be deleted *before* ``expires_at``, but cleanup may lag.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, Optional

from rocketlib import IGlobalBase, debug

from ai.egress.client import http_client
from ai.egress.label import parse_label

from .hotdata_client import HotdataClient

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

    def beginGlobal(self) -> None:
        """Build the REST client on the node's connection at the egress proxy; no database is created here.

        Only what builds the client and the database is read here: every
        other setting is a per-call parameter.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        cfg = self.config

        # Step 1: the database: an existing one to attach to, or the lifetime
        # of each caller's scratch database
        self.database_id = cfg.database_id.strip()
        self.attached = bool(self.database_id)
        self.ttl = cfg.ttl

        # Step 2: the connection's URL and label at the proxy; no key and no
        # workspace are in either
        credential = self.server.credential()

        # Step 3: the clients. The API client's base URL is the Hotdata API at
        # the proxy, and its hook adds the label and the engine's token to each
        # request. The upload client reaches the storage host an upload names
        # through the open-egress listener, under this control's label, so the
        # org's open-egress policy applies (with no label only the platform
        # hosts are reached). The retry budget stays the client's default
        # here; a call's own budget (its job_timeout_secs) rides a per-call view
        self.client = HotdataClient(
            http=http_client(credential),
            uploads=self.server.http(None, label=parse_label(credential.key)),
        )

        # Step 4: the name a caller's scratch database of this configuration is
        # kept under: a digest of the connection, by its stable id (R377: the
        # same across its edits and key rotations, another for another
        # connection, no secret), and the lifetime, as the key and workspace
        # kept it apart before. A server that names no connection gives '':
        # then exactly the lifetime-only key, and a saved database Hotdata says
        # is gone is replaced on use (IInstance._on_database)
        connection = credential.connection
        shape = ['hotdata', connection, self.ttl] if connection else ['hotdata', self.ttl]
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
