# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


import os

from rocketlib import IGlobalBase

from .desearch_search import DesearchSearch


class IGlobal(IGlobalBase):
    """Own the Desearch client for the pipeline run."""

    search: DesearchSearch | None = None

    def beginGlobal(self) -> None:
        """Install the dependencies, fetch the node's Desearch connection and create the client from its key."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

        creds = self.server.credentials('desearch')
        self.search = DesearchSearch(creds.fields['apikey'])

    def endGlobal(self) -> None:
        """Close the client and let it go."""
        search, self.search = self.search, None
        if search is not None:
            search.close()
