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

"""Unit tests for AccountApi: the request each call sends and what it returns (invites, Desktop, requests, inbox)."""

import pytest

from rocketride.account import AccountApi

INVITED = {
    'userId': 'user-1',
    'displayName': 'Ben Lee',
    'email': 'ben@acme.test',
    'role': 'member',
    'status': 'pending',
    'devTeamId': 'team-1',
}
TEAMS = [{'teamId': 'team-1', 'permissions': ['task.control']}]
INVITE_ARGS = {'email': 'ben@acme.test', 'given_name': 'Ben', 'family_name': 'Lee', 'role': 'member'}
WIRE_ARGS = {'email': 'ben@acme.test', 'givenName': 'Ben', 'familyName': 'Lee', 'role': 'member'}


class FakeClient:
    """Async fake whose ``call`` records the command and kwargs it receives."""

    def __init__(self, reply=INVITED):
        self.calls = []
        self.reply = reply

    async def call(self, command, **kwargs):
        """Record the call and return the reply it was given (a server invite result by default)."""
        self.calls.append((command, kwargs))
        return self.reply


@pytest.mark.asyncio
async def test_invite_sends_teams_and_dev_team_and_returns_member():
    """invite() forwards teamAssignments and devTeamId and returns the server's member."""
    fake = FakeClient()
    member = await AccountApi(fake).invite('org-1', **INVITE_ARGS, team_assignments=TEAMS, dev_team_id='team-1')
    assert fake.calls == [
        (
            'rrext_account_members',
            {'subcommand': 'invite', 'orgId': 'org-1', **WIRE_ARGS, 'teamAssignments': TEAMS, 'devTeamId': 'team-1'},
        )
    ]
    assert member == INVITED


@pytest.mark.asyncio
async def test_invite_without_teams_sends_only_the_basics():
    """Leaving the optional arguments out sends the same request as before."""
    fake = FakeClient()
    await AccountApi(fake).invite('org-1', **INVITE_ARGS)
    assert fake.calls == [('rrext_account_members', {'subcommand': 'invite', 'orgId': 'org-1', **WIRE_ARGS})]


@pytest.mark.asyncio
async def test_invite_member_sends_the_same_request_and_returns_none():
    """The deprecated invite_member() still works and still returns None."""
    fake = FakeClient()
    result = await AccountApi(fake).invite_member('org-1', **INVITE_ARGS, team_assignments=TEAMS, dev_team_id='team-1')
    assert fake.calls[0][1]['devTeamId'] == 'team-1'
    assert result is None


@pytest.mark.asyncio
async def test_set_default_org_and_resend_invite_send_the_typescript_requests():
    """set_default_org() and resend_invite() send what TypeScript's setDefaultOrg/resendInvite send, and return None."""
    fake = FakeClient()
    api = AccountApi(fake)
    assert await api.set_default_org('org-1') is None
    assert await api.resend_invite('org-1', 'user-1') is None
    assert fake.calls == [
        ('rrext_account_me', {'subcommand': 'set_default_org', 'orgId': 'org-1'}),
        ('rrext_account_members', {'subcommand': 'resend_invite', 'orgId': 'org-1', 'userId': 'user-1'}),
    ]


@pytest.mark.asyncio
async def test_update_org_name_forwards_its_timeout_to_the_call():
    """update_org_name() sends what TypeScript's updateOrgName sends and hands its timeout to call()."""
    fake = FakeClient({})
    assert await AccountApi(fake).update_org_name('org-1', 'Acme', timeout=5000) is None
    assert fake.calls == [
        ('rrext_account_org', {'subcommand': 'update', 'orgId': 'org-1', 'name': 'Acme', 'timeout': 5000})
    ]


REQUEST = {'id': 'req-1', 'appId': 'pub.paid', 'status': 'open'}
INBOX = {'lines': [{'key': 'team_joined:team-1', 'kind': 'team_joined', 'at': 100}]}
LAYOUT = {'version': 1, 'rev': 3, 'groups': [{'id': 'mine', 'name': 'My apps', 'collapsed': False, 'apps': []}]}


@pytest.mark.asyncio
async def test_set_desktop_sends_the_layout_and_rev_and_returns_the_new_rev():
    """set_desktop() sends what TypeScript's setDesktop sends and returns only the new rev."""
    fake = FakeClient({'updated': True, 'rev': 4})
    result = await AccountApi(fake).set_desktop(LAYOUT, 3)
    assert fake.calls == [('rrext_account_me', {'subcommand': 'set_desktop', 'layout': LAYOUT, 'rev': 3})]
    assert result == {'rev': 4}


@pytest.mark.asyncio
async def test_get_inbox_sends_the_org_and_returns_the_reply():
    """get_inbox() sends what TypeScript's getInbox sends and returns the reply unchanged."""
    fake = FakeClient(INBOX)
    result = await AccountApi(fake).get_inbox('org-1')
    assert fake.calls == [('rrext_account_me', {'subcommand': 'inbox', 'orgId': 'org-1'})]
    assert result == INBOX


@pytest.mark.asyncio
async def test_ask_for_app_sends_the_app_and_returns_the_request():
    """ask_for_app() sends what TypeScript's askForApp sends and unwraps ``request``."""
    fake = FakeClient({'request': REQUEST})
    result = await AccountApi(fake).ask_for_app('org-1', 'pub.paid')
    assert fake.calls == [
        ('rrext_account_members', {'subcommand': 'request_ask', 'orgId': 'org-1', 'appId': 'pub.paid'})
    ]
    assert result == REQUEST


@pytest.mark.asyncio
async def test_cancel_app_request_sends_the_request_id_and_returns_none():
    """cancel_app_request() sends what TypeScript's cancelAppRequest sends and returns None."""
    fake = FakeClient({'cancelled': True})
    result = await AccountApi(fake).cancel_app_request('org-1', 'req-1')
    assert fake.calls == [
        ('rrext_account_members', {'subcommand': 'request_cancel', 'orgId': 'org-1', 'requestId': 'req-1'})
    ]
    assert result is None


@pytest.mark.asyncio
async def test_list_my_app_requests_sends_the_org_and_returns_the_requests():
    """list_my_app_requests() sends what TypeScript's listMyAppRequests sends and unwraps ``requests``."""
    fake = FakeClient({'requests': [REQUEST]})
    result = await AccountApi(fake).list_my_app_requests('org-1')
    assert fake.calls == [('rrext_account_members', {'subcommand': 'request_list_mine', 'orgId': 'org-1'})]
    assert result == [REQUEST]


@pytest.mark.asyncio
async def test_list_app_requests_sends_the_org_and_returns_the_requests():
    """list_app_requests() sends what TypeScript's listAppRequests sends and unwraps ``requests``."""
    fake = FakeClient({'requests': [REQUEST]})
    result = await AccountApi(fake).list_app_requests('org-1')
    assert fake.calls == [('rrext_account_members', {'subcommand': 'request_list', 'orgId': 'org-1'})]
    assert result == [REQUEST]


@pytest.mark.asyncio
async def test_decline_app_request_sends_the_request_id_and_returns_the_request():
    """decline_app_request() sends what TypeScript's declineAppRequest sends and unwraps ``request``."""
    fake = FakeClient({'request': REQUEST})
    result = await AccountApi(fake).decline_app_request('org-1', 'req-1')
    assert fake.calls == [
        ('rrext_account_members', {'subcommand': 'request_decline', 'orgId': 'org-1', 'requestId': 'req-1'})
    ]
    assert result == REQUEST


@pytest.mark.asyncio
async def test_the_request_lists_answer_empty_when_the_reply_has_none():
    """Both request lists answer [] when the reply carries no ``requests``, as the TypeScript calls do."""
    api = AccountApi(FakeClient({}))
    assert await api.list_my_app_requests('org-1') == []
    assert await api.list_app_requests('org-1') == []
