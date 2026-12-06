# =============================================================================
# RocketRide Engine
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
GitHub tool node - global (shared) state.

Reads the resolved node config: the selected auth branch (PAT or GitHub App)
and an optional credentialMap, with the installation-token caches they carry.
A PAT node with no credentialMap holds no token: its service's credentials
``when`` gives it a GitHub connection, and it reaches GitHub through the egress
proxy, which writes the connection's token into each request. A GitHub App and
a map's rows (with the PAT branch's token for the repositories no row names)
reach GitHub directly.
The default repository, the read-only gate, the tool allowlist, the GraphQL
gate and response cap and the rate-limit retry policy are each call's settings
(``IInstance._options``). The schema validates the scalars; ``node_config``
keeps the semantic checks it cannot express and ``IValidator`` runs the same
readers at save time. Which credential serves a call, and the installation
tokens it mints, live in ``credentials``.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from . import credentials, github_client, node_config

#: What a PAT node with no credential map says when it was given no connection. The server chose
#: its connection from the stored config, where the map reads as set in two cases the node reads
#: as empty: a variable reference (``${NAME}``) whose value is empty, which saving
#: again does not change, and a map saved EMPTY by an older engine, encrypted (the server never
#: decrypts), which saving again leaves unencrypted. The node sees only the resolved value, so it
#: cannot tell the two apart and names the remedy for each.
_SAVED_EMPTY = (
    'tool_github: credentialMap is empty, so this pipe was given no connection. If credentialMap names a '
    'variable that is empty, remove the reference and save the pipe, or give the variable a non-empty map; '
    'if an older version saved the map empty, save the pipe again. With no map, the node needs a GitHub '
    'connection (Settings > Agent Connections)'
)


class IGlobal(IGlobalBase):
    """Global state for tool_github: the credentials and their token caches."""

    # The configured authType field only. The node never reads it to serve a call: a
    # credentialMap can serve calls with the other kind, so every tool asks auth_type_for(repo).
    auth_type: str = 'pat'
    token: str = ''
    app_id: str = ''
    private_key_pem: str = ''
    installation_id: str = ''
    credential_map: credentials.CredentialMap | None = None

    # The node credential: a ConnectionCredential, a PatCredential or an AppCredential. With
    # a credentialMap it is the map's default (or None when the node has none of its own).
    _credential = None

    # True when the node reaches GitHub through its connection (a PAT node with no map).
    on_connection: bool = False

    # The control's requests session at the egress proxy, on the connection only.
    _session = None

    def beginGlobal(self) -> None:
        """Read the auth branch and the map; on the connection, build the session at the egress proxy.

        Raises:
            ValueError: A missing or malformed auth field or map row (``node_config``).
            GatewayError: A PAT node with no map, on an engine with no egress proxy or no connection.
        """
        # The resolved config: the active authType branch flattened beside the
        # options, every scalar typed and ranged by the schema
        cfg = self.config

        auth = node_config.read_auth(cfg)
        self.auth_type = auth['authType']
        self.credential_map = auth.get('credentialMap')
        self._credential = None
        self.on_connection = bool(auth.get('connection'))
        if self.on_connection:
            # Imported here: the stubbed unit suite imports this module without the engine's packages
            from ai.egress.sdk import sdk_requests_session
            from rocketlib import NoConnectionError

            # The connection's URL and label at the proxy; no token is in either. The session
            # sends to the proxy's origin only, adds the label and the engine's token to each
            # request, and raises the proxy's own refusal in its words
            try:
                credential = self.server.credential()
            except NoConnectionError as e:
                # The server chose no connection: it read the map as set where the node reads it
                # empty (a variable that expands to an empty map, or a map an older engine saved
                # empty, encrypted, which the server never decrypts); _SAVED_EMPTY names both remedies
                raise NoConnectionError(_SAVED_EMPTY) from e
            self._session = sdk_requests_session(credential)
            self._credential = credentials.ConnectionCredential(
                github_client.ConnectionRoute(self._session, credential.url)
            )
        elif 'appId' in auth:
            self.app_id = auth['appId']
            self.private_key_pem = auth['privateKeyPem']
            self.installation_id = auth['installationId']
            self._credential = credentials.AppCredential(
                self.app_id, self.private_key_pem, self.installation_id, auth['rawKey']
            )
        elif 'token' in auth:
            self.token = auth['token']
            self._credential = credentials.PatCredential(self.token)

    def endGlobal(self) -> None:
        self.auth_type = 'pat'
        self.token = ''
        self.app_id = ''
        self.private_key_pem = ''
        self.installation_id = ''
        self.credential_map = None
        self._credential = None
        self.on_connection = False
        session, self._session = self._session, None
        if session is not None:
            session.close()
        # The compiled redaction patterns are keyed by the secret sets they were built from;
        # a reused engine process must not keep this pipeline's credentials in that cache.
        github_client._secret_pattern.cache_clear()

    # -----------------------------------------------------------------------
    # Per-call credentials. ``repo`` is the call's repository; ``owner`` is used
    # by organization tools, which have none. Each raises CredentialError, whose
    # message names the repository and never a credential, when nothing serves
    # the call.
    # -----------------------------------------------------------------------

    def _serving(self, repo: str | None, owner: str | None):
        """The credential for a call: the credentialMap's best match, else the node credential.

        When the repository chooses the credential (a map, or a GitHub App that finds its
        installation per repository), a repository that is not exactly ``owner/repo`` is
        refused, so a malformed name can never fall through to a less specific entry.
        """
        if self.credential_map is not None or credentials.finds_installations(self._credential):
            credentials.check_scope(repo, owner)
        if self.credential_map is not None:
            return self.credential_map.match(repo, owner, default=self._credential)
        return self._credential

    def get_token(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """A token for a call on ``repo`` (or ``owner``): the PAT, or a cached or freshly minted installation token."""
        return self._serving(repo, owner).token(repo, owner=owner)

    def drop_token(self, token: str, repo: str | None = None, *, owner: str | None = None) -> bool:
        """Forget ``token`` after GitHub answered 401 to it; True when it was a cached installation token."""
        return self._serving(repo, owner).drop(token)

    def auth_type_for(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """``'pat'`` or ``'app'``: the kind of credential that serves a call on ``repo``."""
        return self._serving(repo, owner).kind

    def app_jwt(self, repo: str | None = None) -> str:
        """A fresh App JWT for the GitHub App that serves ``repo`` (``GET /app`` takes no installation token)."""
        return self._serving(repo, None).jwt()

    def installation_id_for(self, repo: str | None = None) -> str:
        """The installation whose token serves ``repo``: the configured one, or the one found for it."""
        return self._serving(repo, None).installation_for(repo)

    def installation_of(self, token: str, repo: str | None = None) -> str | None:
        """The installation that minted ``token`` among the credentials serving ``repo``, if any."""
        return self._serving(repo, None).installation_of(token)

    def secrets(self) -> tuple[str, ...]:
        """Every credential the node holds or has minted, for redaction: tokens, keys, installation tokens."""
        found = [self.token, self.private_key_pem]
        for holder in (self._credential, self.credential_map):
            if holder is not None:
                found.extend(holder.secrets())
        return tuple(dict.fromkeys(secret for secret in found if secret))
