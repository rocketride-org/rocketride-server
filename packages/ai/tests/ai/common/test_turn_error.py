# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""How a failed call is typed for a client: a value its connection does not allow is the caller's, not the provider's."""

from __future__ import annotations

from rocketlib import CredentialRefused

from ai.common.llm_base import _answer_error
from ai.common.llm_tools import MediaInputUnsupported, MediaTooLarge, MediaUnreadable
from ai.common.util import EmptyResponseError


def test_a_turn_its_connection_does_not_allow_is_answered_not_allowed_in_the_servers_words():
    refused = CredentialRefused("Prod (your team's) does not allow gpt-5", 'not_allowed')

    error = _answer_error(refused, 'OpenAI')

    assert (error.code, error.reason, error.message) == (
        'invalid_request',
        'not_allowed',
        "Prod (your team's) does not allow gpt-5",
    )


def test_another_refusal_of_the_credential_is_still_the_providers_failure():
    error = _answer_error(
        CredentialRefused('the node has no connection of this type in this run', 'unavailable'), 'OpenAI'
    )

    assert error.code == 'provider_error' and 'CredentialRefused' in error.message


def test_media_its_model_does_not_take_is_an_invalid_request_naming_the_kind_and_the_model():
    error = _answer_error(MediaInputUnsupported('image', 'gpt-oss-20b'), 'OpenAI')

    assert error.code == 'invalid_request' and "'gpt-oss-20b' does not take image" in error.message


def test_a_media_file_that_cannot_be_read_or_is_too_large_is_an_invalid_request():
    unreadable = _answer_error(MediaUnreadable('image', '.tmp/x.png', 'there is no such file'), 'OpenAI')
    too_large = _answer_error(MediaTooLarge('image', '.tmp/x.png', 20, 10), 'OpenAI')

    assert (unreadable.code, too_large.code) == ('invalid_request', 'invalid_request')
    assert "'.tmp/x.png' cannot be read: there is no such file" in unreadable.message
    assert '20 bytes' in too_large.message and 'at most 10 bytes' in too_large.message


def test_a_reply_the_output_budget_ran_out_on_keeps_our_sentence_naming_the_setting():
    error = _answer_error(EmptyResponseError('model returned no text; Raise modelOutputTokens (now 4096)'), 'OpenAI')

    assert error.code == 'provider_error' and 'modelOutputTokens' in error.message


def test_a_provider_failure_names_only_its_kind():
    error = _answer_error(RuntimeError('https://api.example.com/v1 key sk-123 refused'), 'OpenAI')

    assert error.message == 'the model provider call failed (RuntimeError)'
