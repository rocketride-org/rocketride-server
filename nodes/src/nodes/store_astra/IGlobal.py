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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
from typing import Any, Dict, Mapping

from ai.common.store import StoreGlobalBase


class IGlobal(StoreGlobalBase):
    """The Data API database of one caller, opened on the node's ``astra`` connection, and the stores on it."""

    serverName: str = 'astra'

    CREDENTIAL_TYPE = 'astra'

    # Its connection lists the collections it may reach, and a call names one
    CREDENTIAL_TARGET = 'collection'

    def _build_client(self, creds: Any) -> Any:
        """Open the database handle from the connection's endpoint and application token; astrapy sends nothing for it."""
        from astrapy import DataAPIClient

        # Before the first handle is made: astrapy builds the HTTP clients itself, one per handle
        _clients_ignore_the_environment()
        return DataAPIClient().get_database(creds.fields['url'], token=creds.fields['applicationToken'])

    def _close_client(self, client: Any) -> None:
        """Close the database handle's HTTP client, after its stores closed theirs; a client that fails to close is let go."""
        from .astra_db import close_handle

        try:
            close_handle(client)
        except Exception as e:  # noqa: BLE001 - nothing more can be done with a client that will not close
            from rocketlib import warning

            warning(f'A vector store client did not close cleanly: {e}')

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's database handle."""
        from .astra_db import Store

        return Store(logical_type, config, bag, client)


class _NoEnvHttpx:
    """``httpx`` as astrapy's commander sees it: the clients it builds read nothing from the environment."""

    def __init__(self, httpx: Any) -> None:
        self._httpx = httpx

    def __getattr__(self, name: str) -> Any:
        """Everything but the two client classes is httpx's own."""
        return getattr(self._httpx, name)

    def Client(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - httpx's own name, which astrapy calls
        """An httpx client that follows no proxy the environment names."""
        return self._httpx.Client(*args, **{**kwargs, 'trust_env': False})

    def AsyncClient(self, *args: Any, **kwargs: Any) -> Any:  # noqa: N802 - httpx's own name
        """The async client, which the node never sends on, held to the same rule."""
        return self._httpx.AsyncClient(*args, **{**kwargs, 'trust_env': False})


def _clients_ignore_the_environment() -> None:
    """
    Hold the HTTP clients astrapy builds for itself to the connection alone, never the engine's environment.

    Every other converted node passes ``trust_env=False`` where it builds its
    own client. astrapy builds its own and takes none from its caller: one per
    handle, inside the commander that carries that handle's requests, so the
    database handle has a client and every collection handle another. Left
    alone, each would follow an ``HTTP_PROXY`` or ``HTTPS_PROXY`` named in the
    engine's environment and send the caller's token there.

    So the commander's module is given an ``httpx`` whose clients are built
    with ``trust_env=False``, which covers every handle astrapy makes after
    it. It is done once per process, before the first handle is opened.
    """
    from astrapy.utils import api_commander

    if not isinstance(api_commander.httpx, _NoEnvHttpx):
        api_commander.httpx = _NoEnvHttpx(api_commander.httpx)
