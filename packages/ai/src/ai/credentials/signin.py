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
Sign-in connections: a grant kept fresh by the server, and served to a node as its access token alone.

A sign-in connection (one of ``google`` or ``microsoft`` in its ``user`` credential mode) is a connection whose
credential mode holds a field of type ``oauth2`` (:func:`grant_path`): its grant, the tokens the provider's sign-in
returned, as one JSON object's text::

    {"access_token": "...", "refresh_token": "...", "expiry_date": <ms since 1970>, "scope": "a b",
     "token_type": "Bearer", "oauth_server_url": "https://oauth2.rocketride.ai/refresh"}

The grant is the connection's secret, set by signing in on the connection screen. When a node fetches its
connection (``credential.get``), :func:`serve_grant` looks at the access token. One that is absent, or expires within
:data:`RENEW_BEFORE` seconds, is refreshed: the refresh token is sent to the OAuth broker the grant names, which must
be https and a broker host this server trusts (:func:`broker_hosts`). The answer's token, and its refresh token when
the provider issued a new one, are stored in the keyring as the connection's grant, and the node is served the fresh
token. The node is never served the refresh token, nor the broker's address.

Only the provider's word that the grant is no longer valid signs the connection out: an answer whose ``error`` is
one of :data:`GRANT_REFUSED` (``invalid_grant`` from either provider, Microsoft's ``interaction_required``, Google's
``admin_policy_enforced``). The connection's status then becomes ``auth_required`` and the fetch is refused
(:class:`SignInNeeded`), as a run on it is. Every other failure (no answer, a timeout, a 5xx, a 429, a proxy's 407,
an answer with no token) changes nothing: the fetch is refused for now (:class:`SignInUnavailable`).

Refreshes of one row in this process take turns, and each reads the row's grant again first, so a token another
fetch has just refreshed is served, not refreshed twice. Every write a refresh makes is conditional on the row still
holding the grant it read (:attr:`~ai.credentials.keyring.SecretEdit.expect`), in the keyring's own write: a sign-in,
a Disconnect or another process's refresh made while the provider answered is kept, never overwritten.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, FrozenSet, Mapping, Optional
from urllib.parse import urlparse

from ai.common import server_env
from ai.common.utils import outbound

from . import credential_types
from .keyring import RevisionStale, SecretChanged, SecretEdit, is_internal_type, keyring_backend, secret_fields

#: Seconds before its expiry at which a token is refreshed: a node asks again within the same window
RENEW_BEFORE = 300

#: Seconds a broker refresh may take
REFRESH_TIMEOUT = 10

#: The OAuth broker hosts a grant's refresh is sent to, besides the server's own (``RR_OAUTH_BROKER_URL``)
BUILT_IN_BROKER_HOSTS: FrozenSet[str] = frozenset({'oauth2.rocketride.ai', 'oauth.rocketride.ai'})

#: What a node is served of a grant: the token, what describes it and the account it is for (Google's hosted domain
#: and e-mail, which a sharing gate compares with), never the refresh token or the broker
SERVED_MEMBERS = ('access_token', 'expiry_date', 'scope', 'token_type', 'hd', 'email')

#: The status a connection takes when its grant is refused
AUTH_REQUIRED = 'auth_required'

#: The member a refused grant is kept with, in the sealed secret: the connection needs signing in again whatever
#: status an admin gives it later (disabled, then enabled). A new sign-in replaces the grant, and the mark with it
SIGNED_OUT = 'signedOut'

#: A token endpoint's ``error`` that says the grant is no longer valid, so only a new sign-in helps:
#: ``invalid_grant`` (RFC 6749 section 5.2; Google: "the token may have expired or has been invalidated",
#: developers.google.com/identity/protocols/oauth2/web-server; Microsoft: learn.microsoft.com/entra/identity-platform/
#: v2-oauth2-auth-code-flow, "Error codes for token endpoint errors"), Microsoft's ``interaction_required`` ("another
#: authentication step is required", same table) and Google's ``admin_policy_enforced`` (a service the grant names
#: is restricted, developers.google.com/identity/protocols/oauth2, "Refresh token expiration")
GRANT_REFUSED: FrozenSet[str] = frozenset({'invalid_grant', 'interaction_required', 'admin_policy_enforced'})

#: The most bytes of an error answer read, to find its ``error``
ERROR_BODY_MAX = 65536

#: Why a fetch is refused when the provider cannot renew the grant now
UNREACHABLE = 'the sign-in provider could not be reached: try again later'

#: How many times one fetch renews a grant that another write replaced while the provider answered
_ATTEMPTS = 2

# One lock per row, so two fetches of one connection do not refresh it at once; never released, a row's lock is a
# few bytes and the set of rows a process serves is bounded by its keyring
_row_locks: Dict[str, threading.Lock] = {}
_row_locks_guard = threading.Lock()


class SignInNeeded(Exception):
    """The provider refused the grant: the connection is marked ``auth_required`` and needs signing in again."""


class SignInUnavailable(Exception):
    """The grant could not be refreshed now (the broker could not be reached); nothing was changed."""


def grant_path(type_name: str, fields: Mapping[str, Any]) -> Optional[str]:
    """
    The path of the field a connection keeps its grant in; None for a connection that is no sign-in.

    A connection is a sign-in when its credential mode holds a field of type ``oauth2``
    (``credential_types.grant_field``): a Google connection in its ``user`` mode is one, the same type's service
    account is not.

    Args:
        type_name: The connection's credential type.
        fields: The connection's plain fields, by path: where its credential mode is.

    Returns:
        The grant field's path (``user.grant``), or None.
    """
    return credential_types.grant_field(credential_types.credential_types().get(type_name), fields)


def broker_hosts() -> FrozenSet[str]:
    """
    The hosts a refresh token may be sent to: RocketRide's brokers and the operator's own.

    Returns:
        The hosts, lowercase. A ``RR_OAUTH_BROKER_URL`` that is not a valid broker URL adds none.
    """
    hosts = set(BUILT_IN_BROKER_HOSTS)
    try:
        own = server_env.oauth_broker_url()
    except ValueError:
        own = None
    if own:
        host = urlparse(own).hostname
        if host:
            hosts.add(host.lower())
    return frozenset(hosts)


def _broker_url(grant: Mapping[str, Any]) -> Optional[str]:
    """The grant's broker refresh URL when it is https on a trusted broker host, else None."""
    url = grant.get('oauth_server_url')
    if not isinstance(url, str) or not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.hostname.lower() not in broker_hosts():
        return None
    return url


def _expires_at(grant: Mapping[str, Any]) -> Optional[float]:
    """The grant's expiry in seconds since 1970; None when it names none or a value that is no number."""
    value = grant.get('expiry_date')
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value) / 1000.0
    except (TypeError, ValueError):
        return None


def is_fresh(grant: Mapping[str, Any], now: Optional[float] = None) -> bool:
    """
    Whether a grant's access token can be served as it is.

    Args:
        grant: The grant.
        now: Seconds since 1970 (this moment when None).

    Returns:
        True when it holds a token that names no expiry, or one more than :data:`RENEW_BEFORE` seconds away.
    """
    if not str(grant.get('access_token') or '').strip():
        return False
    expires = _expires_at(grant)
    if expires is None:
        return True
    return expires - (time.time() if now is None else now) > RENEW_BEFORE


def _post(url: str, body: bytes) -> Dict[str, Any]:
    """
    POST a refresh to the broker through the server's outbound opener: the operator's proxy and CA, never the environment's.

    Args:
        url: The broker's refresh URL.
        body: The JSON request.

    Returns:
        The broker's JSON answer, whatever its status: an error status's answer names its ``error`` there.

    Raises:
        SignInUnavailable: The broker could not be reached, or answered with something that is not a JSON object.
    """
    request = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with outbound.urllib_opener().open(request, timeout=REFRESH_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        # An error status: its answer says whether the grant is refused (HTTPError is a URLError, so it comes first)
        try:
            raw = error.read(ERROR_BODY_MAX)
        except OSError:
            raw = b''
        finally:
            error.close()
    except OSError:
        # URLError, a timeout, a reset: nothing was answered
        raise SignInUnavailable(UNREACHABLE) from None
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise SignInUnavailable(UNREACHABLE)
    return answer


def refreshed(
    grant: Mapping[str, Any], post: Optional[Callable[[str, bytes], Dict[str, Any]]] = None
) -> Dict[str, Any]:
    """
    The grant with a new access token from its broker.

    Args:
        grant: The grant as stored.
        post: The broker call (:func:`_post` when None).

    Returns:
        The grant with the new token and expiry, and the new refresh token when the broker issued one.

    Raises:
        SignInNeeded: The grant holds no refresh token or no trusted broker, or the provider answered that it is no
            longer valid (:data:`GRANT_REFUSED`).
        SignInUnavailable: The broker could not be reached, or answered with no token and no such refusal.
    """
    refresh_token = str(grant.get('refresh_token') or '').strip()
    url = _broker_url(grant)
    if not refresh_token or url is None:
        raise SignInNeeded('the sign-in cannot be renewed')
    answer = (post or _post)(url, json.dumps({'refresh_token': refresh_token}).encode())
    error = answer.get('error')
    if isinstance(error, str) and error in GRANT_REFUSED:
        raise SignInNeeded('the provider refused the sign-in')
    token = str(answer.get('access_token') or '').strip()
    if not token:
        raise SignInUnavailable(UNREACHABLE)
    renewed = dict(grant)
    renewed['access_token'] = token
    # No expiry answered is a token that names none, not the old, past one
    expiry = answer.get('expiry_date')
    if expiry is None and isinstance(answer.get('expires_in'), (int, float)):
        expiry = int((time.time() + float(answer['expires_in'])) * 1000)
    renewed['expiry_date'] = expiry
    if str(answer.get('refresh_token') or '').strip():
        renewed['refresh_token'] = str(answer['refresh_token']).strip()
    if str(answer.get('scope') or '').strip():
        renewed['scope'] = str(answer['scope']).strip()
    return renewed


def served(grant: Mapping[str, Any]) -> str:
    """A grant as a node is served it: :data:`SERVED_MEMBERS` alone, as JSON text."""
    return json.dumps({name: grant[name] for name in SERVED_MEMBERS if grant.get(name) is not None})


def _lock_for(row_id: str) -> threading.Lock:
    """The lock refreshes of one row take turns on."""
    with _row_locks_guard:
        return _row_locks.setdefault(row_id, threading.Lock())


def _parse(text: Any) -> Optional[Dict[str, Any]]:
    """A grant's text as a mapping, or None when it is not a JSON object or is marked signed out (:data:`SIGNED_OUT`)."""
    try:
        grant = json.loads(str(text or ''))
    except ValueError:
        return None
    return grant if isinstance(grant, dict) and grant.get(SIGNED_OUT) is not True else None


def _held(backend: Any, row_id: str, path: str) -> Optional[str]:
    """The grant's text the row holds now at ``path`` (its secret read again), or None when it holds none."""
    return (secret_fields(backend.secret(row_id)) or {}).get(path)


def _while_held(path: str, held_text: Optional[str], given: Optional[str] = None) -> SecretEdit:
    """
    An edit of the grant the keyring applies only while the row still holds ``held_text`` (none, when None).

    Args:
        path: The grant field's path (:func:`grant_path`).
        held_text: The grant's text the row held when it was read.
        given: The grant's text to store; None keeps what is held.

    Returns:
        The edit. One that keeps the grant writes it back as it is, or removes none when none is held, so the store
        has a field to apply it to.
    """
    expect = {path: held_text}
    if given is not None:
        return SecretEdit.of({path: given}, expect=expect)
    if held_text is not None:
        return SecretEdit.of({path: held_text}, expect=expect)
    return SecretEdit.of({}, clear=(path,), expect=expect)


def mark_if_signed_out(backend: Any, row_id: str, org_id: str, revision: str, path: str) -> Any:
    """
    Store ``auth_required`` on an active sign-in row that holds no grant it can be served from: none, an unreadable
    one, or one marked :data:`SIGNED_OUT`.

    Blocking (keyring reads and a write): run it off the event loop.

    Args:
        backend: The keyring.
        row_id: The connection's keyring row, active.
        org_id: The org the row lives in.
        revision: The row's revision as the write that made it active left it: a write since (a disable, a delete)
            stands, and nothing is written.
        path: The grant field's path (:func:`grant_path`).

    Returns:
        The row as the write left it; None when its grant can be served, the row is no longer active or was written
        since ``revision``, or a new sign-in landed meanwhile.
    """
    try:
        held_text = _held(backend, row_id, path)
    except KeyError:
        # Disabled, signed out or deleted since it was made active: that write stands
        return None
    if _parse(held_text) is not None:
        return None
    try:
        return _mark_signed_out(backend, row_id, org_id, path, held_text, revision)
    except (SecretChanged, RevisionStale):
        return None


def _mark_signed_out(
    backend: Any, row_id: str, org_id: str, path: str, held_text: Optional[str], revision: Optional[str] = None
) -> Any:
    """
    Store ``auth_required`` on the row while it still holds the grant that was refused: a run on it is refused until someone signs in again.

    The grant is kept marked :data:`SIGNED_OUT` in the same write, so the row still needs a sign-in after an admin
    disables and enables it.

    Args:
        backend: The keyring.
        row_id: The connection's keyring row.
        org_id: The org the row lives in.
        path: The grant field's path (:func:`grant_path`).
        held_text: The grant's text the row held when it was read; None when it held none.
        revision: The row's revision the write is held to; None writes whatever revision the row holds.

    Returns:
        The row as the write left it.

    Raises:
        SecretChanged: The row holds another grant now (a new sign-in): nothing was written.
        RevisionStale: The row was written since ``revision``: nothing was written.
    """
    try:
        held = json.loads(str(held_text or ''))
    except ValueError:
        held = None
    marked = json.dumps({**held, SIGNED_OUT: True}) if isinstance(held, dict) else None
    return backend.update(
        row_id,
        org_id=org_id,
        status=AUTH_REQUIRED,
        secret_edit=_while_held(path, held_text, marked),
        revision=revision,
    )


def _renewed(backend: Any, row_id: str, org_id: str, path: str) -> Dict[str, Any]:
    """
    The row's grant, fresh: as held when it is, else refreshed and stored while the row still holds what was renewed.

    Called under the row's lock. The grant is read again first: another fetch may have stored a fresh one, and a person
    may have signed in again or disconnected since the fetch read the row. A grant another write replaces while the
    provider answers is read again, up to :data:`_ATTEMPTS` times: its renewed token is never stored or served.

    Args:
        backend: The keyring.
        row_id: The connection's keyring row.
        org_id: The org the row lives in.
        path: The grant field's path (:func:`grant_path`).

    Returns:
        The fresh grant.

    Raises:
        SignInNeeded: The row holds no grant, or the provider refused it; the row is now ``auth_required``.
        SignInUnavailable: The provider could not renew it now, the row kept changing while it was renewed, or
            the row is gone, inactive or no longer in the credential mode that holds this grant.
    """
    for _attempt in range(_ATTEMPTS):
        # The row as it is now: its owner may have moved it to a credential mode that signs in to nothing (a
        # service account's key) since the fetch read it. Such a row holds no grant because it needs none, so it
        # is never marked signed out: this fetch read an older row, and is refused for now
        row = backend.get(row_id)
        if row is None or grant_path(row.provider, row.fields) != path:
            raise SignInUnavailable(UNREACHABLE)
        held_text = _held(backend, row_id, path)
        held = _parse(held_text)
        if held is not None and is_fresh(held):
            return held
        try:
            try:
                if held is None:
                    raise SignInNeeded('the connection holds no sign-in')
                renewed = refreshed(held)
            except SignInNeeded:
                # Held to the row just read: a write since (a move to another mode among them) leaves it unmarked
                _mark_signed_out(backend, row_id, org_id, path, held_text, row.revision or None)
                raise
            backend.update(row_id, org_id=org_id, secret_edit=_while_held(path, held_text, json.dumps(renewed)))
        except (SecretChanged, RevisionStale):
            # A sign-in, a Disconnect, another process's refresh or any other write of the row was stored while
            # the provider answered: what was renewed or refused is that older row's grant, so it is read again
            continue
        return renewed
    raise SignInUnavailable(UNREACHABLE)


def serve_grant(row_id: str, org_id: str, fields: Mapping[str, Any], path: str) -> Dict[str, Any]:
    """
    A sign-in connection's fields as a node is served them: the grant refreshed when it must be, as its access part.

    Blocking (a keyring write, a broker call): run it off the event loop.

    Args:
        row_id: The connection's keyring row.
        org_id: The org the row lives in.
        fields: The row's fields as read, by path, its grant among them.
        path: The grant field's path (:func:`grant_path`).

    Returns:
        The fields, the grant replaced by its served form (:func:`served`).

    Raises:
        SignInNeeded: The row holds no readable grant, or the provider refused it; the row is now
            ``auth_required``. Also a row of the server's own internal type (:func:`is_internal_type`), which is left
            as it is.
        SignInUnavailable: The grant needs refreshing and the provider could not renew it now; nothing was changed.
    """
    backend = keyring_backend()
    # A row of the server's own internal type (an org's run-log key) is no sign-in: its secret is never read here,
    # and nothing is written to it
    row = backend.get(row_id)
    if row is not None and is_internal_type(row.provider):
        raise SignInNeeded('the connection holds no sign-in')
    grant = _parse(fields.get(path))
    if grant is None or not is_fresh(grant):
        with _lock_for(row_id):
            grant = _renewed(backend, row_id, org_id, path)
    return {**fields, path: served(grant)}
