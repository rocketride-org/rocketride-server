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

The node always reaches GitHub on its GitHub connection: beginGlobal fetches it
(``self.server.credentials('github')``) and holds what it holds for the run: the
GitHub it reaches (its API URL, GitHub.com or a GitHub Enterprise Server, which
every request goes to) and, by the connection's credential mode, a personal
access token or a GitHub App with the installation-token caches it carries. The
read-only gate, the tool allowlist, the GraphQL mutation gate and
the rate-limit retry policy are the node's configuration, read here once
(``node_config.read_control_options``): each widens what a call may do with
the credential, so no call can change them. The default repository and the
GraphQL response cap are each call's settings (``IInstance._options``). The
schema validates the scalars; ``node_config`` keeps the semantic checks it
cannot express and ``IValidator`` runs the option readers at save time. The
installation tokens a GitHub App mints live in ``credentials``.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from ai.common.utils import no_cookie_session

from . import credentials, github_client, node_config


class IGlobal(IGlobalBase):
    """Global state for tool_github: its connection's credential and its token caches."""

    # The connection's credential: a PatCredential or an AppCredential, held from start to end.
    _credential = None

    #: The connection's GitHub (its REST base and GraphQL endpoint), which every request goes to; None outside a run
    api: github_client.Api | None = None

    # This control's compiled redaction patterns, built in beginGlobal and dropped in endGlobal.
    redactor: github_client.Redactor | None = None

    #: The one HTTP session this control's requests go through; built at start, closed at end.
    session = None

    #: Whether every write, and every GraphQL mutation, is refused (the node's setting); on until the start reads it
    read_only: bool = True
    #: The tools the node publishes and accepts calls for; empty means every tool (the node's setting)
    tools: frozenset = frozenset()
    #: Whether graphql may run a mutation when read-only mode is off (the node's setting)
    graphql_allow_mutations: bool = False
    #: How long, and how often, a call waits out a GitHub rate limit (the node's settings)
    retry_policy: github_client.RetryPolicy = github_client.RetryPolicy()

    def beginGlobal(self) -> None:
        """Read the gates, the allowlist and the retry policy; fetch the GitHub connection's credential.

        Raises:
            ValueError: An allowlist naming a tool this node does not implement, a retry
                setting out of its range, or a connection whose API URL is not an https or
                http base URL or whose credential mode does not hold one well-formed
                credential (``node_config``).
        """
        # The resolved config: the node's options, every scalar typed and ranged by the schema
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

        self._credential = None
        self.api = None
        # This control's own redaction patterns, built from its own secrets as they appear and
        # dropped in endGlobal: nothing of one caller's is held where another caller can reach it
        self.redactor = github_client.Redactor()
        # The one HTTP session every request of this control goes through. It reads nothing from
        # the engine's environment and keeps no cookie, through a redirect as well as between
        # calls, which the session requests builds for a single call does neither of.
        self.session = no_cookie_session()
        # What follows can raise -- the credential call reaches the server, and a connection that
        # does not hold one well-formed credential is refused. A start that raises never reaches
        # endGlobal, so the session opened above would be left for the interpreter to collect,
        # holding its connections until it did.
        try:
            # The connection's fields: its API URL, and its credential mode's fields (a personal
            # access token, or a GitHub App), as the mode it states says
            auth = node_config.read_connection(self.server.credentials('github').fields)
            api = auth['api']
            if auth['kind'] == 'app':
                self._credential = credentials.AppCredential(
                    auth['appId'], auth['privateKeyPem'], auth['installationId'], auth['rawKey'], self.session, api
                )
            else:
                self._credential = credentials.PatCredential(auth['token'])
            self.api = api
        except BaseException:
            session, self.session = self.session, None
            session.close()
            raise

    def endGlobal(self) -> None:
        # The control's gates go with it, back to the narrow defaults; its retry policy is dropped
        self.read_only = True
        self.tools = frozenset()
        self.graphql_allow_mutations = False
        self.retry_policy = None
        self._credential = None
        self.api = None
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
    # message names the repository and never a credential, when the GitHub App
    # cannot serve the call.
    # -----------------------------------------------------------------------

    def _serving(self, repo: str | None, owner: str | None):
        """The connection's credential for a call.

        When the repository chooses the installation (a GitHub App that finds its
        installation per repository), a repository that is not exactly ``owner/repo`` is
        refused before it can reach the lookup.
        """
        if credentials.finds_installations(self._credential):
            credentials.check_scope(repo, owner)
        return self._credential

    def get_token(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """A token for a call on ``repo`` (or ``owner``): the PAT, or a cached or freshly minted installation token."""
        return self._serving(repo, owner).token(repo, owner=owner)

    def drop_token(self, token: str, repo: str | None = None, *, owner: str | None = None) -> bool:
        """Forget ``token`` after GitHub answered 401 to it; True when it was a cached installation token."""
        return self._serving(repo, owner).drop(token)

    def auth_type_for(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """``'pat'`` or ``'app'``: the kind of credential the connection holds."""
        return self._serving(repo, owner).kind

    def app_jwt(self, repo: str | None = None) -> str:
        """A fresh App JWT for the connection's GitHub App (``GET /app`` takes no installation token)."""
        return self._serving(repo, None).jwt()

    def installation_id_for(self, repo: str | None = None) -> str:
        """The installation whose token serves ``repo``: the configured one, or the one found for it."""
        return self._serving(repo, None).installation_for(repo)

    def installation_of(self, token: str, repo: str | None = None) -> str | None:
        """The installation that minted ``token``, if the connection's GitHub App did."""
        return self._serving(repo, None).installation_of(token)

    def secrets(self) -> tuple[str, ...]:
        """Every credential the node holds or has minted, for redaction: the token, the key, installation tokens."""
        if self._credential is None:
            return ()
        return tuple(dict.fromkeys(secret for secret in self._credential.secrets() if secret))
