# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Firestore's first use names the problem in one fixed sentence (R418).

Saving no longer contacts Google, so the start and the first tool call say what
the old save-time check said: a key Google refuses, Google out of reach, a
database that does not exist. Each sentence names the cause and where to fix
it, never a host, key or the SDK's text, which goes to the debug log only (its
type and its text as the egress sanitizer leaves it, never raw) and stays on
the raised error's cause. The node holds no key (it reaches Firestore
on a ``firestore`` connection), so a refused key points to the connection
chosen for it in Agent Connections; the shared module's own words for a key on
the node are tool_vertex_search's, tested here as the module's.

``google_errors`` matches the SDK's classes by name, so the classes here are
stand-ins with the SDK's names and hierarchy (google/api_core/exceptions.py,
google/auth/exceptions.py); the module is core/google_errors.py, which
tool_vertex_search shares.
"""

import importlib
import sys
import types

import pytest

import nodes.core.gcp_auth as gcp_auth

_SECRET = 'raw SDK text: https://firestore.googleapis.com said -----BEGIN PRIVATE KEY----- abc'
_KEY = '{"type": "service_account", "project_id": "acme"}'


# --- the SDK's classes, by name and hierarchy ----------------------------------


class GoogleAPICallError(Exception):
    code = None

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class InvalidArgument(GoogleAPICallError):
    code = 400


class Unauthenticated(GoogleAPICallError):
    code = 401


class PermissionDenied(GoogleAPICallError):
    code = 403


class NotFound(GoogleAPICallError):
    code = 404


class ResourceExhausted(GoogleAPICallError):
    code = 429


class InternalServerError(GoogleAPICallError):
    code = 500


class ServiceUnavailable(GoogleAPICallError):
    code = 503


class DeadlineExceeded(GoogleAPICallError):
    code = 504


class GoogleAPIError(Exception):
    pass


class RetryError(GoogleAPIError):
    """Retries ran out; ``cause`` is the last attempt's error (google/api_core/exceptions.py:75)."""

    def __init__(self, message, cause):
        super().__init__(message)
        self.message = message
        self._cause = cause

    @property
    def cause(self):
        return self._cause


class GoogleAuthError(Exception):
    def __init__(self, *args, retryable=False):
        super().__init__(*args)
        self.retryable = retryable


class TransportError(GoogleAuthError):
    pass


class RefreshError(GoogleAuthError):
    pass


class DefaultCredentialsError(GoogleAuthError):
    pass


class MalformedError(DefaultCredentialsError, ValueError):
    pass


class SSLError(OSError):
    pass


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


def _chained(outer, inner):
    """``outer`` raised while handling ``inner``, as ``raise outer`` inside ``except`` leaves it."""
    outer.__context__ = inner
    return outer


def _caused(outer, inner):
    """``outer`` raised ``from inner``, as compute_engine/credentials.py:154 raises its RefreshError."""
    outer.__cause__ = inner
    return outer


def _retried(last):
    """Retries that ran out on ``last``, as google/api_core/retry/retry_base.py:160 and :216 raise them."""
    return _caused(RetryError('Timeout of 60.0s exceeded', last), last)


#: gRPC's UNAVAILABLE for a token its auth plugin could not refresh, with the token endpoint's OAuth text.
_PLUGIN = 'Getting metadata from plugin failed with error: '

#: The egress proxy's UNAUTHENTICATED for a token trade Google refused, as the SDK raises it (google-api-core's
#: Unauthenticated, its text "401 <details>"): Google's code kept (ai/egress/flows/_cached.py ``_mint``).
_RELAY_REFUSED = "401 Google refused the firestore connection's service account key ({})"


# --- the classification ----------------------------------------------------------


@pytest.fixture(scope='module')
def errors():
    return importlib.import_module('nodes.core.google_errors')


_NOT_FOUND = "the database does not exist: check the node's Database ID and Project ID"
_REACH = "could not reach Google ({}): check this server's network access to Google Cloud"
_SIGN_IN = (
    "Google refused the service account's sign-in (invalid_grant): check the node's Service Account Key JSON, "
    "and that this server's clock is right"
)
#: The shared module's words for a key on the node (tool_vertex_search's); the converted node's are the connection's.
_KEY_ON_NODE = "Google refused the service account key: check the node's Service Account Key JSON"


@pytest.mark.parametrize(
    ('error', 'tail'),
    [
        (Unauthenticated(_SECRET), _KEY_ON_NODE),
        (RefreshError(_SECRET), _KEY_ON_NODE),
        (MalformedError(_SECRET), _KEY_ON_NODE),
        # invalid_grant is a bad key or a token dated wrong by this server's clock (google/oauth2/_client.py:51)
        (
            ServiceUnavailable('Getting metadata from plugin failed with error: invalid_grant: Invalid JWT Signature.'),
            _SIGN_IN,
        ),
        (RefreshError('invalid_grant: Invalid JWT: Token must be a short-lived token (60 minutes)'), _SIGN_IN),
        # Through the egress proxy: its UNAUTHENTICATED keeps Google's code in its text (_RELAY_REFUSED)
        (Unauthenticated(_RELAY_REFUSED.format('invalid_grant')), _SIGN_IN),
        (Unauthenticated(_RELAY_REFUSED.format('invalid_client')), _KEY_ON_NODE),
        # invalid_client is the key itself refused, through gRPC as directly: it names no invalid_grant, no clock
        (ServiceUnavailable(_PLUGIN + 'invalid_client: The OAuth client was not found.'), _KEY_ON_NODE),
        (RefreshError('invalid_client: The OAuth client was not found.'), _KEY_ON_NODE),
        # Retries that ran out on a refusal are named by the refusal, not 'timed out'
        (_retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.')), _SIGN_IN),
        (_retried(Unauthenticated(_SECRET)), _KEY_ON_NODE),
        (_retried(NotFound(_SECRET)), _NOT_FOUND),
        # The last attempt as RetryError.cause alone (no __cause__) is read too
        (
            RetryError('Timeout of 60.0s exceeded', DefaultCredentialsError(_SECRET)),
            'no Google credentials: choose a service account key on the node',
        ),
        # Retries that ran out on anything else are still a timeout
        (_retried(ServiceUnavailable(_SECRET)), _REACH.format('timed out')),
        (RetryError('Timeout of 60.0s exceeded', None), _REACH.format('timed out')),
        (DefaultCredentialsError(_SECRET), 'no Google credentials: choose a service account key on the node'),
        # The metadata server's failure, wrapped by compute_engine/credentials.py:153, is no refused key
        (
            _caused(RefreshError(TransportError(_SECRET)), TransportError(_SECRET)),
            'no Google credentials: choose a service account key on the node',
        ),
        (
            RefreshError("Unexpected response from metadata server: service account info is missing 'email' field."),
            'no Google credentials: choose a service account key on the node',
        ),
        (
            ServiceUnavailable(
                'Getting metadata from plugin failed with error: Failed to retrieve the Google Compute Engine '
                'metadata service. Status: 404'
            ),
            'no Google credentials: choose a service account key on the node',
        ),
        (ServiceUnavailable(_SECRET), _REACH.format('unreachable')),
        (DeadlineExceeded(_SECRET), _REACH.format('timed out')),
        (_chained(TransportError(_SECRET), SSLError(_SECRET)), _REACH.format('TLS refused')),
        (_chained(TransportError(_SECRET), TimeoutError(_SECRET)), _REACH.format('timed out')),
        (TransportError(_SECRET), _REACH.format('unreachable')),
        (
            PermissionDenied('Cloud Firestore API has not been used in project acme or it is disabled.'),
            "Google refused access (permission denied): check the node's Project ID and the service account's "
            'roles in Google Cloud (Cloud Firestore API has not been used in project acme or it is disabled.)',
        ),
        (NotFound(_SECRET), _NOT_FOUND),
        (
            ResourceExhausted(_SECRET),
            "Google is limiting requests (rate limit or quota): try again later, or raise the project's quota in "
            'Google Cloud',
        ),
        (InternalServerError(_SECRET), 'Google answered with an error (HTTP 500): the run log holds its message'),
        (RefreshError(_SECRET, retryable=True), 'Google answered with an error: the run log holds its message'),
        # A local error keeps its own words, as it did before: they say what to fix
        (
            TypeError('Cannot convert to a Firestore Value'),
            'the call to Google failed (TypeError): Cannot convert to a Firestore Value',
        ),
        (KeyError(''), 'the call to Google failed (KeyError): ' + "''"),
    ],
)
def test_each_failure_is_one_fixed_sentence(errors, error, tail):
    said = errors.sentence('Firestore', error, _NOT_FOUND)
    assert said == f'Firestore: {tail}'
    assert 'googleapis' not in said and 'PRIVATE KEY' not in said


def test_a_refused_default_credential_points_to_a_service_account_key(errors):
    said = errors.sentence('Firestore', RefreshError(_SECRET), _NOT_FOUND, auth_type='adc')
    assert said == 'Firestore: Google refused the default credentials: choose a service account key on the node'


def test_a_refused_default_credential_sign_in_names_the_clock_too(errors):
    said = errors.sentence('Firestore', RefreshError('invalid_grant: Bad Request'), _NOT_FOUND, auth_type='adc')
    assert said == (
        "Firestore: Google refused the default credentials' sign-in (invalid_grant): choose a service account key "
        "on the node, and check that this server's clock is right"
    )


def test_a_metadata_server_failure_under_adc_is_no_credentials(errors):
    error = _caused(RefreshError(TransportError(_SECRET)), TransportError(_SECRET))
    said = errors.sentence('Firestore', error, _NOT_FOUND, auth_type='adc')
    assert said == 'Firestore: no Google credentials: choose a service account key on the node'


def test_a_400_carries_googles_words_without_url_or_key(errors):
    error = InvalidArgument(
        # A made-up key in Google's shape, for the sanitizer to strip
        'Document path must not be empty, see https://cloud.google.com/x key=AIzaSyA1234567890abcdefghijk'  # gitleaks:allow
    )
    said = errors.sentence('Firestore', error, _NOT_FOUND)
    assert said.startswith('Firestore: Google answered with an error (HTTP 400): Document path must not be empty')
    assert 'https://' not in said and 'AIzaSy' not in said
    assert len(said) < 400


@pytest.mark.parametrize(
    ('config', 'error', 'tail'),
    [
        (
            {'authType': 'oauth'},
            gcp_auth.GCPAuthError('Unknown authType: oauth'),
            "unknown authentication type: check the node's Authentication Type",
        ),
        (
            {'authType': 'service_account', 'serviceAccountKey': ''},
            gcp_auth.GCPAuthError('missing'),
            "no service account key: upload the key file in the node's Service Account Key JSON",
        ),
        (
            {'authType': 'service_account', 'serviceAccountKey': 'not json'},
            _chained(gcp_auth.GCPAuthError(f'Failed to parse: {_SECRET}'), ValueError(_SECRET)),
            "Google refused the service account key: check the node's Service Account Key JSON",
        ),
        (
            {'authType': 'service_account', 'serviceAccountKey': _KEY},
            _chained(gcp_auth.GCPAuthError(f'Invalid Service Account format: {_SECRET}'), MalformedError(_SECRET)),
            "Google refused the service account key: check the node's Service Account Key JSON",
        ),
        (
            {'authType': 'adc'},
            _chained(gcp_auth.GCPAuthError(f'Failed to acquire ADC: {_SECRET}'), DefaultCredentialsError(_SECRET)),
            'no Google credentials: choose a service account key on the node',
        ),
        (
            {'authType': 'adc'},
            gcp_auth.GCPAuthError('ADC is refused on this server'),
            'no Google credentials: choose a service account key on the node',
        ),
        (
            {'authType': 'adc'},
            _chained(gcp_auth.GCPAuthError('google-auth library is not installed'), ImportError('google.auth')),
            'the Google client library is not installed on this server: the service operator must install the '
            "node's requirements",
        ),
    ],
)
def test_credentials_that_cannot_be_built_are_one_fixed_sentence(errors, config, error, tail):
    said = errors.credentials_sentence('Firestore', config, error, _NOT_FOUND)
    assert said == f'Firestore: {tail}'
    assert 'googleapis' not in said and 'PRIVATE KEY' not in said


#: A message carrying an address and a key body, as a careless SDK might word one.
_LEAKY = 'refused at https://firestore.googleapis.com/v1 for key MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC'


@pytest.mark.parametrize('error', [PermissionDenied(_LEAKY), TypeError(_LEAKY)], ids=['403', 'local'])
def test_words_shown_carry_no_url_and_no_key_body(errors, error):
    # Google's 403 words and a local error's own words are shown, sanitized: no address, no key material
    said = errors.sentence('Firestore', error, _NOT_FOUND)
    assert 'googleapis' not in said and 'https://' not in said and 'MIIEvQ' not in said
    assert said.startswith('Firestore: ') and 'refused at <url>' in said


# --- the start and the tools say it ------------------------------------------------

#: The converted node's words for a key Google refused: the connection's, never the node's.
_KEY_REFUSED = (
    'Firestore: Google refused the service account key: check the connection chosen for this node in Agent Connections'
)

#: The converted node's words for a refused sign-in (invalid_grant): the connection's key, and the server's clock.
_SIGN_IN_REFUSED = (
    "Firestore: Google refused the service account's sign-in (invalid_grant): check the key of the connection "
    "chosen for this node in Agent Connections, and that the RocketRide server's clock is right"
)


class _Collections:
    """A Firestore client whose collection listing raises, or yields nothing."""

    def __init__(self, failure=None, **kwargs):
        self.failure = failure
        self.project = kwargs.get('project')
        self.closed = False

    def collections(self):
        if self.failure is not None:
            raise self.failure
        return iter(())

    def close(self):
        self.closed = True


class _CloseFails(_Collections):
    """A client whose close raises too, as a channel already torn down might."""

    def close(self):
        raise OSError('channel already closed')


class _Channel:
    """The node's channel to the proxy: only closed."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def node_module(monkeypatch):
    """The node's IGlobal and IInstance modules, with the installer stubbed and logs captured."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    glb = importlib.import_module('nodes.db_firestore.IGlobal')
    inst = importlib.import_module('nodes.db_firestore.IInstance')
    logs = {'debug': [], 'warning': []}
    for module in (glb, inst):
        monkeypatch.setattr(module, 'debug', logs['debug'].append, raising=False)
    monkeypatch.setattr(glb, 'warning', logs['warning'].append)
    return glb, inst, logs


def _assert_logged_sanitized(lines, kind):
    """
    The debug log names the failure by its type, and holds the SDK's text only as the egress sanitizer leaves it.

    Args:
        lines: The debug lines the node wrote.
        kind: The failure's class name.
    """
    assert any(f'{kind}: ' in line and 'raw SDK text: <url> said' in line for line in lines), lines
    assert not any(_SECRET in line or 'firestore.googleapis.com' in line for line in lines), lines


def _start(monkeypatch, glb, config, failure=None, build=None, opened=None, client_class=_Collections):
    """
    Run beginGlobal over ``config`` on a stand-in connection, the client (or its build) stood in for.

    Args:
        failure: What the client's collection listing raises, if anything.
        build: What building the client raises, if anything.
        opened: A list each client and channel the start opens is added to.
        client_class: The client stand-in's class.
    """
    monkeypatch.setattr(glb.IGlobal, 'config', property(lambda self: _View(config)), raising=False)
    monkeypatch.setattr(glb.IGlobal, 'server', types.SimpleNamespace(credential=lambda: 'the connection'))
    # The SDK's module only needs to be there: the client itself is the stand-in
    monkeypatch.setattr(glb, 'firestore', types.SimpleNamespace(Client=None))
    opened = [] if opened is None else opened

    def proxied_client(credential, project, database):
        assert credential == 'the connection'
        if build is not None:
            raise build
        opened.append((client_class(failure, project=project), _Channel()))
        return opened[-1]

    monkeypatch.setattr(glb, 'proxied_client', proxied_client)
    node = glb.IGlobal()
    node.beginGlobal()
    return node


_CONFIG = {'projectId': 'acme', 'database': '(default)'}


def test_a_refused_key_at_start_names_the_connection_with_the_sdk_error_as_cause(node_module, monkeypatch):
    glb, _inst, logs = node_module
    failure = Unauthenticated(_SECRET)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == _KEY_REFUSED
    assert raised.value.__cause__ is failure
    _assert_logged_sanitized(logs['debug'], 'Unauthenticated')
    assert not any(_SECRET in line for line in logs['warning'])


def test_a_database_that_does_not_exist_fails_the_start_and_closes_the_channel(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    opened = []
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=NotFound(_SECRET), opened=opened)
    assert str(raised.value) == f'Firestore: {_NOT_FOUND}'
    # The node will not run: its client and its channel to the proxy are not left open
    [(client, channel)] = opened
    assert client.closed and channel.closed


def test_a_refused_sign_in_fails_the_start_naming_the_connection_and_clock(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    opened = []
    failure = ServiceUnavailable('Getting metadata from plugin failed with error: invalid_grant: Invalid JWT')
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure, opened=opened)
    assert str(raised.value) == _SIGN_IN_REFUSED
    assert raised.value.__cause__ is failure
    # The node will not run: its client and its channel to the proxy are not left open
    [(client, channel)] = opened
    assert client.closed and channel.closed


def test_a_refused_sign_in_beneath_a_retry_timeout_fails_the_start(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    failure = _retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.'))
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == _SIGN_IN_REFUSED
    assert raised.value.__cause__ is failure


@pytest.mark.parametrize(
    ('code', 'said'),
    [('invalid_grant', _SIGN_IN_REFUSED), ('invalid_client', _KEY_REFUSED), ('unauthorized_client', _KEY_REFUSED)],
)
def test_the_proxys_refused_token_trade_fails_the_start_by_googles_code(node_module, monkeypatch, code, said):
    # The proxy answers a token trade Google refused as UNAUTHENTICATED, Google's code in its text: invalid_grant
    # names the server's clock too, as it does on the SDK's own path; any other refusal is the key's alone
    glb, _inst, _logs = node_module
    failure = Unauthenticated(_RELAY_REFUSED.format(code))
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == said
    assert raised.value.__cause__ is failure


def test_a_refused_client_through_grpc_fails_the_start_without_naming_invalid_grant(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=ServiceUnavailable(_PLUGIN + 'invalid_client: Unauthorized'))
    assert str(raised.value) == _KEY_REFUSED
    assert 'invalid_grant' not in str(raised.value)


@pytest.mark.parametrize(
    'failure',
    [
        Unauthenticated(_SECRET),
        NotFound(_SECRET),
        _retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.')),
    ],
    ids=['key refused', 'not found', 'sign-in refused beneath a retry'],
)
def test_a_start_that_fails_closes_the_client_and_channel_it_opened(node_module, monkeypatch, failure):
    # The engine calls no endGlobal for a start that fails, so beginGlobal closes the client and its channel itself
    glb, _inst, _logs = node_module
    opened = []
    with pytest.raises(RuntimeError):
        _start(monkeypatch, glb, _CONFIG, failure=failure, opened=opened)
    [(client, channel)] = opened
    assert client.closed and channel.closed


def test_a_close_that_fails_still_raises_the_start_sentence(node_module, monkeypatch):
    glb, _inst, logs = node_module
    opened = []
    failure = Unauthenticated(_SECRET)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure, opened=opened, client_class=_CloseFails)
    assert str(raised.value) == _KEY_REFUSED
    assert raised.value.__cause__ is failure
    assert 'db_firestore: closing the client failed: OSError' in logs['debug']
    # The client's failed close does not leave the channel to the proxy open
    [(_client, channel)] = opened
    assert channel.closed


def test_a_listing_refused_by_iam_only_warns_and_the_node_starts(node_module, monkeypatch):
    glb, _inst, logs = node_module
    opened = []
    node = _start(monkeypatch, glb, _CONFIG, failure=PermissionDenied(_SECRET), opened=opened)
    [(client, channel)] = opened
    assert node.client is client and node.channel is channel
    assert not client.closed and not channel.closed
    assert logs['warning'] == [
        'Firestore: listing collections at start failed (permission denied); continuing, the document tools may still work'
    ]


def test_a_node_with_no_project_is_refused_before_any_client(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    opened = []
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, {'projectId': ' ', 'database': '(default)'}, opened=opened)
    assert str(raised.value) == "Firestore: no Google Cloud project: set the node's Project ID"
    assert opened == []


def test_a_client_that_cannot_be_built_fails_the_start_in_one_sentence(node_module, monkeypatch):
    glb, _inst, logs = node_module
    failure = _chained(ServiceUnavailable(_SECRET), OSError(_SECRET))
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, build=failure)
    assert str(raised.value) == 'Firestore: ' + _REACH.format('unreachable')
    assert raised.value.__cause__ is failure
    _assert_logged_sanitized(logs['debug'], 'ServiceUnavailable')


@pytest.mark.parametrize(
    ('failure', 'said'),
    [
        (NotFound(_SECRET), f'Firestore: {_NOT_FOUND}'),
        (Unauthenticated(_SECRET), _KEY_REFUSED),
        (RefreshError(_SECRET), _KEY_REFUSED),
        (RefreshError(f'invalid_grant: {_SECRET}'), _SIGN_IN_REFUSED),
        (DeadlineExceeded(_SECRET), 'Firestore: ' + _REACH.format('timed out')),
    ],
    ids=['not-found', 'key-refused', 'refresh-refused', 'sign-in-refused', 'timed-out'],
)
def test_a_failed_tool_call_returns_the_sentence_not_the_sdk_text(node_module, failure, said):
    _glb, inst, logs = node_module

    class _Failing:
        def collection(self, name):
            raise failure

    node = inst.IInstance()
    node.IGlobal = types.SimpleNamespace(client=_Failing())
    written = node.set_document({'collection': 'orders', 'document_id': 'a', 'data': {'x': 1}})
    assert written == f'Failed to set document: {said}'
    read = node.get_document({'collection': 'orders', 'document_id': 'a'})
    assert read == {'error': f'Failed to get document: {said}'}
    _assert_logged_sanitized(logs['debug'], type(failure).__name__)
