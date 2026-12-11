# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Atlas node refuses a connection string that would sign in with the engine's own identity or files.

pymongo signs in as the string says. With ``authMechanism=MONGODB-OIDC`` and
``authMechanismProperties=ENVIRONMENT:azure`` (or gcp, or k8s) it fetches the
engine's own cloud token and sends it to the server the string names; with
``ENVIRONMENT:test`` it reads a token file on the engine's disk. MONGODB-AWS
without a key in the string takes the engine's AWS role, GSSAPI its Kerberos
tickets, MONGODB-X509 its client certificate. Each is refused at the save
(``IValidator.validateConfig``) and at the start (``IGlobal.beginGlobal``,
before the MongoClient is built), in a sentence that names the option and
nothing of the string. The shipped SRV form, and SCRAM, still pass both.

Every spelling pymongo reads, and some it does not, is judged: an option's
name in any case or percent-encoded, a value in any case or percent-encoded,
an option repeated with only its second value refused, options split at ``;``.
The check reads the string's text alone: with every name lookup stood in to
fail (the socket's, dnspython's, pymongo's SRV resolver), a ``mongodb+srv://``
string is judged at the save and the start all the same.

The node's own validator and IGlobal run; the start stands in only the
driver module's MongoClient, so no pymongo and no server are needed.
"""

import socket
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import nodes.store_atlas.IValidator as atlas_validator
from nodes.store_atlas.IGlobal import IGlobal

USER = 'atlas-user'
PASSWORD = 'pw-REAL-secret'
CLUSTER = 'cluster0.abc12.mongodb.net'

#: The string the node's description ships as its example, filled in.
SHIPPED = f'mongodb+srv://{USER}:{PASSWORD}@{CLUSTER}/?retryWrites=true'

#: What no refusal may carry: the sign-in, the host and every value the refused strings hold.
HIDDEN = (USER, PASSWORD, CLUSTER, 'azure', 'gcp', 'k8s', 'secret-audience', '/var/run/secrets', 'retryWrites')

#: The opening of each refusal: the option it names.
MECHANISM = "the connection string's authMechanism signs in with the engine's own identity or files"
AWS = "the connection string's authMechanism signs in to AWS without a key and secret in the string"
ENVIRONMENT = "the connection string's authMechanismProperties names ENVIRONMENT"
TOKEN_FILE = "the connection string's authMechanismProperties names a token file"


def _signed_in(query):
    """The SRV form with a user name and password and ``query`` after the shipped option."""
    return f'mongodb+srv://{USER}:{PASSWORD}@{CLUSTER}/?retryWrites=true&{query}'


def _no_sign_in(query):
    """The SRV form with no user information and ``query`` as its options."""
    return f'mongodb+srv://{CLUSTER}/?{query}'


#: The OpenID Connect sign-in that takes the engine's cloud identity, for each environment pymongo fetches it in.
OIDC = 'authMechanism=MONGODB-OIDC&authMechanismProperties=ENVIRONMENT:{}'

REFUSED = [
    pytest.param(_no_sign_in(OIDC.format('azure,TOKEN_RESOURCE:secret-audience')), MECHANISM, id='oidc-azure'),
    pytest.param(_no_sign_in(OIDC.format('gcp,TOKEN_RESOURCE:secret-audience')), MECHANISM, id='oidc-gcp'),
    pytest.param(_no_sign_in(OIDC.format('k8s')), MECHANISM, id='oidc-k8s'),
    pytest.param(_signed_in('authMechanism=MONGODB-OIDC'), MECHANISM, id='oidc-with-a-user'),
    pytest.param(_signed_in('authMechanism=GSSAPI'), MECHANISM, id='gssapi'),
    pytest.param(_no_sign_in('authMechanism=MONGODB-X509'), MECHANISM, id='x509'),
    # A name pymongo does not know is refused with the others: the list says what may sign in
    pytest.param(_signed_in('authMechanism=NTLM'), MECHANISM, id='unknown-name'),
    # pymongo matches an option's name whatever its case, and splits at ';' as well as '&'
    pytest.param(_signed_in('authmechanism=gssapi'), MECHANISM, id='lower-case'),
    pytest.param(_signed_in('AuthMechanism=GSSAPI'), MECHANISM, id='name-mixed-case'),
    pytest.param(_no_sign_in('AUTHMECHANISM=MONGODB-X509'), MECHANISM, id='name-upper-case'),
    pytest.param(_no_sign_in('authMechanism=MongoDB-OIDC'), MECHANISM, id='value-mixed-case'),
    pytest.param(_signed_in('authMechanism=GssApi'), MECHANISM, id='value-mixed-case-gssapi'),
    pytest.param(SHIPPED + ';authMechanism=GSSAPI', MECHANISM, id='semicolons'),
    pytest.param(_no_sign_in('authMechanism=MONGODB%2DOIDC'), MECHANISM, id='value-percent-encoded'),
    pytest.param(_signed_in('authMechanism=GSSAP%49'), MECHANISM, id='value-percent-encoded-gssapi'),
    # pymongo reads an option's name as written; the gate decodes it as well, so an encoded name is judged too
    pytest.param(_signed_in('auth%4Dechanism=GSSAPI'), MECHANISM, id='name-percent-encoded'),
    pytest.param(_signed_in('auth%4dechanism=GSSAPI'), MECHANISM, id='name-percent-lower-hex'),
    # pymongo keeps the last of a repeated option; the gate judges every one, wherever it stands
    pytest.param(_signed_in('authMechanism=MONGODB-OIDC&authMechanism=SCRAM-SHA-256'), MECHANISM, id='repeated'),
    pytest.param(_signed_in('authMechanism=SCRAM-SHA-256&authMechanism=GSSAPI'), MECHANISM, id='repeated-second'),
    pytest.param(_no_sign_in('authMechanism=MONGODB-AWS'), AWS, id='aws-without-a-key'),
    pytest.param(f'mongodb+srv://{USER}@{CLUSTER}/?authMechanism=MONGODB-AWS', AWS, id='aws-without-a-secret'),
    pytest.param(_no_sign_in('authMechanism=mongodb-aws'), AWS, id='aws-mixed-case'),
    pytest.param(_signed_in('authMechanismProperties=ENVIRONMENT:k8s'), ENVIRONMENT, id='environment-alone'),
    pytest.param(
        _signed_in('authMechanism=SCRAM-SHA-256&authMechanismProperties=ENVIRONMENT%3Aazure'),
        ENVIRONMENT,
        id='environment-percent-encoded',
    ),
    pytest.param(_signed_in('AUTHMECHANISMPROPERTIES=environment:azure'), ENVIRONMENT, id='environment-mixed-case'),
    pytest.param(_signed_in('authMechanism%50roperties=Environment:gcp'), ENVIRONMENT, id='properties-name-encoded'),
    pytest.param(_signed_in('authMechanismProperties=ENVIRONMEN%54:k8s'), ENVIRONMENT, id='environment-key-encoded'),
    pytest.param(
        _signed_in('authMechanismProperties=SERVICE_NAME:mongodb,ENVIRONMENT:azure'),
        ENVIRONMENT,
        id='environment-second-property',
    ),
    pytest.param(
        _signed_in('authMechanismProperties=OIDC_TOKEN_FILE:/var/run/secrets/token'),
        TOKEN_FILE,
        id='token-file',
    ),
    # A TLS option pymongo reads from the engine's disk: a client certificate (the X509 sign-in by another
    # name), a CA or a revocation list
    pytest.param(
        _signed_in('tls=true&tlsCertificateKeyFile=/var/run/secrets/client.pem'),
        "the connection string's tlsCertificateKeyFile reads a file on the engine's disk",
        id='tls-client-certificate',
    ),
    pytest.param(
        _signed_in('TLSCERTIFICATEKEYFILE=/var/run/secrets/client.pem'),
        "the connection string's tlsCertificateKeyFile reads a file on the engine's disk",
        id='tls-client-certificate-upper-case',
    ),
    pytest.param(
        _signed_in('tlsCAFile=/var/run/secrets/ca.pem'),
        "the connection string's tlsCAFile reads a file on the engine's disk",
        id='tls-ca-file',
    ),
    pytest.param(
        _signed_in('tls%43RLFile=/var/run/secrets/crl.pem'),
        "the connection string's tlsCRLFile reads a file on the engine's disk",
        id='tls-crl-file-name-encoded',
    ),
    # A TLS option that turns the check of the cluster's certificate or name off, in any spelling of true, or TLS
    # turned off whole: anyone on the path could pose as the cluster and take the password
    pytest.param(
        _signed_in('tlsInsecure=true'),
        "the connection string's tlsInsecure turns off the check of the cluster's certificate",
        id='tls-insecure',
    ),
    pytest.param(
        _signed_in('TLSINSECURE=True'),
        "the connection string's tlsInsecure turns off the check of the cluster's certificate",
        id='tls-insecure-upper-case',
    ),
    pytest.param(
        _signed_in('tls%49nsecure=1'),
        "the connection string's tlsInsecure turns off the check of the cluster's certificate",
        id='tls-insecure-name-encoded',
    ),
    pytest.param(
        _signed_in('tlsAllowInvalidCertificates=true'),
        "the connection string's tlsAllowInvalidCertificates turns off the check of the cluster's certificate",
        id='tls-allow-invalid-certificates',
    ),
    pytest.param(
        _signed_in('tlsallowinvalidhostnames=yes'),
        "the connection string's tlsAllowInvalidHostnames turns off the check of the cluster's certificate",
        id='tls-allow-invalid-hostnames',
    ),
    pytest.param(
        _signed_in('tlsInsecure=false&tlsInsecure=true'),
        "the connection string's tlsInsecure turns off the check of the cluster's certificate",
        id='tls-insecure-repeated',
    ),
    pytest.param(
        _signed_in('tls=false'),
        "the connection string's tls option is false, so its password would cross the network unencrypted",
        id='tls-off',
    ),
    pytest.param(
        _signed_in('ssl=FALSE'),
        "the connection string's tls option is false, so its password would cross the network unencrypted",
        id='ssl-off',
    ),
    # A second '?' in the option part: a parser that splits elsewhere could read an option out of this check's view
    pytest.param(
        _signed_in('appName=x?authMechanism=GSSAPI'),
        "the connection string's options hold a second '?'",
        id='second-question-mark',
    ),
]

#: Strings that sign in with what they hold; each has the SRV shape the save checks.
SIGNED_IN = [
    pytest.param(SHIPPED, id='shipped'),
    pytest.param(_signed_in('authMechanism=SCRAM-SHA-256&authSource=admin'), id='scram-sha-256'),
    pytest.param(_signed_in('authMechanism=SCRAM-SHA-1'), id='scram-sha-1'),
    pytest.param(_signed_in('authMechanism=MONGODB-AWS&authMechanismProperties=AWS_SESSION_TOKEN:t'), id='aws-key'),
    # The checks kept on, said out loud: false keeps them, and tls=true is TLS as the SRV form has it. One option
    # per string: pymongo refuses tlsInsecure beside tlsAllowInvalidHostnames (InvalidURI), even both false
    pytest.param(_signed_in('tlsInsecure=false'), id='tls-insecure-false'),
    pytest.param(_signed_in('tlsAllowInvalidHostnames=false'), id='tls-allow-invalid-hostnames-false'),
    pytest.param(_signed_in('tls=true'), id='tls-on'),
]

#: A string that signs in with nothing. The save names it for its shape (the Atlas form carries a user
#: name and password), so only the start is checked with it.
NO_SIGN_IN = f'mongodb+srv://{CLUSTER}/?retryWrites=true'


def _assert_names_nothing_of(message, uri):
    """The refusal carries neither the string nor any piece of it."""
    assert uri not in message
    for word in HIDDEN:
        assert word not in message, word


# =============================================================================
# The save
# =============================================================================


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(atlas_validator, 'warning', captured.append)
    return captured


def _validator(uri):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = atlas_validator.IValidator()
    instance.glb = SimpleNamespace(logicalType='mongodb+srv', connConfig={'host': uri}, id='atlas_1', name='atlas_1')
    return instance


@pytest.mark.parametrize('uri, words', REFUSED)
def test_a_sign_in_as_the_engine_is_refused_at_the_save_by_its_option(warnings, uri, words):
    """The save refuses each string by its option, before its shape is checked."""
    _validator(uri).validateConfig()

    assert len(warnings) == 1
    assert warnings[0].startswith('MongoDB Atlas: ' + words)
    _assert_names_nothing_of(warnings[0], uri)


def test_a_tls_ca_file_is_refused_naming_the_nodes_ca_certificate_setting_in_its_place(warnings):
    """The CA a string read from the engine's disk is given as PEM text in the node's own setting instead."""
    _validator(_signed_in('tlsCAFile=/var/run/secrets/ca.pem')).validateConfig()

    assert len(warnings) == 1
    assert warnings[0].endswith("give the CA's PEM certificate in the node's CA certificate setting instead")


@pytest.mark.parametrize('uri', SIGNED_IN)
def test_a_string_that_signs_in_with_what_it_holds_passes_the_save(warnings, uri):
    """The control: the shipped form and SCRAM are saved without a word."""
    _validator(uri).validateConfig()

    assert warnings == []


# =============================================================================
# The start
# =============================================================================


def _start(monkeypatch, uri):
    """
    Start the node's IGlobal on ``uri`` with the driver's MongoClient stood in.

    Returns:
        ``(glb, MongoClient)``: the IGlobal and the stand-in client class.
    """
    mongo_client = MagicMock(name='MongoClient')
    driver = types.ModuleType('nodes.store_atlas.atlas')
    driver.MongoClient = mongo_client
    monkeypatch.setitem(sys.modules, 'nodes.store_atlas.atlas', driver)
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType='mongodb+srv', connConfig={'host': uri})
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb, mongo_client


@pytest.mark.parametrize('uri, words', REFUSED)
def test_a_sign_in_as_the_engine_is_refused_at_the_start_before_any_client(monkeypatch, uri, words):
    """The start refuses each string by its option before any MongoClient is built."""
    glb, mongo_client = _start(monkeypatch, uri)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    assert str(refused.value).startswith('MongoDB Atlas: ' + words)
    _assert_names_nothing_of(str(refused.value), uri)
    mongo_client.assert_not_called()
    assert glb.client is None


@pytest.mark.parametrize('uri', [*SIGNED_IN, pytest.param(NO_SIGN_IN, id='no-sign-in')])
def test_a_string_that_signs_in_with_what_it_holds_builds_the_client_from_it(monkeypatch, uri):
    """The control: the client is built from the string, as before."""
    glb, mongo_client = _start(monkeypatch, uri)

    glb.beginGlobal()

    mongo_client.assert_called_once_with(uri)
    assert glb.client is mongo_client.return_value


# =============================================================================
# No name is looked up
# =============================================================================


def _no_lookup(*_args, **_kwargs):
    """Stands in for every way to look a name up: reaching it fails the test."""
    raise AssertionError('a name was looked up')


@pytest.fixture
def no_dns(monkeypatch):
    """The socket's lookups, dnspython's resolver and pymongo's SRV resolver, each failing the test when reached."""
    for name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'create_connection'):
        monkeypatch.setattr(socket, name, _no_lookup)
    try:
        import dns.resolver
    except ImportError:
        pass
    else:
        monkeypatch.setattr(dns.resolver, 'resolve', _no_lookup)
        monkeypatch.setattr(dns.resolver, 'query', _no_lookup, raising=False)
        monkeypatch.setattr(dns.resolver.Resolver, 'resolve', _no_lookup)
    try:
        from pymongo.synchronous import srv_resolver
    except ImportError:
        pass
    else:
        monkeypatch.setattr(srv_resolver, '_resolve', _no_lookup)
        monkeypatch.setattr(srv_resolver._SrvResolver, '__init__', _no_lookup)


#: SRV strings the check reads with every lookup stood in: refused ones, and the shipped form.
SRV_CASES = [
    pytest.param(_no_sign_in(OIDC.format('azure,TOKEN_RESOURCE:secret-audience')), MECHANISM, id='oidc-azure'),
    pytest.param(_signed_in('authMechanism=SCRAM-SHA-256&authMechanism=GSSAPI'), MECHANISM, id='repeated-second'),
    pytest.param(_signed_in('authMechanismProperties=ENVIRONMENT:k8s'), ENVIRONMENT, id='environment'),
    pytest.param(SHIPPED, None, id='shipped'),
]


@pytest.mark.parametrize('uri, words', SRV_CASES)
def test_the_check_looks_no_name_up_at_the_save_or_the_start(monkeypatch, no_dns, warnings, uri, words):
    """
    A mongodb+srv:// string is judged from its text alone: no SRV or TXT lookup, no address lookup.

    pymongo's own parse_uri would look up the cluster's SRV and TXT records
    (the control below); the check splits the options itself.
    """
    _validator(uri).validateConfig()
    glb, mongo_client = _start(monkeypatch, uri)
    if words is None:
        glb.beginGlobal()
        assert warnings == []
        mongo_client.assert_called_once_with(uri)
    else:
        with pytest.raises(ValueError) as refused:
            glb.beginGlobal()
        assert len(warnings) == 1 and warnings[0].startswith('MongoDB Atlas: ' + words)
        assert str(refused.value).startswith('MongoDB Atlas: ' + words)
        mongo_client.assert_not_called()


def test_the_stand_ins_catch_pymongos_own_srv_lookup(no_dns):
    """The control: pymongo's parse_uri, which the check does not use, reaches a stand-in for the SRV string."""
    pytest.importorskip('pymongo')
    from pymongo.uri_parser import parse_uri

    with pytest.raises(AssertionError, match='a name was looked up'):
        parse_uri(SHIPPED)
