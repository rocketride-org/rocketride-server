"""Trusted, read-only Slack access using a fresh Vault credential per call.

The host must supply authoritative identity binding and channel authorization;
neither a Slack auth.test response nor an account ID proves token ownership.
"""

import importlib.util
import re
from pathlib import Path


SLACK_SCOPES = ('channels:read', 'channels:history', 'groups:read', 'groups:history')


class SlackAccessError(RuntimeError):
    """A sanitized authorization or provider failure."""


def _client_type():
    """Load the existing client without starting the Slack engine node lifecycle."""
    path = Path(__file__).resolve().parents[2] / 'tool_slack' / 'slack_client.py'
    spec = importlib.util.spec_from_file_location('_auth0_delegated_slack_client', path)
    if spec is None or spec.loader is None:
        raise SlackAccessError('Slack connector unavailable.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SlackClient


def read_connected(
    vault,
    accounts,
    api_token,
    account_token,
    account_id,
    channel_id,
    *,
    authorize,
    verify_identity,
    connection='sign-in-with-slack',
    limit=50,
):
    """Read a known channel after account, resource, and Slack identity checks.

    ``authorize`` and ``verify_identity`` are trusted host callbacks. The latter
    must verify the user-token type and bind the returned workspace and Slack
    user to the verified principal and selected connected account. A host lacking
    that evidence must deny the request. No posting operation is exposed.
    """
    if not isinstance(channel_id, str) or not re.fullmatch(r'[CG][A-Z0-9]{1,31}', channel_id):
        raise ValueError('A valid Slack channel ID is required.')
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Invalid message limit.')
    if not callable(authorize) or not callable(verify_identity):
        raise ValueError('Trusted authorization and identity verification are required.')

    def permitted(principal):
        accounts.select_unique(api_token, account_token, connection, account_id, required_scopes=SLACK_SCOPES)
        return authorize(principal, channel_id) is True

    def read(principal, provider_token):
        if not provider_token.startswith(('xoxp-', 'xoxe.xoxp-')):
            raise SlackAccessError('A delegated Slack user token is required.')
        client = _client_type()('tool_slack', {'token': provider_token}, {})
        identity = client.check_connection()
        if (
            not isinstance(identity, dict)
            or not identity.get('team_id')
            or not identity.get('user_id')
            or identity.get('bot_id')
            or verify_identity(principal, account_id, identity) is not True
        ):
            raise SlackAccessError('Slack identity could not be verified.')
        return {'messages': client.channel_history(channel_id, limit=limit)}

    try:
        return vault.execute(api_token, connection, read, authorize=permitted)
    except Exception:
        raise SlackAccessError('Slack request failed or is not authorized.') from None
