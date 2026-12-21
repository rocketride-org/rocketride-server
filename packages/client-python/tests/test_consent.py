# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Unit tests for ConsentApi: the ``rrext_consent`` subcommand each method sends and the shape it returns, as the TypeScript SDK's."""

import pytest

from rocketride import RocketRideClient
from rocketride.consent import ConsentApi
from rocketride.types import ConsentQuestion, ConsentRecord, ConsentUseAnswer

#: The subject a question names.
SUBJECT = {
    'kind': 'pipeline',
    'publisherOrgId': 'org-pub',
    'publisher': 'pubdev',
    'name': 'pubdev.docBrain',
    'version': 3,
}

#: One use, as an answer sends it back.
USE: ConsentUseAnswer = {
    'type': 'qdrant',
    'name': 'Docs',
    'connectionId': 'row-1',
    'settings': {'collection': 'docs'},
    'node': 'store_1',
    'provider': 'rocketride.qdrant',
    'platformNode': True,
}

#: A record, as list, answer and request answer it.
RECORD: ConsentRecord = {
    'id': 'c1',
    'state': 'granted',
    'owner': {'kind': 'user', 'id': 'user-1', 'name': 'Ada'},
    'subject': SUBJECT,
    'uses': [USE],
    'requestedBy': None,
    'answeredBy': 'user-1',
    'createdAt': '2026-12-20T10:00:00Z',
    'updatedAt': '2026-12-20T10:00:00Z',
}


class FakeClient:
    """Async fake whose ``call`` records the command and kwargs and answers a fixed body."""

    def __init__(self, body):
        self.body = body
        self.calls = []

    async def call(self, command, **kwargs):
        """Record the call and return the body."""
        self.calls.append((command, kwargs))
        return self.body


@pytest.mark.asyncio
async def test_answer_sends_the_subject_the_scope_and_the_uses():
    fake = FakeClient({'grants': [RECORD], 'refused': []})
    assert await ConsentApi(fake).answer(SUBJECT, [USE], scope='publisher') == {'grants': [RECORD], 'refused': []}
    assert fake.calls == [
        ('rrext_consent', {'subcommand': 'answer', 'subject': SUBJECT, 'scope': 'publisher', 'uses': [USE]})
    ]


@pytest.mark.asyncio
async def test_answer_allows_this_agent_alone_unless_told_otherwise():
    fake = FakeClient({})
    assert await ConsentApi(fake).answer(SUBJECT, [USE]) == {'grants': [], 'refused': []}
    assert fake.calls == [
        ('rrext_consent', {'subcommand': 'answer', 'subject': SUBJECT, 'scope': 'subject', 'uses': [USE]})
    ]


@pytest.mark.asyncio
async def test_answer_for_a_question_sends_back_each_use_the_person_may_answer_for():
    question: ConsentQuestion = {
        'subject': SUBJECT,
        'uses': [
            {**USE, 'title': 'Docs store', 'label': 'Qdrant', 'level': 'user', 'answerable': True, 'granted': False},
            {**USE, 'connectionId': 'row-team', 'level': 'team', 'answerable': False, 'granted': False},
            {**USE, 'connectionId': 'row-2', 'level': 'user', 'answerable': True, 'granted': True},
        ],
    }
    subject, uses = ConsentApi.answer_for(question)
    fake = FakeClient({})
    await ConsentApi(fake).answer(subject, uses)
    assert fake.calls == [
        (
            'rrext_consent',
            {
                'subcommand': 'answer',
                'subject': SUBJECT,
                'scope': 'subject',
                'uses': [
                    {
                        'type': 'qdrant',
                        'name': 'Docs',
                        'connectionId': 'row-1',
                        'settings': {'collection': 'docs'},
                        'node': 'store_1',
                        'title': 'Docs store',
                        'label': 'Qdrant',
                        'provider': 'rocketride.qdrant',
                        'platformNode': True,
                    }
                ],
            },
        )
    ]


def test_answer_for_sends_back_the_code_of_a_node_that_is_not_a_platform_node():
    """An answer covers that code of the node alone: the question's version and digest go back with the use."""
    custom = {**USE, 'provider': 'acme.store', 'platformNode': False, 'nodeVersion': 2, 'nodeSha256': 'a' * 64}
    question: ConsentQuestion = {
        'subject': SUBJECT,
        'uses': [{**custom, 'level': 'user', 'answerable': True, 'granted': False}],
    }

    _, [use] = ConsentApi.answer_for(question)

    assert (use.get('nodeVersion'), use.get('nodeSha256')) == (2, 'a' * 64)


@pytest.mark.asyncio
async def test_request_sends_the_subject_and_the_uses_for_an_admin():
    waiting = {**RECORD, 'state': 'waiting', 'requestedBy': 'user-1', 'answeredBy': None}
    fake = FakeClient({'requests': [waiting], 'refused': []})
    assert await ConsentApi(fake).request(SUBJECT, [USE]) == {'requests': [waiting], 'refused': []}
    assert fake.calls == [('rrext_consent', {'subcommand': 'request', 'subject': SUBJECT, 'uses': [USE]})]


@pytest.mark.asyncio
async def test_list_returns_the_grants_and_the_waiting_requests():
    fake = FakeClient({'grants': [RECORD]})
    assert await ConsentApi(fake).list() == {'grants': [RECORD], 'requests': []}
    assert fake.calls == [('rrext_consent', {'subcommand': 'list'})]


@pytest.mark.asyncio
async def test_revoke_and_refuse_send_the_record():
    fake = FakeClient({'id': 'c1', 'revoked': True})
    await ConsentApi(fake).revoke('c1')
    await ConsentApi(fake).refuse('c2')
    assert fake.calls == [
        ('rrext_consent', {'subcommand': 'revoke', 'id': 'c1'}),
        ('rrext_consent', {'subcommand': 'refuse', 'id': 'c2'}),
    ]


@pytest.mark.asyncio
async def test_revoke_returns_how_many_live_runs_the_revoke_ended():
    fake = FakeClient({'id': 'c1', 'revoked': True, 'ended': 1})
    assert await ConsentApi(fake).revoke('c1') == {'id': 'c1', 'revoked': True, 'ended': 1}


def test_it_is_the_client_namespace_client_consent():
    client = RocketRideClient.__new__(RocketRideClient)
    assert isinstance(client.consent, ConsentApi)
    assert client.consent is client.consent


def test_a_record_names_who_asked_by_their_display_name():
    """``requestedByName`` rides a record beside ``requestedBy`` (None when nobody asked), typed as optional."""
    assert 'requestedByName' in ConsentRecord.__optional_keys__
    named: ConsentRecord = {**RECORD, 'requestedBy': 'user-7', 'requestedByName': 'Member Mo'}
    assert (named['requestedBy'], named['requestedByName']) == ('user-7', 'Member Mo')
