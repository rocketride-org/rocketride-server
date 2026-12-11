# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
xTrace Memory node - global (per-pipe) state.

Holds the control's HTTP client on the node's xTrace connection, and the
shared part of the memory scope: the group ids and the agent and app ids are
the node's settings, read here; a call does not set them. Whose memory a call
stores and recalls is the call's caller, never a setting, and the ingest and
recall options are each call's settings (both in ``IInstance._call_options``).

The node fetches its key, org id and endpoint when the pipeline starts.
"""

from __future__ import annotations

from typing import List, Optional

import httpx

from rocketlib import ConfigError, IGlobalBase

#: The refusal of a pipeline that still sets the retired User id
USER_ID_RETIRED = (
    "xTrace Memory no longer takes a User id: each caller's memory is kept under their own user; remove the setting"
)

#: xTrace's regions; a connection's custom endpoint is used in their place
XTRACE_REGIONS = {
    'production': 'https://api.production.xtrace.ai',
    'staging': 'https://api.staging.xtrace.ai',
}


def split_group_ids(raw: object) -> List[str]:
    """Accept a comma-separated string or a list and return a clean id list."""
    if isinstance(raw, list):
        return [str(g).strip() for g in raw if str(g).strip()]
    if isinstance(raw, str):
        return [g.strip() for g in raw.split(',') if g.strip()]
    return []


class IGlobal(IGlobalBase):
    """Global state for xtrace_memory: the connection's HTTP client and the node's shared memory scope."""

    client: Optional[httpx.Client] = None
    #: The shared groups every call stores into and recalls from: the node's setting
    group_ids: tuple = ()
    #: The agent scope stamped on what is stored and narrowing every recall: the node's setting
    agent_id: str = ''
    #: The app scope stamped on what is stored and narrowing every recall: the node's setting
    app_id: str = ''

    def beginGlobal(self) -> None:
        """
        Read the node's memory scope, fetch its xTrace connection and build the HTTP client from its fields.

        A custom endpoint's CA, when the connection names one, is trusted beside the usual roots.

        Raises:
            ConfigError: The stored config does not fit the schema (an ingest
                timeout or recall limit out of range, a recall mode not listed),
                or it sets the retired User id.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        # The resolved config, read first: a stored value off the schema stops the
        # node at start, as it did before the connection
        config = self.config

        # The retired User id: the schema still declares it (hidden) so a pipeline saved with the old empty value
        # starts; a value would mean the person expects one user's memory for every caller, which the node no longer
        # keeps, so it is refused rather than ignored. The value is not quoted: it is that person's id
        if str(config.get('user_id') or '').strip():
            raise ConfigError(USER_ID_RETIRED)

        # The groups and the agent and app ids are the node's setting, not a param: a call does not set them.
        # The user is not among them: it is each call's caller. An absent or None value is no scope on that axis
        self.group_ids = tuple(split_group_ids(config.get('group_ids')))
        self.agent_id = str(config.get('agent_id') or '').strip()
        self.app_id = str(config.get('app_id') or '').strip()

        # The key and org id go on every request; each request sends its own
        # timeout (IInstance._REQUEST_TIMEOUT)
        creds = self.server.credentials('xtrace')
        fields = creds.fields
        custom = str(fields.get('customEndpoint') or '').strip()
        base_url = custom or XTRACE_REGIONS[fields.get('region') or 'production']
        # A custom endpoint's own CA; xTrace's regions hold public certificates, so with none it is not used
        ca = str(fields.get('caCertificate') or '').strip() if custom else ''
        if fields['apikey']:
            # The key crossing a network unencrypted is refused before a client holds it; an xTrace on this machine
            # (an emulator in development) is excepted: the rule every node keeps. Only a custom endpoint can be http://
            refuse_key_in_clear(
                base_url, sender='This xTrace connection', secret='its API key', field='custom endpoint'
            )
        self.client = httpx.Client(
            # certifi's roots, which httpx verified with before, with the server's outbound CA and the connection's
            # own beside them
            **connection_httpx_kwargs(ca, base='certifi'),
            cookies=no_cookies(),
            base_url=base_url.rstrip('/'),
            headers={'x-api-key': fields['apikey'], 'X-Org-Id': fields['orgId']},
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
