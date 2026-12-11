# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


import os
from pathlib import Path

from ai.common.config import Config, check_credential_resolved
from rocketlib import IGlobalBase, OPEN_MODE, warning

from .desearch_search import DesearchSearch


class IGlobal(IGlobalBase):
    """Validate credentials and own the search backend for the pipeline run."""

    search: DesearchSearch | None = None

    def _get_settings(self) -> tuple[str, int]:
        provider = self.glb.logicalType
        conn_config = self.glb.connConfig
        try:
            config = Config.getNodeConfig(provider, conn_config)
        except Exception:
            raise ValueError('Desearch configuration could not be read') from None
        configured_key = config['apikey']
        if not isinstance(configured_key, str):
            raise ValueError('Desearch API key must be a string')
        apikey = configured_key.strip() or os.environ.get('ROCKETRIDE_DESEARCH_KEY', '').strip()
        check_credential_resolved(provider, 'apikey', apikey, conn_config)
        if not apikey:
            raise ValueError('Desearch API key is required')
        start = config['start']
        if type(start) is not int or not 0 <= start <= 100:
            raise ValueError('Desearch result offset must be an integer from 0 to 100')
        return apikey, start

    def beginGlobal(self) -> None:
        """Initialize the backend in execution mode."""
        if self.IEndpoint.endpoint.openMode == OPEN_MODE.CONFIG:
            return

        apikey, start = self._get_settings()

        from depends import depends

        depends(str(Path(__file__).with_name('requirements.txt')))
        self.search = DesearchSearch(apikey, start)

    def validateConfig(self) -> None:
        """Report configuration errors without making a request."""
        try:
            self._get_settings()
        except ValueError as exc:
            warning(str(exc))

    def endGlobal(self) -> None:
        """Release the run's credentials and search settings."""
        self.search = None
