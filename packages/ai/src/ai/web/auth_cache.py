# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The accounts of the credentials this server process has authenticated for its HTTP requests.

An HTTP request authenticates its credential in the web server's middleware,
and for a caller who sends one request after another that is the same lookup
each time: the key, its user, the user's organization and teams, and what the
account service builds from them. This keeps the account a credential
authenticated to, so the next request with that credential reads it from here.

What makes that safe is the server's own account-changed event. Every change
to an account (a key revoked, a member removed, a role or a plan changed)
ends in ``TaskServer.push_account_update`` for the user or
``TaskServer.push_org_update`` for the organization, which rebuild the open
connections of that user or organization. The same two calls drop that user's
or that organization's entries here first (``drop_user``, ``drop_org``), so
the request after a revoke authenticates again and is refused. Nothing is
checked per request for it.

Rules:

- Only an account is kept. A refused credential is never kept: a key that was
  just created, or just fixed, works on its next request.
- The key is a hash of the credential; the credential itself is not held.
- An entry also ends by itself after ``CONST_AUTH_CACHE_SECONDS``. That bounds
  what no event announces: a key or a session token reaching its own expiry
  date, and a change made without either push.
- An account that changed while it was being looked up is not kept: the caller
  takes a mark before the lookup (``mark``) and hands it back with the result
  (``put``), which is dropped if anything was dropped in between.
- At most ``CONST_AUTH_CACHE_MAX_ENTRIES`` entries, the least recently used
  going first, so a flood of credentials cannot fill memory.
- What a request may spend is never read from here: the credit and
  subscription checks run where the request is forwarded, on live data.

One server process holds one cache. A change handled by another server
process does not reach this one's.
"""

import hashlib
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional, Set, Tuple

from ai.constants import CONST_AUTH_CACHE_MAX_ENTRIES, CONST_AUTH_CACHE_SECONDS


def _org_id_of(account: Any) -> str:
    """The account's primary organization, as ``TaskServer.push_org_update`` reads it; '' when it has none."""
    org = getattr(account, 'organization', None)
    if not org:
        return ''
    found = org.get('id', '') if isinstance(org, dict) else getattr(org, 'id', '')
    return str(found or '')


class AuthCache:
    """
    Credential hash -> the account it authenticated to, dropped by user and by organization.

    Used from the server's event loop only: every call is one step with no
    await in it, so the entries and their two indexes never disagree.
    """

    def __init__(
        self,
        seconds: float = CONST_AUTH_CACHE_SECONDS,
        max_entries: int = CONST_AUTH_CACHE_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Start empty.

        Args:
            seconds: How long an entry is kept when nothing drops it.
            max_entries: The most entries kept.
            clock: The clock entries are aged by.
        """
        self._seconds = seconds
        self._max_entries = max_entries
        self._clock = clock
        #: hash -> (account, user id, organization id, when it ends), least recently used first
        self._entries: 'OrderedDict[str, Tuple[Any, str, str, float]]' = OrderedDict()
        self._by_user: Dict[str, Set[str]] = {}
        self._by_org: Dict[str, Set[str]] = {}
        #: Moves on every drop: an account looked up across a drop is not kept (``mark``, ``put``)
        self._drops = 0
        self.hits = 0
        self.misses = 0

    @staticmethod
    def _key(credential: str) -> str:
        return hashlib.sha256(credential.encode('utf-8')).hexdigest()

    def __len__(self) -> int:
        """How many accounts are kept."""
        return len(self._entries)

    def mark(self) -> int:
        """
        Take the mark to hand back to ``put`` with an account looked up from now.

        Returns:
            The mark.
        """
        return self._drops

    def get(self, credential: str) -> Optional[Any]:
        """
        The account this credential authenticated to, if it is kept and has not ended.

        Args:
            credential: The credential, as it was authenticated.

        Returns:
            The account, or None: the caller authenticates the credential.
        """
        key = self._key(credential)
        entry = self._entries.get(key)
        if entry is not None and entry[3] <= self._clock():
            self._remove(key)
            entry = None
        if entry is None:
            self.misses += 1
            return None
        self._entries.move_to_end(key)
        self.hits += 1
        return entry[0]

    def put(self, credential: str, account: Any, mark: int) -> bool:
        """
        Keep the account a credential authenticated to.

        Args:
            credential: The credential.
            account: The account it authenticated to.
            mark: ``mark()`` as it was before the credential was authenticated.

        Returns:
            True when it was kept; False when something was dropped since the mark, so the account
            may already be out of date.
        """
        if mark != self._drops:
            return False
        key = self._key(credential)
        self._remove(key)
        user_id, org_id = str(getattr(account, 'userId', '') or ''), _org_id_of(account)
        self._entries[key] = (account, user_id, org_id, self._clock() + self._seconds)
        self._by_user.setdefault(user_id, set()).add(key)
        self._by_org.setdefault(org_id, set()).add(key)
        while len(self._entries) > self._max_entries:
            self._remove(next(iter(self._entries)))
        return True

    def drop_user(self, user_id: str) -> int:
        """
        Drop every account kept for one user: the user's account changed.

        Args:
            user_id: The user.

        Returns:
            How many entries were dropped.
        """
        return self._drop(self._by_user.get(str(user_id or ''), ()))

    def drop_org(self, org_id: str) -> int:
        """
        Drop every account kept whose organization is this one: the organization changed.

        Args:
            org_id: The organization.

        Returns:
            How many entries were dropped.
        """
        return self._drop(self._by_org.get(str(org_id or ''), ()))

    def clear(self) -> int:
        """
        Drop everything.

        Returns:
            How many entries were dropped.
        """
        return self._drop(self._entries)

    def _drop(self, keys: Any) -> int:
        # A lookup in flight is not kept either, whether or not an entry was here to drop
        self._drops += 1
        dropped = 0
        for key in list(keys):
            dropped += self._remove(key)
        return dropped

    def _remove(self, key: str) -> int:
        entry = self._entries.pop(key, None)
        if entry is None:
            return 0
        for index, owner in ((self._by_user, entry[1]), (self._by_org, entry[2])):
            keys = index.get(owner)
            if keys is not None:
                keys.discard(key)
                if not keys:
                    del index[owner]
        return 1
