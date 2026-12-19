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
The OSS keyring: credentials in a file the server owns.

On OSS the server keeps its keyring in ``credentials.json``; the SaaS extension
registers its database backend in this one's place. Only the server reads and
writes the file. Engines and nodes never see it or its key: the server's
credential fetch asks :meth:`FileKeyringBackend.secret` for a connection's
secret fields and hands a node only its own connection's fields.

The file:

.. code-block:: json

    {
      "version": 1,
      "key_id": "<32 hex digits>",
      "accounts": [
        {
          "id": "<32 hex digits>",
          "org_id": "<the org the account lives in, whatever its scope>",
          "scope_kind": "user",
          "scope_id": "<the user's, team's or org's id (an org account's is its org_id)>",
          "provider": "openai",
          "name": "work",
          "origin": "https://api.openai.com",
          "fields": {},
          "scopes": [],
          "status": "active",
          "created_at": "2026-11-30T18:04:05Z",
          "updated_at": "2026-11-30T18:04:05Z",
          "nonce": "<base64: 12 bytes>",
          "ciphertext": "<base64: the sealed secret and its 16-byte tag>"
        }
      ],
      "choices": [
        {
          "org_id": "...",
          "owner_kind": "user",
          "owner_id": "<the user's, team's or org's id (an org's is its org_id)>",
          "pipeline_key": "<developerId>.<pipeId>",
          "node_id": "...",
          "credential_id": "<an account's id, one of that owner's own>",
          "updated_at": "2026-11-30T18:04:05Z"
        }
      ],
      "requirements": [
        {
          "org_id": "...",
          "pipeline_key": "<developerId>.<pipeId>",
          "node_id": "...",
          "type": "qdrant",
          "scopes": ["<a fixed name or a target the node needs>"],
          "title": "<the node's display title, or ''>",
          "pipeline": "<the pipeline's display name, or ''>",
          "recorded_by": "<the person a dev pipeline's requirement was recorded for, or null>",
          "updated_at": "2026-11-30T18:04:05Z"
        }
      ]
    }

- **Secrets** are sealed with AES-256-GCM under a master key kept in
  ``credentials.key`` beside the file: 32 random bytes, made on the first
  write. The associated data is the account's identity (id, org, scope,
  provider, name), so a ciphertext copied onto another entry, or an entry
  edited to another org, scope or name, no longer opens. Everything else sits
  outside the ciphertext, so listing and resolving never touch a secret.
- **Orgs.** Every account names its org, a person's own and a team's as well
  as the org's, and nothing resolves or is chosen across orgs: a person's own
  account in one org is not theirs to use in another.
- **key_id** is an HMAC-SHA256 of a fixed string under the master key. It tells
  a wrong key file apart from a tampered entry and says nothing about the key.
- **Choices** are each level's (a person's, a team's, the org's) credential
  for one node of one pipeline, keyed by (org, owner kind, owner id, pipeline,
  node); a ``.pipe`` names no credential. A level chooses only its own
  accounts. Deleting a credential deletes its choices.
- **Picks**, which an unreleased server kept in place of choices, are not
  read: a file that still holds ``picks`` opens without them, says so in the
  log, and the next write leaves them out. Their nodes are chosen for again.
- **Requirements** are what each credentialed node of a pipeline needs (its
  credential type and scopes), keyed by (org, pipeline, recorder, node) and
  replaced per pipeline and recorder: what the Agent Connections screens
  list. The recorder is the person a dev pipeline (``dev:...``) was
  validated or run by, so each person's unpublished work is theirs alone to
  see; a published pipeline's requirements have none and are the org's.
- **Scopes** of an account are what it allows: catalog short names and
  targets (a collection's name), each non-empty printable text that is one
  path segment the shared scope rule can match (``ai.common.scopes``,
  ``usable_target``: no ``/``, ``\\``, ``%`` or dot segment; a server
  decodes ``%`` before it routes, so ``a%62`` would reach ``ab``). Another
  is refused as it is given; one read from the file is kept, so the keyring
  still opens and an operator can remove it, and the rule never matches it.
- **Writes** go to a temporary file in the same folder, are flushed to disk and
  swapped in with ``os.replace``, under an exclusive lock on
  ``credentials.json.lock`` (and a thread lock), so a crash or two writers
  never leave a half-written file and never lose each other's change.
- **Reads** keep the parsed file and check its identity, modification time and
  size on every call, so a change written by another process is seen without a
  restart.
- **Permissions.** Both files are made readable and writable by the server's
  user alone before a byte is written: mode 0600 on POSIX; on Windows, a
  protected DACL with one entry for the process's user, set through pywin32
  (a baseline requirement there). A file that cannot be made private is not
  written at all: the write fails, naming the file, rather than leave the key
  open to whoever its folder lets in.
- **The folder.** On POSIX an existing folder of the file is refused before
  anything in it is read when it is a symbolic link, is not owned by the
  server's effective user, or its group or other users may write in it:
  another local user could have made it, or may put a key file and
  connections sealed under that key in it, which the server would load as
  its own. One that does not exist yet is made on the first write, mode 0700.
"""

from __future__ import annotations

import base64
import collections.abc
import contextlib
import copy
import errno
import hashlib
import hmac
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
import types
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
)

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .keyring import AccountRef, RowCheck, ScopeEdit, SecretEdit, connection_id_from, secret_fields
from ai.common.scopes import target_refusal, usable_target

if TYPE_CHECKING:
    from .origins import KeyGuard

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

_T = TypeVar('_T')

_log = logging.getLogger(__name__)

#: The file format this module reads and writes.
FILE_VERSION = 1

#: Who an account belongs to, in the order an account is resolved through them.
SCOPE_KINDS = ('user', 'team', 'org')

#: The one status an account is used in. Any other keeps it out of
#: :meth:`FileKeyringBackend.get`, :meth:`~FileKeyringBackend.usable` and
#: :meth:`~FileKeyringBackend.secret`.
ACTIVE = 'active'

#: Every status an account may have. ``auth_required`` marks a sign-in to
#: renew (an OAuth refresh refused), never one a person sets.
STATUSES = ('active', 'disabled', 'auth_required')

# An account name travels inside labels, so it follows the label's rule (label.py)
_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}')

# A provider (the credential type) is a catalog short name
_PROVIDER = re.compile(r'[a-z0-9_]{1,64}')

# Account ids and the key id: 32 lowercase hex digits
_HEX32 = re.compile(r'[0-9a-f]{32}')

_KEY_BYTES = 32
_NONCE_BYTES = 12
_TAG_BYTES = 16

# Bounds that keep a mistaken call from bloating the file
_MAX_SECRET = 65536
_MAX_ID = 256
_MAX_SCOPE = 256
_MAX_TITLE = 256
_MAX_PIPELINE_KEY = 512
_MAX_ORIGIN = 2048
_MAX_TIME = 64

# Domain separation: a sealed secret and the key id can never be mistaken for anything else
_AAD_TAG = 'rocketride-keyring/1'
_KEY_ID_INPUT = b'rocketride-keyring key id/1'

# On Windows os.replace is refused while another process (a reader, a virus
# scanner, the indexer) holds the file open, which lasts a moment; elsewhere it
# is tried once
_REPLACE_TRIES = 20 if os.name == 'nt' else 1
_REPLACE_PAUSE_SECS = 0.05

# Whether a folder is flushed after a replace: POSIX only, since Windows
# cannot open a folder to flush it (NTFS journals the rename itself)
_DIRECTORY_FSYNC = os.name != 'nt'

# How long a writer waits for another writer's lock before giving up (Windows;
# POSIX flock waits for as long as it takes, and is let go when its holder dies)
_LOCK_WAIT_SECS = 30.0
_LOCK_PAUSE_SECS = 0.01

# (identity, modification time, size) of a file as it was read
_Stamp = Tuple[int, int, int]


# =============================================================================
# Errors and the non-secret view of an account
# =============================================================================


class CredentialsError(Exception):
    """Every error the file keyring raises. Its message names files, ids and fields, never a secret or the key."""


class CredentialsFileError(CredentialsError):
    """The keyring file or its key file cannot be used: unreadable, corrupt, missing or the wrong key."""


class CredentialsInvalid(CredentialsError, ValueError):
    """
    An argument to a management call is not well formed.

    Attributes:
        field: The argument's name.
    """

    def __init__(self, field: str, message: str) -> None:
        """
        Args:
            field: The argument's name.
            message: A sentence for the user; never the value when it may be a secret.
        """
        super().__init__(message)
        self.field = field


class AccountExists(CredentialsInvalid):
    """Another account has the same scope, provider and name."""


class AccountNotFound(CredentialsError, KeyError):
    """No account has this id: the ``KeyError`` the keyring protocol's ``secret`` raises."""

    def __str__(self) -> str:
        """The message as written: ``KeyError`` would show it quoted, as a key."""
        return str(self.args[0]) if self.args else ''


class AccountInactive(AccountNotFound):
    """The account exists but is not active: as good as gone, so the credential fetch never hands out its secret."""


@dataclass(frozen=True)
class StoredAccount:
    """
    One account as the management calls show it: everything but its secret.

    Attributes:
        id: The account's id (32 hex digits), the ``row_id`` of the keyring protocol.
        org_id: The org the account lives in, whatever its scope.
        scope_kind: ``user``, ``team`` or ``org``.
        scope_id: The id of the user, team or org the account belongs to.
        provider: The credential type, a catalog short name.
        name: The account's name, unique per org, scope and provider.
        origin: The destination the secret may be sent to.
        fields: The account's non-secret settings (host, port, region, ...).
        scopes: The scopes the credential holds, sorted.
        status: One of :data:`STATUSES`.
        created_at: When it was created, ISO 8601 in UTC.
        updated_at: When it last changed, ISO 8601 in UTC.
    """

    id: str
    org_id: str
    scope_kind: str
    scope_id: str
    provider: str
    name: str
    origin: str
    fields: Mapping[str, Any]
    scopes: Tuple[str, ...]
    status: str
    created_at: str
    updated_at: str


# =============================================================================
# Validation
# =============================================================================


def _check_scope_kind(value: Any) -> str:
    """
    Check an account's scope kind.

    Args:
        value: The value given.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not ``user``, ``team`` or ``org``.
    """
    if value not in SCOPE_KINDS:
        raise CredentialsInvalid('scope_kind', f'An account belongs to a user, a team or an org, not {value!r}')
    return value


def _check_text(field: str, value: Any, limit: int) -> str:
    """
    Check an id that comes from elsewhere in the server (a user, team, org, pipeline or node).

    Args:
        field: The argument's name, for the message.
        value: The value given.
        limit: Its longest allowed length.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not 1 to ``limit`` printable characters.
    """
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise CredentialsInvalid(field, f'{field} is 1 to {limit} printable characters')
    return value


def _check_hex32(field: str, value: Any) -> str:
    """
    Check an account id.

    Args:
        field: The argument's name, for the message.
        value: The value given.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not 32 lowercase hex digits.
    """
    if not isinstance(value, str) or not _HEX32.fullmatch(value):
        raise CredentialsInvalid(field, f'{field} is 32 lowercase hex digits')
    return value


def _check_name(value: Any) -> str:
    """
    Check an account name.

    Args:
        value: The value given.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It holds a character a label cannot carry, or is empty or too long.
    """
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise CredentialsInvalid('name', f'An account name is 1 to 64 letters, digits, "-" or "_", not {value!r}')
    return value


def _check_provider(value: Any) -> str:
    """
    Check a provider (the credential type).

    Args:
        value: The value given.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not a catalog short name.
    """
    if not isinstance(value, str) or not _PROVIDER.fullmatch(value):
        raise CredentialsInvalid('provider', f'A provider is 1 to 64 lowercase letters, digits or "_", not {value!r}')
    return value


def _check_origin(value: Any) -> str:
    """
    Check an account's origin.

    Args:
        value: The value given; None is the empty origin.

    Returns:
        The origin.

    Raises:
        CredentialsInvalid: It is not printable text of at most 2048 characters.
    """
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > _MAX_ORIGIN or not value.isprintable():
        raise CredentialsInvalid('origin', f'An origin is printable text of at most {_MAX_ORIGIN} characters')
    return value


def _check_fields(value: Any) -> Dict[str, Any]:
    """
    Check an account's non-secret fields and take a copy of them.

    Args:
        value: The value given; None is no fields.

    Returns:
        A deep copy, as JSON would read it back (tuples become lists).

    Raises:
        CredentialsInvalid: It is not a mapping with text keys whose values JSON can hold.
    """
    if value is None:
        return {}
    if not isinstance(value, collections.abc.Mapping) or not all(isinstance(key, str) for key in value):
        raise CredentialsInvalid('fields', "An account's fields are a mapping with text keys")
    try:
        # A round trip through JSON both checks the values and copies them deeply
        return json.loads(json.dumps(dict(value), allow_nan=False))
    except (TypeError, ValueError):
        raise CredentialsInvalid('fields', "An account's fields hold only values JSON can carry") from None


def _check_scopes(value: Any) -> List[str]:
    """
    Check the scopes a credential holds (catalog short names and targets) and put them in their one canonical order.

    Args:
        value: The value given; None is no scopes.

    Returns:
        The scopes, sorted and without repeats.

    Raises:
        CredentialsInvalid: It is text rather than a list, or a scope is not
            a name or a target: 1 to 256 printable characters.
    """
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, collections.abc.Iterable):
        raise CredentialsInvalid('scopes', 'Scopes are a list of names and targets')
    scopes = list(value)
    for scope in scopes:
        # A catalog short name (sheets) or a target read from a node's config
        # (a collection's name): any text a person can read back, never a
        # control character
        if not isinstance(scope, str) or not 0 < len(scope) <= _MAX_SCOPE or not scope.isprintable():
            raise CredentialsInvalid('scopes', f'A scope is 1 to {_MAX_SCOPE} printable characters')
    return sorted(set(scopes))


def _check_given_scopes(value: Any) -> List[str]:
    """
    Check the scopes a management call gives an account: what it allows, by the shared scope rule.

    The rule is :mod:`ai.common.scopes`, which decides what a connection's
    scopes admit (:func:`~ai.common.scopes.scopes_admit`). A scope it could
    never match (:func:`~ai.common.scopes.usable_target`: ``/``, ``\\``,
    ``%``, a dot segment) is refused on save, with the refusal every place
    that takes a target gives (:func:`~ai.common.scopes.target_refusal`).
    The file's own scopes are read without this check, so a keyring holding
    one stored before it still opens and an operator can remove it; it
    admits nothing, because a node's target that is not usable is refused at
    start with the same refusal.

    Args:
        value: The value given; None is no scopes.

    Returns:
        The scopes, sorted and without repeats.

    Raises:
        CredentialsInvalid: As :func:`_check_scopes`, or a scope the scope rule cannot match.
    """
    scopes = _check_scopes(value)
    if not all(usable_target(scope) for scope in scopes):
        raise CredentialsInvalid('scopes', target_refusal('scopes'))
    return scopes


def _check_scope_edit(edit: Any, scopes: Any) -> Optional[ScopeEdit]:
    """
    Check an edit of an account's scopes before the write that applies it.

    What it adds is checked as any scope given is (:func:`_check_given_scopes`).
    What it removes needs only to be names: removing a scope stored before
    that check (one the scope rule never matches) is how an operator removes it.

    Args:
        edit: The edit given, or None.
        scopes: The ``scopes`` given beside it, or None: never both.

    Returns:
        The edit, its lists checked and without repeats; None for none.

    Raises:
        CredentialsInvalid: Both are given, the edit is not a :class:`ScopeEdit`,
            its limit is not a whole number, or a name is not well formed.
    """
    if edit is None:
        return None
    if scopes is not None:
        raise CredentialsInvalid('scopes', 'Scopes are replaced or edited, not both at once')
    if not isinstance(edit, ScopeEdit) or type(edit.limit) is not int or edit.limit < 0:
        raise CredentialsInvalid('scopes', "The edit of an account's scopes is not well formed")
    return ScopeEdit(
        added=tuple(_check_given_scopes(edit.added)),
        removed=tuple(_check_scopes(edit.removed)),
        limit=edit.limit,
    )


def _check_file_scopes(value: Any) -> List[str]:
    """
    Check the scopes of an account read from the keyring file, which always holds them as a list.

    The management calls take any iterable (:func:`_check_scopes`), but a JSON
    object read that way would count as its keys alone, its values dropped,
    and the next write would keep that changed meaning. So the file's value
    must be an array.

    Args:
        value: The value read.

    Returns:
        The scopes, sorted and without repeats.

    Raises:
        CredentialsInvalid: It is not a JSON array, or a scope is not a name or a target.
    """
    if not isinstance(value, list):
        raise CredentialsInvalid('scopes', 'Scopes in the keyring file are a JSON array')
    return _check_scopes(value)


def _check_status(value: Any) -> str:
    """
    Check an account's status.

    Args:
        value: The value given.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not one of :data:`STATUSES`.
    """
    if value not in STATUSES:
        raise CredentialsInvalid('status', f"An account's status is one of {', '.join(STATUSES)}, not {value!r}")
    return value


def _check_revision(value: Any) -> int:
    """
    Check an account's revision: how many writes it has had since revisions began.

    Args:
        value: The value read (0 for a row written before revisions existed).

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not a whole number of at least 0 (a bool is not one).
    """
    if type(value) is not int or value < 0:
        raise CredentialsInvalid('revision', "An account's revision is a whole number of at least 0")
    return value


def _next_revision(old: Mapping[str, Any]) -> int:
    """The revision a write of ``old`` gives its row: one more than it had (0 for a row with none)."""
    return int(old.get('revision', 0)) + 1


def _check_secret(value: Any) -> str:
    """
    Check a secret without ever repeating it.

    Args:
        value: The value given: the credential's secret fields as one JSON object's text.

    Returns:
        The value.

    Raises:
        CredentialsInvalid: It is not text, is empty or is too long, cannot be
            written as UTF-8, is not one JSON object whose members are
            non-empty text UTF-8 can carry once decoded
            (:func:`~ai.credentials.keyring.secret_fields`; ``{}``, a keyless
            connection's, is one). The message says which, never what the
            value was. Several members are one secret: a database login's
            password and its read-only user's, an S3 key's session token;
            a node is handed every member a row holds, except that a login
            with a read-only user is handed a tier's user and password only
            when the row's scopes grant that tier (``write``, ``read``).
    """
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_SECRET:
        raise CredentialsInvalid('secret', f'A secret is text of 1 to {_MAX_SECRET} characters')

    # Sealing encodes it as UTF-8, after the first create has made the key
    # file; text that cannot be (an unpaired surrogate) is refused before
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise CredentialsInvalid('secret', 'A secret is text that can be written as UTF-8') from None

    # The credential fetch reads what it opens with the same definition, so a secret
    # accepted here is one a node can use, not one that fails on first use.
    # It checks the members as decoded too: a JSON escape can spell in ASCII
    # an unpaired surrogate the check above never sees
    if secret_fields(value) is None:
        raise CredentialsInvalid(
            'secret', 'A secret is one JSON object of its secret fields, each non-empty UTF-8 text ({"apikey": "..."})'
        )
    return value


def _check_sealed(field: str, value: Any, least: int, most: Optional[int]) -> str:
    """
    Check a base64 value read from the file and the length of what it holds.

    Args:
        field: Its name, for the message.
        value: The value read.
        least: The fewest bytes it may decode to.
        most: The most bytes it may decode to, or None for no limit.

    Returns:
        The value, still base64.

    Raises:
        CredentialsInvalid: It is not base64, or decodes to the wrong length.
    """
    try:
        size = len(base64.b64decode(value, validate=True)) if isinstance(value, str) else -1
    except ValueError:
        size = -1
    if size < least or (most is not None and size > most):
        raise CredentialsInvalid(field, f'{field} is base64 of the right length')
    return value


def _check_org_scope(account: Mapping[str, Any]) -> None:
    """
    Check that an org account names its own org, so its two org ids can never disagree.

    Args:
        account: The account's entry, with ``org_id``, ``scope_kind`` and ``scope_id``.

    Raises:
        CredentialsInvalid: An org account's ``scope_id`` is not its ``org_id``.
    """
    if account['scope_kind'] == 'org' and account['scope_id'] != account['org_id']:
        raise CredentialsInvalid('scope_id', "An org account's scope_id is its org_id")


# =============================================================================
# Sealing
# =============================================================================


def _now() -> str:
    """The time now, ISO 8601 in UTC to the second."""
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _identity(account: Mapping[str, Any]) -> Tuple[str, str, str, str, str]:
    """
    What makes an account unique: its org, scope, provider and name.

    Args:
        account: The account's entry.

    Returns:
        ``(org_id, scope_kind, scope_id, provider, name)``.
    """
    return (account['org_id'], account['scope_kind'], account['scope_id'], account['provider'], account['name'])


def _choice_key(choice: Mapping[str, Any]) -> Tuple[str, str, str, str, str]:
    """
    What makes a choice unique: whose it is and which node of which pipeline it is for.

    Args:
        choice: The choice's entry.

    Returns:
        ``(org_id, owner_kind, owner_id, pipeline_key, node_id)``.
    """
    return (choice['org_id'], choice['owner_kind'], choice['owner_id'], choice['pipeline_key'], choice['node_id'])


def _requirement_key(requirement: Mapping[str, Any]) -> Tuple[str, str, str, str]:
    """
    What makes a requirement unique: which node of which pipeline of which org it is for, and who recorded it.

    Args:
        requirement: The requirement's entry.

    Returns:
        ``(org_id, pipeline_key, recorded_by, node_id)``; ``recorded_by`` is
        ``''`` for an entry nobody recorded (a person's id is never empty).
    """
    return (
        requirement['org_id'],
        requirement['pipeline_key'],
        requirement.get('recorded_by') or '',
        requirement['node_id'],
    )


def _check_recorded_by(value: Any) -> Optional[str]:
    """
    Check who a requirement is recorded for.

    Args:
        value: The person's id; None or ``''`` is nobody.

    Returns:
        The id, or None for nobody.

    Raises:
        CredentialsInvalid: It is not a person's id.
    """
    if value is None or value == '':
        return None
    return _check_text('recorded_by', value, _MAX_ID)


def _check_owner(org_id: Any, owner_kind: Any, owner_id: Any) -> Tuple[str, str, str]:
    """
    Check the level a choice belongs to.

    Args:
        org_id: The org.
        owner_kind: ``user``, ``team`` or ``org``.
        owner_id: That user's, team's or org's id.

    Returns:
        ``(org_id, owner_kind, owner_id)``.

    Raises:
        CredentialsInvalid: An id is not well formed, the kind is unknown, or
            the org level names another org.
    """
    org_id = _check_text('org_id', org_id, _MAX_ID)
    if owner_kind not in SCOPE_KINDS:
        raise CredentialsInvalid('owner_kind', f'A choice belongs to a user, a team or an org, not {owner_kind!r}')
    owner_id = _check_text('owner_id', owner_id, _MAX_ID)
    if owner_kind == 'org' and owner_id != org_id:
        raise CredentialsInvalid('owner_id', "The org level's owner id is the org's id")
    return org_id, owner_kind, owner_id


def _check_title(field: str, value: Any) -> str:
    """
    Check a display name kept beside a requirement (a node's title, a pipeline's name).

    Args:
        field: The entry's key, for the message.
        value: The value given; None is none.

    Returns:
        The text, ``''`` for none.

    Raises:
        CredentialsInvalid: It is not text of at most 256 printable characters.
    """
    if value is None or value == '':
        return ''
    if not isinstance(value, str) or len(value) > _MAX_TITLE or not value.isprintable():
        raise CredentialsInvalid(field, f'{field} is at most {_MAX_TITLE} printable characters')
    return value


def _check_requirement(
    org_id: str, pipeline_key: str, node: Any, updated_at: str, recorded_by: Optional[str]
) -> Dict[str, Any]:
    """
    Check one node's requirement and build its entry.

    Args:
        org_id: The org, already checked.
        pipeline_key: The pipeline, already checked.
        node: ``{node_id, type, scopes, title?, pipeline?}``.
        updated_at: When it is recorded.
        recorded_by: The person it is recorded for, already checked; None for nobody.

    Returns:
        The entry, with only the known keys.

    Raises:
        CredentialsInvalid: The node is not such a mapping.
    """
    if not isinstance(node, collections.abc.Mapping):
        raise CredentialsInvalid('nodes', 'Each node is {node_id, type, scopes}')
    try:
        provider = _check_provider(node.get('type'))
    except CredentialsInvalid:
        raise CredentialsInvalid('type', "A node's type is a credential type") from None
    return {
        'org_id': org_id,
        'pipeline_key': pipeline_key,
        'node_id': _check_text('node_id', node.get('node_id'), _MAX_ID),
        'type': provider,
        'scopes': _check_requirement_scopes(node.get('scopes')),
        'title': _check_title('title', node.get('title')),
        'pipeline': _check_title('pipeline', node.get('pipeline')),
        'recorded_by': recorded_by,
        'updated_at': updated_at,
    }


def _check_requirement_scopes(value: Any) -> List[str]:
    """
    Check the scopes a node needs: names and targets, kept in the node's own order.

    Args:
        value: The value given; None is none.

    Returns:
        The scopes, each once, in the order given.

    Raises:
        CredentialsInvalid: It is not a list of names and targets.
    """
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise CredentialsInvalid('scopes', "A node's scopes are a list of names and targets")
    _check_scopes(value)
    return list(dict.fromkeys(value))


def _aad(account: Mapping[str, Any]) -> bytes:
    """
    The associated data an account's secret is sealed with: the account's identity.

    Binding the id, org, scope, provider and name into the seal means a
    ciphertext copied onto another entry, or an entry edited to another owner
    or org, fails to open instead of handing one account's key to another.

    Args:
        account: The account's entry.

    Returns:
        The identity as compact JSON, which cannot be read two ways.
    """
    identity = [
        _AAD_TAG,
        account['id'],
        account['org_id'],
        account['scope_kind'],
        account['scope_id'],
        account['provider'],
        account['name'],
    ]
    return json.dumps(identity, separators=(',', ':')).encode('utf-8')


def _key_id(key: bytes) -> str:
    """
    The non-secret fingerprint that tells which master key a file was written with.

    Args:
        key: The master key.

    Returns:
        An HMAC-SHA256 of a fixed string under the key, as 32 hex digits.
    """
    return hmac.new(key, _KEY_ID_INPUT, hashlib.sha256).hexdigest()[:32]


def _seal(key: bytes, account: Dict[str, Any], secret: str) -> None:
    """
    Seal a secret into an account's entry, under a fresh nonce.

    Args:
        key: The master key.
        account: The account's entry, with its final identity; ``nonce`` and
            ``ciphertext`` are set on it.
        secret: The plaintext.
    """
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, secret.encode('utf-8'), _aad(account))
    account['nonce'] = base64.b64encode(nonce).decode('ascii')
    account['ciphertext'] = base64.b64encode(sealed).decode('ascii')


def _account_ref(account: Mapping[str, Any]) -> AccountRef:
    """
    The keyring protocol's non-secret view of an account.

    Args:
        account: The account's entry.

    Returns:
        An :class:`AccountRef` whose ``scope`` is the scope kind (``user``,
        ``team`` or ``org``). Its fields are a deep copy (``AccountRef`` makes
        the top level read-only), so nothing a caller does reaches the cache.
    """
    return AccountRef(
        row_id=account['id'],
        scope=account['scope_kind'],
        provider=account['provider'],
        name=account['name'],
        origin=account['origin'],
        fields=copy.deepcopy(account['fields']),
        scopes=tuple(account['scopes']),
        revision=str(account.get('revision', 0)),
    )


def _stored(account: Mapping[str, Any]) -> StoredAccount:
    """
    The management calls' non-secret view of an account.

    Args:
        account: The account's entry.

    Returns:
        A :class:`StoredAccount`, with a read-only copy of the fields.
    """
    return StoredAccount(
        id=account['id'],
        org_id=account['org_id'],
        scope_kind=account['scope_kind'],
        scope_id=account['scope_id'],
        provider=account['provider'],
        name=account['name'],
        origin=account['origin'],
        fields=types.MappingProxyType(copy.deepcopy(account['fields'])),
        scopes=tuple(account['scopes']),
        status=account['status'],
        created_at=account['created_at'],
        updated_at=account['updated_at'],
    )


# =============================================================================
# Files on disk
# =============================================================================


def _stamp_of(stat: os.stat_result) -> _Stamp:
    """
    What tells one version of a file from another.

    ``os.replace`` gives every write a new file, so the identity changes even
    when a write lands in the same clock tick with the same size.

    Args:
        stat: The file's status.

    Returns:
        ``(st_ino, st_mtime_ns, st_size)``.
    """
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _check_folder(folder: str) -> None:
    """
    Refuse a keyring folder another local user could have made, or may write in (POSIX).

    Its own status is read (``lstat``, so a link is seen as one): a symbolic
    link, a folder not owned by the server's effective user, and one its
    group or other users may write in are refused. A folder that does not
    exist yet passes: the first write makes it, mode 0700. Windows is
    skipped: its folders carry access lists, not owners and mode bits.

    Args:
        folder: The folder the keyring file sits in.

    Raises:
        CredentialsFileError: The folder is refused, or its status cannot be read.
    """
    if os.name == 'nt':
        return
    try:
        status = os.lstat(folder)
    except FileNotFoundError:
        return
    except OSError as e:
        raise CredentialsFileError(f'The keyring folder {folder} cannot be checked: {e.strerror}') from None

    # What is wrong with it, if anything; the fix is the same for each
    if stat.S_ISLNK(status.st_mode):
        why = 'is a symbolic link'
    elif not stat.S_ISDIR(status.st_mode):
        why = 'is not a folder'
    elif status.st_uid != os.geteuid():
        why = f"is owned by uid {status.st_uid}, not by the server's user (uid {os.geteuid()})"
    elif status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        why = f'can be written by other users (mode {stat.S_IMODE(status.st_mode):o})'
    else:
        return
    raise CredentialsFileError(
        f'The keyring folder {folder} {why}, so saved connections in it are not read: make it a folder of the '
        "server's user that only that user can write in (chmod 700)"
    )


def _restrict(fd: int, path: str, target: str) -> None:
    """
    Make a file readable and writable by this process's user alone, as mode 0600 does.

    Args:
        fd: The file, open.
        path: Its path, which Windows sets the access list by.
        target: The file it is written for, which the message names.

    Raises:
        OSError: POSIX cannot change the file's mode.
        CredentialsFileError: Windows cannot limit the file to this user:
            pywin32 is not installed, or the access list is refused.
    """
    if os.name != 'nt':
        os.fchmod(fd, 0o600)
        return

    # Windows has no mode bits that keep other users out (os.chmod there only
    # sets the read-only flag): the equivalent is a protected access list, so
    # nothing is inherited from the folder, granting this process's user alone.
    # Without it the file keeps whatever access its folder grants, which may
    # let other users read the master key and the sealed secrets both, so the
    # write is refused rather than made with a warning
    try:
        import ntsecuritycon
        import win32api
        import win32security
    except ImportError:
        raise CredentialsFileError(
            f'The file {target} is not written: pywin32 is not installed, so it cannot be limited to this user'
        ) from None
    try:
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        dacl = win32security.ACL()
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, user)
        info = win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION
        win32security.SetNamedSecurityInfo(path, win32security.SE_FILE_OBJECT, info, None, None, dacl, None)
    except Exception as e:  # pywintypes.error is not an OSError
        raise CredentialsFileError(f'The file {target} is not written: it cannot be limited to this user ({e})') from e


def _replace(source: str, target: str) -> None:
    """
    ``os.replace``, tried again while Windows refuses it because the target is open elsewhere.

    Args:
        source: The file to move.
        target: Where it goes, replacing what is there.

    Raises:
        OSError: The move failed for good.
    """
    for remaining in range(_REPLACE_TRIES - 1, -1, -1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if not remaining:
                raise
            time.sleep(_REPLACE_PAUSE_SECS)


def _fsync_directory(directory: str, target: str) -> None:
    """
    Flush a folder's entries to disk, so a replace survives a power cut.

    Windows is skipped: it has no folder flush (a folder cannot be opened to
    flush it), and NTFS journals the rename itself. So is a POSIX file
    system that answers ``EINVAL`` or ``EBADF``, the answers of one that
    cannot flush a folder at all (PostgreSQL's ``fsync_fname`` skips the
    same two).

    Args:
        directory: The folder.
        target: The file just replaced in it, for the message.

    Raises:
        CredentialsFileError: POSIX cannot open or flush the folder. The new
            content is already in place, so it is read from now on; only
            whether it survives a power cut is unknown.
    """
    if not _DIRECTORY_FSYNC:
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError as e:
        raise CredentialsFileError(
            f'The folder {directory} cannot be opened to flush it: {target} is replaced, but may not survive a power cut'
        ) from e
    try:
        os.fsync(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.EBADF):
            raise CredentialsFileError(
                f'The folder {directory} cannot be flushed: {target} is replaced, but may not survive a power cut'
            ) from e
    finally:
        os.close(fd)


def _write_atomic(path: str, data: bytes) -> None:
    """
    Write a file whole or not at all.

    The data goes to a temporary file in the same folder, made private before
    a byte is written, flushed to disk, and then swapped in, so a reader or a
    crash sees the old file or the new one and never part of either.

    Args:
        path: The file.
        data: Its new content.

    Raises:
        OSError: The write failed; the old file is untouched and the temporary
            file is gone.
        CredentialsFileError: The file cannot be made private (Windows); the
            old file is untouched and not a byte of the new one was written.
            Or the folder cannot be flushed after the replace (POSIX): the
            new file is in place and read from now on, but may not survive
            a power cut.
    """
    directory, base = os.path.split(path)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix=f'.{base}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            _restrict(f.fileno(), temporary, path)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    _fsync_directory(directory, path)


@contextlib.contextmanager
def _exclusive(lock_path: str, path: str) -> Iterator[None]:
    """
    Hold the keyring's write lock, which every writer in every process takes.

    Args:
        lock_path: The lock file, made if it is missing.
        path: The keyring file, for messages.

    Yields:
        Nothing; the lock is held until the block ends.

    Raises:
        CredentialsFileError: The lock file cannot be opened, or another
            writer held the lock for too long.
    """
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        raise CredentialsFileError(f'The keyring file {path} cannot be locked for writing') from e
    try:
        if os.name == 'nt':
            # Byte 0 of the lock file, whether or not it has one. msvcrt's own
            # blocking mode retries only once a second, so poll instead
            deadline = time.monotonic() + _LOCK_WAIT_SECS
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise CredentialsFileError(f'The keyring file {path} is locked by another writer') from None
                    time.sleep(_LOCK_PAUSE_SECS)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == 'nt':
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class _Doc:
    """
    The keyring file's content, checked, with the indexes every call looks things up by.

    A ``_Doc`` is never changed once built: a write builds a new one, so a
    reader that took one under the lock can keep using it after letting go.
    """

    def __init__(
        self,
        key_id: Optional[str],
        accounts: List[Dict[str, Any]],
        choices: List[Dict[str, Any]],
        requirements: List[Dict[str, Any]],
    ) -> None:
        """
        Args:
            key_id: The master key's fingerprint, or None before any secret was sealed.
            accounts: The account entries.
            choices: The choice entries.
            requirements: The requirement entries.
        """
        self.key_id = key_id
        self.accounts = accounts
        self.by_id: Dict[str, Dict[str, Any]] = {account['id']: account for account in accounts}
        self.by_identity = {_identity(account): account for account in accounts}

        # A choice naming an account that is gone names nothing: it is left out
        # here and dropped from the file on the next write
        self.choices = [choice for choice in choices if choice['credential_id'] in self.by_id]
        self.by_choice = {_choice_key(choice): choice for choice in self.choices}
        self.choice_counts: Counter[Tuple[str, str]] = Counter(
            (choice['org_id'], choice['credential_id']) for choice in self.choices
        )
        self.requirements = requirements

    def to_bytes(self) -> bytes:
        """The file's content for this document."""
        content = {
            'version': FILE_VERSION,
            'key_id': self.key_id,
            'accounts': self.accounts,
            'choices': self.choices,
            'requirements': self.requirements,
        }
        return json.dumps(content, indent=2).encode('utf-8') + b'\n'


def _list_doc(
    doc: _Doc,
    *,
    org_id: Optional[str] = None,
    scope_kind: Optional[str] = None,
    scope_id: Optional[str] = None,
    provider: Optional[str] = None,
    name: Optional[str] = None,
    status: Optional[str] = None,
) -> List[StoredAccount]:
    """Filter one immutable document's accounts by every non-None filter."""
    wanted = {
        field: value
        for field, value in (
            ('org_id', org_id),
            ('scope_kind', scope_kind),
            ('scope_id', scope_id),
            ('provider', provider),
            ('name', name),
            ('status', status),
        )
        if value is not None
    }
    return [_stored(account) for account in doc.accounts if all(account[f] == v for f, v in wanted.items())]


class _FileSnapshot:
    """
    Point-in-time read-only view of one immutable ``_Doc`` snapshot.

    Captured once under ``FileKeyringBackend._lock`` so multi-step reads (such
    as listing visible scope layers and counting each account's ``usedBy``
    choices) observe one consistent keyring version with a single ``os.stat()``.
    """

    def __init__(self, doc: _Doc) -> None:
        self._doc = doc

    def list(
        self,
        *,
        org_id: Optional[str] = None,
        scope_kind: Optional[str] = None,
        scope_id: Optional[str] = None,
        provider: Optional[str] = None,
        name: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[StoredAccount]:
        """The accounts in this snapshot that match every filter given."""
        return _list_doc(
            self._doc,
            org_id=org_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            provider=provider,
            name=name,
            status=status,
        )

    def choices_of(self, *, org_id: str, row_id: str) -> int:
        """How many choices in this snapshot name one account."""
        return self._doc.choice_counts.get((org_id, row_id), 0)


# =============================================================================
# The backend
# =============================================================================


class FileKeyringBackend:
    """
    The keyring in ``credentials.json``: the OSS server's :class:`~ai.credentials.keyring.KeyringBackend`.

    Safe to share between threads. Every call is synchronous and short: a
    ``stat``, and a read only when the file changed. :meth:`secret` is the one
    call that returns a plaintext secret.
    """

    def __init__(self, path: str) -> None:
        """
        Args:
            path: The keyring file. Its key file is the same path with the
                extension ``.key`` (``credentials.json`` -> ``credentials.key``),
                and its lock file the same path plus ``.lock``. None of them
                needs to exist yet.

        Raises:
            ValueError: The path ends in ``.key``, so it would be its own key file.
            CredentialsFileError: Its folder exists and another user could
                have made it or may write in it (POSIX, ``_check_folder``).
        """
        self._path = os.path.abspath(path)
        self._key_path = os.path.splitext(self._path)[0] + '.key'
        if self._key_path == self._path:
            raise ValueError("The keyring file cannot end in .key: that name is its key file's")
        self._lock_path = self._path + '.lock'
        # Before anything in it is read: a folder another user planted could hold a key and connections of theirs
        _check_folder(os.path.dirname(self._path))

        # Reentrant: a write holds it while it fetches the master key, which takes it too
        self._lock = threading.RLock()
        self._doc = _Doc(None, [], [], [])
        self._stamp: Optional[_Stamp] = None
        self._key: Optional[bytes] = None
        self._key_stamp: Optional[_Stamp] = None

    @property
    def path(self) -> str:
        """The keyring file."""
        return self._path

    @property
    def key_path(self) -> str:
        """The master key's file."""
        return self._key_path

    def __repr__(self) -> str:
        """The backend by its file; the key is never shown."""
        return f'FileKeyringBackend({self._path!r})'

    # -------------------------------------------------------------------------
    # The keyring protocol
    # -------------------------------------------------------------------------

    def get(self, row_id: str) -> Optional[AccountRef]:
        """
        One account by its id.

        Args:
            row_id: The account's id.

        Returns:
            The account, or None when no active account has this id.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            account = self._current().by_id.get(row_id)
        if account is None or account['status'] != ACTIVE:
            return None
        return _account_ref(account)

    def usable(self, *, org_id: str, user_id: Optional[str], team_id: Optional[str], provider: str) -> List[AccountRef]:
        """
        The accounts of one provider a person may use in one org.

        Their own come first, then their home team's, then the org's (plan
        §4); within each layer, by name. Only accounts of ``org_id`` are
        listed, their own included: nothing crosses an org. A run with no
        caller passes its owner's ids.

        Args:
            org_id: The org the run is in.
            user_id: The person, or None to skip their own accounts.
            team_id: Their home team, or None to skip the team's accounts.
            provider: The credential type.

        Returns:
            The active accounts, in that order.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            doc = self._current()
        found: List[AccountRef] = []
        for scope_kind, scope_id in zip(SCOPE_KINDS, (user_id, team_id, org_id)):
            if not scope_id:
                continue
            layer = [
                account
                for account in doc.accounts
                if account['org_id'] == org_id
                and account['scope_kind'] == scope_kind
                and account['scope_id'] == scope_id
                and account['provider'] == provider
                and account['status'] == ACTIVE
            ]
            found.extend(_account_ref(account) for account in sorted(layer, key=lambda account: account['name']))
        return found

    def secret(self, row_id: str) -> str:
        """
        Open an account's secret: the only call that returns plaintext.

        Args:
            row_id: The account's id.

        Returns:
            The secret.

        Raises:
            AccountNotFound: No account has this id.
            AccountInactive: The account is not active.
            CredentialsFileError: A file cannot be read or is corrupt, the key
                file is missing or is not the file's key, or the sealed secret
                was altered or moved from another account.
        """
        with self._lock:
            doc = self._current()
            account = doc.by_id.get(row_id)
            if account is None:
                raise AccountNotFound(f'No account has the id {row_id!r}')
            if account['status'] != ACTIVE:
                raise AccountInactive(f'The account {row_id} is {account["status"]}, not active')
            key = self._master_key(doc, create=False)
        return self._open(key, account)

    def connection_id(self, row_id: str) -> str:
        """
        A stable, non-secret id of an account, from the key file's key (``keyring.connection_id_from``).

        Args:
            row_id: The account's id.

        Returns:
            32 lowercase hex digits.

        Raises:
            CredentialsFileError: The key file cannot be read or is not the file's key.
        """
        with self._lock:
            key = self._master_key(self._current(), create=False)
        return connection_id_from(key, row_id)

    def choice(self, *, org_id: str, owner_kind: str, owner_id: str, pipeline_key: str, node_id: str) -> Optional[str]:
        """
        The credential one level chose for one node of one pipeline.

        Args:
            org_id: The org.
            owner_kind: The level: ``user``, ``team`` or ``org``.
            owner_id: That user's, team's or org's id.
            pipeline_key: The pipeline (``<developerId>.<pipeId>``).
            node_id: The node's id in that pipeline.

        Returns:
            The account's id, or None when that level chose none. The account
            may since have been disabled: :meth:`get` says whether it is usable.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            found = self._current().by_choice.get((org_id, owner_kind, owner_id, pipeline_key, node_id))
        return found['credential_id'] if found is not None else None

    def set_choice(
        self,
        *,
        org_id: str,
        owner_kind: str,
        owner_id: str,
        pipeline_key: str,
        node_id: str,
        row_id: Optional[str],
    ) -> None:
        """
        Record, or clear, the credential one level chose for one node of one pipeline, replacing any earlier choice.

        A level chooses only its own accounts: the account must be in the
        same org, of this owner and active, checked in the same write that
        keeps the choice. Whether the caller may choose for this level is the
        server's to check.

        Args:
            org_id: The org.
            owner_kind: The level: ``user``, ``team`` or ``org``.
            owner_id: That user's, team's or org's id (an org's is ``org_id``).
            pipeline_key: The pipeline (``<developerId>.<pipeId>``).
            node_id: The node's id in that pipeline.
            row_id: The account chosen, or None to clear the choice.

        Raises:
            CredentialsInvalid: An argument is not well formed.
            AccountNotFound: No account of this owner has this id (another
                owner's, another org's and a missing one read the same).
            AccountInactive: The account is not active (a ``KeyError`` too,
                so the caller chooses again).
            CredentialsFileError: The keyring file cannot be read, written or locked.
        """
        key = (
            *_check_owner(org_id, owner_kind, owner_id),
            _check_text('pipeline_key', pipeline_key, _MAX_PIPELINE_KEY),
            _check_text('node_id', node_id, _MAX_ID),
        )
        where = dict(zip(('org_id', 'owner_kind', 'owner_id', 'pipeline_key', 'node_id'), key))
        if row_id is not None:
            _check_hex32('row_id', row_id)
        elif self.choice(**where) is None:
            # Clearing a choice never made writes nothing
            return

        def change(doc: _Doc) -> Tuple[_Doc, None]:
            kept = [existing for existing in doc.choices if _choice_key(existing) != key]
            if row_id is None:
                return _Doc(doc.key_id, doc.accounts, kept, doc.requirements), None
            account = doc.by_id.get(row_id)
            # Another org's, another owner's and none at all read the same, so
            # a choice cannot probe which ids exist
            if (
                account is None
                or account['org_id'] != org_id
                or account['scope_kind'] != owner_kind
                or account['scope_id'] != owner_id
            ):
                raise AccountNotFound(f'No account of this owner has the id {row_id!r}')
            # Checked in the same write that keeps the choice: one disabled since
            # the caller listed it is refused, as get, usable and secret refuse it
            if account['status'] != ACTIVE:
                raise AccountInactive(f'The account {row_id} is {account["status"]}, not active')
            choice = dict(where, credential_id=row_id, updated_at=_now())
            return _Doc(doc.key_id, doc.accounts, kept + [choice], doc.requirements), None

        self._mutate(change)

    def choices_of(self, *, org_id: str, row_id: str) -> int:
        """
        How many node choices name one account: every level's, in every pipeline.

        Args:
            org_id: The caller's org: an account of another org counts none.
            row_id: The account.

        Returns:
            The number of choices that name it.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            doc = self._current()
        return doc.choice_counts.get((org_id, row_id), 0)

    #: Most distinct ``dev:`` pipeline keys kept per ``(org_id, recorded_by)`` in ``requirements``; older dev keys
    #: are evicted on write so repeated validations of throwaway dev projects cannot bloat ``credentials.json``.
    _MAX_DEV_PIPELINES_PER_RECORDER = 256

    def put_requirements(
        self,
        *,
        org_id: str,
        pipeline_key: str,
        nodes: Iterable[Mapping[str, Any]],
        recorded_by: Optional[str] = None,
    ) -> None:
        """
        Record what each credentialed node of one pipeline needs, replacing what the same recorder recorded for it.

        Args:
            org_id: The org.
            pipeline_key: The pipeline (``<developerId>.<pipeId>``, or ``dev:...``).
            nodes: One mapping per node: ``node_id``, ``type`` (the credential
                type), ``scopes`` (the names and targets it needs) and,
                optional, ``title`` (the node's display title) and
                ``pipeline`` (the pipeline's display name). Empty removes the
                pipeline's requirements of this recorder.
            recorded_by: The person a dev pipeline is recorded for; None for
                a published pipeline, whose requirements are the org's. What
                another person (or nobody) recorded for the same pipeline is
                left as it is.

        Raises:
            CredentialsInvalid: An argument or a node is not well formed, or
                a node id is given twice. Nothing is written.
            CredentialsFileError: The keyring file cannot be read, written or locked.
        """
        org_id = _check_text('org_id', org_id, _MAX_ID)
        pipeline_key = _check_text('pipeline_key', pipeline_key, _MAX_PIPELINE_KEY)
        recorder = _check_recorded_by(recorded_by)
        if isinstance(nodes, (str, bytes, collections.abc.Mapping)) or not isinstance(nodes, collections.abc.Iterable):
            raise CredentialsInvalid('nodes', 'nodes is a list of {node_id, type, scopes}')
        now = _now()
        entries = [_check_requirement(org_id, pipeline_key, node, now, recorder) for node in nodes]
        if len({entry['node_id'] for entry in entries}) != len(entries):
            raise CredentialsInvalid('nodes', 'A node id is given twice')
        replaced = (org_id, pipeline_key, recorder or '')

        def change(doc: _Doc) -> Tuple[_Doc, None]:
            others = [existing for existing in doc.requirements if _requirement_key(existing)[:3] != replaced]
            combined = others + entries
            if entries and pipeline_key.startswith('dev:'):
                # Bound unpublished dev: pipeline keys per (org, recorder) by evicting the oldest updated_at first
                dev_latest: Dict[str, str] = {}
                for row in combined:
                    if (
                        row['org_id'] == org_id
                        and (row.get('recorded_by') or '') == (recorder or '')
                        and row['pipeline_key'].startswith('dev:')
                    ):
                        pk = row['pipeline_key']
                        ts = row.get('updated_at') or ''
                        if pk not in dev_latest or ts > dev_latest[pk]:
                            dev_latest[pk] = ts
                overflow = len(dev_latest) - self._MAX_DEV_PIPELINES_PER_RECORDER
                if overflow > 0:
                    evict = set(
                        sorted(
                            (pk for pk in dev_latest if pk != pipeline_key),
                            key=lambda pk: dev_latest[pk],
                        )[:overflow]
                    )
                    combined = [
                        row
                        for row in combined
                        if not (
                            row['org_id'] == org_id
                            and (row.get('recorded_by') or '') == (recorder or '')
                            and row['pipeline_key'] in evict
                        )
                    ]
            return _Doc(doc.key_id, doc.accounts, doc.choices, combined), None

        self._mutate(change)

    def requirements(self, *, org_id: str, pipeline_key: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        What the credentialed nodes of one pipeline, or of every pipeline of the org, need.

        Args:
            org_id: The org.
            pipeline_key: Only this pipeline; None for all of the org's.

        Returns:
            One dict per node, by pipeline key and then in the order recorded
            (pipeline order): ``pipeline_key``, ``node_id``, ``type``,
            ``scopes``, ``title``, ``pipeline``, ``recorded_by`` (the person
            it was recorded for, or None) and ``updated_at``; copies. A dev
            pipeline two people recorded is answered once for each.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            doc = self._current()
        found = [
            {key: copy.deepcopy(value) for key, value in existing.items() if key != 'org_id'}
            for existing in doc.requirements
            if existing['org_id'] == org_id and (pipeline_key is None or existing['pipeline_key'] == pipeline_key)
        ]
        # Stable: within a pipeline, the order its nodes were recorded in
        return sorted(found, key=lambda entry: entry['pipeline_key'])

    # -------------------------------------------------------------------------
    # Management: create, update, delete and list are the KeyringAdmin the
    # rrext_credentials subcommands of the same names call (list with org_id)
    # -------------------------------------------------------------------------

    def create(
        self,
        org_id: str,
        scope_kind: str,
        scope_id: str,
        provider: str,
        name: str,
        secret: str,
        origin: str = '',
        fields: Optional[Mapping[str, Any]] = None,
        scopes: Iterable[str] = (),
        created_by: Optional[str] = None,
    ) -> StoredAccount:
        """
        Add an account, active, with its secret sealed.

        The first account ever written also makes the master key file.

        Args:
            org_id: The org it lives in, whatever its scope.
            scope_kind: ``user``, ``team`` or ``org``.
            scope_id: The id of the user, team or org it belongs to; an org
                account's is ``org_id``.
            provider: The credential type, a catalog short name.
            name: Its name, unique for that org, scope and provider.
            secret: The credential's secret fields (its key, password, private
                key or refresh token) as one JSON object's text, each member
                non-empty text (``{"apikey": "..."}``), as many members as the
                type has secret fields (a node is handed every one, but a
                login with a read-only user only the tiers its scopes grant).
            origin: The destination the secret may be sent to.
            fields: Non-secret settings (host, port, region, ...).
            scopes: The scopes the credential holds.
            created_by: The user adding it: taken as the protocol has it, not
                kept, since the file's accounts record no creator.

        Returns:
            The account, without its secret.

        Raises:
            CredentialsInvalid: An argument is not well formed.
            AccountExists: The scope already has an account of this provider and name.
            CredentialsFileError: A file cannot be read, written or locked, or
                the key file is missing while accounts exist.
        """
        account: Dict[str, Any] = {
            'id': '',
            'org_id': _check_text('org_id', org_id, _MAX_ID),
            'scope_kind': _check_scope_kind(scope_kind),
            'scope_id': _check_text('scope_id', scope_id, _MAX_ID),
            'provider': _check_provider(provider),
            'name': _check_name(name),
            'origin': _check_origin(origin),
            'fields': _check_fields(fields),
            'scopes': _check_given_scopes(scopes),
            'status': ACTIVE,
        }
        _check_org_scope(account)
        secret = _check_secret(secret)

        def change(doc: _Doc) -> Tuple[_Doc, StoredAccount]:
            if _identity(account) in doc.by_identity:
                raise AccountExists('name', f'This scope already has a {provider} account named {name!r}')
            key = self._master_key(doc, create=True)
            row = dict(account)
            row['id'] = self._new_id(doc)
            row['created_at'] = row['updated_at'] = _now()
            row['revision'] = 0
            _seal(key, row, secret)
            return _Doc(_key_id(key), doc.accounts + [row], doc.choices, doc.requirements), _stored(row)

        return self._mutate(change)

    def update(
        self,
        row_id: str,
        *,
        org_id: str,
        name: Optional[str] = None,
        secret: Optional[str] = None,
        origin: Optional[str] = None,
        fields: Optional[Mapping[str, Any]] = None,
        scopes: Optional[Iterable[str]] = None,
        status: Optional[str] = None,
        scope_edit: Optional[ScopeEdit] = None,
        key_guard: Optional[KeyGuard] = None,
        row_check: Optional[RowCheck] = None,
        secret_edit: Optional[SecretEdit] = None,
    ) -> StoredAccount:
        """
        Change an account. Each argument left as None keeps its value.

        A new secret is sealed under a fresh nonce; a new name seals the
        existing secret again, because the name is part of what it is sealed
        to. An account cannot move to another org or scope: create it there
        and delete this one.

        Args:
            row_id: The account's id.
            org_id: The caller's org: an account of another org is not found.
            name: A new name.
            secret: New secret fields replacing the held ones whole, as one
                JSON object's text like ``create``'s: an update that moves
                where the key goes. Never with ``secret_edit``.
            secret_edit: Some secret fields, each replacing the one held, and
                the ones its ``clear`` names removed, every other held field
                kept (keyring.SecretEdit); a name both given and removed is
                refused (``field`` ``clearSecretFields``). Applied
                under the file's lock to the secret the file holds then and
                sealed under a fresh nonce. The held secret must open and be
                fields. With ``key_guard``, refused as ``KeyNotCarried`` when
                the update moves a sending field on the account as the file
                holds it then: the kept fields would reach the new place.
            origin: A new origin; ``''`` clears it.
            fields: New fields, replacing the old; ``{}`` clears them.
            scopes: New scopes, replacing the old; ``()`` clears them.
            status: A new status, one of :data:`STATUSES`.
            scope_edit: An edit of the scopes, applied inside this write to
                the scopes the file holds then; never with ``scopes``.
            key_guard: The rules the update is held to (T1): a fields update
                without a new key moves no stored key, and a key carried or
                cleared goes where its stated destination says. Checked
                inside this write, against the account's fields and sealed
                secret as the file holds them then, so no write between the
                command's read and this one slips past them. The old secret
                is opened only for a fields update that moves a sending field
                without a new key; a new key never opens it, so a rotation
                still replaces a secret that does not open. Never given with
                ``origin``: the guard reads where the key goes with the
                origin the account was saved with.
            row_check: A check of the account as this write will keep it
                (keyring.RowCheck): called inside this write, under the file's
                lock, once the change is applied and the secret sealed, with
                the account and a reader of the secret fields it would hold.
                What it raises is raised as it came, and the file is not
                written.

        Returns:
            The account as it is now, without its secret.

        Raises:
            CredentialsInvalid: An argument is not well formed, ``scopes`` and
                ``scope_edit`` are both given, ``origin`` and ``key_guard``
                are both given (``field`` ``origin``), a ``key_guard`` that
                carries a key comes without ``secret`` (``field`` ``secret``:
                the old key would go to a moved place), or the edit would hold
                more than its limit (``field`` ``scopes``). Nothing is written.
            KeyNotCarried: ``key_guard`` refuses the update: it moves where
                the account's stored key goes, without the key. Nothing is written.
            KeyElsewhere: ``key_guard`` refuses the update: the destination
                it states is not where the account will send its key. Nothing is written.
            AccountExists: The new name is taken in the account's scope.
            AccountNotFound: No account has this id.
            CredentialsFileError: A file cannot be read, written or locked, the
                key file is missing or wrong, or the old secret does not open.
        """
        changes: Dict[str, Any] = {}
        if name is not None:
            changes['name'] = _check_name(name)
        if origin is not None:
            changes['origin'] = _check_origin(origin)
        if fields is not None:
            changes['fields'] = _check_fields(fields)
        if scopes is not None:
            changes['scopes'] = _check_given_scopes(scopes)
        if status is not None:
            changes['status'] = _check_status(status)
        if secret is not None:
            secret = _check_secret(secret)
        # The given fields checked as a secret is, before the lock; never beside a whole secret
        if secret_edit is not None:
            if secret is not None:
                raise CredentialsInvalid('secret', 'An update gives new secret fields whole or as an edit, not both')
            if not isinstance(secret_edit, SecretEdit) or not (secret_edit.fields or secret_edit.clear):
                raise CredentialsInvalid('secretFields', 'A secret edit gives or removes at least one secret field')
            both = sorted(set(dict(secret_edit.fields)) & set(secret_edit.clear))
            if both:
                raise CredentialsInvalid(
                    'clearSecretFields', f'{", ".join(both)} cannot be both given and removed in one update'
                )
            _check_secret(json.dumps(dict(secret_edit.fields)))
        # An edit's names checked as given scopes are, before the lock
        edit = _check_scope_edit(scope_edit, scopes)
        # The guard reads the saved origin: a new one beside it would move the key past the check
        if key_guard is not None and origin is not None:
            raise CredentialsInvalid(
                'origin', 'An update held to where its key goes keeps the origin it was saved with'
            )
        # A guard carrying a key skips the old secret: only a write that replaces it, or edits it, may say so
        if key_guard is not None and key_guard.carries_key and secret is None and secret_edit is None:
            raise CredentialsInvalid('secret', 'An update held to carrying a key writes that key')

        def change(doc: _Doc) -> Tuple[_Doc, StoredAccount]:
            old = doc.by_id.get(row_id)
            if old is None or old['org_id'] != org_id:
                raise AccountNotFound(f'No account has the id {row_id!r}')
            if key_guard is not None:
                # T1, against what the file holds now: its fields, and whether its sealed secret holds a
                # key only where that decides (a move without a new key). A new key replaces the old
                # whole, so its old seal is never opened: a rotation still repairs one that does not open
                stored = _stored(old)
                holds_key = False
                if not key_guard.carries_key and key_guard.moved(stored):
                    holds_key = bool(secret_fields(self._open(self._master_key(doc, create=False), old)))
                key_guard.check(stored, holds_key)
                if secret_edit is not None:
                    # An edit keeps the held fields: they would go where the update moves the key
                    moved = key_guard.moved(stored)
                    if moved:
                        from .origins import KeyNotCarried

                        raise KeyNotCarried(moved)
            row = copy.deepcopy(old)
            row.update(changes)
            if edit is not None:
                # Applied to the scopes the file holds now, in its canonical order
                try:
                    row['scopes'] = sorted(edit.apply(old['scopes']))
                except ValueError as error:
                    raise CredentialsInvalid('scopes', str(error)) from None
            row['updated_at'] = _now()
            # Every write moves it, a secret-only rotation included: updated_at is to the second, this is not
            row['revision'] = _next_revision(old)
            renamed = row['name'] != old['name']
            if renamed and _identity(row) in doc.by_identity:
                raise AccountExists('name', f'This scope already has a {row["provider"]} account named {row["name"]!r}')
            if secret_edit is not None:
                # The held fields as the file holds them now, each given one replacing its own
                key = self._master_key(doc, create=False)
                held = secret_fields(self._open(key, old))
                if held is None:
                    raise CredentialsInvalid(
                        'secretFields',
                        "This connection's saved secret is not kept as fields: enter every secret field again",
                    )
                _seal(key, row, _check_secret(json.dumps(secret_edit.apply(held))))
            elif secret is not None or renamed:
                key = self._master_key(doc, create=False)
                _seal(key, row, secret if secret is not None else self._open(key, old))
            if row_check is not None:
                # The account as this write would keep it, and its secret fields opened only if asked:
                # a rotation's new ones, else those it keeps
                row_check(
                    _stored(row), lambda: secret_fields(self._open(self._master_key(doc, create=False), row)) or {}
                )
            accounts = [row if account['id'] == row_id else account for account in doc.accounts]
            return _Doc(doc.key_id, accounts, doc.choices, doc.requirements), _stored(row)

        return self._mutate(change)

    def add_scopes(self, org_id: str, row_id: str, scopes: Sequence[str], max_scopes: int = 256) -> StoredAccount:
        """
        Add scopes to what an account allows, in one write no other writer can interleave with.

        The account's scopes are read from the file inside the write's lock
        and merged with the given ones there: the stored, then the new, each
        once, kept in the file's one canonical order. So a scope another call
        removed meanwhile stays removed, and two calls at once both land.

        Args:
            org_id: The caller's org: an account of another org is not found.
            row_id: The account's id.
            scopes: The names and targets to add, each as ``update`` takes them.
            max_scopes: The most the account may allow once they are added.

        Returns:
            The account as it is now, without its secret.

        Raises:
            CredentialsInvalid: With ``field`` ``scopes``: a scope is not
                well formed, or the merge would hold more than
                ``max_scopes``. Nothing is written.
            AccountNotFound: No account of that org has this id.
            CredentialsFileError: The keyring file cannot be read, written or locked.
        """
        # Checked before the lock: the merge inside it reads nothing but the file
        given = _check_given_scopes(scopes)
        if type(max_scopes) is not int or max_scopes < 0:
            raise CredentialsInvalid('scopes', 'The most scopes an account allows is a whole number')

        def change(doc: _Doc) -> Tuple[_Doc, StoredAccount]:
            old = doc.by_id.get(row_id)
            if old is None or old['org_id'] != org_id:
                raise AccountNotFound(f'No account has the id {row_id!r}')
            merged = list(dict.fromkeys([*old['scopes'], *given]))
            if len(merged) > max_scopes:
                raise CredentialsInvalid(
                    'scopes', f'An account allows at most {max_scopes} scopes, and this would make it {len(merged)}'
                )
            row = copy.deepcopy(old)
            # The file's canonical order, as every write keeps it
            row['scopes'] = sorted(merged)
            row['updated_at'] = _now()
            row['revision'] = _next_revision(old)
            accounts = [row if account['id'] == row_id else account for account in doc.accounts]
            return _Doc(doc.key_id, accounts, doc.choices, doc.requirements), _stored(row)

        return self._mutate(change)

    def delete(self, row_id: str, *, org_id: str) -> None:
        """
        Remove an account and every choice of it.

        Args:
            row_id: The account's id.
            org_id: The caller's org: an account of another org is not found.

        Raises:
            AccountNotFound: No account of that org has this id.
            CredentialsFileError: The keyring file cannot be read, written or locked.
        """

        def change(doc: _Doc) -> Tuple[_Doc, None]:
            row = doc.by_id.get(row_id)
            if row is None or row['org_id'] != org_id:
                raise AccountNotFound(f'No account has the id {row_id!r}')
            accounts = [account for account in doc.accounts if account['id'] != row_id]
            choices = [choice for choice in doc.choices if choice['credential_id'] != row_id]
            return _Doc(doc.key_id, accounts, choices, doc.requirements), None

        self._mutate(change)

    def list(
        self,
        *,
        org_id: Optional[str] = None,
        scope_kind: Optional[str] = None,
        scope_id: Optional[str] = None,
        provider: Optional[str] = None,
        name: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[StoredAccount]:
        """
        The accounts that match every filter given, without their secrets.

        Args:
            org_id: Only accounts of this org.
            scope_kind: Only accounts of this scope kind.
            scope_id: Only accounts of this user, team or org.
            provider: Only accounts of this credential type.
            name: Only accounts of this name.
            status: Only accounts in this status.

        Returns:
            The accounts, in the order they were created.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            doc = self._current()
        return _list_doc(
            doc,
            org_id=org_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            provider=provider,
            name=name,
            status=status,
        )

    def snapshot(self) -> _FileSnapshot:
        """
        Capture one point-in-time read-only snapshot of the keyring.

        Multi-step reads (such as listing every visible scope layer and each
        row's ``usedBy`` choice count) call this once so every step observes
        the same document version under concurrent writes.

        Returns:
            A read-only view implementing ``list`` and ``choices_of`` over the
            captured immutable document.

        Raises:
            CredentialsFileError: The keyring file cannot be read or is corrupt.
        """
        with self._lock:
            doc = self._current()
        return _FileSnapshot(doc)

    # -------------------------------------------------------------------------
    # Reading
    # -------------------------------------------------------------------------

    def _current(self) -> _Doc:
        """
        The keyring as it is on disk now, read again only when the file changed.

        Called with ``self._lock`` held.

        Returns:
            The document; an empty one when the file is missing.

        Raises:
            CredentialsFileError: The file cannot be read or is corrupt.
        """
        try:
            stamp = _stamp_of(os.stat(self._path))
        except FileNotFoundError:
            self._doc, self._stamp = _Doc(None, [], [], []), None
            return self._doc
        except OSError:
            raise CredentialsFileError(f'The keyring file {self._path} cannot be read') from None
        if stamp != self._stamp:
            self._doc, self._stamp = self._read()
        return self._doc

    def _read(self) -> Tuple[_Doc, Optional[_Stamp]]:
        """
        Read and check the keyring file.

        The stamp comes from the open file, not the path, so it always belongs
        to the content read even when a writer replaces the file meanwhile.

        Returns:
            The document and the stamp of the file it came from; an empty
            document and None when the file is missing.

        Raises:
            CredentialsFileError: The file cannot be read or is corrupt.
        """
        try:
            with open(self._path, 'rb') as f:
                stamp = _stamp_of(os.fstat(f.fileno()))
                raw = f.read()
        except FileNotFoundError:
            return _Doc(None, [], [], []), None
        except OSError:
            raise CredentialsFileError(f'The keyring file {self._path} cannot be read') from None
        return self._parse(raw), stamp

    def _corrupt(self, why: str) -> CredentialsFileError:
        """
        The error for a keyring file that is not what this module writes.

        Args:
            why: What is wrong, naming entries by position and fields by name,
                never quoting the content.

        Returns:
            The error, to raise.
        """
        return CredentialsFileError(f'The keyring file {self._path} is corrupt: {why}')

    def _parse(self, raw: bytes) -> _Doc:
        """
        Check the keyring file's content and build its document.

        Args:
            raw: The file's bytes.

        Returns:
            The document.

        Raises:
            CredentialsFileError: The content is not a keyring this module can
                read. The message never quotes the content: a hand-edited file
                may hold a secret anywhere.
        """
        # Step 1: JSON, an object, a version this module knows
        try:
            content = json.loads(raw.decode('utf-8'))
        except ValueError:  # UnicodeDecodeError and JSONDecodeError both are
            raise self._corrupt('it is not JSON') from None
        except RecursionError:
            # Nesting deeper than the parser recurses ([[[[...) is refused by
            # recursion, not by a parse error
            raise self._corrupt('it is nested too deeply to be a keyring') from None
        if not isinstance(content, dict):
            raise self._corrupt('it is not a JSON object')
        version = content.get('version')
        if type(version) is not int or version < 1:
            raise self._corrupt('its version is missing')
        if version > FILE_VERSION:
            raise CredentialsFileError(
                f'The keyring file {self._path} was written by a newer server (version {version})'
            )

        # Step 2: the key id, which every file with a sealed secret has
        key_id = content.get('key_id')
        if key_id is not None and not (isinstance(key_id, str) and _HEX32.fullmatch(key_id)):
            raise self._corrupt('its key_id is not 32 hex digits')

        # Step 3: the accounts, each checked as a management call would, and unique
        listed = content.get('accounts', [])
        if not isinstance(listed, list):
            raise self._corrupt('its accounts are not a list')
        accounts = [self._account_from_file(index, item) for index, item in enumerate(listed)]
        if accounts and key_id is None:
            raise self._corrupt('it holds accounts but no key_id')
        if len({account['id'] for account in accounts}) != len(accounts):
            raise self._corrupt('two accounts have the same id')
        if len({_identity(account) for account in accounts}) != len(accounts):
            raise self._corrupt('two accounts have the same org, scope, provider and name')

        # Step 4: the choices, unique per level, pipeline and node
        listed = content.get('choices', [])
        if not isinstance(listed, list):
            raise self._corrupt('its choices are not a list')
        choices = [self._choice_from_file(index, item) for index, item in enumerate(listed)]
        if len({_choice_key(choice) for choice in choices}) != len(choices):
            raise self._corrupt('two choices are for the same level, pipeline and node')

        # Step 5: the picks an unreleased server kept in place of choices are
        # not read; the next write leaves them out (module docstring)
        if 'picks' in content:
            _log.warning(
                'The keyring file %s holds picks, which are not read: their nodes are chosen for again', self._path
            )

        # Step 6: the requirements, unique per org, pipeline and node
        listed = content.get('requirements', [])
        if not isinstance(listed, list):
            raise self._corrupt('its requirements are not a list')
        requirements = [self._requirement_from_file(index, item) for index, item in enumerate(listed)]
        if len({_requirement_key(entry) for entry in requirements}) != len(requirements):
            raise self._corrupt('two requirements are for the same pipeline, recorder and node')

        return _Doc(key_id, accounts, choices, requirements)

    def _account_from_file(self, index: int, item: Any) -> Dict[str, Any]:
        """
        Check one account entry read from the file.

        Args:
            index: Its position in the list, for the message.
            item: The entry.

        Returns:
            The entry: the known keys in their canonical form, then any key this version does not know, kept as it
            was written. A later version's field (a row written by a newer server, then edited by this one) must
            survive this version's rewrite, so a key it does not read is carried through, never dropped.

        Raises:
            CredentialsFileError: The entry is not well formed.
        """
        if not isinstance(item, dict):
            raise self._corrupt(f'account {index} is not an object')
        try:
            account = {
                'id': _check_hex32('id', item.get('id')),
                'org_id': _check_text('org_id', item.get('org_id'), _MAX_ID),
                'scope_kind': _check_scope_kind(item.get('scope_kind')),
                'scope_id': _check_text('scope_id', item.get('scope_id'), _MAX_ID),
                'provider': _check_provider(item.get('provider')),
                'name': _check_name(item.get('name')),
                'origin': _check_origin(item.get('origin')),
                'fields': _check_fields(item.get('fields')),
                'scopes': _check_file_scopes(item.get('scopes')),
                'status': _check_status(item.get('status')),
                'created_at': _check_text('created_at', item.get('created_at'), _MAX_TIME),
                'updated_at': _check_text('updated_at', item.get('updated_at'), _MAX_TIME),
                'nonce': _check_sealed('nonce', item.get('nonce'), _NONCE_BYTES, _NONCE_BYTES),
                'ciphertext': _check_sealed('ciphertext', item.get('ciphertext'), _TAG_BYTES + 1, None),
                # Absent on a row written before revisions existed: it is revision 0 until its next write
                'revision': _check_revision(item.get('revision', 0)),
            }
            _check_org_scope(account)
        except CredentialsInvalid as e:
            # The field's name only: its value may be a secret pasted in the wrong place
            raise self._corrupt(f'account {index} has no valid {e.field}') from None
        # A key this version does not know (a newer server's field) is kept as written, so a rewrite keeps it
        for name, value in item.items():
            if name not in account:
                account[name] = copy.deepcopy(value)
        return account

    def _choice_from_file(self, index: int, item: Any) -> Dict[str, Any]:
        """
        Check one choice entry read from the file.

        Args:
            index: Its position in the list, for the message.
            item: The entry.

        Returns:
            The entry, with only the known keys.

        Raises:
            CredentialsFileError: The entry is not well formed.
        """
        if not isinstance(item, dict):
            raise self._corrupt(f'choice {index} is not an object')
        try:
            org_id, owner_kind, owner_id = _check_owner(
                item.get('org_id'), item.get('owner_kind'), item.get('owner_id')
            )
            return {
                'org_id': org_id,
                'owner_kind': owner_kind,
                'owner_id': owner_id,
                'pipeline_key': _check_text('pipeline_key', item.get('pipeline_key'), _MAX_PIPELINE_KEY),
                'node_id': _check_text('node_id', item.get('node_id'), _MAX_ID),
                'credential_id': _check_hex32('credential_id', item.get('credential_id')),
                'updated_at': _check_text('updated_at', item.get('updated_at'), _MAX_TIME),
            }
        except CredentialsInvalid as e:
            raise self._corrupt(f'choice {index} has no valid {e.field}') from None

    def _requirement_from_file(self, index: int, item: Any) -> Dict[str, Any]:
        """
        Check one requirement entry read from the file.

        Args:
            index: Its position in the list, for the message.
            item: The entry.

        Returns:
            The entry, with only the known keys.

        Raises:
            CredentialsFileError: The entry is not well formed.
        """
        if not isinstance(item, dict):
            raise self._corrupt(f'requirement {index} is not an object')
        try:
            return _check_requirement(
                _check_text('org_id', item.get('org_id'), _MAX_ID),
                _check_text('pipeline_key', item.get('pipeline_key'), _MAX_PIPELINE_KEY),
                item,
                _check_text('updated_at', item.get('updated_at'), _MAX_TIME),
                # Absent from a file written before requirements named their recorder
                _check_recorded_by(item.get('recorded_by')),
            )
        except CredentialsInvalid as e:
            raise self._corrupt(f'requirement {index} has no valid {e.field}') from None

    # -------------------------------------------------------------------------
    # The master key and sealed secrets
    # -------------------------------------------------------------------------

    def _master_key(self, doc: _Doc, *, create: bool) -> bytes:
        """
        The master key, read from its file when that changed, and checked against the keyring.

        Args:
            doc: The keyring the key must open.
            create: Make the key file when it is missing and no account has a
                sealed secret, so no secret can be lost by it.

        Returns:
            The 32-byte key.

        Raises:
            CredentialsFileError: The key file is missing while accounts exist,
                cannot be read, written or made private, is not 32 bytes, or is
                not the key the keyring was written with. The message names the
                file only.
        """
        with self._lock:
            # Step 1: a missing key file is made only when nothing was sealed under another
            try:
                stamp = _stamp_of(os.stat(self._key_path))
            except FileNotFoundError:
                if not create or doc.accounts:
                    raise CredentialsFileError(f'The keyring key file {self._key_path} is missing') from None
                key = os.urandom(_KEY_BYTES)
                try:
                    _write_atomic(self._key_path, key)
                except OSError as e:
                    raise CredentialsFileError(f'The keyring key file {self._key_path} cannot be written') from e
                self._key, self._key_stamp = key, None
                return key
            except OSError:
                raise CredentialsFileError(f'The keyring key file {self._key_path} cannot be read') from None

            # Step 2: read it again only when it changed
            if self._key is None or stamp != self._key_stamp:
                try:
                    with open(self._key_path, 'rb') as f:
                        stamp = _stamp_of(os.fstat(f.fileno()))
                        key = f.read(_KEY_BYTES + 1)
                except OSError:
                    raise CredentialsFileError(f'The keyring key file {self._key_path} cannot be read') from None
                if len(key) != _KEY_BYTES:
                    raise CredentialsFileError(
                        f'The keyring key file {self._key_path} does not hold a {_KEY_BYTES}-byte key'
                    )
                self._key, self._key_stamp = key, stamp

            # Step 3: the key must be the one the accounts were sealed under
            key = self._key
            if doc.accounts and not hmac.compare_digest(doc.key_id or '', _key_id(key)):
                raise CredentialsFileError(
                    f'The keyring key file {self._key_path} is not the key {self._path} was written with'
                )
            return key

    def _open(self, key: bytes, account: Mapping[str, Any]) -> str:
        """
        Open an account's sealed secret.

        Args:
            key: The master key.
            account: The account's entry.

        Returns:
            The secret.

        Raises:
            CredentialsFileError: The seal does not open: the ciphertext, its
                nonce or the account's identity was changed after sealing.
        """
        nonce = base64.b64decode(account['nonce'])
        sealed = base64.b64decode(account['ciphertext'])
        try:
            return AESGCM(key).decrypt(nonce, sealed, _aad(account)).decode('utf-8')
        except InvalidTag:
            raise CredentialsFileError(
                f'The account {account["id"]} in {self._path} does not open: its sealed secret was altered or moved from another account'
            ) from None

    # -------------------------------------------------------------------------
    # Writing
    # -------------------------------------------------------------------------

    @staticmethod
    def _new_id(doc: _Doc) -> str:
        """
        A fresh account id.

        Args:
            doc: The keyring, whose ids it must not repeat.

        Returns:
            32 hex digits.
        """
        while True:
            row_id = uuid.uuid4().hex
            if row_id not in doc.by_id:
                return row_id

    def _mutate(self, change: Callable[[_Doc], Tuple[_Doc, _T]]) -> _T:
        """
        Read, change and write the keyring as one step no other writer can interleave with.

        Args:
            change: Builds the new document from the one on disk, and the
                call's result; it raises to change nothing.

        Returns:
            What ``change`` returned beside the document.

        Raises:
            CredentialsFileError: The folder, the lock or the file cannot be
                made, taken or written; the old file is then unchanged. Or
                the folder cannot be flushed after the write (POSIX): the
                change is then in place, and only its surviving a power cut
                is unknown.
            Exception: Whatever ``change`` raised; nothing was written.
        """
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self._path), mode=0o700, exist_ok=True)
            except OSError as e:
                raise CredentialsFileError(f'The folder of the keyring file {self._path} cannot be made') from e
            with _exclusive(self._lock_path, self._path):
                # From disk, never the cache: another process may have written since the last read
                doc, _ = self._read()
                new_doc, result = change(doc)
                try:
                    _write_atomic(self._path, new_doc.to_bytes())
                except OSError as e:
                    raise CredentialsFileError(f'The keyring file {self._path} cannot be written') from e
                finally:
                    # The next read takes the file from disk, whatever it now holds
                    self._stamp = None
            return result
