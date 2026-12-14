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
Global handler for the Authoritative Overlay node.

The regulator and the company CIK are per-call parameters the instance reads
from its settings. The IGlobal keeps only a bounded cache of SEC submission
metadata, one entry per CIK a call has asked about: fetching a company's
submission index is a network round trip, so calls for the same CIK reuse it.

One IGlobal serves every caller whose resolved configuration is identical,
possibly in different organizations, and the cache is safe to share among
them: it holds only what the SEC publishes (the submission index and the
report dates of its historical shards), fetched from a fixed public URL with a
fixed User-Agent and no credential, and keyed by the CIK and the shard name
the SEC gives. Those are the same bytes for every caller, and nothing a caller
sent (its answer, its filters, who it is) is kept. What sharing changes is the
cache's lifetime: a shared IGlobal may never go idle, and the SEC rewrites its
recent index with each filing and its same-named shards as filings roll out of
it, so the connector allows these responses to be kept only for a bounded
time, never for the process. Each company's entry is therefore bounded by age
(``MAX_AGE_SECONDS``) as well as by count (``MAX_COMPANIES``).
"""

import threading
import time
from collections import OrderedDict

import requests
from rocketlib import IGlobalBase

from ai.common.utils import no_cookie_session

# ==== Constants ==================================================================

#: The most companies whose submission metadata one IGlobal keeps; the least recently used goes first.
MAX_COMPANIES = 8

#: Seconds a company's submission metadata is reused before the SEC is asked again: long enough for
#: the answers of one document or run to share it, short enough that a new filing is seen soon.
MAX_AGE_SECONDS = 300


class IGlobal(IGlobalBase):
    """IGlobal for the Authoritative Overlay node: the SEC HTTP session and the per-CIK cache of public SEC submission metadata."""

    session: requests.Session | None = None

    def beginGlobal(self):
        """Open the HTTP session every SEC request goes through, and create the empty submission cache and its lock."""
        # The node, not the engine's environment, decides where its requests go: no_cookie_session()
        # reads nothing from the environment and carries the operator's outbound proxy and CA.
        # The session may serve several callers: it keeps no cookie, so nothing of one call reaches
        # the next, and nothing a redirect sets reaches the host it redirects to
        self.session = no_cookie_session()
        self._lock = threading.Lock()
        self._submissions = OrderedDict()

    def submission_cache_for(self, cik: str) -> dict:
        """
        The submission metadata cache of one company, created on first use and replaced once it is too old.

        Args:
            cik: The company's zero-padded CIK.

        Returns:
            The dict ``query_sec`` fills with that company's submission index and shards.
        """
        with self._lock:
            # Step 1: a company asked about recently reuses its metadata; an entry
            # older than MAX_AGE_SECONDS is not returned, because the SEC may have
            # rewritten its index or shards since it was fetched
            now = time.monotonic()
            entry = self._submissions.get(cik)
            if entry is not None and now - entry[0] < MAX_AGE_SECONDS:
                self._submissions.move_to_end(cik)
                return entry[1]

            # Step 2: a new or expired company starts an empty cache stamped now and
            # becomes the most recently used, so the next fetch refills it
            cache = {}
            self._submissions[cik] = (now, cache)
            self._submissions.move_to_end(cik)

            # Step 3: drop the least recently used companies past the bound
            while len(self._submissions) > MAX_COMPANIES:
                self._submissions.popitem(last=False)
            return cache

    def endGlobal(self):
        """Close the HTTP session and drop every cached submission and the lock."""
        if self.session is not None:
            self.session.close()
        self.session = None
        self._submissions = None
        self._lock = None
