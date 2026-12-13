# Controlled Auth0 live checks

## Synthetic packaged-runtime fixture

The local fixture uses only synthetic credentials and a local TLS fake FGA
provider. It needs a separately created disposable Windows runtime under
`build/auth0-*`, the matching node archive in `dist/nodes`, local Node
dependencies, and the engine's offline Python dependency cache. Do not point
it at a shared or active runtime. Prepare and digest-check the package, and
stage this checkout's Python SDK, with:

```powershell
python nodes/test/tool_auth0/prepare_fixture.py build/auth0-isolated-runtime
$env:AUTH0_TEST_ENGINE = (Resolve-Path 'build/auth0-isolated-runtime/server/engine.exe').Path
$env:PYTHONPATH = 'dist/server/Lib/site-packages;packages/client-python/src'
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
$env:UV_CACHE_DIR = (Resolve-Path 'build/auth0-test-uv-cache').Path
python -m pytest nodes/test/tool_auth0/test_fga_engine_fixture.py --noconftest -q -s -p pytest_timeout --timeout=420
```

Create the writable cache directory before resolving it. Server startup allows
180 seconds by default (`AUTH0_TEST_STARTUP_TIMEOUT` overrides it); pipeline
startup allows 120 seconds. On Windows, sandbox socket creation stalled in the
recorded environment; the successful runs used an unsandboxed disposable
runtime. An existing runtime binary is not proof that it was built from the
checkout under test. The separate Management example uses the same environment
and `python -m pytest nodes/test/tool_auth0/test_example_model.py --noconftest
-q -s -p pytest_timeout --timeout=500`, with `UV_OFFLINE=1`; it also uses local
fake services. The model fixture loads the `cl100k_base` tokenizer before
starting the fake proxy. For offline runs, set `TIKTOKEN_CACHE_DIR` to a
directory with that encoding already cached. The first load otherwise downloads
the encoding during dependency setup. Do not run both fixtures concurrently: both use base port 41000.

## Opt-in provider checks

These scripts are unverified against a live tenant. They make no provider calls
unless `AUTH0_LIVE_TEST=I_ACCEPT_LIVE_READS` is explicitly set. Use only an
authorized disposable tenant, test identities, mailbox and FGA store. Set
secrets through an approved local secret channel, never in a pipe, command
history, chat, logs or a committed file. Remove them from the process environment
after use. Do not paste callback URLs or tokens into chat.

`python nodes/test/tool_auth0/live_test.py` runs the registered FGA pipeline
through an already configured engine. Set `AUTH0_TEST_ENGINE_URI` and
`AUTH0_TEST_ENGINE_KEY`; configure the engine's FGA variables separately. Its
six fixed synthetic cases and expected decisions are in `live_test.py`: first
create that exact *disposable* model and relationship fixture, or adjust the
cases locally. The runner does not write tuples. It compares individual checks,
sequential batch and native batch. The native check requires provider support.

`python nodes/test/tool_auth0/live_trusted.py OPERATION` runs trusted helper
checks from a local operator process, independent of the missing protected
application host. Use `PYTHONPATH` including `nodes/src` and the engine's
Python dependencies. Provide `AUTH0_TEST_ISSUER` (canonical issuer ending in
`/`), `AUTH0_TEST_API_AUDIENCE`, and `AUTH0_TEST_API_TOKEN`, a user access
token for that dedicated API. All except CIBA also require a same-user My
Account API token in `AUTH0_TEST_ACCOUNT_TOKEN`, `AUTH0_TEST_CONNECTION`, and
the exact registered HTTPS `AUTH0_TEST_CALLBACK`. The token needs the relevant
My Account scopes. Tokens must be JWTs verifiable by the configured validator.

- `discover` lists connection and account counts only; requires
  `read:me:connected_accounts`.
- `consent` requires `AUTH0_LIVE_MUTATION=consent`,
  `create:me:connected_accounts`, and space-separated `AUTH0_TEST_PROVIDER_SCOPES`.
  It opens the consent URL in a browser. After consent, paste the complete
  redirect URL at the hidden prompt; its fragment contains the state and
  single-use code. Use a callback controlled by the test operator, with no
  third-party scripts or URL logging. The SQLite state lives in a temporary
  directory. This manual local flow is not a deployed host boundary.
- `disconnect` requires `AUTH0_LIVE_MUTATION=disconnect`,
  `delete:me:connected_accounts` and `AUTH0_TEST_ACCOUNT_ID` for an explicitly
  disposable connected account. This removes the account and Auth0-stored
  credentials; it does not automatically revoke copied provider tokens. Clear
  any cached credentials even if the request fails or times out.
- `exchange` requires `AUTH0_TEST_ACCOUNT_ID`, `AUTH0_TEST_CLIENT_ID`, and
  `AUTH0_TEST_CLIENT_SECRET` for the Custom API Client with Token Vault grant.
  A fresh same-user unique-account check precedes exchange; no token is printed.
- `gmail` requires those exchange settings, `AUTH0_TEST_GMAIL_QUERY`, the Gmail
  readonly scope, and the Google Workspace node's installed dependencies. It
  prints only a count of message references from the authorized test mailbox.
- `ciba` requires `AUTH0_LIVE_MUTATION=ciba`, CIBA-enabled client credentials,
  a user enrolled in a supported approval method and `AUTH0_TEST_CIBA_EXPECTED`
  set to `token_received`, `access_denied` or `expired_token`. Run separately
  for approval, denial and expiry. The test requests a 60-second expiry, honors
  polling intervals, validates an approval token against the initiating subject,
  and never executes an action. A locally timed-out poll is not provider expiry.

These checks establish provider behavior for test inputs only. They do not
establish user-to-engine identity binding, source ACL synchronization, mandatory
authorization, protected hosting, or resistance to direct engine bypass.
