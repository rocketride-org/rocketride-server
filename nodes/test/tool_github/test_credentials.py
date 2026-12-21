# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Credential resolution in IGlobal.

credentialMap parsing and matching, per-repository GitHub App installations and the
token cache per installation. Only HTTP is faked.
"""

import base64
import json
import types
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import pytest
import requests

from ._fake_github import CONNECTION_TOKEN, FakeGitHub, app, app_config, claims, dispatch, install, real_node
from ._stubs import conn_config, flat_config, scoped_stubs

SENTINEL = 'ghp_sentinel_never_echo_2592pr3'


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    install(monkeypatch, fake)
    return fake


def _begin_error(cfg) -> str:
    """The message the node's readers raise for ``cfg`` (a call's options, then the control's auth), on the flat config.

    Past the schema on purpose: it stores a credentialMap as the form's rows, so the
    object, JSON-text, bad-key and bad-value cases here are the node's own checks.
    """
    with scoped_stubs(cfg):
        from tool_github import node_config

        view = flat_config(cfg)
        with pytest.raises(ValueError) as error:
            node_config.read_options(view)
            node_config.read_auth(view)
        return str(error.value)


def _validate_warnings(cfg) -> list[str]:
    """The warnings the package validator emits for ``cfg``, on the same flat config."""
    with scoped_stubs(cfg):
        from rocketlib import warning
        from tool_github.IValidator import IValidator

        validator = IValidator()
        # The views the resolver would serve, handed in directly (see _begin_error): the
        # restricted one for the auth, the full one for the options (params)
        validator._config_restricted = flat_config(cfg)
        validator._config_view = flat_config(cfg)
        validator.validateConfig()
        return [str(call.args[0]) for call in warning.call_args_list]


# ---------------------------------------------------------------------------
# credentialMap: matching
# ---------------------------------------------------------------------------

MAP = {'acme/payments': 'tok-exact', 'acme/*': 'tok-owner', '*': 'tok-default'}


def test_map_precedence_exact_then_owner_then_default(github):
    # Stored as the form's rows (the schema's array leaf); the test stubs store the terse
    # object form that way. A whole map as JSON text is not storable in the property model.
    with real_node({'credentialMap': MAP}) as inst:
        glb = inst.IGlobal
        assert glb.get_token('acme/payments') == 'tok-exact'
        assert glb.get_token('acme/web') == 'tok-owner'
        assert glb.get_token('other/repo') == 'tok-default'
        assert glb.get_token(None) == 'tok-default'
        assert glb.get_token(owner='acme') == 'tok-owner'
        assert glb.get_token(owner='zeta') == 'tok-default'
    assert github.calls == []


ROWS = [{'credentialRepository': key, 'credentialValue': value} for key, value in MAP.items()]


def test_map_rows_from_the_canvas_form_match_like_the_object(github):
    with real_node({'credentialMap': ROWS}) as inst:
        glb = inst.IGlobal
        assert glb.get_token('acme/payments') == 'tok-exact'
        assert glb.get_token('acme/web') == 'tok-owner'
        assert glb.get_token('other/repo') == 'tok-default'
        assert glb.get_token(owner='acme') == 'tok-owner'
    assert github.calls == []


def test_blank_rows_from_the_canvas_form_are_ignored(github):
    rows = [
        {'credentialRepository': '', 'credentialValue': ''},
        {'credentialRepository': 'acme/*', 'credentialValue': 'tok-owner'},
        {},
    ]
    with real_node({'credentialMap': rows, 'token': 'ghp_node'}) as inst:
        assert inst.IGlobal.get_token('acme/web') == 'tok-owner'
        assert inst.IGlobal.get_token('zeta/x') == 'ghp_node'


def test_an_app_credential_row_may_hold_the_object_or_its_text(github, rsa_private_key_pem):
    entry = {'appId': '111', 'privateKey': rsa_private_key_pem, 'installationId': '456'}
    for value in (entry, json.dumps(entry)):
        with real_node({'credentialMap': [{'credentialRepository': 'acme/*', 'credentialValue': value}]}) as inst:
            assert inst.IGlobal.auth_type_for('acme/api') == 'app'


@pytest.mark.parametrize(
    ('rows', 'expected'),
    [
        ([{'credentialRepository': 'acme/*'}], 'credentialMap row 1 has no credential'),
        ([{'credentialRepository': 'acme/*', 'credentialValue': '  '}], 'credentialMap row 1 has no credential'),
        ([{'credentialValue': SENTINEL}], 'credentialMap row 1 has a credential but no repository'),
        (
            [{'credentialRepository': 'a/b', 'credentialValue': 'tok'}, 'not a row'],
            'credentialMap row 2 must be an object',
        ),
        (
            [{'credentialRepository': SENTINEL, 'credentialValue': 'tok'}],
            'credentialMap row 1: credentialRepository is not a repository',
        ),
        (
            [{'credentialRepository': 'a/b', 'credentialValue': 'tok', 'extra': SENTINEL}],
            'credentialMap row 1 has 1 unknown field',
        ),
        (
            [
                {'credentialRepository': 'a/b', 'credentialValue': 'tok'},
                {'credentialRepository': 'a/b', 'credentialValue': 'tok2'},
            ],
            'credentialMap row 2 repeats the repository of an earlier row',
        ),
        (
            [{'credentialRepository': ['a/b'], 'credentialValue': 'tok'}],
            'credentialMap row 1: credentialRepository must be text',
        ),
        (
            [{'credentialRepository': 'a/b', 'credentialValue': 7}],
            'credentialMap row 1: credentialValue must be text or an App credential object',
        ),
        (
            [
                {'credentialRepository': 'A/B', 'credentialValue': 'tok'},
                {'credentialRepository': 'a/b', 'credentialValue': 'tok2'},
            ],
            'appears twice (keys are not case sensitive)',
        ),
    ],
)
def test_bad_rows_fail_at_start_by_position_without_echoing_values(rows, expected):
    message = _begin_error({'credentialMap': rows})
    assert expected in message
    assert SENTINEL not in message


def test_map_matching_ignores_case_like_github(github):
    with real_node({'credentialMap': {'Acme/Payments': 'tok-exact', 'ACME/*': 'tok-owner'}}) as inst:
        assert inst.IGlobal.get_token('acme/PAYMENTS') == 'tok-exact'
        assert inst.IGlobal.get_token('aCmE/other') == 'tok-owner'


@pytest.mark.parametrize(
    ('call', 'named'),
    [
        ({'repo': 'other/repo'}, 'other/repo'),
        ({'owner': 'zeta'}, 'zeta'),
        ({}, 'a call without a repository'),
    ],
)
def test_no_match_without_default_names_the_repository_never_the_map(github, call, named):
    with real_node({'credentialMap': {'acme/*': SENTINEL, 'acme/payments': 'tok-exact'}}) as inst:
        from tool_github.github_client import CredentialError

        with pytest.raises(CredentialError) as error:
            inst.IGlobal.get_token(call.get('repo'), owner=call.get('owner'))
    message = str(error.value)
    assert named in message
    assert SENTINEL not in message
    assert 'acme' not in message
    assert 'tok-exact' not in message


# ---------------------------------------------------------------------------
# credentialMap: validated at pipeline start
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('key', ['acme', 'acme/*/x', '*/repo', 'ac me/x', '../x', 'acme/..', '', SENTINEL, 'a/b/c'])
def test_bad_map_key_fails_at_start_naming_its_position_not_its_text(key):
    message = _begin_error({'credentialMap': {'acme/*': 'tok', key: 'tok-2'}})
    assert message == (
        'tool_github: credentialMap key 2 is not a repository (owner/repo), an owner entry '
        '(the owner, a slash and an asterisk) or the default entry (a single asterisk)'
    )
    if key:
        assert key not in message.split('key 2', 1)[1]
    assert 'tok-2' not in message


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('', 'must be a non-empty token'),
        (f'{SENTINEL} trailing', 'must be a non-empty token without spaces or line breaks'),
        (5, 'must be a token string or an object'),
        (None, 'must be a token string or an object'),
        ([SENTINEL], 'must be a token string or an object'),
        ({'appId': '1'}, 'private key required for GitHub App auth'),
        ({'privateKey': 'x'}, 'App ID required for GitHub App auth'),
        ({'appId': '1', 'privateKey': SENTINEL, 'installationID': '5'}, 'has 1 unknown field(s)'),
        ({'appId': '1', 'privateKey': 'x', SENTINEL: '5', 'other': 1}, 'has 2 unknown field(s)'),
        ({'appId': True, 'privateKey': SENTINEL}, ': appId must be a string or a number'),
        ({'appId': '1', 'privateKey': 5}, ': privateKey must be a string'),
        (
            {'appId': '1', 'privateKey': SENTINEL, 'installationId': 4.5},
            ': installationId must be a string or a number',
        ),
    ],
)
def test_bad_map_value_fails_at_start_without_echoing_it(value, expected):
    message = _begin_error({'credentialMap': {'acme/*': value}})
    assert message.startswith('tool_github: the credentialMap entry for owner acme')
    if expected:
        assert expected in message
    assert SENTINEL not in message


def test_a_token_with_a_trailing_line_break_is_trimmed(github):
    with real_node({'credentialMap': {'*': f'{SENTINEL}\n'}}) as inst:
        assert inst.IGlobal.get_token('a/b') == SENTINEL


def test_non_numeric_installation_id_in_the_map_fails_at_start(rsa_private_key_pem):
    message = _begin_error({'credentialMap': {'acme/*': app(rsa_private_key_pem, installation_id='12x')}})
    assert message == (
        'tool_github: the credentialMap entry for owner acme: installation ID must be numeric for GitHub App auth'
    )


@pytest.mark.parametrize(
    ('key', 'expected'),
    [
        ('not a pem', 'invalid GitHub App private key'),
        ('ec', 'must be an RSA key'),
        ('data:application/x-pem-file;base64,QUJDRA', 'invalid GitHub App private key upload'),
    ],
)
def test_bad_private_key_in_the_map_fails_at_start(rsa_private_key_pem, ec_private_key_pem, key, expected):
    pem = ec_private_key_pem if key == 'ec' else key
    message = _begin_error({'credentialMap': {'*': 'tok', 'beta/*': app(pem)}})
    assert message.startswith('tool_github: the credentialMap entry for owner beta: ')
    assert expected in message
    assert '-----BEGIN' not in message


def test_map_private_key_upload_is_decoded_like_the_node_key(github, rsa_private_key_pem):
    upload = 'data:application/x-pem-file;base64,' + base64.b64encode(rsa_private_key_pem.encode()).decode()
    with real_node({'credentialMap': {'acme/*': app(upload, installation_id='5')}}) as inst:
        inst.IGlobal.get_token('acme/x')
        assert claims(github.bearer_for('/app/installations/5/access_tokens'), rsa_private_key_pem)['iss'] == '111'
        secrets = inst.IGlobal.secrets()
    assert upload in secrets
    assert rsa_private_key_pem in secrets


def test_map_json_text_that_does_not_parse_fails_without_echoing_it():
    message = _begin_error({'credentialMap': '{"acme/*": ' + SENTINEL + '}'})
    assert message == 'tool_github: credentialMap is not valid JSON (line 1, column 12)'


@pytest.mark.parametrize('raw', [[SENTINEL], '["acme/*"]', 7])
def test_map_that_is_not_an_object_fails_at_start(raw):
    message = _begin_error({'credentialMap': raw})
    # A scalar is refused outright; a list is read as rows, so its first non-row is named by position.
    assert 'credentialMap must be a list of rows' in message or 'credentialMap row 1 must be an object' in message
    assert SENTINEL not in message


#: What a credentialMap value holding <REDACTED> is refused with, after the entry it sits in
HOLDS = "holds <REDACTED> in place of a credential; write the credential itself in the node's Credential map setting"


def _read_map(raw):
    """The CredentialMap the node reads from ``raw``."""
    with scoped_stubs({'credentialMap': raw}):
        from tool_github import node_config

        return node_config.read_credential_map(raw)


@pytest.mark.parametrize('raw', ['<REDACTED>', {'acme/*': '<REDACTED>'}])
def test_redacted_fails_at_start_naming_the_entry_and_the_setting(raw):
    where = 'credentialMap' if isinstance(raw, str) else 'the credentialMap entry for owner acme'
    message = _begin_error({'credentialMap': raw})
    assert message == f'tool_github: {where} {HOLDS}'


@pytest.mark.parametrize('held', ['<REDACTED>', 'ghp_sentinel_<REDACTED>'])
@pytest.mark.parametrize(
    ('cfg', 'what', 'setting'),
    [
        ({'token': None, 'credentialMap': {'acme/*': 'tok'}}, 'token', 'Personal Access Token (with a credential map)'),
        ({'authType': 'app', 'appId': None, 'privateKey': 'key'}, 'App ID', 'App ID'),
        ({'authType': 'app', 'appId': '111', 'privateKey': None}, 'private key', 'App Private Key (.pem)'),
    ],
)
def test_redacted_in_the_nodes_own_credential_fails_at_start_naming_the_setting(cfg, what, setting, held):
    # Before, the token and the App ID were sent to GitHub, and the key was only a file that does not load
    message = _begin_error({name: held if value is None else value for name, value in cfg.items()})
    assert message == (
        f'tool_github: {what} holds <REDACTED> in place of a credential; write the credential itself in the '
        f"node's {setting} setting"
    )


def _uploaded(text: str) -> str:
    """A key file as the canvas stores an upload: a data URL of its bytes."""
    return 'data:application/x-pem-file;base64,' + base64.b64encode(text.encode()).decode()


def test_redacted_inside_an_uploaded_key_file_fails_at_start_like_text():
    pem = _uploaded('-----BEGIN RSA PRIVATE KEY-----\n<REDACTED>\n-----END RSA PRIVATE KEY-----\n')
    own = _begin_error({'authType': 'app', 'appId': '111', 'privateKey': pem})
    assert own.startswith('tool_github: private key holds <REDACTED>')
    in_map = _begin_error({'credentialMap': {'acme/*': {'appId': '111', 'privateKey': pem}}})
    assert in_map == f'tool_github: the credentialMap entry for owner acme: privateKey {HOLDS}'


@pytest.mark.parametrize('body', ['<REDACTED>', 'QUJD<REDACTED>'])
def test_redacted_in_place_of_an_uploads_bytes_is_named_not_read_as_a_bad_upload(body):
    message = _begin_error(
        {'authType': 'app', 'appId': '1', 'privateKey': f'data:application/x-pem-file;base64,{body}'}
    )
    assert message.startswith('tool_github: private key holds <REDACTED>')


def test_redacted_in_a_stored_token_the_node_does_not_read_is_no_error(github):
    # Without a map the node uses its connection's token, with App auth its App's
    with real_node({'token': '<REDACTED>'}) as inst:
        assert inst.IGlobal.get_token('a/b') == CONNECTION_TOKEN


def _start_on_connection(token: str):
    """Start a node whose GitHub connection holds ``token``."""
    from rocketlib.testing.credentials import StandInServer

    with scoped_stubs({}):
        from tool_github.IGlobal import IGlobal

        glb = IGlobal()
        glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(openMode='open'))
        glb.glb = types.SimpleNamespace(logicalType='rocketride.tool_github', connConfig=conn_config())
        with patch.object(IGlobal, 'server', StandInServer({'github': {'pat': token}}), create=True):
            glb.beginGlobal()
        return glb


@pytest.mark.parametrize('held', ['<REDACTED>', f'{SENTINEL}<REDACTED>'])
def test_redacted_in_the_connections_token_fails_at_start_before_any_request(github, held):
    with pytest.raises(ValueError) as error:
        _start_on_connection(held)
    assert str(error.value) == (
        "tool_github: the GitHub connection's token holds REDACTED in place of a credential; write the credential "
        'itself in the GitHub connection'
    )
    assert github.calls == []


def test_a_connection_changed_to_redacted_is_refused_at_the_next_start(github):
    # The engine starts a caller's node again once its connection was changed
    assert _start_on_connection('ghp_good').get_token('a/b') == 'ghp_good'
    with pytest.raises(ValueError, match='holds REDACTED'):
        _start_on_connection('<REDACTED>')
    assert _start_on_connection('ghp_good').get_token('a/b') == 'ghp_good'


@pytest.mark.parametrize('token', ['REDACTED', '<redacted>', 'ghp_REDACTED'])
def test_a_token_that_is_not_the_mark_itself_is_used_as_written(github, token):
    assert _start_on_connection(token).get_token('a/b') == token


@pytest.mark.parametrize('form', ['object', 'json-text'])
@pytest.mark.parametrize('token', ['${ROCKETRIDE_ACME_TOKEN}', 'pre-${ROCKETRIDE_TOKEN}', '${ROCKETRIDE_A', '${}'])
def test_a_token_holding_dollar_brace_is_a_token_as_written(form, token):
    # Nothing fills a ${...} and nothing refuses one: GitHub's own reply is what the author sees
    credential_map = {'acme/*': token, '*': 'literal-token'}
    raw = credential_map if form == 'object' else json.dumps(credential_map)
    try:
        read = _read_map(raw)
    except ValueError as refused:
        pytest.fail(f'the map was refused: {refused}')
    assert read.match('acme/api').token('acme/api') == token
    assert read.match('beta/web').token('beta/web') == 'literal-token'


@pytest.mark.parametrize(
    ('node', 'fields'),
    [
        ({'token': SENTINEL}, 'token'),
        ({'authType': 'app', 'appId': '1', 'privateKey': SENTINEL}, 'appId, privateKey'),
    ],
)
def test_a_map_default_and_a_node_credential_together_fail_at_start(node, fields):
    message = _begin_error({**node, 'credentialMap': {'acme/*': 'tok-acme', '*': 'tok-default'}})
    assert message == (
        f'tool_github: credentialMap has a default entry and the node has its own credential ({fields}); '
        f'remove one of them: the default entry from credentialMap, or {fields} from the node settings'
    )
    assert SENTINEL not in message


def test_the_node_token_is_the_default_when_the_map_has_no_star(github):
    with real_node({'token': SENTINEL, 'credentialMap': {'acme/*': 'tok-acme'}}) as inst:
        glb = inst.IGlobal
        assert glb.get_token('acme/api') == 'tok-acme'
        assert glb.get_token('other/repo') == SENTINEL
        assert glb.get_token(None) == SENTINEL
        assert glb.get_token(owner='zeta') == SENTINEL
        assert glb.auth_type_for('other/repo') == 'pat'
        assert {SENTINEL, 'tok-acme'} <= set(glb.secrets())
    assert github.calls == []


def test_the_node_app_is_the_default_when_the_map_has_no_star(github, rsa_private_key_pem):
    github.installations = {'beta/web': 22}
    with real_node({**app_config(rsa_private_key_pem), 'credentialMap': {'acme/*': 'tok-acme'}}) as inst:
        assert inst.IGlobal.get_token('acme/api') == 'tok-acme'
        assert inst.IGlobal.get_token('beta/web') == 'ghs_fake_22_1'
        assert inst.IGlobal.auth_type_for('beta/web') == 'app'
    assert claims(github.bearer_for('/repos/beta/web/installation'), rsa_private_key_pem)['iss'] == '111'


def test_with_a_map_an_incomplete_node_credential_still_fails_at_start():
    message = _begin_error({'authType': 'app', 'installationId': '5', 'credentialMap': {'acme/*': 'tok'}})
    assert message == 'tool_github: App ID, private key required for GitHub App auth'


def _begin_and_warning(cfg) -> tuple[str, list[str]]:
    """The beginGlobal error and the validateConfig warnings for ``cfg``."""
    return _begin_error(cfg), _validate_warnings(cfg)


def test_a_token_with_a_space_is_refused_as_any_such_token_without_the_value():
    message, warnings = _begin_and_warning({'credentialMap': {'*': '${not a name}', 'x/y': SENTINEL}})
    assert (
        message
        == 'tool_github: the credentialMap default entry must be a non-empty token without spaces or line breaks'
    )
    assert warnings == [message]
    assert SENTINEL not in message and 'not a name' not in message


def test_a_private_key_holding_dollar_brace_is_read_as_its_text_and_never_printed():
    # Not a PEM: refused as any malformed key is, naming the entry, never the text
    entry = {'appId': '1', 'privateKey': '${ROCKETRIDE_KEY}'}
    message, _ = _begin_and_warning({'credentialMap': {'acme/api': entry}})
    assert message.startswith('tool_github: the credentialMap entry for acme/api: ')
    assert 'placeholder' not in message and 'ROCKETRIDE_KEY' not in message


@pytest.mark.parametrize('raw', ['${ROCKETRIDE_GITHUB_MAP}', '${ROCKETRIDE_A {"*": "' + SENTINEL + '"}'])
def test_a_whole_map_text_that_is_not_json_names_only_a_line_and_column(raw):
    message, warnings = _begin_and_warning({'credentialMap': raw})
    assert message == 'tool_github: credentialMap is not valid JSON (line 1, column 1)'
    assert warnings == [message]


@pytest.mark.parametrize('token', [f'{SENTINEL}\nsecond-half', f'{SENTINEL} second-half', f'{SENTINEL}\tsecond-half'])
def test_a_node_token_with_inner_whitespace_fails_at_start_without_the_token(token):
    # The PAT branch's token is read beside a map only (without one the node holds none)
    message, warnings = _begin_and_warning({'token': token, 'credentialMap': {'acme/api': 'ghp_map'}})
    assert message == 'tool_github: token must not contain spaces or line breaks'
    assert warnings == [message]
    assert SENTINEL not in message
    assert 'second-half' not in message


def test_a_map_token_with_a_line_break_fails_at_start_without_the_token():
    message = _begin_error({'credentialMap': {'acme/api': f'{SENTINEL}\nsecond-half'}})
    assert message == (
        'tool_github: the credentialMap entry for acme/api must be a non-empty token without spaces or line breaks'
    )


def test_unknown_app_fields_are_counted_never_named(rsa_private_key_pem):
    entry = {'appId': '1', 'privateKey': rsa_private_key_pem, SENTINEL: 'x', 'installationID': '5'}
    message = _begin_error({'credentialMap': {'acme/api': entry}})
    assert message == (
        'tool_github: the credentialMap entry for acme/api has 2 unknown field(s); '
        'expected appId, privateKey and an optional installationId'
    )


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


def test_keys_that_differ_only_in_case_fail_at_start():
    message = _begin_error({'credentialMap': {'Acme/*': 'tok-1', 'acme/*': 'tok-2'}})
    assert message == 'tool_github: the credentialMap entry for owner acme appears twice (keys are not case sensitive)'


@pytest.mark.parametrize('raw', ['', '   ', {}, [], None])
def test_an_empty_map_means_the_nodes_connection(github, raw):
    # Empty as the service's credentials "when" reads a null: the node fetches its connection's
    # token, and reads none of its own
    with scoped_stubs({'credentialMap': raw}):
        from tool_github import node_config

        assert node_config.read_auth(flat_config({'credentialMap': raw})) == {'authType': 'pat', 'connection': True}
    # Only the forms the schema stores reach the node through the resolver: an absent
    # map or an empty one (the text forms are the parser's own case above).
    stored = None if isinstance(raw, str) and raw else raw
    with real_node({'credentialMap': stored, 'token': 'ghp_node'}) as inst:
        assert inst.IGlobal.credential_map is None
        assert inst.IGlobal.on_connection is True
        assert inst.IGlobal.get_token('a/b') == CONNECTION_TOKEN


def test_a_map_that_parses_to_no_rows_still_needs_the_node_token():
    # Not empty as the server reads it (JSON text of an empty object), so no connection: as before
    assert _begin_error({'credentialMap': '{}'}) == 'tool_github: token is required'


def test_validate_config_warns_with_the_start_message_without_raising():
    messages = _validate_warnings({'credentialMap': {'acme': SENTINEL}})
    assert len(messages) == 1
    assert messages[0].startswith('tool_github: credentialMap key 1 is not a repository (owner/repo)')


# ---------------------------------------------------------------------------
# GitHub App without installationId: the installation per repository
# ---------------------------------------------------------------------------


def test_app_without_installation_id_starts_without_a_request(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem)) as inst:
        assert inst.IGlobal.installation_id == ''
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


def test_map_app_entries_find_installations_with_their_own_app(github, rsa_private_key_pem):
    github.installations = {'beta/web': 22}
    credential_map = {'acme/*': app(rsa_private_key_pem, '111', '5'), 'beta/*': app(rsa_private_key_pem, '222')}
    with real_node({'credentialMap': credential_map}) as inst:
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_5_1'
        assert inst.IGlobal.get_token('beta/web') == 'ghs_fake_22_1'
    assert claims(github.bearer_for('/app/installations/5/access_tokens'), rsa_private_key_pem)['iss'] == '111'
    assert claims(github.bearer_for('/repos/beta/web/installation'), rsa_private_key_pem)['iss'] == '222'
    assert claims(github.bearer_for('/app/installations/22/access_tokens'), rsa_private_key_pem)['iss'] == '222'


@pytest.mark.parametrize('line_breaks', ['escaped', 'raw'])
def test_map_app_entries_given_as_json_text_work_like_objects(github, rsa_private_key_pem, line_breaks):
    # The canvas form edits every value as text, so an App entry arrives as its JSON text. A
    # value pasted into it may hold the PEM's line breaks in the string as they are.
    github.installations = {'beta/web': 22}
    text = json.dumps(app(rsa_private_key_pem, '222'))
    if line_breaks == 'raw':
        text = text.replace('\\n', '\n')
        assert '\n' in text
    credential_map = {'acme/*': json.dumps(app(rsa_private_key_pem, '111', '5')), 'beta/*': text}
    with real_node({'credentialMap': credential_map}) as inst:
        assert inst.IGlobal.get_token('acme/api') == 'ghs_fake_5_1'
        assert inst.IGlobal.get_token('beta/web') == 'ghs_fake_22_1'
    assert claims(github.bearer_for('/app/installations/22/access_tokens'), rsa_private_key_pem)['iss'] == '222'


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (
            '{"appId": "1", "privateKey": ' + SENTINEL,
            'the credentialMap entry for owner acme is not valid JSON (line 1',
        ),
        ('{"appId": "1", "extra": "' + SENTINEL + '"}', 'has 1 unknown field(s)'),
    ],
    ids=['not-json', 'unknown-field'],
)
def test_a_bad_app_entry_given_as_json_text_fails_at_start_without_echoing_it(value, expected):
    message = _begin_error({'credentialMap': {'acme/*': value}})
    assert expected in message
    assert SENTINEL not in message


def test_services_json_lets_the_canvas_edit_the_map_as_rows_with_a_masked_credential():
    # A free-form map of strings renders in the canvas with the form library's bare defaults
    # (a "newKey Key" label, an unlabeled value, an icon-less remove button): the canvas has
    # templates for lists but none for additional properties. Rows of two named columns use
    # the canvas's list templates and its secret widget, like tool_http_request's default
    # headers; the map is declared in the property model beside the auth selector.
    import importlib.util
    from pathlib import Path

    here = Path(__file__).resolve()
    spec = importlib.util.spec_from_file_location('_github_discovery', here.parents[1] / 'framework' / 'discovery.py')
    discovery = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discovery)
    services = discovery._parse_service_json(str(here.parents[2] / 'src' / 'nodes' / 'tool_github' / 'services.json'))
    definitions = services['propertyDefinitions']
    field = definitions['github.credentialMap']
    assert field['type'] == 'array'
    assert field['items'] == {'type': 'object', 'properties': ['github.credentialRepository', 'github.credentialValue']}
    assert field['default'] == []
    assert field['secret'] is True
    assert definitions['github.credentialRepository']['type'] == 'string'
    value = definitions['github.credentialValue']
    assert value['type'] == 'string'
    assert value['secret'] is True
    assert 'github.credentialMap' in services['properties']
    # The node's own credential is optional once a map serves the calls: the node checks it
    assert 'required' not in definitions['github.token']
    assert 'required' not in definitions['github.appId']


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
        glb.beginGlobal()
        installations = {'acme/api': '11', 'beta/web': '22'}
        expiries = {'11': [2000.0, 5000.0], '22': [3000.0]}
        minted = []

        def mint(app_id, pem, installation, session=None):
            minted.append(installation)
            return f'tok-{installation}-{len(minted)}', expiries[installation].pop(0)

        with (
            patch(
                'tool_github.credentials.github_client.find_repo_installation',
                side_effect=lambda a, p, r, session=None: installations[r],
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
        glb.beginGlobal()
        expiries = iter([2000.0, 3000.0, 4000.0])
        minted = []

        def mint(app_id, pem, installation, session=None):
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


def test_map_entries_keep_their_own_token_caches(github, rsa_private_key_pem):
    credential_map = {'acme/*': app(rsa_private_key_pem, '111', '5'), 'beta/*': app(rsa_private_key_pem, '111', '5')}
    with real_node({'credentialMap': credential_map}) as inst:
        inst.IGlobal.get_token('acme/api')
        inst.IGlobal.get_token('acme/web')
        inst.IGlobal.get_token('beta/web')
        inst.IGlobal.get_token('beta/api')
    # One token per entry, each reused within its entry.
    assert len(github.requests_to('/app/installations/5/access_tokens')) == 2


def test_secrets_cover_every_credential_and_minted_token(github, rsa_private_key_pem):
    github.installations = {'beta/web': 22}
    credential_map = {'acme/payments': SENTINEL, 'beta/*': app(rsa_private_key_pem, '222'), '*': 'tok-default'}
    with real_node({'credentialMap': credential_map}) as inst:
        inst.IGlobal.get_token('beta/web')
        secrets = set(inst.IGlobal.secrets())
    assert {SENTINEL, 'tok-default', rsa_private_key_pem.strip(), 'ghs_fake_22_1'} <= secrets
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
@pytest.mark.parametrize('mapped', [False, True])
def test_zero_app_ids_are_invalid_instead_of_missing_or_auto_discovered(rsa_private_key_pem, field, value, mapped):
    cfg = app_config(rsa_private_key_pem, **{field: value})
    if mapped:
        cfg.pop('authType')
        cfg = {'credentialMap': {'acme/api': cfg}}
    message = _begin_error(cfg)
    assert 'greater than zero' in message
    assert 'required' not in message


def test_app_client_id_is_still_accepted(github, rsa_private_key_pem):
    with real_node(app_config(rsa_private_key_pem, appId='Iv1.client-id')) as inst:
        assert inst.IGlobal.app_id == 'Iv1.client-id'
    assert github.calls == []


@pytest.mark.parametrize('repo', ['acme/api/', '/acme/api', 'acme/../api', 'acme//api', 'acme', SENTINEL, 0])
def test_invalid_default_repository_is_refused_at_start_without_echoing_it(github, repo):
    message = _begin_error({'token': 'tok-default', 'defaultRepo': repo})
    assert message == 'tool_github: defaultRepo must be a repository in owner/repo form'
    assert github.calls == []


def test_default_repository_is_stripped_and_used_for_routing(github):
    with real_node({'credentialMap': {'acme/api': 'tok-exact'}, 'defaultRepo': ' acme/api '}) as inst:
        assert inst._options().default_repo == 'acme/api'
        assert inst.IGlobal.get_token(inst._options().default_repo) == 'tok-exact'
