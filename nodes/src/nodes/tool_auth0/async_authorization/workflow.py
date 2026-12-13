"""Durable trusted-backend CIBA action workflow using SQLite.

This is not an agent tool or a hosted service. The application must protect the
database, authenticate callers, configure approved policies and connectors,
and keep the engine's privileged endpoints inaccessible to untrusted clients.
"""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .binding import ApprovalBinding, proposal_hash, verify_binding


class ActionError(RuntimeError):
    """An action is not eligible or an authorization service failed."""


class ApprovedActionWorkflow:
    """Persist proposals and atomically claim an approved action once."""

    def __init__(self, database_path, validator, ciba, authorize, execute, describe):
        if not callable(describe):
            raise ValueError('A trusted action description function is required.')
        self._path, self._validator, self._ciba = str(database_path), validator, ciba
        self._authorize, self._execute, self._describe = authorize, execute, describe
        with self._db() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS auth0_actions ('
                'id TEXT PRIMARY KEY, initiator TEXT NOT NULL, approver TEXT NOT NULL, '
                'proposal TEXT NOT NULL, digest TEXT NOT NULL, request_id TEXT NOT NULL, '
                'expires_at REAL NOT NULL, next_poll REAL NOT NULL, poll_interval INTEGER NOT NULL, '
                'state TEXT NOT NULL)'
            )

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self._path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def propose(self, access_token, proposal, *, scope='openid'):
        """Start a CIBA request and persist the exact proposal before execution."""
        try:
            principal = self._validator.verify(access_token)
            digest = proposal_hash(proposal)
            serialized = json.dumps(proposal, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
            # Work from the exact persisted snapshot, not a caller-owned mutable object.
            saved = json.loads(serialized)
            if self._authorize(principal, json.loads(serialized)) is not True:
                raise ActionError('Action is not authorized.')
            binding_message = self._describe(saved)
            if not isinstance(binding_message, str) or not binding_message.strip() or len(binding_message) > 512:
                raise ActionError('Action description is invalid.')
            if proposal_hash(saved) != digest:
                raise ActionError('Action description changed the proposal.')
            action_id = uuid.uuid4().hex
            with self._db() as db:
                db.execute(
                    'INSERT INTO auth0_actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    (action_id, principal.subject, principal.subject, serialized, digest, '', 0, 0, 0, 'preparing'),
                )
            # MVP: the authenticated initiator is also the approver.
            try:
                started_at = time.time()
                result = self._ciba.initiate(principal.subject, binding_message, scope=scope)
            except Exception:
                self._transition(action_id, 'preparing', 'failed')
                raise
            now = time.time()
            with self._db() as db:
                db.execute(
                    'UPDATE auth0_actions SET request_id=?, expires_at=?, next_poll=?, poll_interval=?, state=? '
                    'WHERE id=? AND state=?',
                    (
                        result['auth_req_id'],
                        started_at + result['expires_in'],
                        now + result['interval'],
                        result['interval'],
                        'pending',
                        action_id,
                        'preparing',
                    ),
                )
            return action_id
        except ActionError:
            raise
        except Exception:
            raise ActionError('Action proposal could not be authorized.') from None

    def poll_and_execute(self, access_token, action_id, *, proposal=None):
        """Poll Auth0; execute at most one claimed attempt after all checks.

        An exception from the external operation records ``unknown`` and is
        never retried automatically. ``proposal`` may only confirm the saved
        payload; it cannot alter it.
        """
        try:
            principal = self._validator.verify(access_token)
            with self._db() as db:
                row = db.execute(
                    'SELECT initiator, approver, proposal, digest, request_id, expires_at, next_poll, '
                    'poll_interval, state FROM auth0_actions WHERE id=?',
                    (action_id,),
                ).fetchone()
            if row is None or row[0] != principal.subject:
                raise ActionError('Action not found.')
            initiator, approver, raw, digest, request_id, expires, next_poll, interval, state = row
            saved = json.loads(raw)
            if proposal is not None and proposal_hash(proposal) != digest:
                raise ActionError('Action has changed and needs new approval.')
            if state != 'pending':
                return state
            now = time.time()
            if now >= expires:
                self._transition(action_id, 'pending', 'expired')
                return 'expired'
            if now < next_poll:
                return 'pending'
            # Acquire the poll lease so concurrent callers cannot consume the
            # same CIBA response or execute the action twice.
            if not self._transition(action_id, 'pending', 'polling'):
                return 'busy'
            try:
                result = self._ciba.poll(request_id)
                status = result['status']
                if status in ('authorization_pending', 'slow_down'):
                    delay = interval + (5 if status == 'slow_down' else 0)
                    with self._db() as db:
                        db.execute(
                            'UPDATE auth0_actions SET state=?, next_poll=?, poll_interval=? WHERE id=? AND state=?',
                            ('pending', time.time() + delay, delay, action_id, 'polling'),
                        )
                    return 'pending'
                if status in ('access_denied', 'expired_token'):
                    result_state = 'denied' if status == 'access_denied' else 'expired'
                    self._transition(action_id, 'polling', result_state)
                    return result_state
                if status != 'token_received':
                    raise ActionError('Authorization is unavailable.')
                binding = ApprovalBinding(request_id, initiator, approver, digest, expires)
                verify_binding(
                    binding,
                    request_id=request_id,
                    initiator=principal.subject,
                    proposal=saved,
                    access_token=result['access_token'],
                    validator=self._validator,
                )
                if self._authorize(principal, json.loads(raw)) is not True:
                    self._transition(action_id, 'polling', 'denied')
                    return 'denied'
                if time.time() >= expires:
                    self._transition(action_id, 'polling', 'expired')
                    return 'expired'
                if not self._transition(action_id, 'polling', 'executing'):
                    raise ActionError('Action could not be claimed.')
            except Exception:
                # Poll or validation failure cannot authorize the action. It is
                # unsafe to assume whether Auth0 consumed a successful grant.
                self._transition(action_id, 'polling', 'unknown')
                raise ActionError('Authorization could not be verified.') from None
            try:
                self._execute(principal, saved)
            except Exception:
                self._transition(action_id, 'executing', 'unknown')
                return 'unknown'
            self._transition(action_id, 'executing', 'completed')
            return 'completed'
        except ActionError:
            raise
        except Exception:
            raise ActionError('Action request failed.') from None

    def _transition(self, action_id, expected, target):
        with self._db() as db:
            cursor = db.execute(
                'UPDATE auth0_actions SET state=? WHERE id=? AND state=?', (target, action_id, expected)
            )
            return cursor.rowcount == 1
