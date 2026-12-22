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

"""A consent refusal: the question it carries (``consent``) and its two reasons, read as the TypeScript SDK reads them."""

from rocketride.core.exceptions import DAPException

#: A use as the server's question lists it.
USE = {
    'node': 'store_1',
    'title': 'Docs store',
    'provider': 'rocketride.qdrant',
    'type': 'qdrant',
    'label': 'Qdrant',
    'name': 'Docs',
    'level': 'team',
    'connectionId': 'row-team',
    'settings': {'collection': 'docs'},
    'platformNode': True,
    'pipe': 'a.pipe',
    'answerable': False,
    'granted': False,
}

#: The question a refusal carries.
CONSENT = {
    'subject': {
        'kind': 'app',
        'publisherOrgId': 'org-pub',
        'publisher': 'pubdev',
        'name': 'pubdev.helper',
        'version': 2,
    },
    'uses': [
        USE,
        {
            **USE,
            'node': 'store_2',
            'name': 'Mine',
            'level': 'user',
            'connectionId': 'row-1',
            'answerable': True,
            'granted': True,
        },
    ],
}

#: Its missing entry.
ENTRY = {
    'node': 'store_1',
    'type': 'qdrant',
    'label': 'Qdrant',
    'name': 'Docs',
    'reason': 'admin_consent_needed',
    'level': 'team',
    'pipe': 'a.pipe',
    'text': "Docs (your team's) needs an admin's approval for this agent",
}


def _packet(consent=CONSENT):
    """A consent refusal's packet, as the server sends it."""
    return {'message': 'The agent needs consent', 'code': 'TASK_AUTH_REQUIRED', 'consent': consent, 'missing': [ENTRY]}


def _consent(err):
    """The question an exception carries, read the same way whether or not the class declares it."""
    return getattr(err, 'consent', None)


def test_a_consent_refusal_carries_the_question_with_every_use():
    assert _consent(DAPException(_packet())) == CONSENT


def test_a_missing_entry_keeps_the_consent_reason_and_its_pipeline_file():
    assert DAPException(_packet()).missing == (ENTRY,)


def test_a_question_that_is_not_one_and_each_use_that_is_not_one_are_left_out():
    assert _consent(DAPException(_packet('nope'))) is None
    assert _consent(DAPException(_packet({'uses': []}))) is None
    kept = _consent(DAPException(_packet({**CONSENT, 'uses': [USE, {'node': 'x'}, 'no']})))
    assert kept is not None and kept['uses'] == [USE]


def test_any_other_refusal_carries_no_question():
    assert _consent(DAPException({'message': 'no', 'code': 'TASK_AUTH_REQUIRED', 'missing': []})) is None


def test_a_use_that_now_wants_more_keeps_what_was_granted_before():
    """A use an earlier grant allowed with other settings carries them (``grantedSettings``), typed as optional."""
    from rocketride.types import ConsentUse

    wider = {**USE, 'settings': {'collection': 'payroll'}, 'grantedSettings': {'collection': 'docs'}}
    err = DAPException(_packet({**CONSENT, 'uses': [wider]}))

    assert _consent(err)['uses'][0]['grantedSettings'] == {'collection': 'docs'}
    assert 'grantedSettings' in ConsentUse.__optional_keys__


def test_a_use_a_request_waits_for_keeps_that_request():
    """A use a member already asked the admins for carries the request (``requested``), typed as optional."""
    from rocketride.types import ConsentRequested, ConsentUse

    requested = {'at': '2026-12-20T09:30:00Z', 'of': 'team'}
    err = DAPException(_packet({**CONSENT, 'uses': [{**USE, 'requested': requested}]}))

    assert _consent(err)['uses'][0]['requested'] == requested
    assert 'requested' in ConsentUse.__optional_keys__
    assert set(ConsentRequested.__annotations__) == {'at', 'of'}
