# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Credential resolution in IGlobal.

The GitHub connection's token, per-repository GitHub App installations and the
token cache per installation. Only HTTP is faked.
"""

import base64
import types
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest
import requests

from ._fake_github import FakeGitHub, app_config, claims, connection_server, dispatch, install, real_node
from ._stubs import GITHUB_COM, conn_config, connection, flat_config, scoped_stubs, to_conn_config, to_connection

SENTINEL = 'ghp_sentinel_never_echo_2592pr3'


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    install(monkeypatch, fake)
    return fake


def _begin_error(cfg) -> str:
    """The message the node's readers raise for ``cfg``: a call's options, then the connection's fields."""
    with scoped_stubs(cfg):
        from tool_github import node_config

        with pytest.raises(ValueError) as error:
            node_config.read_options(flat_config(to_conn_config(cfg)))
            node_config.read_connection(to_connection(cfg))
        return str(error.value)


# ---------------------------------------------------------------------------
# The connection's personal access token
# ---------------------------------------------------------------------------


def test_a_token_with_a_trailing_line_break_is_trimmed(github):
    with real_node({'pat': f'{SENTINEL}\n'}) as inst:
        assert inst.IGlobal.get_token('a/b') == SENTINEL


@pytest.mark.parametrize('token', ['${ROCKETRIDE_ACME_TOKEN}', 'pre-${ROCKETRIDE_TOKEN}', '${ROCKETRIDE_A', '${}'])
def test_a_token_holding_dollar_brace_is_a_token_as_written(token):
    # Nothing fills a ${...} and nothing refuses one: GitHub's own reply is what the author sees
    with scoped_stubs():
        from tool_github import node_config

        from tool_github import github_client

        assert node_config.read_connection(connection(pat=token)) == {
            'api': github_client.Api.of(GITHUB_COM),
            'kind': 'pat',
            'token': token,
        }


# ---------------------------------------------------------------------------
# <REDACTED> in the connection: the mark left where a credential was taken out
# ---------------------------------------------------------------------------


def _start_on_connection(fields: dict):
    """Start a node whose GitHub connection holds ``fields`` (GitHub.com and the ``pat`` mode unless they say otherwise)."""
    from rocketlib.testing.credentials import StandInServer

    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = IGlobal()
        glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(openMode='open'))
        glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
        with patch.object(IGlobal, 'server', StandInServer({'github': connection(**fields)}), create=True):
            glb.beginGlobal()
        return glb


def _holds_redacted(what: str) -> str:
    """The refusal for a connection field holding the mark; the word is written without its brackets."""
    return (
        f"tool_github: the GitHub connection's {what} holds REDACTED in place of a credential; write the credential "
        'itself in the GitHub connection'
    )


def _uploaded(text: str) -> str:
    """A key file as the connection screen stores an upload: a data URL of its bytes."""
    return 'data:application/x-pem-file;base64,' + base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize('held', ['<REDACTED>', f'{SENTINEL}<REDACTED>'])
def test_redacted_in_the_connections_token_fails_at_start_before_any_request(github, held):
    with pytest.raises(ValueError) as error:
        _start_on_connection({'pat': held})
    assert str(error.value) == _holds_redacted('token')
    assert SENTINEL not in str(error.value)
    assert github.calls == []


@pytest.mark.parametrize('held', ['<REDACTED>', 'ghp_sentinel_<REDACTED>'])
@pytest.mark.parametrize(
    ('fields', 'what'),
    [
        ({'appId': None, 'privateKey': 'key'}, 'App ID'),
        ({'appId': '111', 'privateKey': None}, 'private key'),
        ({'appId': '111', 'privateKey': 'key', 'installationId': None}, 'installation ID'),
    ],
)
def test_redacted_in_a_connections_app_field_fails_at_start_naming_the_field(github, fields, what, held):
    # Without the check the App ID was sent to GitHub, and the key was only a file that does not load
    with pytest.raises(ValueError) as error:
        _start_on_connection(
            {'credentialMode': 'app', **{name: held if value is None else value for name, value in fields.items()}}
        )
    assert str(error.value) == _holds_redacted(what)
    assert github.calls == []


def test_redacted_inside_an_uploaded_key_file_fails_at_start_like_text(github):
    pem = _uploaded('-----BEGIN RSA PRIVATE KEY-----\n<REDACTED>\n-----END RSA PRIVATE KEY-----\n')
    with pytest.raises(ValueError) as error:
        _start_on_connection({'credentialMode': 'app', 'appId': '111', 'privateKey': pem})
    assert str(error.value) == _holds_redacted('private key')
    assert github.calls == []


@pytest.mark.parametrize('body', ['<REDACTED>', 'QUJD<REDACTED>'])
def test_redacted_in_place_of_an_uploads_bytes_is_named_not_read_as_a_bad_upload(github, body):
    with pytest.raises(ValueError) as error:
        _start_on_connection(
            {'credentialMode': 'app', 'appId': '1', 'privateKey': f'data:application/x-pem-file;base64,{body}'}
        )
    assert str(error.value) == _holds_redacted('private key')


def test_a_connection_changed_to_redacted_is_refused_at_the_next_start(github):
    # The engine starts a caller's node again once its connection was changed
    assert _start_on_connection({'pat': 'ghp_good'}).get_token('a/b') == 'ghp_good'
    with pytest.raises(ValueError, match='holds REDACTED'):
        _start_on_connection({'pat': '<REDACTED>'})
    assert _start_on_connection({'pat': 'ghp_good'}).get_token('a/b') == 'ghp_good'


@pytest.mark.parametrize('token', ['REDACTED', '<redacted>', 'ghp_REDACTED'])
def test_a_token_that_is_not_the_mark_itself_is_used_as_written(github, token):
    assert _start_on_connection({'pat': token}).get_token('a/b') == token


def test_concurrent_calls_share_one_token_per_installation(github, rsa_private_key_pem):
    import threading

    github.installations = {'acme/api': 11}
    github.mint_delay = 0.05
    tokens = []
    with real_node(app_config(rsa_private_key_pem)) as inst:
        threads = [threading.Thread(target=lambda: tokens.append(inst.IGlobal.get_token('acme/api'))) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert tokens == ['ghs_fake_11_1'] * 8
    # One token for the installation; racing lookups are allowed and harmless.
    assert len(github.requests_to('/app/installations/11/access_tokens')) == 1
    assert 1 <= len(github.requests_to('/repos/acme/api/installation')) <= 8


# ---------------------------------------------------------------------------
# GitHub App without installationId: the installation per repository
# ---------------------------------------------------------------------------


def test_app_without_installation_id_starts_without_a_request(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem)) as inst:
        assert inst.IGlobal._credential.installation_id == ''
    assert github.calls == []


def test_installation_is_found_per_repository_across_organizations_and_cached(github, rsa_private_key_pem):
    github.installations = {'acme/api': 11, 'beta/web': 22}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        glb = inst.IGlobal
        assert glb.get_token('acme/api') == 'ghs_fake_11_1'
        assert glb.get_token('beta/web') == 'ghs_fake_22_1'
        assert [(c.method, c.path) for c in github.calls] == [
            ('GET', '/repos/acme/api/installation'),
            ('POST', '/app/installations/11/access_tokens'),
            ('GET', '/repos/beta/web/installation'),
            ('POST', '/app/installations/22/access_tokens'),
        ]
        # The lookups are signed with the App JWT, never a token.
        for call in github.requests_to('/repos/'):
            assert claims(call.bearer, rsa_private_key_pem)['iss'] == '111'
        # Cache hits: same repository (any case), and the installation ID for it.
        assert glb.get_token('acme/api') == 'ghs_fake_11_1'
        assert glb.get_token('ACME/Api') == 'ghs_fake_11_1'
        assert glb.installation_id_for('beta/web') == '22'
        assert len(github.calls) == 4


def test_two_repositories_of_one_installation_share_its_token(github, rsa_private_key_pem):
    github.installations = {'acme/api': 11, 'acme/web': 11}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        assert inst.IGlobal.get_token('acme/api') == inst.IGlobal.get_token('acme/web') == 'ghs_fake_11_1'
    assert len(github.requests_to('/app/installations/11/')) == 1
    assert len(github.requests_to('/repos/')) == 2


def test_app_not_installed_names_the_repository_and_is_looked_up_again(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.github_client import CredentialError

        for _ in range(2):
            with pytest.raises(CredentialError, match='The GitHub App is not installed on gamma/tool') as error:
                inst.IGlobal.get_token('gamma/tool')
            assert 'eyJ' not in str(error.value)
        github.installations['gamma/tool'] = 33
        assert inst.IGlobal.get_token('gamma/tool') == 'ghs_fake_33_1'
    assert len(github.requests_to('/repos/gamma/tool/installation')) == 3


@pytest.mark.parametrize(
    ('failure', 'expected'),
    [
        (401, 'GitHub rejected the GitHub App credential (HTTP 401) while finding the installation for acme/api'),
        (500, 'GitHub answered HTTP 500 while finding the GitHub App installation for acme/api'),
        ('transport', 'Could not reach GitHub to find the GitHub App installation for acme/api'),
        ('body', 'GitHub returned an unexpected answer while finding the GitHub App installation for acme/api'),
    ],
)
def test_installation_lookup_failures_name_the_repository_never_the_jwt(
    monkeypatch, github, rsa_private_key_pem, failure, expected
):
    if failure == 'transport':
        install(monkeypatch, Mock(side_effect=requests.ConnectionError('dns down')))
    elif failure == 'body':
        github.routes[('GET', '/repos/acme/api/installation')] = None
        github.installations['acme/api'] = 'not-an-id'
    else:
        github.lookup_status = failure
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.github_client import CredentialError

        with pytest.raises(CredentialError) as error:
            inst.IGlobal.get_token('acme/api')
    assert str(error.value).startswith(expected)
    assert 'eyJ' not in str(error.value)
    assert 'refused' not in str(error.value)


@pytest.mark.parametrize('call', [{}, {'owner': 'acme'}])
def test_a_call_without_a_repository_needs_an_installation_id(github, rsa_private_key_pem, call):
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.credentials import NO_ORGANIZATION_INSTALLATION, NO_REPOSITORY
        from tool_github.github_client import CredentialError

        with pytest.raises(CredentialError) as error:
            inst.IGlobal.get_token(None, owner=call.get('owner'))
    # An organization call cannot be helped by defaultRepo, so its message does not suggest it.
    assert str(error.value) == (NO_ORGANIZATION_INSTALLATION if call else NO_REPOSITORY)
    assert ('defaultRepo' in str(error.value)) is not bool(call)
    assert github.calls == []


@pytest.mark.parametrize(
    'repo', ['acme/api/../../evil/x', 'acme', 'acme/api?x=1', '../acme/api', 'acme/api/', '/acme/api', 'acme//api']
)
def test_a_malformed_repository_is_refused_before_the_lookup(github, rsa_private_key_pem, repo):
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.credentials import BAD_REPOSITORY
        from tool_github.github_client import CredentialError

        with pytest.raises(CredentialError) as error:
            inst.IGlobal.get_token(repo)
    assert str(error.value) == BAD_REPOSITORY
    assert github.calls == []


def test_a_configured_installation_id_is_used_without_a_lookup(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem, installationId='456')) as inst:
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_456_1'
        assert inst.IGlobal.get_token('beta/web') == 'ghs_fake_456_1'
        assert inst.IGlobal.get_token() == 'ghs_fake_456_1'
    assert [c.path for c in github.calls] == ['/app/installations/456/access_tokens']


# ---------------------------------------------------------------------------
# A cached installation GitHub no longer knows: looked up once more
# ---------------------------------------------------------------------------


def _expired_tokens(github):
    """Every minted token is already expired, so each call mints again."""
    github.expires_in = -10


def test_a_cached_installation_github_no_longer_knows_is_looked_up_once_more(github, rsa_private_key_pem):
    _expired_tokens(github)
    github.installations = {'acme/api': 11}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_11_1'
        # The App was reinstalled: the old installation is gone and the repository has a new one.
        github.installations['acme/api'] = 12
        github.mint_missing = {'11'}
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_12_1'
        assert inst.IGlobal.installation_id_for('acme/api') == '12'
    assert [(c.method, c.path) for c in github.calls] == [
        ('GET', '/repos/acme/api/installation'),
        ('POST', '/app/installations/11/access_tokens'),
        ('POST', '/app/installations/11/access_tokens'),
        ('GET', '/repos/acme/api/installation'),
        ('POST', '/app/installations/12/access_tokens'),
    ]


def test_a_second_404_is_a_structured_error_and_the_installation_is_forgotten(github, rsa_private_key_pem):
    _expired_tokens(github)
    github.installations = {'acme/api': 11}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.github_client import CredentialError

        inst.IGlobal.get_token('acme/api')
        github.mint_missing = {'11'}
        with pytest.raises(CredentialError) as error:
            inst.IGlobal.get_token('acme/api')
        assert str(error.value).startswith('GitHub no longer has the GitHub App installation found for acme/api')
        # The envelope tools return it as a result naming the repository.
        result = dispatch(inst, 'repo_languages', {'repo': 'acme/api'})
        assert result['status'] is None
        assert result['message'].startswith('GitHub no longer has the GitHub App installation found for acme/api')
        assert not github.requests_to('/repos/acme/api/languages')
        # Forgotten: once the App is installed again, the next call starts with a fresh lookup.
        github.installations['acme/api'] = 12
        before = len(github.calls)
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_12_1'
    assert [(c.method, c.path) for c in github.calls[before:]] == [
        ('GET', '/repos/acme/api/installation'),
        ('POST', '/app/installations/12/access_tokens'),
    ]


def test_a_404_right_after_a_fresh_lookup_is_not_looked_up_again(github, rsa_private_key_pem):
    github.installations = {'acme/api': 11}
    github.mint_missing = {'11'}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        from tool_github.github_client import CredentialError

        with pytest.raises(CredentialError, match='no longer has the GitHub App installation found for acme/api'):
            inst.IGlobal.get_token('acme/api')
    assert len(github.requests_to('/repos/acme/api/installation')) == 1


def test_a_configured_installation_404_keeps_githubs_error_without_a_lookup(github, rsa_private_key_pem):
    github.mint_missing = {'456'}
    with real_node(app_config(rsa_private_key_pem, installationId='456')) as inst:
        from tool_github.github_client import CredentialError, GitHubAPIError

        with pytest.raises(GitHubAPIError) as error:
            inst.IGlobal.get_token('acme/api')
    assert not isinstance(error.value, CredentialError)
    assert error.value.status_code == 404
    assert not github.requests_to('/repos/')


# ---------------------------------------------------------------------------
# Token cache per installation, with the early-refresh margin
# ---------------------------------------------------------------------------


def test_tokens_are_cached_and_refreshed_per_installation(rsa_private_key_pem):
    with scoped_stubs(app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = IGlobal()
        glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(openMode='open'))
        glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
        # The class, imported afresh inside scoped_stubs, answers self.server with the bound connection
        IGlobal.server = connection_server()
        glb.beginGlobal()
        installations = {'acme/api': '11', 'beta/web': '22'}
        expiries = {'11': [2000.0, 5000.0], '22': [3000.0]}
        minted = []

        def mint(app_id, pem, installation, session=None, *, api):
            minted.append(installation)
            return f'tok-{installation}-{len(minted)}', expiries[installation].pop(0)

        with (
            patch(
                'tool_github.credentials.github_client.find_repo_installation',
                side_effect=lambda a, p, r, session=None, *, api: installations[r],
            ),
            patch('tool_github.credentials.github_client.mint_installation_token', side_effect=mint),
            patch('tool_github.credentials.time.time') as clock,
        ):
            clock.return_value = 1000.0
            assert glb.get_token('acme/api') == 'tok-11-1'
            assert glb.get_token('beta/web') == 'tok-22-2'
            # t=1500: both cached.
            clock.return_value = 1500.0
            assert glb.get_token('acme/api') == 'tok-11-1'
            assert glb.get_token('beta/web') == 'tok-22-2'
            assert minted == ['11', '22']
            # t=1945: within 60 s of installation 11's expiry (2000) only.
            clock.return_value = 1945.0
            assert glb.get_token('acme/api') == 'tok-11-3'
            assert glb.get_token('beta/web') == 'tok-22-2'
            assert minted == ['11', '22', '11']
            # The replaced token stays a secret: a request may still carry it.
            assert {'tok-11-1', 'tok-11-3', 'tok-22-2'} <= set(glb.secrets())


def test_two_refreshes_keep_every_token_a_secret(rsa_private_key_pem):
    with scoped_stubs(app_config(rsa_private_key_pem, installationId='456')):
        from tool_github.IGlobal import IGlobal

        glb = IGlobal()
        glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(openMode='open'))
        glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
        # The class, imported afresh inside scoped_stubs, answers self.server with the bound connection
        IGlobal.server = connection_server()
        glb.beginGlobal()
        expiries = iter([2000.0, 3000.0, 4000.0])
        minted = []

        def mint(app_id, pem, installation, session=None, *, api):
            minted.append(f'tok-{len(minted) + 1}')
            return minted[-1], next(expiries)

        with (
            patch('tool_github.credentials.github_client.mint_installation_token', side_effect=mint),
            patch('tool_github.credentials.time.time') as clock,
        ):
            for now in (1000.0, 1945.0, 2945.0):
                clock.return_value = now
                glb.get_token()
        assert minted == ['tok-1', 'tok-2', 'tok-3']
        # Both replaced tokens may still be in flight: they stay secrets.
        assert {'tok-1', 'tok-2', 'tok-3'} <= set(glb.secrets())


def test_a_slot_keeps_its_last_64_tokens_for_redaction():
    with scoped_stubs():
        from tool_github.credentials import MINTED_KEPT, _TokenSlot

        slot = _TokenSlot()
        for number in range(MINTED_KEPT + 6):
            slot.drop(slot.token)
            slot.get(lambda number=number: (f'tok-{number}', 9e9))
    assert MINTED_KEPT == 64
    assert len(slot.minted) == 64
    assert slot.minted[0] == 'tok-6'
    assert slot.minted[-1] == f'tok-{MINTED_KEPT + 5}'


def test_secrets_cover_the_key_and_every_minted_token(github, rsa_private_key_pem):
    github.installations = {'beta/web': 22}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        inst.IGlobal.get_token('beta/web')
        secrets = set(inst.IGlobal.secrets())
    assert {rsa_private_key_pem.strip(), 'ghs_fake_22_1'} <= secrets
    assert '' not in secrets


@pytest.mark.full
def test_dropping_one_installations_token_does_not_wait_for_another_slots_mint(github, rsa_private_key_pem):
    github.installations = {'acme/api': 11, 'beta/api': 22}
    with real_node(app_config(rsa_private_key_pem)) as inst:
        inst.IGlobal.get_token('acme/api')
        rejected = inst.IGlobal.get_token('beta/api')
        credential = inst.IGlobal._credential
        unrelated = credential._slots['11']
        locked, release = Event(), Event()

        def hanging_mint():
            with unrelated.lock:
                locked.set()
                assert release.wait(5), 'test did not release the unrelated mint'

        with ThreadPoolExecutor(max_workers=2) as pool:
            mint = pool.submit(hanging_mint)
            try:
                assert locked.wait(2)
                assert pool.submit(credential.drop, rejected).result(timeout=2) is True
                assert credential._slots['22'].token == ''
                assert unrelated.token
            finally:
                release.set()
            mint.result(timeout=2)


@pytest.mark.parametrize('field', ['appId', 'installationId'])
@pytest.mark.parametrize('value', [0, '0', '000'])
def test_zero_app_ids_are_invalid_instead_of_missing_or_auto_discovered(rsa_private_key_pem, field, value):
    message = _begin_error(app_config(rsa_private_key_pem, **{field: value}))
    assert 'greater than zero' in message
    assert 'required' not in message


def test_app_client_id_is_still_accepted(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem, appId='Iv1.client-id')) as inst:
        assert inst.IGlobal._credential.app_id == 'Iv1.client-id'
    assert github.calls == []


@pytest.mark.parametrize('repo', ['acme/api/', '/acme/api', 'acme/../api', 'acme//api', 'acme', SENTINEL, 0])
def test_invalid_default_repository_is_refused_at_start_without_echoing_it(github, repo):
    message = _begin_error({'pat': 'tok-default', 'defaultRepo': repo})
    assert message == 'tool_github: defaultRepo must be a repository in owner/repo form'
    assert github.calls == []


def test_default_repository_is_stripped_and_used_for_routing(github):
    with real_node({'pat': 'tok-exact', 'defaultRepo': ' acme/api '}) as inst:
        assert inst._options().default_repo == 'acme/api'
        assert inst.IGlobal.get_token(inst._options().default_repo) == 'tok-exact'
