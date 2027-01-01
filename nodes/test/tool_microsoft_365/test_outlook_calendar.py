# =============================================================================
# RocketRide Engine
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

"""
Focused tier/body-shape tests for the Outlook Calendar service.

Real ``IInstance`` method calls with only the HTTP layer
(``graph_client._urlopen``) mocked, mirroring
``test_outlook_mail_guards.py``'s bootstrap.
"""

from __future__ import annotations

import io
import json
import sys
import types
import urllib.error
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

import pytest

_TEST_DIR = Path(__file__).resolve().parents[2]  # nodes/test -> nodes
_REPO_ROOT = _TEST_DIR.parent
_NODES_SRC = _TEST_DIR / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

# Self-sufficient bootstrap (same technique as test_outlook_mail_guards.py /
# test_onedrive_invite_gate.py): stub the engine runtime modules the
# outlook_calendar package imports (depends/rocketlib/ai.common.config), but
# load the *real* ai.common.utils.tool_args module directly by file path —
# it has no heavy deps (json/typing/rocketlib.warning only) — so
# normalize_tool_input/require_str/etc. behave exactly as in production
# instead of returning MagicMocks.
_added = []
for _name in ('depends', 'rocketlib', 'ai', 'ai.common'):
    if _name not in sys.modules:
        _stub = types.ModuleType(_name)
        if _name == 'depends':
            _stub.depends = lambda *a, **k: None
        if _name == 'rocketlib':
            _stub.IInstanceBase = object
            _stub.IGlobalBase = object
            _stub.OPEN_MODE = types.SimpleNamespace(CONFIG='CONFIG')
            _stub.warning = lambda *a, **k: None
            _stub.tool_function = lambda **kw: lambda f: f
        sys.modules[_name] = _stub
        _added.append(_name)

if 'ai.common.utils' not in sys.modules:
    _tool_args_path = _REPO_ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'tool_args.py'
    _spec = spec_from_file_location('ai.common.utils.tool_args', _tool_args_path)
    _tool_args = module_from_spec(_spec)
    sys.modules['ai.common.utils.tool_args'] = _tool_args
    _spec.loader.exec_module(_tool_args)
    _utils_mod = types.ModuleType('ai.common.utils')
    for _n in (
        'normalize_tool_input',
        'optional_str',
        'optional_str_list',
        'optional_bool',
        'require_str',
        'require_str_list',
        'int_arg',
    ):
        setattr(_utils_mod, _n, getattr(_tool_args, _n))
    sys.modules['ai.common.utils'] = _utils_mod
    _added.append('ai.common.utils')
    _added.append('ai.common.utils.tool_args')

_fresh_nodes = 'nodes' not in sys.modules
from nodes.tool_microsoft_365 import graph_client as gc  # noqa: E402
from nodes.tool_microsoft_365.outlook_calendar import client as occ  # noqa: E402
from nodes.tool_microsoft_365.outlook_calendar.IInstance import IInstance  # noqa: E402

# Capture these from the *same* dotted-loaded nodes.core.microsoft_access module
# that IInstance.py itself imported from (identical import path -> identical
# MicrosoftAccessError class object), rather than re-importing the file under a
# bare module name afterward — a second load would mint a distinct class object
# that pytest.raises(MicrosoftAccessError) below could never match against
# exceptions raised inside IInstance.py.
from nodes.core.microsoft_access import MicrosoftAccessError, OUTLOOK_CALENDAR, resolve_microsoft_access  # noqa: E402

for _name in _added:
    sys.modules.pop(_name, None)
if _fresh_nodes:
    for _name in [k for k in list(sys.modules) if k == 'nodes' or k.startswith('nodes.')]:
        sys.modules.pop(_name, None)


def _resp(body: dict, status: int = 200):
    m = mock.MagicMock()
    m.read.return_value = json.dumps(body).encode()
    m.status = status
    m.headers = {}
    m.__enter__ = lambda s: s
    m.__exit__ = lambda s, *a: False
    return m


def _http_error(status: int, body: dict | None = None):
    payload = io.BytesIO(json.dumps({'error': body or {}}).encode())
    return urllib.error.HTTPError('u', status, 'err', {}, payload)


def _instance(*, tier: str) -> IInstance:
    inst = IInstance()
    cfg = {'outlookCalendarAccess': tier}
    access = resolve_microsoft_access(cfg, OUTLOOK_CALENDAR)
    auth = mock.MagicMock()
    auth.token.return_value = 'TOK'
    # The control's access (its configured tier and gates), resolved once at its start
    inst.IGlobal = types.SimpleNamespace(
        auth=auth, cfg={}, acting='', access=access, signin=None, signed_in=True, renew=lambda server: None, server=None
    )
    # The binding checked the control's scopes against the grant
    inst.__dict__['_graph_scopes_checked'] = True
    return inst


class TestReadonlyBlocksWrite:
    def test_readonly_blocks_create_event(self):
        # (a) readonly tier blocks a write-class tool via require_write.
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.outlook_calendar_create_event(
                {'subject': 'Sync', 'start': '2026-08-11T14:00:00', 'end': '2026-08-11T14:30:00'}
            )


class TestCreateEventBodyShape:
    def test_create_event_posts_correct_body_shape(self):
        # (b) create_event POSTs the {subject, start, end, attendees} shape,
        # wrapping plain-string start/end and mapping attendee emails.
        inst = _instance(tier='write')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'id': 'e1'})) as u:
            out = inst.outlook_calendar_create_event(
                {
                    'subject': 'Sync',
                    'start': '2026-08-11T14:00:00',
                    'end': '2026-08-11T14:30:00',
                    'attendees': ['alex@contoso.com', 'sam@contoso.com'],
                    'location': 'Room 1',
                }
            )
            assert out == {'id': 'e1'}
            req = u.call_args[0][0]
            assert req.get_method() == 'POST'
            assert req.full_url.endswith('/events')
            body = json.loads(req.data)
            assert body['subject'] == 'Sync'
            assert body['start'] == {'dateTime': '2026-08-11T14:00:00', 'timeZone': 'UTC'}
            assert body['end'] == {'dateTime': '2026-08-11T14:30:00', 'timeZone': 'UTC'}
            assert body['attendees'] == [
                {'emailAddress': {'address': 'alex@contoso.com'}, 'type': 'required'},
                {'emailAddress': {'address': 'sam@contoso.com'}, 'type': 'required'},
            ]
            assert body['location'] == {'displayName': 'Room 1'}

    def test_create_event_uses_specific_calendar(self):
        inst = _instance(tier='write')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'id': 'e1'})) as u:
            inst.outlook_calendar_create_event(
                {
                    'subject': 'Sync',
                    'start': '2026-08-11T14:00:00',
                    'end': '2026-08-11T14:30:00',
                    'calendar': 'cal-2',
                }
            )
            req = u.call_args[0][0]
            assert '/calendars/cal-2/events' in req.full_url


class TestRespondEnumValidation:
    def test_respond_rejects_invalid_response_enum(self):
        # (c) respond rejects an invalid response value with a clear error.
        inst = _instance(tier='write')
        with pytest.raises(ValueError, match='response'):
            inst.outlook_calendar_respond({'event_id': 'e1', 'response': 'maybe'})

    def test_respond_accepts_valid_enum(self):
        inst = _instance(tier='write')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({})) as u:
            out = inst.outlook_calendar_respond({'event_id': 'e1', 'response': 'accept'})
            assert out == {'responded': 'e1', 'response': 'accept'}
            req = u.call_args[0][0]
            assert req.full_url.endswith('/events/e1/accept')

    def test_respond_requires_response(self):
        inst = _instance(tier='write')
        with pytest.raises(ValueError, match='required'):
            inst.outlook_calendar_respond({'event_id': 'e1'})

    def test_respond_blocked_for_readonly_tier(self):
        inst = _instance(tier='readonly')
        with pytest.raises(MicrosoftAccessError, match='read-only'):
            inst.outlook_calendar_respond({'event_id': 'e1', 'response': 'accept'})


class TestListEvents:
    def test_list_events_exposes_next_link(self):
        inst = _instance(tier='readonly')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'value': [], '@odata.nextLink': 'https://next'})):
            out = inst.outlook_calendar_list_events({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
            assert out == {'events': [], 'next_link': 'https://next'}

    def test_list_events_next_link_is_none_on_last_page(self):
        inst = _instance(tier='readonly')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'value': []})):
            out = inst.outlook_calendar_list_events({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
            assert out['next_link'] is None


class TestFindMeetingTimes:
    @pytest.mark.parametrize(
        'partial', [{'window_start': '2026-08-11T09:00:00'}, {'window_end': '2026-08-11T17:00:00'}]
    )
    def test_partial_window_is_rejected_not_ignored(self, partial):
        inst = _instance(tier='readonly')
        with mock.patch.object(gc, '_urlopen') as u:
            with pytest.raises(ValueError, match='window_start.*window_end'):
                inst.outlook_calendar_find_meeting_times({'attendees': ['a@contoso.com'], **partial})
            u.assert_not_called()

    def test_full_window_sets_time_constraint(self):
        inst = _instance(tier='readonly')
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'meetingTimeSuggestions': []})) as u:
            inst.outlook_calendar_find_meeting_times(
                {
                    'attendees': ['a@contoso.com'],
                    'window_start': '2026-08-11T09:00:00',
                    'window_end': '2026-08-11T17:00:00',
                }
            )
            body = json.loads(u.call_args[0][0].data)
            assert body['timeConstraint']['timeslots'][0]['start']['dateTime'] == '2026-08-11T09:00:00'


class TestDeltaSync:
    def test_delta_sync_with_delta_link_gets_that_absolute_url(self):
        # (d) a caller-provided delta_link is GETed directly, not rebuilt from start/end.
        inst = _instance(tier='readonly')
        absolute_url = 'https://graph.microsoft.com/v1.0/me/calendarView/delta?$deltatoken=abc123'
        with mock.patch.object(
            gc, '_urlopen', return_value=_resp({'value': [], '@odata.deltaLink': absolute_url})
        ) as u:
            out = inst.outlook_calendar_delta_sync({'delta_link': absolute_url})
            assert out == {'events': [], 'delta_link': absolute_url, 'next_link': None}
            req = u.call_args[0][0]
            assert req.full_url == absolute_url
            assert req.get_method() == 'GET'

    def test_delta_sync_first_call_uses_start_end_params(self):
        inst = _instance(tier='readonly')
        with mock.patch.object(
            gc, '_urlopen', return_value=_resp({'value': [], '@odata.deltaLink': 'https://graph.microsoft.com/d'})
        ) as u:
            out = inst.outlook_calendar_delta_sync({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
            assert out == {'events': [], 'delta_link': 'https://graph.microsoft.com/d', 'next_link': None}
            req = u.call_args[0][0]
            assert '/calendarView/delta' in req.full_url
            assert 'startDateTime=' in req.full_url
            assert 'endDateTime=' in req.full_url

    def test_delta_sync_follows_next_link_until_delta_link(self):
        # Every page but the last carries only a nextLink; all events and the final deltaLink come back.
        inst = _instance(tier='readonly')
        next_url = 'https://graph.microsoft.com/v1.0/me/calendarView/delta?$skiptoken=p2'
        delta_url = 'https://graph.microsoft.com/v1.0/me/calendarView/delta?$deltatoken=end'
        pages = [
            _resp({'value': [{'id': 'e1'}], '@odata.nextLink': next_url}),
            _resp({'value': [{'id': 'e2'}], '@odata.deltaLink': delta_url}),
        ]
        with mock.patch.object(gc, '_urlopen', side_effect=pages) as u:
            out = inst.outlook_calendar_delta_sync({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
        assert [e['id'] for e in out['events']] == ['e1', 'e2']
        assert out['delta_link'] == delta_url
        assert out['next_link'] is None
        assert u.call_args_list[1][0][0].full_url == next_url

    def test_delta_sync_refuses_next_link_off_graph(self):
        # A nextLink on another host is not followed with the bearer token.
        inst = _instance(tier='readonly')
        with mock.patch.object(
            gc, '_urlopen', return_value=_resp({'value': [], '@odata.nextLink': 'https://evil.example/x'})
        ) as u:
            with pytest.raises(ValueError, match='non-Graph URL'):
                inst.outlook_calendar_delta_sync({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
        assert u.call_count == 1

    def test_delta_sync_page_cap_returns_next_link(self, monkeypatch):
        # At the page cap the tool stops and hands the pending nextLink back.
        monkeypatch.setitem(IInstance.outlook_calendar_delta_sync.__globals__, '_MAX_DELTA_PAGES', 2)
        inst = _instance(tier='readonly')
        next_url = 'https://graph.microsoft.com/v1.0/me/calendarView/delta?$skiptoken=more'
        with mock.patch.object(
            gc, '_urlopen', side_effect=lambda *a, **k: _resp({'value': [{'id': 'e'}], '@odata.nextLink': next_url})
        ) as u:
            out = inst.outlook_calendar_delta_sync({'start': '2026-08-01T00:00:00', 'end': '2026-08-08T00:00:00'})
        assert u.call_count == 2
        assert len(out['events']) == 2
        assert out == {'events': out['events'], 'delta_link': None, 'next_link': next_url}

    def test_delta_sync_without_start_end_or_delta_link_raises(self):
        inst = _instance(tier='readonly')
        with pytest.raises(ValueError, match='start'):
            inst.outlook_calendar_delta_sync({})


#: The user the connection's app mode acts for, and another user of the same tenant.
_ALICE = 'alice@contoso.com'
_BOB = 'bob@contoso.com'
_GRAPH = 'https://graph.microsoft.com/v1.0'


def _app_instance(acting: str = _ALICE) -> IInstance:
    """A read call in the connection's app mode, acting as ``acting`` (the connection's user, as beginGlobal holds it)."""
    inst = _instance(tier='readonly')
    inst.IGlobal = types.SimpleNamespace(
        auth=inst.IGlobal.auth,
        cfg={},
        acting=acting,
        signin=None,
        signed_in=False,
        renew=lambda server: None,
        server=None,
        access=inst.IGlobal.access,
    )
    return inst


def _refused(inst: IInstance, link: str) -> None:
    """The link is refused in words naming the accepted shape, without repeating it, and nothing is sent."""
    with mock.patch.object(gc, '_urlopen') as u:
        with pytest.raises(ValueError, match='delta_link must be the delta_link or next_link this tool returned') as e:
            inst.outlook_calendar_delta_sync({'delta_link': link})
        u.assert_not_called()
    assert link not in str(e.value)
    assert 'calendarView/delta' in str(e.value)


class TestDeltaLinkGuard:
    """A caller's delta_link is sent only when it has the shape the node's own first delta call has."""

    @pytest.mark.parametrize(
        'link',
        [
            # Another user of the tenant, even one the connection admits (its list may be "*@contoso.com"):
            # the node's own first call reads only its acting user
            f'{_GRAPH}/users/{_BOB}/calendarView/delta?$deltatoken=abc',
            f'{_GRAPH}/users/{_BOB}/calendarView/delta?$skiptoken=next',
            # The same user, written so a decoder would walk the path to another one
            f'{_GRAPH}/users/alice%40contoso.com%2F..%2F{_BOB}/calendarView/delta',
            # An escape that decodes to the acting user only on a second decoding
            f'{_GRAPH}/users/alice%2540contoso.com/calendarView/delta',
        ],
    )
    def test_another_users_link_is_refused(self, link):
        _refused(_app_instance(), link)

    @pytest.mark.parametrize(
        'link',
        [
            f'{_GRAPH}/users/{_ALICE}/messages/delta?$deltatoken=abc',
            f'{_GRAPH}/users/{_ALICE}/messages',
            f'{_GRAPH}/users/{_ALICE}/calendarView?startDateTime=2026-08-01&endDateTime=2026-08-08',
            f'{_GRAPH}/users/{_ALICE}/calendarView/delta/extra',
            f'{_GRAPH}/users?$select=mail',
            f'https://graph.microsoft.com/beta/users/{_ALICE}/calendarView/delta',
        ],
    )
    def test_a_link_to_another_resource_is_refused(self, link):
        _refused(_app_instance(), link)

    @pytest.mark.parametrize(
        'link',
        [
            f'https://evil.example/v1.0/users/{_ALICE}/calendarView/delta?$deltatoken=abc',
            f'https://graph.microsoft.com.evil.example/v1.0/users/{_ALICE}/calendarView/delta',
            f'http://graph.microsoft.com/v1.0/users/{_ALICE}/calendarView/delta',
            f'https://user@graph.microsoft.com/v1.0/users/{_ALICE}/calendarView/delta',
            f'https://graph.microsoft.com:8443/v1.0/users/{_ALICE}/calendarView/delta',
        ],
    )
    def test_a_link_off_a_graph_host_is_refused(self, link):
        _refused(_app_instance(), link)

    @pytest.mark.parametrize(
        'link',
        [
            f'{_GRAPH}/me/messages/delta?$deltatoken=abc',
            # The node signed in as a user builds /me links only, never /users/<name>
            f'{_GRAPH}/users/{_BOB}/calendarView/delta?$deltatoken=abc',
            'https://evil.example/v1.0/me/calendarView/delta?$deltatoken=abc',
        ],
    )
    def test_the_signed_in_user_mode_accepts_only_its_own_me_link(self, link):
        _refused(_instance(tier='readonly'), link)

    @pytest.mark.parametrize(
        ('acting', 'link'),
        [
            # The acting user's own link, the shape the first call hands back, and its paging link
            (_ALICE, f'{_GRAPH}/users/{_ALICE}/calendarView/delta?$deltatoken=abc'),
            (_ALICE, f'{_GRAPH}/users/{_ALICE}/calendarView/delta?$skiptoken=next'),
            # The acting user written in another case, as Graph compares names
            (_ALICE, f'{_GRAPH}/users/Alice@Contoso.com/calendarView/delta?$deltatoken=abc'),
            # A guest acting user, its "#EXT#" encoded as the node encodes it
            (
                'guest_fabrikam.com#EXT#@contoso.onmicrosoft.com',
                f'{_GRAPH}/users/guest_fabrikam.com%23EXT%23@contoso.onmicrosoft.com/calendarView/delta?$deltatoken=a',
            ),
        ],
    )
    def test_the_acting_users_link_is_sent(self, acting, link):
        inst = _app_instance(acting)
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'value': [], '@odata.deltaLink': link})) as u:
            out = inst.outlook_calendar_delta_sync({'delta_link': link})
        assert out == {'events': [], 'delta_link': link, 'next_link': None}
        req = u.call_args[0][0]
        assert req.full_url == link
        assert req.get_method() == 'GET'

    @pytest.mark.parametrize(
        'written',
        [
            f'  {_GRAPH}/users/{_ALICE}/calendarView/delta?$deltatoken=abc',
            f'HTTPS://Graph.Microsoft.com/v1.0/users/{_ALICE}/calendarView/delta?$deltatoken=abc',
        ],
    )
    def test_what_is_sent_is_the_link_as_checked(self, written):
        inst = _app_instance()
        with mock.patch.object(gc, '_urlopen', return_value=_resp({'value': []})) as u:
            inst.outlook_calendar_delta_sync({'delta_link': written})
        assert u.call_args[0][0].full_url == f'{_GRAPH}/users/{_ALICE}/calendarView/delta?$deltatoken=abc'


class TestEventDatetimeHelper:
    def test_event_datetime_wraps_plain_string(self):
        assert occ.event_datetime('2026-08-11T14:00:00') == {
            'dateTime': '2026-08-11T14:00:00',
            'timeZone': 'UTC',
        }

    def test_event_datetime_passes_through_shaped_dict_unchanged(self):
        # (e) an already-shaped dict is passed through unchanged (e.g. a
        # caller-supplied non-UTC time zone must not be clobbered).
        shaped = {'dateTime': '2026-08-11T09:00:00', 'timeZone': 'America/New_York'}
        assert occ.event_datetime(shaped) is shaped

    def test_event_datetime_rejects_other_types(self):
        with pytest.raises(ValueError):
            occ.event_datetime(12345)


class TestAttendeeList:
    def test_attendee_list_maps_emails(self):
        assert occ.attendee_list(['a@contoso.com', 'b@contoso.com']) == [
            {'emailAddress': {'address': 'a@contoso.com'}, 'type': 'required'},
            {'emailAddress': {'address': 'b@contoso.com'}, 'type': 'required'},
        ]
