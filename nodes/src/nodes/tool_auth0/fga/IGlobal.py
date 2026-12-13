"""Lifecycle for the read-only Auth0 FGA tool node."""

from ai.common.config import Config
from rocketlib import IGlobalBase, OPEN_MODE, warning

from .client import ClientCredentials, FgaClient


def build_client(cfg):
    """Build a client using one configured store, model and read-only principal."""
    endpoint = cfg.get('apiUrl')
    supplier = ClientCredentials(cfg.get('clientId'), cfg.get('clientSecret'), endpoint)
    try:
        client = FgaClient(endpoint, cfg.get('storeId'), cfg.get('modelId'), supplier)
        return client, supplier
    except Exception:
        supplier.close()
        raise


class IGlobal(IGlobalBase):
    """Own a service credential, never an individual employee credential."""

    client = None
    credentials = None

    def beginGlobal(self):
        if self.IEndpoint.endpoint.openMode == OPEN_MODE.CONFIG:
            return
        cfg = Config.getNodeConfig(self.glb.logicalType, self.glb.connConfig)
        self.client, self.credentials = build_client(cfg)

    def validateConfig(self):
        try:
            client, credentials = build_client(Config.getNodeConfig(self.glb.logicalType, self.glb.connConfig))
            credentials.close()
            del client
        except (TypeError, ValueError) as exc:
            warning(str(exc))

    def endGlobal(self):
        if self.credentials is not None:
            self.credentials.close()
        self.credentials = None
        self.client = None
