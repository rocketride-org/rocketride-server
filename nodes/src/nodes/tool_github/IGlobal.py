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
A PAT node with no credentialMap takes its token from its GitHub connection:
its service's credentials ``when`` gives it one, and beginGlobal fetches it
(``self.server.credentials('github')``). A GitHub App and a map's rows (with
the PAT branch's token for the repositories no row names) keep their settings
in the pipe's config. Every credential reaches GitHub directly.
The read-only gate, the tool allowlist, the GraphQL mutation gate and the
rate-limit retry policy are the node's configuration too, read here once
(``node_config.read_control_options``): each widens what a call may do with
the credential, so no call can change them. The default repository and the
GraphQL response cap are each call's settings (``IInstance._options``). The
schema validates the scalars; ``node_config`` keeps the semantic checks it
cannot express and ``IValidator`` runs the same readers at save time. Which credential serves a call, and the installation
tokens it mints, live in ``credentials``.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from ai.common.utils import no_cookie_session

from . import credentials, github_client, node_config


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

    # The node credential: a PatCredential or an AppCredential. With
    # a credentialMap it is the map's default (or None when the node has none of its own).
    _credential = None

    # True when the node's token is its GitHub connection's (a PAT node with no map).
    on_connection: bool = False

    # This control's compiled redaction patterns, built in beginGlobal and dropped in endGlobal.
    redactor: github_client.Redactor | None = None

    #: The one HTTP session this control's requests go through; built at start, closed at end.
    session = None

    #: The GitHub API every request goes to: the connection's, or the node's setting; github.com when
    #: neither names one. Set at start: a request before it, or after the end, is refused
    api_url: str | None = None

    #: Whether every write, and every GraphQL mutation, is refused (the node's setting); on until the start reads it
    read_only: bool = True
    #: The tools the node publishes and accepts calls for; empty means every tool (the node's setting)
    tools: frozenset = frozenset()
    #: Whether graphql may run a mutation when read-only mode is off (the node's setting)
    graphql_allow_mutations: bool = False
    #: How long, and how often, a call waits out a GitHub rate limit (the node's settings)
    retry_policy: github_client.RetryPolicy = github_client.RetryPolicy()

    def beginGlobal(self) -> None:
        """Read the gates, the allowlist, the retry policy, the auth branch and the map; fetch a connection's token.

        Raises:
            ValueError: A missing or malformed auth field or map row, an allowlist naming a tool
                this node does not implement, or a retry setting out of its range (``node_config``).
        """
        # The resolved config: the active authType branch flattened beside the
        # options, every scalar typed and ranged by the schema
        cfg = self.config

        # The node's settings, not params: a call cannot widen them. Read before any
        # credential is touched, so a bad value fails the start with nothing opened
        from .IInstance import validate_tool_names

        options = node_config.read_control_options(cfg)
        self.read_only = options['readOnly']
        self.tools = validate_tool_names(options['tools'])
        self.graphql_allow_mutations = options['graphqlAllowMutations']
        self.retry_policy = github_client.RetryPolicy(
            budget_seconds=options['rateLimitBudgetSeconds'], max_retries=options['rateLimitMaxRetries']
        )
        self.api_url = options['apiUrl'] or github_client.BASE_URL

        auth = node_config.read_auth(cfg)
        self.auth_type = auth['authType']
        self.credential_map = auth.get('credentialMap')
        self._credential = None
        # This control's own redaction patterns, built from its own secrets as they appear and
        # dropped in endGlobal: nothing of one caller's is held where another caller can reach it
        self.redactor = github_client.Redactor()
        # The one HTTP session every request of this control goes through. It reads nothing from
        # the engine's environment and keeps no cookie, through a redirect as well as between
        # calls, which the session requests builds for a single call does neither of.
        self.session = no_cookie_session()
        # The map's App rows were built while the configuration was read, with no control to own a
        # session; they get this one, so their mints and installation lookups ride it too
        if self.credential_map is not None:
            self.credential_map.send_on(self.session, self.api_url)
        self.on_connection = bool(auth.get('connection'))
        # What follows can raise -- the credential call reaches the server, and a connection whose
        # fields are not what this node expects raises on the lookup. A start that raises never
        # reaches endGlobal, so the session opened above would be left for the interpreter to
        # collect, holding its connections until it did.
        try:
            if self.on_connection:
                # The connection's fields, as stored: its personal access token
                creds = self.server.credentials('github')
                self.token = creds.fields['pat']
                # The connection decides where its token goes; a node API URL naming another is refused
                self.api_url = node_config.connection_api_url(creds.fields, options['apiUrl'])
                self._credential = credentials.PatCredential(self.token)
            elif 'appId' in auth:
                self.app_id = auth['appId']
                self.private_key_pem = auth['privateKeyPem']
                self.installation_id = auth['installationId']
                self._credential = credentials.AppCredential(
                    self.app_id, self.private_key_pem, self.installation_id, auth['rawKey'], self.session, self.api_url
                )
            elif 'token' in auth:
                self.token = auth['token']
                self._credential = credentials.PatCredential(self.token)
        except BaseException:
            session, self.session = self.session, None
            self.api_url = None
            # The map's rows were handed this session above; say so explicitly rather than leave
            # them holding one that is about to be closed
            if self.credential_map is not None:
                self.credential_map.send_on(None, None)
            session.close()
            raise

    def endGlobal(self) -> None:
        # The control's gates go with it, back to the narrow defaults; its retry policy is dropped
        self.read_only = True
        self.tools = frozenset()
        self.graphql_allow_mutations = False
        self.retry_policy = None
        self.api_url = None
        self.auth_type = 'pat'
        self.token = ''
        self.app_id = ''
        self.private_key_pem = ''
        self.installation_id = ''
        self.credential_map = None
        self._credential = None
        self.on_connection = False
        # The compiled patterns are keyed by the secret sets they were built from, so they go with
        # the control they belong to: this one's, and no other caller's
        redactor, self.redactor = self.redactor, None
        if redactor is not None:
            redactor.clear()
        # The session is this control's too, and its connections go with it
        session, self.session = self.session, None
        if session is not None:
            session.close()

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
