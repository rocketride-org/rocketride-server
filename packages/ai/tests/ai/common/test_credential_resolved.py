# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A credential that holds a placeholder fails with a sentence saying it is never filled.

Nothing fills a ${...} in a pipeline, so without this check the placeholder text goes
to the provider as the key and the user reads "Incorrect API key provided" instead of
what is wrong.
"""

import pytest

from ai.common.config import UnresolvedCredentialError, check_credential_resolved, warn_if_credential_unresolved


@pytest.mark.parametrize('value', ['sk-live-key', '', None, 42, {'nested': '${ROCKETRIDE_X}'}])
def test_a_written_or_absent_value_passes(value):
    check_credential_resolved('llm_openai', 'apikey', value)


def test_a_placeholder_says_it_is_never_filled_and_to_enter_the_key():
    with pytest.raises(ValueError) as caught:
        check_credential_resolved('llm_openai', 'apikey', '${ROCKETRIDE_OPENAI_KEY}')

    message = str(caught.value)
    assert message == (
        'llm_openai: apikey is set to ${ROCKETRIDE_OPENAI_KEY}, a placeholder that is never filled. '
        'Enter the key itself in the node settings or in its connection.'
    )
    # The engine splits error text on '*', which would cut the message short.
    assert '*' not in message


def test_a_placeholder_inside_a_longer_value_is_caught():
    with pytest.raises(
        ValueError, match=r'apikey is set to \$\{ROCKETRIDE_KEY_PART\}, a placeholder that is never filled'
    ):
        check_credential_resolved('embedding_openai', 'apikey', 'sk-${ROCKETRIDE_KEY_PART}')


def test_a_placeholder_of_any_name_is_caught():
    with pytest.raises(ValueError, match=r'apikey is set to \$\{OPENAI_API_KEY\}, a placeholder that is never filled'):
        check_credential_resolved('llm_openai', 'apikey', '${OPENAI_API_KEY}')


def test_the_error_is_an_unresolved_credential_error():
    with pytest.raises(UnresolvedCredentialError, match='a placeholder that is never filled'):
        check_credential_resolved('llm_nebius', 'apikey', '${ROCKETRIDE_NEBIUS_KEY}')


def test_the_error_is_a_value_error_so_existing_handlers_still_catch_it():
    with pytest.raises(ValueError):
        check_credential_resolved('llm_openai', 'apikey', '${ROCKETRIDE_OPENAI_KEY}')


def test_a_save_time_check_warns_and_says_to_skip_the_probe(monkeypatch):
    import ai.common.config as config_module

    warned = []
    monkeypatch.setattr(config_module, 'warning', warned.append)

    assert warn_if_credential_unresolved('llm_openai', 'apikey', '${ROCKETRIDE_OPENAI_KEY}') is True
    assert warned and 'apikey is set to ${ROCKETRIDE_OPENAI_KEY}, a placeholder that is never filled' in warned[0]


def test_a_save_time_check_lets_a_written_key_through(monkeypatch):
    import ai.common.config as config_module

    warned = []
    monkeypatch.setattr(config_module, 'warning', warned.append)

    assert warn_if_credential_unresolved('llm_openai', 'apikey', 'sk-live-key') is False
    assert warned == []
