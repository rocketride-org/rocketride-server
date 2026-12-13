"""Hosting-independent Connected Accounts coordination for trusted code.

The host owns authentication, token acquisition and protected session storage.
None of these operations is an agent tool or an HTTP route.
"""


class ConnectedAccountCoordinator:
    """Bind a My Account token supplier to a verified API principal."""

    def __init__(self, validator, account_token_for, accounts, workflow):
        if not callable(getattr(validator, 'verify', None)) or not callable(account_token_for):
            raise ValueError('Trusted identity and token acquisition are required.')
        self._validator = validator
        self._account_token_for = account_token_for
        self._accounts = accounts
        self._workflow = workflow

    def _account_token(self, api_token):
        try:
            principal = self._validator.verify(api_token)
            token = self._account_token_for(principal)
            if not isinstance(token, str) or not token.strip():
                raise ValueError('Invalid token.')
        except Exception:
            raise ValueError('My Account authentication unavailable.') from None
        # ConnectedAccounts independently verifies the supplied token and
        # compares its subject and issuer with the original API token.
        return token

    def list_accounts(self, api_token, connection):
        return self._accounts.list_accounts(api_token, self._account_token(api_token), connection)

    def initiate(self, api_token, connection, scopes):
        return self._workflow.initiate(api_token, self._account_token(api_token), connection, scopes)

    def complete(self, api_token, state, connect_code):
        return self._workflow.complete(api_token, self._account_token(api_token), state, connect_code)
