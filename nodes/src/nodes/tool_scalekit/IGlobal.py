# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Shared Scalekit connection."""

import httpx
from rocketlib import IGlobalBase

from .scalekit_client import AgentKit, required


class IGlobal(IGlobalBase):
    """Own one credential-bound client for the pipeline run."""

    client = None

    def beginGlobal(self):
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        fields = self.server.credentials('scalekit').fields
        url = httpx.URL(required(fields.get('environmentUrl'), 'environmentUrl'))
        if url.scheme != 'https' or not url.host or url.userinfo or url.path != '/' or url.query or url.fragment:
            raise ValueError('environmentUrl must be an HTTPS origin')
        http = httpx.Client(base_url=url, cookies=no_cookies(), **httpx_kwargs())
        try:
            self.client = AgentKit(self.config, fields, http)
        except Exception:
            http.close()
            raise

    def endGlobal(self):
        client, self.client = self.client, None
        if client is not None:
            client.http.close()
