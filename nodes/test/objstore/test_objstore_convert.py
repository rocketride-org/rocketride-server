# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A saved objstore or aws pipe converts onto an S3 connection: its keys go, its store or region is named, its buckets listed.

Both services now reach their store through the egress proxy on an ``s3``
connection, which holds the endpoint, the region and the access key. A pipe's
``parameters`` group (``url``, ``accessKey``, ``secretKey``, ``region``) is
dropped, and the conversion names the store (objstore's ``url``) or the region
(aws's ``region``) it held (``legacy.warn``), so the person who picks the
node's connection picks one for that store. The buckets the pipe read, the
first segments of its include paths, fill the node's new ``buckets`` field,
its credential scope (``legacy.scopeFromPaths``), with a warning naming them;
an include path outside a listed bucket, or one whose bucket is a pattern, is
refused. These run the real converter over the nodes' real schemas and
definitions (the engine's, read from this tree's services files).
"""

import json
from pathlib import Path

import pytest
import rocketlib

from ai.egress.keyring import AccountRef
from ai.modules.task.task_convert import convert_pipeline
from ai.modules.task.task_convert import state_key_rule
from ai.modules.task.task_credentials import fill_state_key

#: The two services, both on the one library.
_SERVICES = ('objstore', 'aws')


@pytest.fixture(autouse=True)
def _registered():
    """The engine serves this tree's definitions of the nodes."""
    for logical_type in _SERVICES:
        definition = rocketlib.getServiceDefinition(logical_type)
        assert definition is not None, f'{logical_type} is not registered with the engine'
        assert {k: v for k, v in definition.get('credentials').items() if k not in ('label', 'description')} == {
            'type': 's3',
            'properties': [
                's3.endpoint',
                's3.region',
                's3.accessKeyId',
                's3.secretAccessKey',
                's3.sessionToken',
                's3.caCertificate',
                's3.verifyCertificate',
                's3.scopes',
            ],
            'scopes': [{'field': 'buckets'}],
        }, 'the engine reads another tree'


def _convert(provider, config):
    """Convert one component through the engine's schema: ``(result, its config as it stands)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'source_1', 'provider': provider, 'name': 'Store', 'config': config}],
    }
    result = convert_pipeline(pipe)
    return result, result.pipeline['components'][0]['config']


def _messages(entries):
    return [entry['message'] for entry in entries]


def _saved(provider, parameters, include):
    """A pipe as the old editor saved one: the source markers, the parameters group, the include paths."""
    return {'type': provider, 'mode': 'Source', 'parameters': parameters, 'include': include}


# -----------------------------------------------------------------------------
# objstore: the store's URL is named, the keys go
# -----------------------------------------------------------------------------


def test_an_objstore_pipe_names_its_store_and_lists_its_buckets():
    config = _saved(
        'objstore',
        {'url': 'http://127.0.0.1:9000', 'accessKey': 'minio-id', 'secretKey': 'minio-secret'},
        ['photos/2024/*', 'docs/*', 'photos/2025/*'],
    )
    result, kept = _convert('objstore', config)

    assert not result.errors, result.errors
    messages = _messages(result.warnings)
    assert any('used the S3-compatible store http://127.0.0.1:9000:' in message for message in messages)
    assert any('reads the buckets docs, photos,' in message for message in messages)
    # The keys and the URL are gone, the buckets derived, sorted, without repeats
    assert 'parameters' not in kept
    assert 'minio-secret' not in str(kept) and 'minio-id' not in str(kept)
    assert kept['buckets'] == ['docs', 'photos']
    assert kept['include'] == ['photos/2024/*', 'docs/*', 'photos/2025/*']


def test_the_store_is_named_without_its_userinfo():
    # The warning is shown and may be logged: a URL's userinfo never is
    config = _saved(
        'objstore', {'url': 'https://user:pa55@minio.lan:9000', 'accessKey': 'k', 'secretKey': 's'}, ['b/*']
    )
    result, _ = _convert('objstore', config)

    assert not result.errors, result.errors
    messages = ' '.join(_messages(result.warnings))
    assert 'https://minio.lan:9000' in messages
    assert 'pa55' not in messages and 'user:' not in messages


def test_a_url_written_at_the_root_is_named_too():
    result, kept = _convert(
        'objstore', {'url': 'http://minio.lan:9000', 'accessKey': 'k', 'secretKey': 's', 'include': ['b/*']}
    )

    assert not result.errors, result.errors
    assert any('used the S3-compatible store http://minio.lan:9000:' in m for m in _messages(result.warnings))
    assert 'url' not in kept and kept['buckets'] == ['b']


# -----------------------------------------------------------------------------
# Nothing a pipe relied on is dropped without a word (R344 O3, O4, O6)
# -----------------------------------------------------------------------------


def test_an_objstore_pipe_names_its_region_for_the_connection():
    # A store that checks the region (Wasabi, Ceph zones, R2's auto) refuses a signature made for another
    config = _saved(
        'objstore',
        {'url': 'https://s3.eu-central-2.wasabisys.com', 'region': 'eu-central-2', 'accessKey': 'k', 'secretKey': 's'},
        ['b/*'],
    )
    result, kept = _convert('objstore', config)

    assert not result.errors, result.errors
    assert any(
        'used the region eu-central-2: set the region of its S3 connection to eu-central-2' in m
        for m in _messages(result.warnings)
    )
    assert 'parameters' not in kept


@pytest.mark.parametrize('provider', _SERVICES)
@pytest.mark.parametrize('use_ssl, scheme', [(False, 'http://'), (True, 'https://')])
def test_a_pipe_names_its_use_ssl_and_the_scheme_it_chose(provider, use_ssl, scheme):
    parameters = {'url': 'minio.lan:9000', 'useSSL': use_ssl, 'accessKey': 'k', 'secretKey': 's'}
    if provider == 'aws':
        parameters['region'] = 'us-east-1'
    result, kept = _convert(provider, _saved(provider, parameters, ['b/*']))

    assert not result.errors, result.errors
    (message,) = [m for m in _messages(result.warnings) if 'useSSL' in m]
    assert f'this pipe set useSSL to {use_ssl}, which chose the scheme only of a url written without one' in message
    assert f'{scheme} for {use_ssl}' in message and 'a url that named its scheme kept it' in message
    assert 'parameters' not in kept


@pytest.mark.parametrize('provider, at', [('objstore', 'parameters'), ('objstore', 'root'), ('aws', 'parameters')])
def test_a_pipe_is_told_its_store_certificate_is_checked_now_and_how_to_trust_its_own(provider, at):
    # R344 O7: the old node never checked TLS, so a private-CA or self-signed store worked; the proxy checks it
    url = 'https://minio.lan:9000'
    parameters = {'url': url, 'accessKey': 'k', 'secretKey': 's'}
    if provider == 'aws':
        parameters['region'] = 'us-east-1'
    config = _saved(provider, parameters, ['b/*']) if at == 'parameters' else {**parameters, 'include': ['b/*']}
    result, _ = _convert(provider, config)

    assert not result.errors, result.errors
    (message,) = [m for m in _messages(result.warnings) if 'TLS certificate' in m]
    assert message.startswith(f'this pipe reached {url} without checking its TLS certificate')
    # The two fields, by the titles the connection's form shows
    assert 'CA certificate (optional)' in message and "Verify the store's certificate" in message


def test_an_aws_pipe_with_no_custom_url_is_not_told_of_certificates():
    # The region's own endpoints carry public certificates the proxy checks as the old node never did
    config = _saved('aws', {'region': 'us-east-1', 'accessKey': 'k', 'secretKey': 's'}, ['b/*'])
    result, _ = _convert('aws', config)

    assert not result.errors, result.errors
    assert not [m for m in _messages(result.warnings) if 'TLS certificate' in m]


def test_an_aws_pipe_names_a_custom_url_ahead_of_the_public_endpoint():
    # A VPC or FIPS endpoint the node used in place of the region's own
    url = 'https://bucket.vpce-0123-abcd.s3.us-east-1.vpce.amazonaws.com'
    config = _saved('aws', {'region': 'us-east-1', 'url': url, 'accessKey': 'k', 'secretKey': 's'}, ['b/*'])
    result, kept = _convert('aws', config)

    assert not result.errors, result.errors
    (message,) = [m for m in _messages(result.warnings) if 'this pipe sent its requests to' in m]
    assert (
        f"this pipe sent its requests to {url}, not the region's public S3 endpoint: choose an S3 connection "
        f'whose endpoint is {url}' in message
    )
    assert 'parameters' not in kept


def test_the_custom_url_warning_steers_to_an_interface_endpoint_the_connection_takes():
    # The warning never steers into a refusal: an S3 interface endpoint's bucket host is an S3 connection's
    # endpoint, so the warning names it as the endpoint to choose, with no "not taken yet" clause
    url = 'https://bucket.vpce-0123-abcd.s3.us-east-1.vpce.amazonaws.com'
    config = _saved('aws', {'region': 'us-east-1', 'url': url, 'accessKey': 'k', 'secretKey': 's'}, ['b/*'])
    result, _ = _convert('aws', config)
    (message,) = [m for m in _messages(result.warnings) if 'this pipe sent its requests to' in m]
    assert f'choose an S3 connection whose endpoint is {url}' in message
    assert 'not taken' not in message


# -----------------------------------------------------------------------------
# aws: the region is named
# -----------------------------------------------------------------------------


@pytest.mark.parametrize('region', ['us-east-1', 'eu-west-2', 'cn-north-1'])
def test_an_aws_pipe_names_its_region(region):
    config = _saved('aws', {'accessKey': 'AKIA-ID', 'secretKey': 'aws-secret', 'region': region}, ['logs/*'])
    result, kept = _convert('aws', config)

    assert not result.errors, result.errors
    # The endpoint named for the region's partition: a China region's is under .amazonaws.com.cn (R333)
    (message,) = [m for m in _messages(result.warnings) if f'used the region {region}:' in m]
    assert (
        f'choose an S3 connection whose region is {region} and whose endpoint is the S3 endpoint of {region}' in message
    )
    assert f's3.{region}.amazonaws.com, or s3.{region}.amazonaws.com.cn in a China region' in message
    assert 'https://s3.' not in message
    assert 'parameters' not in kept and 'aws-secret' not in str(kept)
    assert kept['buckets'] == ['logs']


# -----------------------------------------------------------------------------
# The buckets: listed ones are the person's, a pattern is never one
# -----------------------------------------------------------------------------


@pytest.mark.parametrize('provider', _SERVICES)
def test_a_listed_bucket_list_is_kept(provider):
    config = {'buckets': ['photos', 'docs'], 'include': ['photos/*', 'docs/a/*']}
    result, kept = _convert(provider, config)

    assert not result.errors, result.errors
    assert kept == config and not result.touched


@pytest.mark.parametrize('provider', _SERVICES)
def test_an_include_path_outside_the_listed_buckets_is_refused(provider):
    config = {'buckets': ['photos'], 'include': ['photos/*', 'private/*']}
    result, kept = _convert(provider, config)

    assert len(result.errors) == 1
    assert 'private' in result.errors[0]['message'] and 'does not list' in result.errors[0]['message']
    assert kept == config and not result.touched


@pytest.mark.parametrize('path', ['*', '*/folder/*', 'logs-*/x', '${ROCKETRIDE_BUCKET}/*'])
def test_a_pattern_bucket_is_refused(path):
    # A pattern names no single bucket, so no connection could grant it
    config = _saved('objstore', {'url': 'http://minio.lan:9000', 'accessKey': 'k', 'secretKey': 's'}, [path])
    result, kept = _convert('objstore', config)

    assert result.errors, path
    assert any('names no single one of its buckets' in m for m in _messages(result.errors))
    assert kept == config


def test_a_pipe_with_no_include_paths_derives_no_buckets():
    result, kept = _convert('objstore', {'parameters': {'url': 'http://m:9000', 'accessKey': 'k', 'secretKey': 's'}})

    assert not result.errors, result.errors
    assert 'buckets' not in kept
    assert not any('reads the buckets' in m for m in _messages(result.warnings))


# -----------------------------------------------------------------------------
# O14: a converted node keeps its old endpoint key, byte for byte
# -----------------------------------------------------------------------------

#: The shared cases (testdata/contracts/state_key_cases.json): the engine's nodetest reads the same table.
_STATE_CASES = [
    case
    for case in json.loads(
        (Path(__file__).resolve().parents[3] / 'testdata' / 'contracts' / 'state_key_cases.json').read_text(
            encoding='utf-8'
        )
    )['cases']
    if case['service'] in _SERVICES
]


def _connection(provider, origin, **fields):
    """A keyring row as the server holds it: its origin and its plain fields."""
    return AccountRef(
        row_id='row-1', scope='user', provider=provider, name='Store', origin=origin, fields=fields, scopes=()
    )


def _pin_of(case):
    """What the conversion of the case's old pipe pins."""
    result, kept = _convert(case['service'], _saved(case['service'], case['parameters'], ['photos/*']))
    assert not result.errors, result.errors
    return kept.get('stateKey')


@pytest.mark.parametrize('case', _STATE_CASES, ids=[case['name'] for case in _STATE_CASES])
def test_a_converted_node_keeps_the_old_key_while_its_connection_is_for_the_old_store(case):
    pin = _pin_of(case)
    connection = case['connection']

    key = fill_state_key(
        pin,
        _connection('s3', connection['origin'], accessKeyId=connection['accessKeyId']),
        state_key_rule(case['service']),
    )

    assert key == case['stateKey']
    if case['stateKey'] is not None and not case.get('oldDiffers'):
        # The old node's own key (base.cpp:173-181 @ ae8ec0dd78: _ts(url, "/", accessKey))
        assert key == f'{case["old"]["url"]}/{case["old"]["accessKey"]}'


def test_the_pin_names_no_key_value_and_no_secret_of_the_pipe():
    # The pipe's access key is a secret (an engine-encrypted value or an env reference): the pin
    # holds the url and a placeholder for the connection's plain accessKeyId, never the pipe's value
    pin = _pin_of(_STATE_CASES[0])

    assert pin == {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}


def test_a_pipe_saved_current_gets_no_pin_and_a_converted_one_keeps_its_pin_through_another_conversion():
    current = {'buckets': ['photos'], 'include': ['photos/*']}
    result, kept = _convert('objstore', current)
    assert 'stateKey' not in kept and not result.touched

    first, pinned = _convert(
        'objstore',
        _saved('objstore', {'url': 'http://127.0.0.1:9000', 'accessKey': 'a', 'secretKey': 's'}, ['photos/*']),
    )
    assert not first.errors and pinned['stateKey']['key'] == 'http://127.0.0.1:9000/{=accessKeyId}'

    # Saved as converted, the config is current: it converts to itself, its pin as it was
    again, kept_again = _convert('objstore', pinned)
    assert not again.errors and not again.touched
    assert kept_again == pinned


def test_a_type_that_marked_the_access_key_id_secret_gets_no_key(monkeypatch):
    from ai.modules.task import task_credentials

    types = dict(task_credentials.load_credential_types())
    s3 = dict(types['s3'])
    s3['properties'] = [
        {**prop, 'secret': True} if prop.get('path') == 'accessKeyId' or prop.get('name') == 'accessKeyId' else prop
        for prop in s3.get('properties') or []
    ]
    types['s3'] = s3
    monkeypatch.setattr(task_credentials, 'load_credential_types', lambda: types)
    case = _STATE_CASES[0]

    key = fill_state_key(
        _pin_of(case),
        _connection('s3', case['connection']['origin'], accessKeyId='AKIAIOSFODNN7EXAMPLE'),
        state_key_rule(case['service']),
    )

    assert key is None


def test_a_pin_names_only_a_declared_plain_field():
    case = _STATE_CASES[0]
    connection = _connection('s3', case['connection']['origin'], accessKeyId='AKIAIOSFODNN7EXAMPLE')
    rule = state_key_rule(case['service'])

    # A field the type does not declare, or one it declares secret, fills nothing: no key at all
    assert fill_state_key({'key': '/{=notAField}', 'store': ['.amazonaws.com']}, connection, rule) is None
    assert fill_state_key({'key': '/{=secretAccessKey}', 'store': ['.amazonaws.com']}, connection, rule) is None
    # And a malformed pin is no key
    for pin in (None, 'x', {'key': '', 'store': []}):
        assert fill_state_key(pin, connection, rule) is None
    # A pin with no store takes the store the rule makes (the run-start form of a url set
    # from a variable): it gives exactly the key the conversion's own pin gives, never more
    converted = fill_state_key(
        {'key': '/{=accessKeyId}', 'store': ['.amazonaws.com', '.amazonaws.com.cn']}, connection, rule
    )
    assert converted == '/AKIAIOSFODNN7EXAMPLE'
    assert fill_state_key({'key': '/{=accessKeyId}'}, connection, rule) == converted
