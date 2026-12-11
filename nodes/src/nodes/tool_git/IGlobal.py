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
Git tool node - global (shared) state.

Reads the resolved node config (repo path/URL and the selected authentication
branch): what this configuration determines, shared by every caller whose
resolved configuration is the same. It holds no repository. The working tree
is one request's: the instance clones the configured remote URL (or the
agent's ``clone`` / ``init`` creates one) into a temporary folder of its own,
uses it for that request's tool calls and deletes it when the request ends. A
clone on one engine's disk cannot be reached from another request or engine,
so nothing of it is kept. A configured local path is opened in place by each
request and never deleted.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse

from rocketlib import IGlobalBase

from .git_repo import GitError, GitRepo, scrub_credentials


# ---------------------------------------------------------------------------
# Filesystem cleanup helpers
# ---------------------------------------------------------------------------


def _force_writable_then_retry(func: Callable[..., Any], path: str, exc_info: Any) -> None:
    """Clear the read-only bit on *path* and retry *func* - rmtree onerror/onexc handler.

    libgit2 leaves pack files in ``.git/objects/pack/`` read-only on Windows, so a
    plain ``shutil.rmtree`` (or ``ignore_errors=True``) leaves orphan temp dirs in
    ``%TEMP%/rocketride_git_*``. Re-chmod and retry so the worktree is fully removed.
    """
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        # Best-effort - don't let cleanup failures break the pipeline.
        pass


def _rmtree(path: str) -> None:
    """Remove *path* recursively, defeating Windows read-only attributes."""
    # Python 3.12 renamed onerror -> onexc; support both signatures.
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_writable_then_retry)
    else:
        shutil.rmtree(path, onerror=_force_writable_then_retry)


# ---------------------------------------------------------------------------
# IGlobal - what the configuration determines
# ---------------------------------------------------------------------------


class IGlobal(IGlobalBase):
    """Global state for tool_git: the repository location and the credentials this configuration determines."""

    repo_path: str = ''
    auth_type: str = 'none'
    username: str = ''
    token: str = ''
    ssh_key: str = ''
    ssh_passphrase: str = ''
    #: The Git connection's origin (``ai.common.utils.ConnectionOrigin``), set on the instance in the connection mode
    #: only; None in every other mode
    origin: Any = None

    def beginGlobal(self) -> None:
        """Read the repository location and the credentials; no repository is opened or cloned here."""
        # Step 1: the resolved node config. The active authType branch is
        # flattened in: the token branch carries username/token, the ssh branch
        # sshKey/sshPassphrase, both required by the schema where the branch
        # needs them; "none" carries nothing. safeMode and readOnlyMode are each
        # call's gates: the instance passes them per operation
        cfg = self.config
        self.repo_path = str(cfg.repoPath or '').strip()
        self.auth_type = cfg.authType
        self.username = str(cfg.get('username') or '').strip()
        self.token = str(cfg.get('token') or '').strip()
        self.ssh_key = str(cfg.get('sshKey') or '').strip()
        self.ssh_passphrase = str(cfg.get('sshPassphrase') or '').strip()

        # Step 2: the token mode: libgit2 sends the user name and token as HTTP Basic auth, readable in transit on
        # plain http://, so a configured remote URL there is refused before anything is cloned, a Git server on this
        # machine excepted. A local path, and an ssh or git URL, carry no token over http and are not judged here;
        # the credential call refuses the same for a local repository's own remotes
        if self.auth_type == 'token' and self.token and self.is_remote:
            self._refuse_token_in_clear()

        # Step 3: the connection mode: the user name and token are the Git connection's, given only to its origin;
        # a configured remote URL must be on it (a local path is opened in place, its remotes checked as it pushes)
        if self.auth_type == 'connection':
            self.username, self.token, self.origin = self._fetch_connection()
            if self.is_remote:
                try:
                    self.origin.require(self.repo_path, 'The repository URL')
                except ValueError as exc:
                    raise ValueError(f'tool_git: {exc}') from None

    def _refuse_token_in_clear(self) -> None:
        """
        Refuse the node's own token for a configured remote URL on plain http:// to a server that is not this machine.

        Raises:
            ValueError: The repository URL is http:// to another machine. The message names the setting, never the
                URL or the token.
        """
        # Deferred: the stubbed unit suite imports this module without the engine's packages
        from ai.common.utils import refuse_key_in_clear

        try:
            refuse_key_in_clear(self.repo_path, sender='The Git node', secret='its token', field='repository path')
        except ValueError as exc:
            raise ValueError(f'tool_git: {exc}') from None

    def _fetch_connection(self) -> tuple:
        """
        The Git connection's user name, token and origin, fetched from the server for this control.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or the connection's URL or
                token is unusable. Never quotes a secret.
        """
        # Deferred: the stubbed unit suite imports this module without the engine's packages
        from ai.common.utils import ConnectionOrigin, ConnectionOriginError

        try:
            fields = self.server.credentials('git').fields
        except Exception as e:
            raise ValueError(
                f'tool_git: Authentication is a Git connection, but none could be had ({e}); choose one for this node '
                'in its settings, or add one under Settings > Agent Connections'
            ) from None
        token = str(fields.get('connectionToken') or '').strip()
        if not token:
            raise ValueError("tool_git: the Git connection's token is empty")
        try:
            origin = ConnectionOrigin.of(str(fields.get('connectionUrl') or '').strip())
        except ConnectionOriginError as exc:
            raise ValueError(f'tool_git: the Git connection cannot be used: {exc}') from None
        return str(fields.get('connectionUsername') or '').strip(), token, origin

    def endGlobal(self) -> None:
        """Let go of the credentials, so nothing secret is held once the node ends.

        The repository location goes too: a remote URL can carry a user name
        and token (``https://user:token@host/repo``).
        """
        self.repo_path = ''
        self.username = ''
        self.token = ''
        self.ssh_key = ''
        self.ssh_passphrase = ''
        self.__dict__.pop('origin', None)

    @property
    def is_remote(self) -> bool:
        """Whether the configured repository is a remote URL, cloned by each request that needs it."""
        return _is_url(self.repo_path)

    def new_repo(self) -> GitRepo:
        """A GitRepo wrapper with this configuration's credentials and no repository bound yet.

        The credentials are given only to the configured remote URL's scheme,
        host and port (or a configured local repository's own remotes): a
        clone URL from a tool call on any other host gets none.
        """
        return GitRepo(
            repo_path='',
            auth_type=self.auth_type,
            username=self.username,
            token=self.token,
            ssh_key=self.ssh_key,
            ssh_passphrase=self.ssh_passphrase,
            credential_url=self.repo_path if self.is_remote else '',
            origin=self.origin,
        )

    def bind_configured(self, git: GitRepo, clone_path: Callable[[], str]) -> None:
        """Bind ``git`` to the configured repository: a clone of a remote URL, or a local path opened in place.

        Args:
            git: A wrapper from ``new_repo``.
            clone_path: Gives the folder a remote URL is cloned into: one of the
                request's own, asked for only when there is something to clone.

        Raises:
            ValueError: The clone or the open failed; a URL in the message has
                its credentials removed.
        """
        # Step 1: a remote URL is cloned into the request's folder
        if self.is_remote:
            try:
                git.clone(url=self.repo_path, path=clone_path())
            except Exception as exc:
                # Re-raise with credentials scrubbed: libgit2 sometimes echoes
                # the raw URL (with credentials) in error text
                raise ValueError(
                    f'tool_git: failed to clone {_redacted(self.repo_path)!r}: {scrub_credentials(exc)}'
                ) from exc

        # Step 2: a local path is opened in place; mutations persist on disk
        elif self.repo_path:
            try:
                git.open(self.repo_path)
            except GitError as exc:
                raise ValueError(f'tool_git: {exc}') from exc

        # Step 3: no repoPath leaves the wrapper unbound: the agent calls clone or init


# ---------------------------------------------------------------------------
# Small config-parsing helpers
# ---------------------------------------------------------------------------


def _is_url(value: str) -> bool:
    """Return True if value looks like a remote git URL."""
    return value.startswith(('http://', 'https://', 'git://', 'git@', 'ssh://'))


def _redacted(url: str) -> str:
    """The URL with any credentials removed, safe for an error message."""
    # Step 1: git@host:org/repo SSH shorthand - no safe way to partially redact
    parsed = urlparse(url)
    if not parsed.scheme and url.startswith('git@'):
        return '<ssh-url>'

    # Step 2: rebuild netloc as hostname[:port], which drops any userinfo
    safe_host = parsed.hostname or ''
    if parsed.port:
        safe_host = f'{safe_host}:{parsed.port}'
    return urlunparse((parsed.scheme, safe_host, parsed.path, '', '', ''))
