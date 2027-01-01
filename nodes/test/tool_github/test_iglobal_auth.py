# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

import base64
import types
from unittest.mock import patch

import pytest

from ._fake_github import CONNECTION_TOKEN, connection_server
from ._stubs import conn_config, scoped_stubs


def _make_global(IGlobal):
    """An IGlobal on the stored config and the connection the enclosing ``scoped_stubs`` bound."""
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
    # ``server`` is a property of the engine's base class: the node's own class, imported
    # afresh inside this scoped_stubs, shadows it with the connection the test bound
    IGlobal.server = connection_server()
    return glb


def _app_config(rsa_private_key_pem, **overrides):
    """A connection in the GitHub App mode, with an installation ID; ``overrides`` replace its fields."""
    cfg = {'credentialMode': 'app', 'appId': '123', 'privateKey': rsa_private_key_pem, 'installationId': '456'}
    cfg.update(overrides)
    return cfg


# ---------------------------------------------------------------------------
# beginGlobal
# ---------------------------------------------------------------------------


def test_begin_global_fetches_its_connections_token_once():
    """The node takes its token from its GitHub connection, fetched once at start."""
    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        server = connection_server()
        with patch.object(IGlobal, 'server', server):
            glb.beginGlobal()
            assert glb.get_token('acme/app') == CONNECTION_TOKEN
            assert glb.get_token('acme/other') == CONNECTION_TOKEN
        assert server.fetches == ['github']
        assert glb.auth_type_for() == 'pat'
        assert glb.secrets() == (CONNECTION_TOKEN,)


def test_begin_global_without_a_connection_fails_at_start():
    """The server's refusal (no connection chosen) stops the start."""
    from rocketlib.testing.credentials import CredentialRefused, StandInServer

    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch.object(IGlobal, 'server', StandInServer({})):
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
        glb.beginGlobal()
        glb.endGlobal()
        assert glb.secrets() == ()


def test_begin_global_app_missing_id_raises(rsa_private_key_pem):
    """A connection holding the App's key without its ID names the field it lacks."""
    with scoped_stubs(_app_config(rsa_private_key_pem, appId='')):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with pytest.raises(ValueError, match='tool_github: App ID required for GitHub App auth'):
            glb.beginGlobal()


def test_begin_global_app_missing_key_raises(rsa_private_key_pem):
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
        assert glb._credential.private_key_pem == rsa_private_key_pem


def test_begin_global_app_accepts_pasted_pem_text(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem, privateKey='\n' + rsa_private_key_pem + '\n')):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        glb.beginGlobal()
        assert glb._credential.private_key_pem == rsa_private_key_pem.strip()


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
    """The connection's field: refused at start, before any request; the connection screen's pattern refuses it at save."""
    with scoped_stubs(_app_config(rsa_private_key_pem, installationId=installation_id)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint:
            with pytest.raises(ValueError, match='installation ID must be (numeric|greater than zero)'):
                glb.beginGlobal()
        mock_mint.assert_not_called()


@pytest.mark.parametrize('app_id', ['0', '000', '-1', '+0', ' 0 '])
def test_begin_global_app_id_of_zero_or_less_raises(rsa_private_key_pem, app_id):
    """The connection's field: refused at start, before any request; the connection screen's pattern refuses it at save."""
    with scoped_stubs(_app_config(rsa_private_key_pem, appId=app_id)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint:
            with pytest.raises(ValueError, match='numeric App ID must be greater than zero'):
                glb.beginGlobal()
        mock_mint.assert_not_called()


def test_begin_global_app_valid_does_not_call_network(rsa_private_key_pem):
    with scoped_stubs(_app_config(rsa_private_key_pem)):
        from tool_github.IGlobal import IGlobal

        glb = _make_global(IGlobal)
        with patch('tool_github.IGlobal.github_client.mint_installation_token') as mock_mint:
            glb.beginGlobal()
        mock_mint.assert_not_called()
        assert glb.auth_type_for() == 'app'
        assert glb._credential.app_id == '123'
        assert glb._credential.installation_id == '456'
        # Nothing minted yet: the only secrets are the key as decoded and as configured.
        assert set(glb.secrets()) == {glb._credential.private_key_pem, rsa_private_key_pem}


# ---------------------------------------------------------------------------
# validateConfig: the package validator runs the option readers at save time
# ---------------------------------------------------------------------------


def _validate_warnings(cfg) -> list[str]:
    """The warnings ``IValidator.validateConfig`` emits for ``cfg``; schema errors raise."""
    with scoped_stubs(cfg):
        from rocketlib import warning
        from tool_github.IValidator import IValidator

        validator = _make_global(IValidator)
        validator.validateConfig()
        return [call.args[0] for call in warning.call_args_list]


def test_validate_config_checks_no_credential():
    """The credential is the connection's, which only a start fetches: saving asks nothing of it."""
    assert _validate_warnings({}) == []


# ---------------------------------------------------------------------------
# get_token: caching + refresh
# ---------------------------------------------------------------------------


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
