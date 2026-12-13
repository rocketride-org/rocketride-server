"""Immutable proposal binding helpers for a trusted application.

The caller must persist bindings and verified request state in protected
durable storage and atomically claim execution. This module is not a state
machine and cannot prevent replay across processes on its own.
"""

import hashlib
import hmac
import json
import math
import time
from dataclasses import dataclass


class BindingError(ValueError):
    """Approval is invalid or cannot safely authorize the proposal."""


def proposal_hash(proposal):
    """Hash a JSON object; reject NaN and nonportable values."""
    if not isinstance(proposal, dict):
        raise BindingError('Action proposal must be an object.')
    try:
        encoded = json.dumps(proposal, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError):
        raise BindingError('Action proposal is not valid JSON.') from None
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class ApprovalBinding:
    """Persist these fields with a pending request in protected storage."""

    request_id: str
    initiator: str
    approver: str
    proposal_digest: str
    expires_at: float


def verify_binding(binding, *, request_id, initiator, proposal, access_token, validator, now=None):
    """Verify binding and CIBA access-token subject before an app's final checks.

    This does not prove that a token originated from a particular CIBA request:
    the trusted application must associate the token response with the persisted
    request when polling and must never accept a client-submitted grant token.
    The application must also revalidate permissions and atomically prevent replay.
    """
    if not isinstance(binding, ApprovalBinding):
        raise BindingError('Invalid approval binding.')
    if (
        not all(isinstance(x, str) and x for x in (binding.request_id, binding.initiator, binding.approver))
        or binding.request_id != request_id
        or binding.initiator != initiator
        or not isinstance(binding.proposal_digest, str)
        or not hmac.compare_digest(binding.proposal_digest, proposal_hash(proposal))
    ):
        raise BindingError('Approval does not match the action.')
    moment = time.time() if now is None else now
    if (
        isinstance(binding.expires_at, bool)
        or not isinstance(binding.expires_at, (int, float))
        or not math.isfinite(binding.expires_at)
        or isinstance(moment, bool)
        or not isinstance(moment, (int, float))
        or not math.isfinite(moment)
        or moment >= binding.expires_at
    ):
        raise BindingError('Approval has expired or is invalid.')
    try:
        identity = validator.verify(access_token)
    except Exception:
        raise BindingError('Approval token verification failed.') from None
    if getattr(identity, 'subject', None) != binding.approver:
        raise BindingError('Approval token does not identify the approver.')
    return identity
