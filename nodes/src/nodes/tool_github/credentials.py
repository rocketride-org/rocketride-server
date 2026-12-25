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
The credential that serves a tool call, and the installation tokens it mints.

Every call is served by the node's GitHub connection: a personal access token, or
a GitHub App. A GitHub App without an installation ID finds the installation per
repository with ``GET /repos/{owner}/{repo}/installation`` and the App JWT, and
caches it for the run. Each installation's token is cached and refreshed
``REFRESH_SKEW_SECONDS`` before it expires.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Callable

from rocketlib import warning

from . import github_client, repository_reads
from .github_client import CredentialError

# Refresh an installation token this many seconds before its actual expiry, so
# an in-flight request never races a token that dies mid-call.
REFRESH_SKEW_SECONDS = 60
# After a failed early refresh, wait this long before asking GitHub again, so parallel
# tool calls do not queue behind a hanging token request while the cached token is valid.
REFRESH_RETRY_SECONDS = 15
# Installation tokens a slot keeps for redaction after it replaces or drops them; a run
# mints about one per installation per hour, so this covers days of tokens still in flight.
MINTED_KEPT = 64

NO_REPOSITORY = (
    'This call names no repository, so the GitHub App installation cannot be found from one. '
    'Pass repo where the tool takes it, set defaultRepo, or set the installation ID on the GitHub '
    'connection.'
)
# Organization tools name an organization, not a repository, and the node does not look
# installations up by organization.
NO_ORGANIZATION_INSTALLATION = (
    'This call names an organization, not a repository, and the GitHub App installation is found '
    'from a repository. Set the installation ID on the GitHub connection.'
)
BAD_REPOSITORY = (
    'The repository is not in owner/repo form (one slash, no empty or dot-only parts), so no '
    'credential was chosen for it.'
)
BAD_OWNER = 'The organization is not a plain owner name, so no credential was chosen for it.'
_OWNER_RE = re.compile(r'[A-Za-z0-9_.-]+')


def check_scope(repo: str | None, owner: str | None) -> None:
    """Refuse a repository that is not exactly owner/repo, or an owner that is not a plain name.

    Called before the repository chooses a GitHub App installation, so ``acme/app/`` or
    ``/acme/app`` never reaches the installation lookup. The messages never repeat the value.
    """
    if repo:
        try:
            repository_reads.repository_path(repo.strip())
        except ValueError:
            raise CredentialError(BAD_REPOSITORY) from None
    elif owner is not None:
        name = owner.strip()
        if not _OWNER_RE.fullmatch(name) or name in ('.', '..'):
            raise CredentialError(BAD_OWNER)


def finds_installations(credential) -> bool:
    """Whether ``credential`` is a GitHub App that finds its installation per repository."""
    return isinstance(credential, AppCredential) and not credential.installation_id


class _TokenSlot:
    """One installation's token: cached, refreshed early, kept through a failed early refresh.

    ``minted`` holds every token the slot has minted (the last ``MINTED_KEPT``): neither a
    refresh nor a drop removes one, since a request sent with it may still be in flight and
    its answer must still be redacted. It is replaced, never changed in place, so readers
    need no lock.
    """

    def __init__(self) -> None:
        self.token = ''
        self.minted: tuple[str, ...] = ()
        self.expiry = 0.0
        self.failed_at = 0.0
        self.lock = threading.Lock()

    def get(self, mint: Callable[[], tuple[str, float]]) -> str:
        with self.lock:
            now = time.time()
            still_valid = bool(self.token) and now < self.expiry
            needs_refresh = not still_valid or now >= self.expiry - REFRESH_SKEW_SECONDS
            backing_off = still_valid and now < self.failed_at + REFRESH_RETRY_SECONDS
            if needs_refresh and not backing_off:
                try:
                    token, expiry = mint()
                except Exception:
                    # Re-read the clock: the request may have hung for DEFAULT_TIMEOUT.
                    # A failed early refresh must not discard a token GitHub still accepts.
                    failed_at = time.time()
                    if not self.token or failed_at >= self.expiry:
                        raise
                    self.failed_at = failed_at
                    warning('tool_github: token refresh failed; using the cached token until it expires')
                else:
                    if token not in self.minted:
                        self.minted = (*self.minted, token)[-MINTED_KEPT:]
                    self.token, self.expiry = token, expiry
            return self.token

    def drop(self, token: str) -> bool:
        """Forget ``token`` (GitHub answered 401 to it); True when this slot minted it.

        Several calls in flight can carry the same revoked token. The first to see the
        401 clears the slot; the others find a fresh token already cached (or mint one)
        and are retried too, so each of them answers True. The slot is cleared only
        while ``token`` is still its current token.
        """
        with self.lock:
            if not token or token not in self.minted:
                return False
            if self.token == token:
                # The token stays in ``minted``: a request sent with it may still be answered.
                self.token, self.expiry, self.failed_at = '', 0.0, 0.0
            return True


class PatCredential:
    """A token used as given (a personal access token, or any token GitHub accepts as Bearer)."""

    kind = 'pat'

    def __init__(self, token: str) -> None:
        self._token = token

    def token(self, repo: str | None = None, *, owner: str | None = None) -> str:
        return self._token

    def drop(self, token: str) -> bool:
        # A token used as given cannot be replaced by the node.
        return False

    def installation_of(self, token: str) -> str | None:
        return None

    def installation_for(self, repo: str | None = None) -> str:
        raise CredentialError('This call uses a token, not a GitHub App, so it has no installation.')

    def jwt(self) -> str:
        raise CredentialError('This call uses a token, not a GitHub App, so it has no App JWT.')

    def secrets(self) -> tuple[str, ...]:
        return (self._token,)


class AppCredential:
    """A GitHub App: a fixed installation, or one found per repository, with a token cache per installation."""

    kind = 'app'

    def __init__(
        self, app_id: str, private_key_pem: str, installation_id: str, raw_key: str, session, api: github_client.Api
    ) -> None:
        self.app_id = app_id
        self.private_key_pem = private_key_pem
        self.installation_id = installation_id
        # The control's own session, for the two calls this makes with the App JWT on them
        self.session = session
        # The connection's GitHub, which those two calls go to: the App is registered there
        self.api = api
        # The key as configured (a data URL upload, say) is a secret too.
        self._raw_key = raw_key
        self._installations: dict[str, str] = {}
        self._slots: dict[str, _TokenSlot] = {}
        self._lock = threading.Lock()

    def installation_for(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """The configured installation, or the one found for ``repo`` (cached for the run)."""
        return self._installation(repo, owner)[0]

    def _installation(self, repo: str | None, owner: str | None = None) -> tuple[str, bool]:
        """The installation for ``repo``, and whether it came from the cache."""
        if self.installation_id:
            return self.installation_id, False
        if not repo:
            raise CredentialError(NO_ORGANIZATION_INSTALLATION if owner else NO_REPOSITORY)
        check_scope(repo, None)
        repo = repo.strip()
        key = repo.lower()
        with self._lock:
            found = self._installations.get(key)
        if found is not None:
            return found, True
        # Not under the lock: a slow lookup must not hold up calls for other repositories.
        # Two calls racing for one repository both look it up, which is harmless.
        found = github_client.find_repo_installation(
            self.app_id, self.private_key_pem, repo, self.session, api=self.api
        )
        with self._lock:
            self._installations[key] = found
        return found, False

    def token(self, repo: str | None = None, *, owner: str | None = None) -> str:
        """A token for ``repo``; a cached installation GitHub no longer knows is looked up once more."""
        installation, cached = self._installation(repo, owner)
        repo = (repo or '').strip()
        try:
            return self._mint_for(installation)
        except github_client.GitHubAPIError as exc:
            # A configured installation is the user's to fix; keep GitHub's error.
            if exc.status_code != 404 or self.installation_id:
                raise
        # GitHub has no such installation any more (the App was reinstalled, or the
        # repository moved to another account): forget it and, if it was cached, look again once.
        self._forget(repo)
        if cached:
            installation, _ = self._installation(repo)
            try:
                return self._mint_for(installation)
            except github_client.GitHubAPIError as exc:
                if exc.status_code != 404:
                    raise
            self._forget(repo)
        raise CredentialError(
            f'GitHub no longer has the GitHub App installation found for {repo} (HTTP 404 on the token request). '
            'Install the App on the repository again, or check where it moved.'
        )

    def _mint_for(self, installation: str) -> str:
        with self._lock:
            slot = self._slots.get(installation)
            if slot is None:
                slot = self._slots[installation] = _TokenSlot()
        return slot.get(
            lambda: github_client.mint_installation_token(
                self.app_id, self.private_key_pem, installation, self.session, api=self.api
            )
        )

    def _forget(self, repo: str) -> None:
        with self._lock:
            self._installations.pop(repo.lower(), None)

    def jwt(self) -> str:
        return github_client.sign_app_jwt(self.app_id, self.private_key_pem)

    def drop(self, token: str) -> bool:
        """Forget a cached installation token GitHub answered 401 to (an App uninstall revokes them)."""
        with self._lock:
            slots = list(self._slots.values())
        # The tuple is replaced atomically. Skip unrelated slots before taking their
        # locks, which can be held across a slow installation-token mint.
        return any(slot.drop(token) for slot in slots if token in slot.minted)

    def installation_of(self, token: str) -> str | None:
        """The installation that minted ``token``, or None when none of this App's slots did."""
        with self._lock:
            slots = list(self._slots.items())
        return next((installation for installation, slot in slots if token in slot.minted), None)

    def secrets(self) -> tuple[str, ...]:
        with self._lock:
            slots = list(self._slots.values())
        tokens = (token for slot in slots for token in slot.minted)
        return (self.private_key_pem, self._raw_key, *tokens)
