"""Isolated trusted-backend Gmail read adapter using the existing connector.

The app owns the connection registry and authenticates its caller. Neither
the Token Vault token nor the ephemeral Google service is shared globally.
"""

import json


class GmailAccessError(RuntimeError):
    """A sanitized Gmail authorization or execution failure."""


class DelegatedGmail:
    """Execute a small read-only Gmail surface using a per-call credential."""

    def __init__(self, vault, owns_connection, *, connection='google-oauth2'):
        self._vault, self._owns_connection, self._connection = vault, owns_connection, connection

    def search(self, access_token, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 1024:
            raise ValueError('A valid Gmail query is required.')

        def read(principal, provider_token):
            if self._owns_connection(principal, self._connection) is not True:
                raise GmailAccessError('Connection is not authorized.')
            from nodes.tool_google_workspace.gmail import client as gmail

            # Only a transient in-memory config is passed to the existing builder;
            # it is never written to a pipe or retained on a shared node global.
            service = gmail.build_service('user', {'userToken': json.dumps({'access_token': provider_token})}, [])
            try:
                data = service.users().messages().list(userId='me', q=query, maxResults=25).execute(num_retries=0)
                return {'messages': [gmail.clean_ref(item) for item in data.get('messages', [])]}
            finally:
                close = getattr(service, 'close', None)
                if callable(close):
                    close()

        try:
            return self._vault.execute(
                access_token,
                self._connection,
                read,
                authorize=lambda principal: self._owns_connection(principal, self._connection),
            )
        except Exception:
            raise GmailAccessError('Gmail request failed or is not authorized.') from None


def search_connected(vault, accounts, access_token, account_token, account_id, query, *, connection='google-oauth2'):
    """Read Gmail only after a fresh, user-bound, unambiguous account check.

    Both bearers remain inside trusted backend code. A caller must still enforce
    its operation policy and protect the resulting mailbox data.
    """

    def owns(principal, selected_connection):
        accounts.select_unique(
            access_token,
            account_token,
            selected_connection,
            account_id,
            required_scopes=('https://www.googleapis.com/auth/gmail.readonly',),
        )
        return True

    return DelegatedGmail(vault, owns, connection=connection).search(access_token, query)
