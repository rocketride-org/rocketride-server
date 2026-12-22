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

Reads the resolved node config (repo path/URL and the authentication type)
and, with a Git connection, the connection's credentials: what this
configuration determines, shared by every caller whose resolved configuration
is the same. It holds no repository. The working tree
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

from .git_repo import (
    GitError,
    GitRepo,
    _endpoint,
    _remote_authority,
    _ssh_on_origin,
    scrub_credentials,
    ssh_host_of,
)

#: The authentication types the schema offers
_AUTH_TYPES = ('none', 'connection')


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
    #: The Git connection's SSH host (``ssh_host_of``), '' for its URL's host; set in the connection mode only
    ssh_host: str = ''

    def beginGlobal(self) -> None:
        """
        Read the repository location and, with a Git connection, its credentials; no repository is opened here.

        Raises:
            ValueError: The authentication type is not one the node offers, or the connection cannot be had or used
                for the configured repository. Never quotes a secret.
        """
        # Step 1: the resolved node config: the repository and the authentication type. safeMode and readOnlyMode
        # are each call's gates: the instance passes them per operation. A type the node does not offer is refused,
        # never run as none
        cfg = self.config
        self.repo_path = str(cfg.repoPath or '').strip()
        _refuse_login(self.repo_path)
        if cfg.authType not in _AUTH_TYPES:
            raise ValueError('tool_git: authType must be none or connection')
        self.auth_type = cfg.authType

        # Step 2: the connection mode: the credentials are the Git connection's, each given only where it names; a
        # configured remote URL there must have its credential (a local path is opened in place, its remotes checked
        # as it pushes)
        if self.auth_type == 'connection':
            (
                self.username,
                self.token,
                self.ssh_key,
                self.ssh_passphrase,
                self.origin,
                self.ssh_host,
            ) = self._fetch_connection()
            if self.is_remote:
                self._require_on_connection(self.repo_path)

    def _fetch_connection(self) -> tuple:
        """
        The Git connection's user name, token, SSH key and passphrase, origin and SSH host, fetched for this control.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), the connection holds
                neither a token nor an SSH key, or its URL or SSH host is unusable. Never quotes a secret.
        """
        # Deferred: the stubbed unit suite imports this module without the engine's packages
        from ai.common.utils import ConnectionOrigin, ConnectionOriginError

        try:
            fields = self.server.credentials('git').fields
        except Exception as e:
            raise ValueError(
                f'tool_git: Authentication is a Git connection, but none could be had ({e}); pick one in this '
                "node's settings, or add one under Settings > Agent Connections"
            ) from None
        token = str(fields.get('connectionToken') or '').strip()
        ssh_key = str(fields.get('connectionSshKey') or '').strip()
        if not token and not ssh_key:
            raise ValueError('tool_git: the Git connection holds neither a token nor an SSH key')
        try:
            origin = ConnectionOrigin.of(str(fields.get('connectionUrl') or '').strip())
        except ConnectionOriginError as exc:
            raise ValueError(f'tool_git: the Git connection cannot be used: {exc}') from None
        try:
            ssh_host = ssh_host_of(fields.get('connectionSshHost'))
        except GitError as exc:
            raise ValueError(f'tool_git: {exc}') from None
        # Do NOT strip the passphrase: whitespace is valid in one
        passphrase = str(fields.get('connectionSshPassphrase') or '')
        return str(fields.get('connectionUsername') or '').strip(), token, ssh_key, passphrase, origin, ssh_host

    def _require_on_connection(self, url: str) -> None:
        """
        Refuse a configured remote URL the Git connection cannot serve.

        An SSH URL must be on the connection's SSH host under its path, and the connection must hold an SSH key: an
        SSH server always asks for a key, and the connection's goes nowhere else. An http(s) URL on the connection's
        origin needs the connection's token; one on another server is cloned with no credential, so it starts.

        Raises:
            ValueError: An SSH URL off the connection, or a URL on it whose kind of credential the connection does
                not hold. Never quotes a login or a secret.
        """
        endpoint = _endpoint(url)
        if endpoint is not None and endpoint[0] == 'ssh':
            if not _ssh_on_origin(url, self.origin, self.ssh_host):
                raise ValueError(
                    f"tool_git: The repository URL is not an SSH remote on the Git connection's server "
                    f'(SSH host {self.ssh_host or self.origin.host}, under the path of {self.origin.url})'
                )
            if not self.ssh_key:
                raise ValueError(
                    'tool_git: the repository URL is an SSH remote, but the Git connection holds no SSH key'
                )
            return
        if self.origin.admits(url) and not self.token:
            raise ValueError('tool_git: the repository URL is an HTTPS remote, but the Git connection holds no token')

    def endGlobal(self) -> None:
        """Let go of the credentials and the repository location, so nothing of the control is held once it ends."""
        self.repo_path = ''
        self.username = ''
        self.token = ''
        self.ssh_key = ''
        self.ssh_passphrase = ''
        self.__dict__.pop('origin', None)
        self.__dict__.pop('ssh_host', None)

    @property
    def is_remote(self) -> bool:
        """Whether the configured repository is a remote URL, cloned by each request that needs it."""
        return _is_url(self.repo_path)

    def new_repo(self) -> GitRepo:
        """A GitRepo wrapper with this configuration's credentials and no repository bound yet.

        A Git connection's token is given only to URLs on its origin, and its
        SSH key only to SSH URLs on its SSH host under its path: a clone URL
        from a tool call anywhere else gets none, and a push there is refused.
        """
        return GitRepo(
            repo_path='',
            auth_type=self.auth_type,
            username=self.username,
            token=self.token,
            ssh_key=self.ssh_key,
            ssh_passphrase=self.ssh_passphrase,
            origin=self.origin,
            ssh_host=self.ssh_host,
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
                # The message names the path; scrubbed, so a URL the node did not take for one (an upper-case
                # scheme) shows no user name or password
                raise ValueError(f'tool_git: {scrub_credentials(exc)}') from exc

        # Step 3: no repoPath leaves the wrapper unbound: the agent calls clone or init


# ---------------------------------------------------------------------------
# Small config-parsing helpers
# ---------------------------------------------------------------------------


def _refuse_login(repo_path: str) -> None:
    """
    Refuse a configured remote URL that carries a login: the Repository Path is saved in the pipeline in clear.

    An HTTP(S) or ``git://`` URL may hold no user part at all. An SSH remote names its user (``git@github.com``),
    which is no secret, so only a password there is refused. A local path is opened in place and never looked at.

    Raises:
        ValueError: The URL carries a login; the message says to use a Git connection and never quotes the URL.
    """
    from ai.common.utils import refuse_login  # deferred: the tests stand in for ai.common.utils

    remote = _remote_authority(repo_path)
    if remote is None:
        return
    scheme, authority = remote
    user = authority.rpartition('@')[0]
    refuse_login(
        authority if scheme != 'ssh' or ':' in user else '',
        'tool_git: the Repository Path',
        'remove it, and set Authentication Type to a Git connection, which keeps the user name, token and SSH key '
        'secret',
    )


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
