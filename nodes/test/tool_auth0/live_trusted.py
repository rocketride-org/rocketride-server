"""Opt-in provider checks for trusted Auth0 helpers; never executes an action."""

import argparse
import getpass
import importlib.util
import os
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

NODE = Path(__file__).resolve().parents[2] / 'src/nodes/tool_auth0'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, NODE / path)
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f'Missing {name}.')
    return value


def callback_parameters(callback, registered):
    parsed, expected = urlsplit(callback), urlsplit(registered)
    if (parsed.scheme, parsed.netloc, parsed.path, parsed.query) != (
        expected.scheme,
        expected.netloc,
        expected.path,
        expected.query,
    ):
        raise ValueError('Callback does not match configured URI.')
    fragment = parse_qs(parsed.fragment, strict_parsing=True)
    if len(fragment.get('state', [])) != 1 or len(fragment.get('connect_code', [])) != 1:
        raise ValueError('Invalid callback parameters.')
    return fragment['state'][0], fragment['connect_code'][0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['discover', 'consent', 'disconnect', 'exchange', 'gmail', 'ciba'])
    args = parser.parse_args()
    if os.environ.get('AUTH0_LIVE_TEST') != 'I_ACCEPT_LIVE_READS':
        print('Live checks disabled; see LIVE_RUNNERS.md.')
        return 2
    if args.operation in ('consent', 'disconnect', 'ciba') and os.environ.get('AUTH0_LIVE_MUTATION') != args.operation:
        print('This operation requires its specific AUTH0_LIVE_MUTATION acknowledgement.')
        return 2
    try:
        identity = load('auth0_live_identity', 'authentication/token_validator.py')
        accounts_mod = load('auth0_live_accounts', 'token_vault/connected_accounts.py')
        issuer = required('AUTH0_TEST_ISSUER')
        api_token = required('AUTH0_TEST_API_TOKEN')
        validator = identity.AccessTokenValidator(issuer, required('AUTH0_TEST_API_AUDIENCE'))
        principal = validator.verify(api_token)
        if args.operation == 'ciba':
            ciba = load('auth0_live_ciba', 'async_authorization/client.py')
            client = ciba.CibaClient(
                issuer,
                required('AUTH0_TEST_CLIENT_ID'),
                required('AUTH0_TEST_CLIENT_SECRET'),
                required('AUTH0_TEST_API_AUDIENCE'),
            )
            expected = required('AUTH0_TEST_CIBA_EXPECTED')
            if expected not in ('token_received', 'access_denied', 'expired_token'):
                raise ValueError('Invalid expected CIBA outcome.')
            start = time.monotonic()
            result = client.initiate(principal.subject, 'Approve the Auth0 integration test', requested_expiry=60)
            interval = result['interval']
            while time.monotonic() < start + result['expires_in'] + 10:
                time.sleep(interval)
                response = client.poll(result['auth_req_id'])
                status = response['status']
                if status == 'slow_down':
                    interval += 5
                elif status != 'authorization_pending':
                    if (
                        status == 'token_received'
                        and validator.verify(response['access_token']).subject != principal.subject
                    ):
                        raise ValueError('CIBA token subject mismatch.')
                    print(
                        f'CIBA outcome: {status}; expected outcome {"matched" if status == expected else "did not match"}.'
                    )
                    return 0 if status == expected else 1
            print('CIBA polling ended without a terminal provider response.')
            return 1
        account_token = required('AUTH0_TEST_ACCOUNT_TOKEN')
        account_validator = identity.AccessTokenValidator(issuer, issuer + 'me/')
        accounts = accounts_mod.ConnectedAccounts(issuer, validator, account_validator, required('AUTH0_TEST_CALLBACK'))
        connection = required('AUTH0_TEST_CONNECTION')
        if args.operation == 'discover':
            connections = accounts.list_connections(api_token, account_token)
            found = accounts.list_accounts(api_token, account_token, connection)
            print(f'Connected Accounts discovery succeeded; {len(connections)} connection(s), {len(found)} account(s).')
        elif args.operation == 'consent':
            scopes = required('AUTH0_TEST_PROVIDER_SCOPES').split()
            with tempfile.TemporaryDirectory(prefix='auth0-live-') as temp:
                workflow = accounts_mod.ConnectionWorkflow(accounts, Path(temp) / 'state.sqlite')
                url = workflow.initiate(api_token, account_token, connection, scopes)
                if not webbrowser.open(url):
                    raise ValueError('Could not open browser for consent.')
                callback = getpass.getpass('Paste the complete callback URL (input hidden): ')
                state, code = callback_parameters(callback, required('AUTH0_TEST_CALLBACK'))
                workflow.complete(api_token, account_token, state, code)
            print('Connected Accounts consent completed.')
        elif args.operation == 'disconnect':
            accounts.delete_account(api_token, account_token, required('AUTH0_TEST_ACCOUNT_ID'))
            print('Disconnect request succeeded; discard any cached provider credentials.')
        else:
            vault_mod = load('auth0_live_vault', 'token_vault/client.py')
            vault = vault_mod.TokenVault(
                issuer, required('AUTH0_TEST_CLIENT_ID'), required('AUTH0_TEST_CLIENT_SECRET'), validator
            )
            account_id = required('AUTH0_TEST_ACCOUNT_ID')
            accounts.select_unique(api_token, account_token, connection, account_id)
            if args.operation == 'exchange':
                vault.execute(
                    api_token,
                    connection,
                    lambda _principal, _token: True,
                    authorize=lambda _: bool(accounts.select_unique(api_token, account_token, connection, account_id)),
                )
                print('Token Vault exchange succeeded; provider token withheld.')
            else:
                gmail = load('auth0_live_gmail', 'token_vault/gmail.py')
                result = gmail.search_connected(
                    vault,
                    accounts,
                    api_token,
                    account_token,
                    account_id,
                    required('AUTH0_TEST_GMAIL_QUERY'),
                    connection=connection,
                )
                print(f'Gmail read succeeded; {len(result["messages"])} message reference(s), contents withheld.')
        return 0
    except Exception as exc:
        print(f'Live check failed ({type(exc).__name__}); provider details withheld.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
