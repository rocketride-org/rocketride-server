# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

import base64
import types
from unittest.mock import patch

import pytest

from rocketlib.config import ConfigError

from ._fake_github import CONNECTION_TOKEN, connected, connection_server
from ._stubs import conn_config, scoped_stubs


def _make_global(IGlobal):
    """An IGlobal on the stored config the enclosing ``scoped_stubs`` bound; ``self.config`` resolves it."""
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
    return glb


def _app_config(rsa_private_key_pem, **overrides):
    cfg = {'authType': 'app', 'appId': '123', 'privateKey': rsa_private_key_pem, 'installationId': '456'}
    cfg.update(overrides)
    return cfg


# ---------------------------------------------------------------------------
# beginGlobal
# ---------------------------------------------------------------------------


def test_begin_global_pat_without_a_map_fetches_its_connections_token_once():
    """A PAT node with no credentialMap takes its token from its GitHub connection, fetched once at start."""
    with scoped_stubs({'token': ''}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        server = connection_server()
        with patch.object(IGlobal, 'server', server, create=True):
            glb.beginGlobal()
            assert glb.get_token('acme/app') == CONNECTION_TOKEN
            assert glb.get_token('acme/other') == CONNECTION_TOKEN
        assert server.fetches == [('github', ())]
        assert glb.auth_type == 'pat' and glb.on_connection is True
        assert glb.secrets() == (CONNECTION_TOKEN,)


def test_begin_global_pat_without_a_map_reads_no_stored_token():
    """A token a pipe still stores is not read without a map: the connection's token is used."""
    with scoped_stubs({'token': 'ghp_abc'}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with connected(IGlobal):
            glb.beginGlobal()
        assert glb.token == CONNECTION_TOKEN


def test_begin_global_pat_without_a_connection_fails_at_start():
    """The server's refusal (no connection chosen) stops the start."""
    from rocketlib.testing.credentials import CredentialRefused, StandInServer

    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch.object(IGlobal, 'server', StandInServer({}), create=True):
            with pytest.raises(CredentialRefused):
                glb.beginGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_github'
    for path in source.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


def test_end_global_forgets_the_connections_token():
    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with connected(IGlobal):
            glb.beginGlobal()
        glb.endGlobal()
        assert glb.token == '' and glb.on_connection is False and glb.secrets() == ()


@pytest.mark.parametrize('cfg', [{'token': 'ghp_abc', 'credentialMap': {'acme/*': 'ghp_map'}}, 'app'])
def test_begin_global_without_the_connection_mode_asks_for_no_connection(rsa_private_key_pem, cfg):
    """A PAT node with a map, and a GitHub App node, run as they always have: no connection is asked."""
    cfg = _app_config(rsa_private_key_pem) if cfg == 'app' else cfg

    def no_connection():
        raise AssertionError('the node asked for a connection')

    with scoped_stubs(cfg):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch.object(IGlobal, 'server', types.SimpleNamespace(credential=no_connection), create=True):
            glb.beginGlobal()
        assert glb.on_connection is False


@pytest.mark.parametrize('auth_type', ['App', 'github_app', 'PAT', 'oauth'])
def test_begin_global_unknown_auth_type_raises(rsa_private_key_pem, auth_type):
    """A selector value with no branch is a schema error naming the options."""
    cfg = _app_config(rsa_private_key_pem, authType=auth_type, token='ghp_abc')
    with scoped_stubs(cfg):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ConfigError, match='is set to a value that is not one of its options') as raised:
            glb.beginGlobal()
        assert "'pat'" in str(raised.value) and "'app'" in str(raised.value)
        assert f"'{auth_type}'" not in str(raised.value)


def test_begin_global_app_missing_fields_raises():
    """The App fields are optional in the schema (a credentialMap may serve every call), so the node names them."""
    with scoped_stubs({'authType': 'app', 'appId': '', 'privateKey': '', 'installationId': ''}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='App ID, private key required'):
            glb.beginGlobal()


def test_begin_global_app_missing_key_upload_raises(rsa_private_key_pem):
    """The key is an upload the resolver does not check, so the node reports it missing."""
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey='')):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='private key required for GitHub App auth'):
            glb.beginGlobal()


def test_begin_global_app_invalid_key_raises(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey='not a pem')):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='invalid GitHub App private key'):
            glb.beginGlobal()


def test_begin_global_app_non_rsa_key_raises(rsa_private_key_pem, ec_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey=ec_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='must be an RSA key'):
            glb.beginGlobal()


def test_begin_global_app_accepts_uploaded_pem_data_url(rsa_private_key_pem):
    data_url = 'data:application/x-pem-file;base64,' + base64.b64encode(rsa_private_key_pem.encode()).decode()
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey=data_url)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()
        assert glb.private_key_pem == rsa_private_key_pem


def test_begin_global_app_accepts_pasted_pem_text(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey='\n' + rsa_private_key_pem + '\n')):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()
        assert glb.private_key_pem == rsa_private_key_pem.strip()


@pytest.mark.parametrize(
    'upload',
    [
        'data:application/x-pem-file;base64,QUJDRA',  # bad padding
        'data:application/x-pem-file;base64,QUJD RA==',  # stray character: rejected, not dropped
        'data:application/x-pem-file;base64,' + base64.b64encode(b'\xff\xfe').decode(),  # not UTF-8
    ],
)
def test_begin_global_app_corrupt_pem_upload_raises(rsa_private_key_pem, upload):
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey=upload)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='invalid GitHub App private key upload'):
            glb.beginGlobal()


@pytest.mark.parametrize(
    'installation_id', ['../x', '12 34', '１２３', 'https://github.com/settings/installations/456', '0', '000', ' 0 ']
)
def test_begin_global_app_installation_id_the_node_refuses_raises(rsa_private_key_pem, installation_id):
    """Refused while the config resolves, in the setting's words: validate, publish and a start check that too."""
    with scoped_stubs(_app_config(rsa_private_key_pem, installationId=installation_id)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ConfigError, match='"app.installationId" must be a number greater than 0'):
            glb.beginGlobal()


@pytest.mark.parametrize('app_id', ['0', '000', '-1', '+0', ' 0 '])
def test_begin_global_app_id_of_zero_or_less_raises_in_the_settings_words(rsa_private_key_pem, app_id):
    with scoped_stubs(_app_config(rsa_private_key_pem, appId=app_id)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ConfigError, match='"app.appId" must be greater than 0 when it is a number'):
            glb.beginGlobal()


def test_begin_global_app_valid_does_not_call_network(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint:
            glb.beginGlobal()
        mock_mint.assert_not_called()
        assert glb.auth_type == 'app'
        assert glb.app_id == '123'
        assert glb.installation_id == '456'
        # Nothing minted yet: the only secrets are the key as decoded and as configured.
        assert set(glb.secrets()) == {glb.private_key_pem, rsa_private_key_pem}


# ---------------------------------------------------------------------------
# Stored shape: the auth leaves live under their branch, the other branch survives
# ---------------------------------------------------------------------------


def test_switching_auth_type_keeps_the_other_branch(rsa_private_key_pem):
    """A stored App block under a PAT selection is kept, not validated, not read."""
    with scoped_stubs({'token': 'ghp_abc', 'appId': '', 'installationId': ''}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with connected(IGlobal):
            glb.beginGlobal()
        assert glb.auth_type == 'pat'
        assert glb.on_connection is True
        assert glb.app_id == ''


# ---------------------------------------------------------------------------
# validateConfig: the package validator runs the same readers at save time
# ---------------------------------------------------------------------------


def _validate_warnings(cfg) -> list[str]:
    """The warnings ``IValidator.validateConfig`` emits for ``cfg``; schema errors raise."""
    with scoped_stubs(cfg):
        from rocketlib import warning
        from tool_github.IValidator import IValidator

        validator = _make_global(IValidator)
        validator.validateConfig()
        return [call.args[0] for call in warning.call_args_list]


def test_validate_config_needs_no_pat_without_a_map():
    """Without a credentialMap the token is the connection's: none is asked of the node."""
    assert _validate_warnings({'token': ''}) == []


def test_validate_config_refuses_an_unknown_auth_type():
    """The selector is the schema's: an unknown value is a schema error, not a node warning."""
    with pytest.raises(ConfigError, match='is set to a value that is not one of its options') as raised:
        _validate_warnings({'authType': 'App', 'token': 'ghp_abc'})
    assert "'App'" not in str(raised.value)


def test_validate_config_warns_on_missing_app_fields():
    warnings = _validate_warnings({'authType': 'app'})
    assert warnings == ['tool_github: App ID, private key required for GitHub App auth']


def test_validate_config_warns_on_malformed_key(rsa_private_key_pem):
    warnings = _validate_warnings(_app_config(rsa_private_key_pem, privateKey='not a pem'))
    assert len(warnings) == 1
    assert warnings[0].startswith('tool_github: invalid GitHub App private key')


def test_validate_config_warns_on_corrupt_key_upload(rsa_private_key_pem):
    warnings = _validate_warnings(
        _app_config(rsa_private_key_pem, privateKey='data:application/x-pem-file;base64,QUJDRA')
    )
    assert len(warnings) == 1
    assert warnings[0].startswith('tool_github: invalid GitHub App private key upload')


def test_validate_config_refuses_a_non_numeric_installation_id(rsa_private_key_pem):
    """An error, not a warning: the setting's pattern refuses it, so the config does not resolve."""
    with pytest.raises(ConfigError, match='"app.installationId" must be a number greater than 0'):
        _validate_warnings(_app_config(rsa_private_key_pem, installationId='../x'))


def test_validate_config_no_warning_on_valid_app_config(rsa_private_key_pem):
    assert _validate_warnings(_app_config(rsa_private_key_pem)) == []


def test_validate_config_no_warning_on_valid_pat_config():
    assert _validate_warnings({'token': 'ghp_abc'}) == []


# ---------------------------------------------------------------------------
# get_token: caching + refresh
# ---------------------------------------------------------------------------


def test_get_token_pat_passthrough_with_a_map():
    """With a credentialMap the PAT branch's token serves the repositories no row names, as given."""
    with scoped_stubs({'token': 'ghp_abc', 'credentialMap': {'acme/*': 'ghp_map'}}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()
        assert glb.get_token('other/x') == 'ghp_abc'
        assert glb.get_token('acme/x') == 'ghp_map'


def test_get_token_caches_and_refreshes(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)  # expires at t=2000

            # First call at t=1000: mints.
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 1

            # Second call at t=1500, still well within TTL: cached, no re-mint.
            mock_time.return_value = 1500.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 1

            # Third call at t=1945 (within REFRESH_SKEW_SECONDS=60 of the 2000 expiry): re-mints.
            mock_mint.return_value = ('ghs_token2', 5000.0)
            mock_time.return_value = 1945.0
            assert glb.get_token() == 'ghs_token2'
            assert mock_mint.call_count == 2


def test_get_token_keeps_cached_token_when_early_refresh_fails(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from rocketlib import warning
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            # Refresh window (expiry - 30): GitHub is down, the still-valid token is kept.
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.return_value = 1970.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2
            warning.assert_called_once()
            assert 'token refresh failed' in warning.call_args.args[0]

            # GitHub is back after the retry window (1970 + 15): re-mints.
            mock_mint.side_effect = None
            mock_mint.return_value = ('ghs_token2', 5000.0)
            mock_time.return_value = 1986.0
            assert glb.get_token() == 'ghs_token2'


def test_get_token_does_not_retry_refresh_within_backoff_window(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from rocketlib import warning
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.return_value = 1970.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2

            # 1970 + 15 = 1985: calls before that use the cached token without a request or a warning.
            for now in (1971.0, 1980.0, 1984.9):
                mock_time.return_value = now
                assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2
            warning.assert_called_once()

            # The window is over: the request is sent again.
            mock_time.return_value = 1985.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 3
            assert warning.call_count == 2


def test_get_token_backoff_window_starts_when_the_slow_refresh_fails(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            # The request starts at 1945 (inside the refresh window) and hangs until 1975 before failing.
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.side_effect = [1945.0, 1975.0]
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2

            # 1975 + 15 = 1990: a call at 1985 must not send the request again.
            mock_time.side_effect = None
            mock_time.return_value = 1985.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2


def test_get_token_raises_when_the_slow_refresh_fails_after_expiry(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            # Starts at 1975 with a valid token, fails at 2005: the token died while waiting.
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.side_effect = [1975.0, 2005.0]
            with pytest.raises(ValueError, match='token request failed'):
                glb.get_token()


def test_get_token_backoff_ends_at_expiry(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            # Fails at 1999; at 2001 the token is dead, so the backoff must not hand it out.
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.return_value = 1999.0
            assert glb.get_token() == 'ghs_token1'
            mock_time.return_value = 2001.0
            with pytest.raises(ValueError, match='token request failed'):
                glb.get_token()
            assert mock_mint.call_count == 3


def test_get_token_first_mint_failure_has_no_backoff(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.return_value = 1000.0
            with pytest.raises(ValueError, match='token request failed'):
                glb.get_token()

            # Nothing is cached, so the next call one second later asks GitHub again.
            mock_mint.side_effect = None
            mock_mint.return_value = ('ghs_token1', 5000.0)
            mock_time.return_value = 1001.0
            assert glb.get_token() == 'ghs_token1'
            assert mock_mint.call_count == 2


def test_get_token_raises_when_refresh_fails_after_expiry(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with (
            patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint,
            patch('tool_github.credentials.time.time') as mock_time,
        ):
            mock_mint.return_value = ('ghs_token1', 2000.0)
            mock_time.return_value = 1000.0
            assert glb.get_token() == 'ghs_token1'

            # Past expiry (expiry + 1): nothing usable is left, the error propagates.
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            mock_time.return_value = 2001.0
            with pytest.raises(ValueError, match='token request failed'):
                glb.get_token()


def test_get_token_raises_when_first_mint_fails(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()

        with patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint:
            mock_mint.side_effect = ValueError('GitHub App token request failed: 503')
            with pytest.raises(ValueError, match='token request failed'):
                glb.get_token()
