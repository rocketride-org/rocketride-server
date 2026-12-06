# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Firestore's first use names the problem in one fixed sentence (R418).

Saving no longer contacts Google, so the start and the first tool call say what
the old save-time check said: a key Google refuses, no credentials, Google out
of reach, a database that does not exist. Each sentence names the cause and the
node's field to fix, never a host, key or the SDK's text, which goes to the
debug log only and stays on the raised error's cause.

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
_KEY_REFUSED = "Google refused the service account key: check the node's Service Account Key JSON"


@pytest.mark.parametrize(
    ('error', 'tail'),
    [
        (Unauthenticated(_SECRET), "Google refused the service account key: check the node's Service Account Key JSON"),
        (RefreshError(_SECRET), "Google refused the service account key: check the node's Service Account Key JSON"),
        (MalformedError(_SECRET), "Google refused the service account key: check the node's Service Account Key JSON"),
        # invalid_grant is a bad key or a token dated wrong by this server's clock (google/oauth2/_client.py:51)
        (
            ServiceUnavailable('Getting metadata from plugin failed with error: invalid_grant: Invalid JWT Signature.'),
            _SIGN_IN,
        ),
        (RefreshError('invalid_grant: Invalid JWT: Token must be a short-lived token (60 minutes)'), _SIGN_IN),
        # invalid_client is the key itself refused, through gRPC as directly: it names no invalid_grant, no clock
        (ServiceUnavailable(_PLUGIN + 'invalid_client: The OAuth client was not found.'), _KEY_REFUSED),
        (RefreshError('invalid_client: The OAuth client was not found.'), _KEY_REFUSED),
        # Retries that ran out on a refusal are named by the refusal, not 'timed out'
        (_retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.')), _SIGN_IN),
        (_retried(Unauthenticated(_SECRET)), _KEY_REFUSED),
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


def _start(monkeypatch, glb, config, credentials=None, failure=None, made=None, client_class=_Collections):
    """Run beginGlobal over ``config`` with the credential build and the client stood in for.

    Args:
        monkeypatch: pytest's monkeypatch.
        glb: The node's IGlobal module.
        config: The resolved config.
        credentials: A stand-in for get_gcp_credentials; None builds credentials for project acme.
        failure: What the start's collection listing raises; None lists nothing.
        made: A list each client opened is appended to, for the test to inspect.
        client_class: The client stand-in's class.

    Returns:
        The started IGlobal.
    """
    monkeypatch.setattr(glb.IGlobal, 'config', property(lambda self: _View(config)), raising=False)
    if credentials is None:
        monkeypatch.setattr(glb, 'get_gcp_credentials', lambda cfg, scopes: (object(), 'acme'))
    else:
        monkeypatch.setattr(glb, 'get_gcp_credentials', credentials)

    def client(**kwargs):
        opened = client_class(failure, **kwargs)
        if made is not None:
            made.append(opened)
        return opened

    monkeypatch.setattr(glb, 'firestore', types.SimpleNamespace(Client=client))
    node = glb.IGlobal()
    node.beginGlobal()
    return node


_CONFIG = {'authType': 'service_account', 'serviceAccountKey': _KEY, 'database': '(default)'}


def test_a_refused_key_at_start_is_one_sentence_with_the_sdk_error_as_cause(node_module, monkeypatch):
    glb, _inst, logs = node_module
    failure = Unauthenticated(_SECRET)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == (
        "Firestore: Google refused the service account key: check the node's Service Account Key JSON"
    )
    assert raised.value.__cause__ is failure
    assert any(_SECRET in line for line in logs['debug'])
    assert not any(_SECRET in line for line in logs['warning'])


def test_a_database_that_does_not_exist_fails_the_start(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=NotFound(_SECRET))
    assert str(raised.value) == f'Firestore: {_NOT_FOUND}'


def test_a_refused_sign_in_fails_the_start_naming_key_and_clock(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    failure = ServiceUnavailable('Getting metadata from plugin failed with error: invalid_grant: Invalid JWT')
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == f'Firestore: {_SIGN_IN}'
    assert raised.value.__cause__ is failure


def test_a_refused_sign_in_beneath_a_retry_timeout_fails_the_start(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    failure = _retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.'))
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure)
    assert str(raised.value) == f'Firestore: {_SIGN_IN}'
    assert raised.value.__cause__ is failure


def test_a_refused_client_through_grpc_fails_the_start_without_naming_invalid_grant(node_module, monkeypatch):
    glb, _inst, _logs = node_module
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=ServiceUnavailable(_PLUGIN + 'invalid_client: Unauthorized'))
    assert str(raised.value) == f'Firestore: {_KEY_REFUSED}'
    assert 'invalid_grant' not in str(raised.value)


@pytest.mark.parametrize(
    'failure',
    [
        Unauthenticated(_SECRET),
        NotFound(_SECRET),
        DefaultCredentialsError(_SECRET),
        _retried(ServiceUnavailable(_PLUGIN + 'invalid_grant: Invalid JWT Signature.')),
    ],
    ids=['key refused', 'not found', 'no credentials', 'sign-in refused beneath a retry'],
)
def test_a_start_that_fails_closes_the_client_it_opened(node_module, monkeypatch, failure):
    # The engine calls no endGlobal for a start that fails, so beginGlobal closes the client itself
    glb, _inst, _logs = node_module
    made: list = []
    with pytest.raises(RuntimeError):
        _start(monkeypatch, glb, _CONFIG, failure=failure, made=made)
    assert len(made) == 1 and made[0].closed


def test_a_close_that_fails_still_raises_the_start_sentence(node_module, monkeypatch):
    glb, _inst, logs = node_module
    failure = Unauthenticated(_SECRET)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, _CONFIG, failure=failure, client_class=_CloseFails)
    assert str(raised.value) == f'Firestore: {_KEY_REFUSED}'
    assert raised.value.__cause__ is failure
    assert any('closing the client failed' in line for line in logs['debug'])


def test_a_listing_refused_by_iam_only_warns_and_the_node_starts(node_module, monkeypatch):
    glb, _inst, logs = node_module
    made: list = []
    node = _start(monkeypatch, glb, _CONFIG, failure=PermissionDenied(_SECRET), made=made)
    assert node.client is not None and not made[0].closed
    assert logs['warning'] == [
        'Firestore: listing collections at start failed (permission denied); continuing, the document tools may still work'
    ]


def test_credentials_that_cannot_be_built_fail_the_start_in_one_sentence(node_module, monkeypatch):
    glb, _inst, logs = node_module
    failure = _chained(gcp_auth.GCPAuthError(f'Failed to acquire ADC: {_SECRET}'), DefaultCredentialsError(_SECRET))

    def refuse(cfg, scopes):
        raise failure

    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, glb, {'authType': 'adc', 'database': '(default)'}, credentials=refuse)
    assert str(raised.value) == 'Firestore: no Google credentials: choose a service account key on the node'
    assert raised.value.__cause__ is failure
    assert any(_SECRET in line for line in logs['debug'])


def test_a_failed_tool_call_returns_the_sentence_not_the_sdk_text(node_module):
    _glb, inst, logs = node_module

    class _Failing:
        def collection(self, name):
            raise NotFound(_SECRET)

    node = inst.IInstance()
    node.IGlobal = types.SimpleNamespace(client=_Failing(), auth_type='service_account')
    written = node.set_document({'collection': 'orders', 'document_id': 'a', 'data': {'x': 1}})
    assert written == f'Failed to set document: Firestore: {_NOT_FOUND}'
    read = node.get_document({'collection': 'orders', 'document_id': 'a'})
    assert read == {'error': f'Failed to get document: Firestore: {_NOT_FOUND}'}
    assert any(_SECRET in line for line in logs['debug'])
