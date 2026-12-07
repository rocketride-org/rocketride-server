# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
What every OAuth token trade shares: the kept tokens, one mint at a time per key, the refusal cache and the token endpoint's answer.

A flow (:mod:`.microsoft`, :mod:`.google`) supplies two steps:

- :meth:`CachedTokenFlow._credentials`: the connection's secret read and
  checked, and the key its token is kept under (never the secret itself:
  a digest of it, so a rotated secret is a new key);
- :meth:`CachedTokenFlow._exchange`: the token request sent over the
  relay's upstream client, and its answer read (:func:`read_answer`).

The rest is here, once:

- A token is kept until five minutes before it expires (at least a minute,
  never past its life), its life counted from when it was asked for: a slow
  answer shortens the keep, and one whose keep already ran out is used once
  and not kept. :data:`CAPACITY` keys at most, the oldest dropped first.
- One mint at a time per key: requests that arrive while one mints wait for
  it and share its token, or its failure. A request cancelled while it mints
  leaves the next waiter to mint.
- A refusal of the connection's secret (the flow's refusal codes) is ``401
  auth_required`` and is answered again for :data:`REFUSED_FOR` seconds
  without asking the endpoint, so a bad secret is not sent over and over.
- Anything else that keeps a token from being minted is ``502
  token_unavailable``.
- :meth:`CachedTokenFlow.forget` drops the token a provider just refused.
- :meth:`CachedTokenFlow.forget_row` drops every token and refusal kept for
  a keyring row that was deleted or changed (the keys of each row's grants
  are noted as they are used, :data:`CAPACITY` rows at most). Nothing is
  kept for a grant read before its row's last forget (:attr:`Grant.read`):
  not a token, a refusal, a failure shared with a waiter or a loaded key.

A message names the connection's type and at most the provider's error
code: never a secret, a token, an assertion or the endpoint's answer. An
error's text is never logged, only its kind.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, Mapping, Optional, Set, Tuple

import httpx

from ..identity import Grant, ticket
from . import FlowError, TokenFlow


#: Seconds a whole mint may take: connecting, sending and reading the answer.
MINT_TIMEOUT = 10.0

#: How many keys keep a token at once; the oldest is dropped first.
CAPACITY = 1024

#: How long a refusal of a connection's secret is answered again without asking:
#: an endpoint throttles a caller that asks over and over with a bad secret. A
#: changed secret is another key, so it is tried at once.
REFUSED_FOR = 30.0

#: A token is kept until this many seconds before it expires ...
_EARLY = 300.0

#: ... but at least this long, when its life allows it.
_LEAST = 60.0

#: The most of the token endpoint's answer read: a token is a few KiB.
MAX_ANSWER = 64 * 1024

#: An error code as a message may name it: anything else is left out.
_ERROR_CODE = re.compile(r'[a-z_]{1,64}')

#: A token as a header can carry it.
_TOKEN_TEXT = re.compile(r'[\x21-\x7e]+')

#: What a kept token is keyed by: the flow's own tuple, a digest in place of any secret.
Key = Tuple[str, ...]


@dataclass(frozen=True)
class _Kept:
    """
    A token kept for a key.

    Attributes:
        token: The access token.
        until: When it stops being used, on the flow's clock.
    """

    token: str
    until: float


class _Slot:
    """
    The mint of one key: the lock its requests take turns on, and what the last mint came to.

    Attributes:
        lock: Held by the request that mints.
        users: Requests holding or waiting for the lock; at none the slot goes.
        attempts: Mints finished, either way.
        failure: The last mint's failure as ``(status, code, message)``, or
            None when it minted. Kept as values, not as the error: an
            error's traceback holds the frames the secret was a local of.
        failed: The keyring row and the read ticket of the grant whose mint
            failed: a waiter shares the failure only when neither that row
            nor its own was forgotten since (R340).
    """

    def __init__(self) -> None:
        """Create the slot: on the proxy's loop, where its lock is used."""
        self.lock = asyncio.Lock()
        self.users = 0
        self.attempts = 0
        self.failure: Optional[Tuple[int, str, str]] = None
        self.failed: Tuple[str, int] = ('', 0)


class CachedTokenFlow(TokenFlow):
    """
    A token trade whose tokens are kept per key and minted one at a time.

    Attributes:
        issuer: Whose token endpoint it asks, as a message names it ("Microsoft").
        secret_noun: What the connection's secret is, as a refusal names it
            ("app credentials").
        refusals: The endpoint's error codes that refuse the connection's
            secret: a person must fix them.
    """

    issuer: str = ''
    secret_noun: str = ''
    refusals: FrozenSet[str] = frozenset()

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        capacity: int = CAPACITY,
        timeout: float = MINT_TIMEOUT,
    ) -> None:
        """
        Create the flow, keeping no token yet.

        Args:
            clock: Seconds on a clock that never goes back (a test's stand-in).
            capacity: How many keys keep a token at once.
            timeout: Seconds a whole mint may take.
        """
        self._clock = clock
        self._capacity = max(1, capacity)
        self._timeout = timeout
        self._tokens: 'OrderedDict[Key, _Kept]' = OrderedDict()
        self._slots: Dict[Key, _Slot] = {}
        # Each key the endpoint refused: the refusal, and until when it is answered again
        self._refused: 'OrderedDict[Key, Tuple[Tuple[int, str, str], float]]' = OrderedDict()
        # The keys each keyring row's grants were kept under, so the row's
        # deletion or change finds them (forget_row); the oldest row goes first
        self._rows: 'OrderedDict[str, Set[Key]]' = OrderedDict()
        # The ticket of each row's last forget, the capacity's newest rows: a
        # grant read before it keeps nothing. A row that falls out raises the
        # floor, the forget every other row is taken to have had (fail closed)
        self._forgot: 'OrderedDict[str, int]' = OrderedDict()
        self._floor = 0

    # ---------------------------------------------------------------------------------------
    # The steps a flow supplies
    # ---------------------------------------------------------------------------------------

    def _credentials(self, grant: Grant) -> Tuple[Key, Any]:
        """
        The connection's secret, read and checked, and the key its token is kept under.

        Args:
            grant: The connection's grant.

        Returns:
            ``(key, what the exchange needs)``. The key holds a digest in
            place of any secret (:func:`digest`).

        Raises:
            FlowError: 403 for a field the connection does not hold or one
                that cannot be used. Never a value.
        """
        raise NotImplementedError

    async def _exchange(self, provider: str, material: Any, client: httpx.AsyncClient) -> Tuple[int, bytes]:
        """
        Send the token request and read its answer (:func:`read_answer`).

        Args:
            provider: The connection's type.
            material: What :meth:`_credentials` returned for the exchange.
            client: The relay's upstream client.

        Returns:
            ``(status, the answer's body)``.

        Raises:
            FlowError: A request the flow refuses to send (raised as it is).
            Exception: Whatever sending or reading raised.
        """
        raise NotImplementedError

    # ---------------------------------------------------------------------------------------
    # TokenFlow
    # ---------------------------------------------------------------------------------------

    async def fields(self, grant: Grant, client: httpx.AsyncClient) -> Mapping[str, str]:
        """
        The access token for one request on a connection: one kept from before, or a new one.

        Args:
            grant: The connection's grant.
            client: The relay's upstream client, which the mint goes through.

        Returns:
            ``{"accessToken": <token>}``.

        Raises:
            FlowError: As :meth:`_credentials` refuses; 401 ``auth_required``
                when the endpoint refuses the connection's secret; 502
                ``token_unavailable`` for any other failure.
        """
        # Step 1: the connection's secret, checked, and the key its token is
        # kept under, filed under the grant's keyring row for forget_row
        key, material = self._credentials(grant)
        self._note_row(grant.row_id, key)

        # Step 2: a token kept from before; a refusal of this very secret
        # answered again for a while, without asking the endpoint
        refused = self._refused.get(key)
        if refused is not None:
            if self._clock() < refused[1]:
                raise FlowError(*refused[0])
            del self._refused[key]
        kept = self._kept(key)
        if kept is not None:
            return {'accessToken': kept}

        # Step 3: one mint at a time per key. The slot is looked up and made
        # with no await between, on the proxy's one loop, so two requests
        # never make two
        slot = self._slots.get(key)
        if slot is None:
            slot = self._slots[key] = _Slot()
        slot.users += 1
        seen = slot.attempts
        try:
            async with slot.lock:
                # Step 4: what a mint finished while this request waited came
                # to: its token, or its failure. A failure is shared only when
                # no forget of the failed grant's row, or of this one's, came
                # after the failed grant was read: one may have changed what
                # the endpoint would answer (R340)
                kept = self._kept(key)
                if kept is not None:
                    return {'accessToken': kept}
                if slot.attempts != seen and slot.failure is not None:
                    row, read = slot.failed
                    if not self._forgotten_since(row, read) and not self._forgotten_since(grant.row_id, read):
                        raise FlowError(*slot.failure)

                # Step 5: this request mints; a cancelled one counts as no attempt.
                # The token's life is counted from when it was asked for: the
                # endpoint counts it from its answer, which the network delays
                asked = self._clock()
                try:
                    token, lifetime = await self._mint(grant.provider, material, client)
                    if self._clock() >= asked + lifetime:
                        raise FlowError(
                            502,
                            'token_unavailable',
                            f"{self.issuer}'s token endpoint gave the {grant.provider} connection a token already expired",
                        )
                except FlowError as error:
                    slot.failure = (error.status, error.code, str(error))
                    slot.failed = (grant.row_id, grant.read)
                    # a refusal for a grant read before its row's forget is not
                    # kept either: the row's next request asks the endpoint again
                    if self._settle(grant, key) and error.code == 'auth_required':
                        self._refused.pop(key, None)
                        self._refused[key] = (slot.failure, self._clock() + REFUSED_FOR)
                        while len(self._refused) > self._capacity:
                            self._refused.popitem(last=False)
                    slot.attempts += 1
                    raise
                except BaseException:
                    # A cancelled mint (or one that failed otherwise) counts as no
                    # attempt, but settles too: the flow's worker thread may still be
                    # loading for this key (a key file parsed off the loop), and what
                    # it stores must be filed under the grant's row, or dropped when
                    # the row was forgotten, as after any mint
                    self._settle(grant, key)
                    raise
                slot.failure = None
                slot.attempts += 1
                # A grant read before its row's forget (a lookup joined before
                # it, a grant held across it, a mint running through it) may be
                # the row's old state: the request gets its token, nothing keeps it
                if self._settle(grant, key):
                    self._keep(key, token, lifetime, asked)
                return {'accessToken': token}
        finally:
            # Step 6: the slot goes with its last request, so slots never pile up
            slot.users -= 1
            if slot.users == 0 and self._slots.get(key) is slot:
                del self._slots[key]

    def forget(self, grant: Grant) -> None:
        """
        Drop the token a provider just refused for a connection: the next request mints a new one.

        A token minted since by another request is kept: only the one the
        refused request carried goes (the grant the relay passes holds it as
        ``accessToken``). A grant with no token drops whatever is kept.

        Args:
            grant: The connection's grant, as the refused request had it.
        """
        try:
            key, _ = self._credentials(grant)
        except FlowError:
            return
        kept = self._tokens.get(key)
        refused = grant.secrets.get('accessToken')
        if kept is not None and (refused is None or refused == kept.token):
            del self._tokens[key]

    def forget_row(self, row_id: str) -> None:
        """
        Drop every token and refusal kept under a keyring row's keys: the row was deleted or changed.

        A key another row shares (the same secret saved twice) loses its
        token too, and mints once more at that row's next request.

        Args:
            row_id: The row's id; an empty one, or one never seen, drops nothing.
        """
        if not row_id:
            return
        # Recorded first, even for a row never seen (its first mint may be
        # under way), so a worker that stores after checking it is dropped below.
        # A worker thread reads the marker with no lock (_forgotten_since), so it
        # is never absent while it moves: set in place, then moved to the newest
        # end, and a marker trimmed off the oldest end raises the floor BEFORE it
        # goes. A check sees the marker or a floor at least as high, never neither
        self._forgot[row_id] = ticket()
        self._forgot.move_to_end(row_id)
        while len(self._forgot) > self._capacity:
            oldest = next(iter(self._forgot))
            self._floor = max(self._floor, self._forgot[oldest])
            del self._forgot[oldest]
        keys = self._rows.pop(row_id, None)
        if not keys:
            return
        for key in keys:
            self._tokens.pop(key, None)
            self._refused.pop(key, None)
        self._forget_keys(keys)

    def _forgotten_since(self, row_id: str, read: int) -> bool:
        """
        Whether a keyring row was forgotten after a grant of it was read: then nothing is kept for that grant.

        A plain read of two values, safe from a worker thread (a flow's key
        loader checks it before it stores).

        Args:
            row_id: The grant's row; a grant from no row is never forgotten.
            read: The grant's read ticket (:attr:`Grant.read`).

        Returns:
            True when the row's last forget, or the floor for a row no longer
            recorded, came after the read.
        """
        return bool(row_id) and self._forgot.get(row_id, self._floor) > read

    def _settle(self, grant: Grant, key: Key) -> bool:
        """
        After a mint, on the proxy's loop: whether what it came to may be kept.

        When it may, its key is filed under the grant's row again, so a row
        that left the bounded rows table while it minted can still be
        forgotten (what the mint keeps is found). When it may not, whatever
        else the flow stored for the key during the mint (a loaded key) goes.

        Args:
            grant: The mint's grant.
            key: The key its token is kept under.

        Returns:
            True when the grant's row was not forgotten after it was read.
        """
        if self._forgotten_since(grant.row_id, grant.read):
            self._forget_keys((key,))
            return False
        self._note_row(grant.row_id, key)
        return True

    def _forget_keys(self, keys: Iterable[Key]) -> None:
        """
        Drop whatever else a flow keeps under a forgotten row's keys; the base keeps nothing else.

        Args:
            keys: The keys :meth:`forget_row` dropped, or a stale mint's key (:meth:`_settle`).
        """

    def _note_row(self, row_id: str, key: Key) -> None:
        """
        File a key under the keyring row whose grant it came from, :attr:`_capacity` rows at most, the oldest dropped first.

        Args:
            row_id: The grant's row; an empty one (a grant from no row) files nothing.
            key: The key the grant's token is kept under.
        """
        if not row_id:
            return
        keys = self._rows.get(row_id)
        if keys is None:
            keys = self._rows[row_id] = set()
        else:
            self._rows.move_to_end(row_id)
        keys.add(key)
        while len(self._rows) > self._capacity:
            # A row no longer filed could not be forgotten later: what it kept
            # goes now. Another row sharing a key mints once more
            _, evicted = self._rows.popitem(last=False)
            for old in evicted:
                self._tokens.pop(old, None)
                self._refused.pop(old, None)
            self._forget_keys(evicted)

    # ---------------------------------------------------------------------------------------
    # The kept tokens
    # ---------------------------------------------------------------------------------------

    def _kept(self, key: Key) -> Optional[str]:
        """
        The token kept for a key, while it may still be used.

        Args:
            key: The key.

        Returns:
            The token, or None when none is kept or it is due to be replaced
            (and then it is dropped).
        """
        kept = self._tokens.get(key)
        if kept is None:
            return None
        if self._clock() >= kept.until:
            del self._tokens[key]
            return None
        return kept.token

    def _keep(self, key: Key, token: str, lifetime: float, asked: float) -> None:
        """
        Keep a new token for a key: until :data:`_EARLY` seconds before it expires, at least :data:`_LEAST`, never past its life.

        Its life runs from when it was asked for, never from when the answer
        came: a slow answer shortens how long it is kept, and one whose keep
        has already run out is used once and not kept.

        Args:
            key: The key.
            token: The token.
            lifetime: Its ``expires_in``, in seconds.
            asked: When it was asked for, on the flow's clock.
        """
        until = asked + min(lifetime, max(lifetime - _EARLY, _LEAST))
        self._tokens.pop(key, None)
        if self._clock() >= until:
            return
        self._tokens[key] = _Kept(token, until)
        while len(self._tokens) > self._capacity:
            self._tokens.popitem(last=False)

    # ---------------------------------------------------------------------------------------
    # The mint
    # ---------------------------------------------------------------------------------------

    async def _mint(self, provider: str, material: Any, client: httpx.AsyncClient) -> Tuple[str, float]:
        """
        Ask the token endpoint for a new token.

        Args:
            provider: The connection's type, which a message names.
            material: What :meth:`_credentials` returned for the exchange.
            client: The relay's upstream client.

        Returns:
            ``(access token, seconds it lives)``.

        Raises:
            FlowError: 401 ``auth_required`` when the endpoint refuses the
                connection's secret; 502 ``token_unavailable`` when the
                endpoint fails, is not reached in time or answers anything
                but a token; as the exchange refuses to send.
        """
        issuer = self.issuer
        # Under the flow's own module, as each flow logged before the cache was shared
        log = logging.getLogger(type(self).__module__)
        unavailable = f"{issuer}'s token endpoint gave the {provider} connection no access token"

        # Step 1: the request and its answer, within the timeout as a whole.
        # An error's text is never kept: none is expected to hold the secret,
        # but the exchange carries it, so only the error's kind is logged
        try:
            status, answer = await asyncio.wait_for(self._exchange(provider, material, client), timeout=self._timeout)
        except FlowError:
            raise
        except (asyncio.TimeoutError, httpx.TimeoutException):
            raise FlowError(
                502, 'token_unavailable', f"{issuer}'s token endpoint did not answer the {provider} connection in time"
            ) from None
        except Exception as error:
            log.debug('No %s token: the token endpoint failed (%s)', provider, type(error).__name__)
            raise FlowError(
                502,
                'token_unavailable',
                f"{issuer}'s token endpoint could not be reached for the {provider} connection",
            ) from None

        # Step 2: the answer as a JSON object; anything else is no token
        try:
            document = json.loads(answer.decode('utf-8'))
        except (ValueError, RecursionError):
            document = None
        if not isinstance(document, dict):
            log.debug('No %s token: the token endpoint answered %d without a JSON object', provider, status)
            raise FlowError(502, 'token_unavailable', unavailable)

        # Step 3: a refusal of the connection's secret needs a person; any other
        # error names the provider's code when it is one
        if status != 200:
            code = document.get('error')
            code = code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else ''
            log.debug('No %s token: the token endpoint answered %d %s', provider, status, code or '(no code)')
            if status in (400, 401) and code in self.refusals:
                raise FlowError(
                    401, 'auth_required', f"{issuer} refused the {provider} connection's {self.secret_noun} ({code})"
                )
            raise FlowError(502, 'token_unavailable', f'{unavailable} ({code})' if code else unavailable)

        # Step 4: a bearer token a header can carry, and its life in seconds
        token = document.get('access_token')
        token_type = document.get('token_type', 'Bearer')
        lifetime = seconds(document.get('expires_in'))
        if (
            not isinstance(token, str)
            or not _TOKEN_TEXT.fullmatch(token)
            or not isinstance(token_type, str)
            or token_type.lower() != 'bearer'
            or lifetime is None
        ):
            log.debug('No %s token: the token endpoint answered 200 without a usable token', provider)
            raise FlowError(502, 'token_unavailable', unavailable)
        return token, lifetime


async def read_answer(response: httpx.Response) -> Tuple[int, bytes]:
    """
    A token endpoint's status and body, :data:`MAX_ANSWER` bytes at most; the response is closed.

    Args:
        response: The response, sent with ``stream=True``.

    Returns:
        ``(status, the answer's body)``.

    Raises:
        ValueError: An answer longer than :data:`MAX_ANSWER`.
    """
    try:
        chunks = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > MAX_ANSWER:
                raise ValueError('the answer is too long')
            chunks.append(chunk)
        return response.status_code, b''.join(chunks)
    finally:
        await response.aclose()


def digest(secret: str) -> str:
    """
    What a kept token is keyed by in place of a secret.

    Args:
        secret: The secret.

    Returns:
        Its SHA-256, in hex.
    """
    return hashlib.sha256(secret.encode('utf-8', 'surrogatepass')).hexdigest()


def seconds(value: object) -> Optional[float]:
    """
    A token's ``expires_in``: a number of seconds, or the same in text.

    Args:
        value: The member's value.

    Returns:
        The seconds, or None when it is not a positive, finite number.
    """
    # Text of ASCII digits only, short enough for any real lifetime
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number > 0 else None
