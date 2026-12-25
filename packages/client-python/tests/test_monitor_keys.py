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

"""Monitor key scope tests — no server required.

The scope IS the kind: a monitor key with ``team_id`` addresses the team's
DEPLOYED run; without it, the caller's own dev run. These tests pin the
wire arguments and, critically, the key-string ENCODE/DECODE round-trip:
reconnect replays subscriptions through that pair, so an encoder-only
change would silently drop the team scope after a reconnect.
"""

import asyncio

import pytest

from rocketride.core.dap_client import DAPClient
from rocketride.mixins.events import EventMixin


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _ClientShell(EventMixin):
    """Detached client shell: mixin methods available, no socket.

    Captures rrext_monitor wire calls instead of sending them.
    """

    def __init__(self):
        # Deliberately skip DAPClient.__init__ — these tests exercise only
        # the monitor bookkeeping, never the transport.
        self._monitor_keys = {}
        self._monitor_adds = {}
        self._monitor_add_id = 0
        self._monitor_adds_landed = set()
        self._set_events_locks = {}
        self._monitor_resyncs = set()
        # The restore-retry registry __init__ would make
        self._monitor_retries = {}
        self._monitor_restore_generation = 0
        self._monitor_session = 0
        self._monitor_acked = {}
        self._monitor_in_flight = {}
        self._monitor_overlapped = set()
        self.calls = []

    def is_connected(self) -> bool:
        """Always 'connected' so _sync_monitor reaches the capture below."""
        return True

    async def call(self, command, **kwargs):
        """Record the wire call instead of sending it."""
        self.calls.append(kwargs)


def _round_trip(key):
    """Round-trip a key through the private encode/decode pair."""
    return EventMixin._monitor_string_to_key(EventMixin._monitor_key_to_string(key))


# ---------------------------------------------------------------------------
# Key string round-trip — the reconnect path depends on this symmetry
# ---------------------------------------------------------------------------


def test_round_trips_dev_key():
    """A dev key (no team_id) survives encode/decode unchanged."""
    key = {'project_id': 'proj-1', 'source': 'src-1'}
    assert _round_trip(key) == key


@pytest.mark.parametrize(
    'key,bad_key,expected_hint',
    [
        ({'project_id': 'p1', 'source': 's1', 'pipeId': 99}, 'pipeId', 'pipe_id'),
        ({'project_id': 'p1', 'source': 's1', 'teamId': 't1'}, 'teamId', 'team_id'),
        ({'project_id': 'p1', 'source': 's1', 'runKind': 'deploy'}, 'runKind', 'run_kind'),
        ({'projectId': 'p1', 'source': 's1'}, 'projectId', 'project_id'),
        ({'project_id': 'p1', 'source': 's1', 'unknown': 1}, 'unknown', None),
        ({'token': 'tk-1', 'pipe_id': 99}, 'pipe_id', None),
    ],
)
def test_monitor_key_rejects_unknown_keys(key, bad_key, expected_hint):
    """Unknown or wrong-case keys raise ValueError instead of silently widening scope."""
    with pytest.raises(ValueError) as raised:
        EventMixin._monitor_key_to_string(key)
    msg = str(raised.value)
    assert bad_key in msg
    if expected_hint:
        assert expected_hint in msg


def test_round_trips_team_scoped_key():
    """A team-scoped key keeps its team_id through the round-trip."""
    key = {'project_id': 'proj-1', 'source': 'src-1', 'team_id': 'team-1'}
    assert _round_trip(key) == key


def test_round_trips_team_scoped_pipe_key():
    """team_id and pipe_id coexist through the round-trip."""
    key = {'project_id': 'proj-1', 'source': 'src-1', 'pipe_id': 42, 'team_id': 'team-1'}
    assert _round_trip(key) == key


def test_round_trips_token_key():
    """Token keys are untouched by the scope suffix."""
    assert _round_trip({'token': 'acme.docBrain.parsePDF'}) == {'token': 'acme.docBrain.parsePDF'}


def test_round_trips_ids_containing_former_delimiters():
    """'@' and '.' are free text in ids — the delimiter-joined encoding
    decoded 'chat@legacy' as source 'chat' + team 'legacy', silently
    rewriting the subscription scope on reconnect.
    """
    key = {'project_id': 'proj.dotted', 'source': 'chat@legacy'}
    assert _round_trip(key) == key
    key = {'project_id': 'proj-1', 'source': 'a.b@c', 'pipe_id': 7, 'team_id': 'team@x'}
    assert _round_trip(key) == key


def test_dev_and_team_keys_are_distinct_entries():
    """The same project/source in dev vs team scope must not share a map slot."""
    dev = EventMixin._monitor_key_to_string({'project_id': 'proj-1', 'source': 'src-1'})
    team = EventMixin._monitor_key_to_string({'project_id': 'proj-1', 'source': 'src-1', 'team_id': 'team-1'})
    assert dev != team


# ---------------------------------------------------------------------------
# Wire arguments
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_team_id_rides_the_wire_only_when_present():
    """The teamId argument is sent for team-scoped keys and omitted for dev keys."""
    shell = _ClientShell()
    await shell.add_monitor({'project_id': 'proj-1', 'source': 'src-1', 'team_id': 'team-1'}, ['all'])
    await shell.add_monitor({'project_id': 'proj-1', 'source': 'src-1'}, ['all'])
    assert shell.calls[0]['teamId'] == 'team-1'
    assert 'teamId' not in shell.calls[1]


@pytest.mark.asyncio
async def test_reconnect_resubscribe_keeps_team_scope():
    """The reconnect replay must re-register with the team scope intact."""
    shell = _ClientShell()
    await shell.add_monitor({'project_id': 'proj-1', 'source': 'src-1', 'team_id': 'team-1'}, ['summary'])
    shell.calls.clear()
    await shell._resubscribe_all_monitors()
    assert len(shell.calls) == 1
    assert shell.calls[0]['teamId'] == 'team-1'


@pytest.mark.asyncio
async def test_remove_monitor_releases_the_scoped_subscription():
    """remove_monitor with the matching scoped key sends the empty unsubscribe."""
    shell = _ClientShell()
    key = {'project_id': 'proj-1', 'source': 'src-1', 'team_id': 'team-1'}
    await shell.add_monitor(key, ['all'])
    await shell.remove_monitor(key, ['all'])
    # Second call is the empty-types unsubscribe for the SAME scoped key.
    assert len(shell.calls) == 2
    assert shell.calls[1]['teamId'] == 'team-1'
    assert shell.calls[1]['types'] == []


@pytest.mark.asyncio
async def test_add_and_remove_monitor_ref_count_event_types_case_insensitively():
    shell = _ClientShell()
    key = {'project_id': 'proj-1', 'source': 'src-1'}

    await shell.add_monitor(key, ['TASK'])
    await shell.remove_monitor(key, ['task'])
    assert shell.calls[0]['types'] == ['task']
    assert shell.calls[1]['types'] == []
    assert shell._monitor_keys == {}

    await shell.add_monitor(key, ['SUMMARY'])
    await shell.add_monitor(key, ['summary'])
    assert shell.calls[3]['types'] == ['summary']
    await shell.remove_monitor(key, ['Summary'])
    assert shell.calls[4]['types'] == ['summary']
    await shell.remove_monitor(key, ['SUMMARY'])
    assert shell.calls[5]['types'] == []
    assert shell._monitor_keys == {}


# ---------------------------------------------------------------------------
# A pinned run's version rides the key (a DVR session's monitor is one)
# ---------------------------------------------------------------------------


def test_round_trips_a_pinned_version_key():
    key = {'project_id': 'p1', 'source': 's1', 'team_id': 't1', 'version': 3}
    assert EventMixin._monitor_string_to_key(EventMixin._monitor_key_to_string(key)) == key


def test_a_teams_bare_id_and_its_audience_spelling_are_one_entry():
    """The server keeps one subscription for both spellings, so the registry does too."""
    bare = EventMixin._monitor_key_to_string({'project_id': 'p1', 'source': 's1', 'team_id': 't1'})
    audience = EventMixin._monitor_key_to_string({'project_id': 'p1', 'source': 's1', 'team_id': '=team/t1'})
    assert bare == audience
    # An org's audience has no second spelling and stays as it is
    org = {'project_id': 'p1', 'source': 's1', 'team_id': '=org/o1'}
    assert EventMixin._monitor_string_to_key(EventMixin._monitor_key_to_string(org)) == org


@pytest.mark.asyncio
async def test_the_holder_that_lets_go_first_does_not_unsubscribe_the_other_spelling():
    shell = _ClientShell()
    # A host's monitor names the team by its bare id; a DVR session names the same team by its audience
    await shell.add_monitor({'project_id': 'p1', 'source': 's1', 'team_id': 't1'}, ['summary'])
    await shell.add_monitor({'project_id': 'p1', 'source': 's1', 'team_id': '=team/t1'}, ['all'])
    # One subscription, with both holders' types
    assert sorted(shell.calls[1]['types']) == ['all', 'summary']
    # The session lets go: the host's types stay subscribed, and no empty list is sent
    await shell.remove_monitor({'project_id': 'p1', 'source': 's1', 'team_id': '=team/t1'}, ['all'])
    assert shell.calls[2]['types'] == ['summary']


@pytest.mark.asyncio
async def test_a_connect_listener_that_ends_the_connection_ends_the_notification():
    shell = _ClientShell()
    shell._connect_subscribers = []
    connected = [True]
    shell.is_connected = lambda: connected[0]
    heard = []

    async def on_connected(info):
        heard.append('caller')

    shell._caller_on_connected = on_connected

    def first():
        heard.append('first')
        # What a listener that closes the connection leaves behind
        connected[0] = False

    shell.subscribe_connected(first)
    shell.subscribe_connected(lambda: heard.append('second'))
    await shell.on_connected('info')
    assert heard == ['first']


@pytest.mark.asyncio
async def test_the_caller_hears_a_disconnect_only_after_its_connect(monkeypatch):
    shell = _ClientShell()
    shell._connect_subscribers = []
    shell._caller_connected = False
    shell._caller_on_connected = None
    heard = []

    async def on_disconnected(reason, has_error):
        heard.append(reason)

    shell._caller_on_disconnected = on_disconnected

    # The transport's own teardown, which this detached shell has nothing for
    async def nothing(self, *args):
        return None

    monkeypatch.setattr(DAPClient, 'on_disconnected', nothing)

    # A connection the caller was never told of: no disconnect either
    await shell.on_disconnected('dropped before the connect', True)
    assert heard == []
    # Told of the connect, the caller hears its end, once
    shell._caller_connected = True
    await shell.on_disconnected('dropped', True)
    await shell.on_disconnected('again', True)
    assert heard == ['dropped']


@pytest.mark.asyncio
async def test_a_raising_disconnect_handler_is_logged_and_the_teardown_still_runs(monkeypatch):
    """As in TypeScript: the caller's error is logged, and the client's own disconnect handling still runs."""
    shell = _ClientShell()
    shell._connect_subscribers = []
    shell._caller_connected = True
    shell._caller_on_connected = None
    logged = []
    shell.debug_message = logged.append

    async def on_disconnected(reason, has_error):
        raise ValueError('handler failed')

    shell._caller_on_disconnected = on_disconnected
    teardown = []

    async def record(self, *args):
        teardown.append(args)

    monkeypatch.setattr(DAPClient, 'on_disconnected', record)

    await shell.on_disconnected('closed', True)

    assert teardown == [('closed', True)]
    assert logged == ['Error handler failed in user disconnected event handler']


@pytest.mark.asyncio
async def test_a_raising_connect_or_connect_error_handler_is_logged_and_the_chain_still_runs(monkeypatch):
    """As in TypeScript: the caller's error is logged, and the client's own handling still runs."""
    shell = _ClientShell()
    shell._connect_subscribers = []
    logged = []
    shell.debug_message = logged.append

    async def raising(*args):
        raise ValueError('handler failed')

    shell._caller_on_connected = raising
    shell._caller_on_connect_error = raising
    chain = []

    async def record_connected(self, info):
        chain.append(('connected', info))

    async def record_connect_error(self, error):
        chain.append(('connect_error', str(error)))

    monkeypatch.setattr(DAPClient, 'on_connected', record_connected)
    monkeypatch.setattr(DAPClient, 'on_connect_error', record_connect_error)

    await shell.on_connected('info')
    await shell.on_connect_error(ConnectionError('refused'))

    assert chain == [('connected', 'info'), ('connect_error', 'refused')]
    assert logged == [
        'Error handler failed in user connected event handler',
        'Error handler failed in user on_connect_error handler',
    ]


def test_a_listener_registered_twice_is_two_registrations_and_a_disposer_removes_its_own_once():
    shell = _ClientShell()
    shell._connect_subscribers = []
    heard = []

    def listener():
        heard.append(1)

    # Both registrations live at once: the same function is heard twice
    first = shell.subscribe_connected(listener)
    second = shell.subscribe_connected(listener)
    for entry in list(shell._connect_subscribers):
        entry()
    assert heard == [1, 1]
    # The first disposer, twice: it removes its own registration and never the other
    first()
    first()
    heard.clear()
    for entry in list(shell._connect_subscribers):
        entry()
    assert heard == [1]
    second()
    assert shell._connect_subscribers == []


def test_a_pinned_key_and_the_published_versions_key_are_distinct_entries():
    pinned = EventMixin._monitor_key_to_string({'project_id': 'p1', 'source': 's1', 'team_id': 't1', 'version': 3})
    published = EventMixin._monitor_key_to_string({'project_id': 'p1', 'source': 's1', 'team_id': 't1'})
    assert pinned != published


def test_a_key_string_written_before_the_version_existed_still_parses():
    assert EventMixin._monitor_string_to_key('p:["p1", "s1", null, "t1", ""]') == {
        'project_id': 'p1',
        'source': 's1',
        'team_id': 't1',
    }


@pytest.mark.asyncio
async def test_a_pinned_keys_subscription_sends_its_version():
    client = _ClientShell()
    await client.add_monitor({'project_id': 'p1', 'source': 's1', 'team_id': '=team/t1', 'version': 3}, ['all'])
    assert client.calls[-1] == {'projectId': 'p1', 'source': 's1', 'types': ['all'], 'teamId': '=team/t1', 'version': 3}


# ---------------------------------------------------------------------------
# A refused monitor restore is reported and asked for again
# ---------------------------------------------------------------------------


class _Refusal(Exception):
    """A refusal as the client raises it: the server's message, and its code when it sent one."""

    def __init__(self, code=None):
        super().__init__('refused')
        self.code = code


class _RetryShell(_ClientShell):
    """A detached shell whose rrext_monitor answers are scripted and whose retry waits are recorded.

    ``answers`` holds one entry per call: True accepts, False refuses, a
    string refuses with that code, and ``'hold'`` keeps the request in
    flight until the test answers it through its future in ``held`` (the
    latest is ``release``), with True or False. A call with no entry left is
    accepted. A call whose types include one of ``refuse_types`` is refused,
    as the server refuses OPS on a key that is not the wildcard. With
    ``hold`` set, a retry's wait lasts until the retry is cancelled, so a
    test can act while it waits.
    """

    def __init__(self, answers):
        super().__init__()
        self.answers = list(answers)
        self.waits = []
        self.debug = []
        self.connected = True
        self.hold = False
        self.held = []
        self.release = None
        self.refuse_types = set()
        self.debug_raises = False

    def is_connected(self) -> bool:
        return self.connected

    async def _resubscribe_all_monitors(self):
        """The replay as a login runs it: in a new session, where nothing is answered yet.

        The shell keeps one session, so the requests a test holds across the
        replay stay counted; it forgets only the answered sets, as the login's
        new session would.
        """
        self._monitor_acked.clear()
        await super()._resubscribe_all_monitors()

    async def call(self, command, **kwargs):
        self.calls.append(kwargs)
        if self.refuse_types & set(kwargs.get('types', [])):
            raise _Refusal()
        answer = self.answers.pop(0) if self.answers else True
        if answer == 'hold':
            self.release = asyncio.get_running_loop().create_future()
            self.held.append(self.release)
            answer = await self.release
        if answer is True:
            return
        raise _Refusal(answer if isinstance(answer, str) else None)

    def debug_message(self, msg: str) -> None:
        self.debug.append(msg)
        if self.debug_raises:
            raise RuntimeError('the debug callback failed')

    async def _monitor_retry_wait(self, delay, stop):
        self.waits.append(delay)
        if self.hold:
            await stop.wait()
            return True
        await asyncio.sleep(0)
        return stop.is_set()


_KEY = {'token': 'tk-refused'}


async def _refused_restore(answers, *, restore=False):
    """A shell holding one monitor whose restore the server refuses (or answers ``restore``), with the retry it left."""
    shell = _RetryShell([True, restore] + list(answers))
    await shell.add_monitor(_KEY, ['output'])
    await shell._resubscribe_all_monitors()
    return shell, shell._monitor_retries.get('t:tk-refused')


@pytest.mark.asyncio
async def test_a_refused_restore_is_reported_and_asked_for_again_with_a_doubling_wait_until_it_lands():
    shell, retry = await _refused_restore([False, False, True])
    await retry.task
    assert shell.waits == [1.0, 2.0, 4.0]
    # The subscribe, the refused restore, two refused retries and the one that lands
    assert len(shell.calls) == 5
    assert all(call == {'token': 'tk-refused', 'types': ['output']} for call in shell.calls)
    assert shell.debug == [
        'Monitor t:tk-refused was not restored: refused; asking again in 1 s',
        'Monitor t:tk-refused was not restored: refused; asking again in 2 s',
        'Monitor t:tk-refused was not restored: refused; asking again in 4 s',
        'Monitor t:tk-refused restored on a retry',
    ]
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_it_gives_up_after_the_sixth_retry_is_refused_and_says_so_once():
    shell, retry = await _refused_restore([False] * 6)
    await retry.task
    assert shell.waits == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]
    # The subscribe, the refused restore and six refused retries; nothing after
    assert len(shell.calls) == 8
    assert (
        shell.debug[-1]
        == 'Monitor t:tk-refused was not restored after 6 attempts: refused; giving up until the next login'
    )
    assert sum('giving up' in line for line in shell.debug) == 1
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_a_restore_refused_as_not_registered_is_not_asked_for_again():
    shell, retry = await _refused_restore([], restore='TASK_NOT_REGISTERED')
    assert retry is None
    assert shell.debug == [
        'Monitor t:tk-refused was not restored: refused; asking again cannot help (TASK_NOT_REGISTERED), so it waits for the next login'
    ]
    assert len(shell.calls) == 2


@pytest.mark.asyncio
async def test_a_retry_refused_as_not_registered_ends_the_retry():
    shell, retry = await _refused_restore(['TASK_NOT_REGISTERED'])
    await retry.task
    assert shell.waits == [1.0]
    assert len(shell.calls) == 3
    assert shell.debug[-1].endswith('asking again cannot help (TASK_NOT_REGISTERED), so it waits for the next login')
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_dropping_the_key_ends_its_retry():
    shell, retry = await _refused_restore([])
    shell.hold = True
    await asyncio.sleep(0)
    await shell.remove_monitor(_KEY, ['output'])
    await retry.task
    # The subscribe, the refused restore and the unsubscribe; no retry asked
    assert [call['types'] for call in shell.calls] == [['output'], ['output'], []]
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_a_retry_stops_when_the_connection_is_gone():
    shell, retry = await _refused_restore([])
    shell.connected = False
    await retry.task
    assert len(shell.calls) == 2
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_a_disconnect_ends_the_retry(monkeypatch):
    shell, retry = await _refused_restore([])
    shell.hold = True
    shell._caller_connected = False
    shell._caller_on_disconnected = None

    # The transport's own teardown, which this detached shell has nothing for
    async def nothing(self, *args):
        return None

    monkeypatch.setattr(DAPClient, 'on_disconnected', nothing)
    await asyncio.sleep(0)
    await shell.on_disconnected('lost', True)
    await retry.task
    assert len(shell.calls) == 2
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_a_later_subscribe_that_lands_ends_the_retry_so_the_key_is_not_asked_for_twice():
    shell, retry = await _refused_restore([])
    shell.hold = True
    await asyncio.sleep(0)
    await shell.add_monitor(_KEY, ['summary'])
    await retry.task
    assert [call['types'] for call in shell.calls] == [['output'], ['output'], ['output', 'summary']]
    assert shell._monitor_retries == {}


async def _settle(turns=20):
    """Let background tasks (a retry, a reconcile) run their next steps."""
    for _ in range(turns):
        await asyncio.sleep(0)


async def _held_retry(answers):
    """A shell whose monitor restore was refused and whose retry's request is held in flight."""
    shell, retry = await _refused_restore(['hold'] + list(answers))
    while not shell.held:
        await asyncio.sleep(0)
    return shell, retry


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_retry_overtaken_in_flight_by_clear_all_monitors_is_discarded_reported_once_and_not_asked_again():
    shell, retry = await _held_retry([])
    lines = len(shell.debug)
    # clear_all_monitors sends its unsubscribe at once, beside the unanswered retry
    await asyncio.wait_for(shell.clear_all_monitors(), timeout=2)
    assert [call['types'] for call in shell.calls] == [['output'], ['output'], ['output'], []]
    # The overtaken retry's refusal: reported once, never asked again
    shell.held[0].set_result(False)
    await retry.task
    assert sum('a newer update for it went out meanwhile' in line for line in shell.debug[lines:]) == 1
    assert shell.waits == [1.0]
    # The retry and the clear overlapped, so the registry's set, [], goes once
    await _settle()
    assert [call['types'] for call in shell.calls][3:] == [[], []]
    assert shell._monitor_retries == {}


async def _held_restore(keys):
    """A shell holding monitors for ``keys`` whose restore is under way, the first key's request held in flight."""
    shell = _RetryShell([True] * len(keys) + ['hold'])
    for key in keys:
        await shell.add_monitor(key, ['output'])
    restore = asyncio.ensure_future(shell._resubscribe_all_monitors())
    while shell.release is None:
        await asyncio.sleep(0)
    return shell, restore


@pytest.mark.asyncio
@pytest.mark.full
async def test_out_of_order_answers_a_retry_answered_after_a_newer_subscribe_is_resynced_once_with_the_current_types():
    shell, retry = await _held_retry([True, True])
    # The subscribe goes out at once, beside the unanswered retry, and lands
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    assert shell.calls[3]['types'] == ['output', 'summary']
    # The retry is answered last: the server may hold its older ['output'], so the current types go once more
    shell.held[0].set_result(True)
    await retry.task
    await _settle()
    assert [call['types'] for call in shell.calls] == [
        ['output'],
        ['output'],
        ['output'],
        ['output', 'summary'],
        ['output', 'summary'],
    ]
    assert shell._monitor_in_flight == {}


@pytest.mark.asyncio
@pytest.mark.full
async def test_refused_after_explicit_a_restore_refused_after_a_subscribe_for_its_key_is_discarded_and_never_retried():
    """T2/T3: the subscribe owns the key."""
    shell, restore = await _held_restore([_KEY])
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    assert [call['types'] for call in shell.calls] == [['output'], ['output'], ['output', 'summary']]
    shell.release.set_result(False)
    await restore
    await _settle()
    assert sum('a newer update for it went out meanwhile' in line for line in shell.debug) == 1
    assert shell._monitor_retries == {}
    # The restore and the subscribe overlapped, so the registry's set goes once; the restore is not asked again
    assert [call['types'] for call in shell.calls][2:] == [['output', 'summary'], ['output', 'summary']]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_restore_superseded_by_clear_all_monitors_subscribes_no_further_key():
    """T1: once the registry is cleared, the restore that was under way sends no further key."""
    key_b = {'token': 'tk-b'}
    shell, restore = await _held_restore([_KEY, key_b])
    await asyncio.wait_for(shell.clear_all_monitors(), timeout=2)
    shell.release.set_result(True)
    await restore
    await _settle()
    for_b = [call['types'] for call in shell.calls if call.get('token') == 'tk-b']
    # The subscribe from before the restore, then only the unsubscribe
    assert for_b == [['output'], []]
    assert shell._monitor_keys == {}


@pytest.mark.asyncio
async def test_logout_and_detach_end_the_pending_retries():
    """T5 and T4: no retry asks after a deauth, nor on the transport an attach to another server opens."""
    from rocketride import RocketRideClient

    for end in ('logout', 'detach'):
        client = RocketRideClient(uri='http://127.0.0.1:9', auth='unused')
        client._monitor_keys['t:tk-refused'] = {'output': 1}
        client._schedule_monitor_retry('t:tk-refused', client._monitor_restore_generation)
        retry = client._monitor_retries['t:tk-refused']
        await getattr(client, end)()
        assert client._monitor_retries == {}, end
        await asyncio.wait_for(retry.task, timeout=5)


@pytest.mark.asyncio
async def test_a_raising_debug_callback_does_not_end_the_retry():
    shell = _RetryShell([True, False, False, True])
    shell.debug_raises = True
    await shell.add_monitor(_KEY, ['output'])
    await shell._resubscribe_all_monitors()
    retry = shell._monitor_retries['t:tk-refused']
    await retry.task
    assert retry.task.exception() is None
    assert shell.waits == [1.0, 2.0]
    assert len(shell.calls) == 4
    assert shell.debug[-1] == 'Monitor t:tk-refused restored on a retry'


@pytest.mark.asyncio
async def test_an_older_restore_does_not_replace_a_newer_ones_retry():
    shell = _RetryShell([True])
    shell.hold = True
    await shell.add_monitor(_KEY, ['output'])
    # The newer restore's retry for the key
    shell._cancel_monitor_retries()
    newer_generation = shell._monitor_restore_generation
    shell._schedule_monitor_retry('t:tk-refused', newer_generation)
    newer = shell._monitor_retries['t:tk-refused']
    # A restore from before it, still running, asks to schedule its own: refused, and the newer one stays
    shell._schedule_monitor_retry('t:tk-refused', newer_generation - 1)
    assert shell._monitor_retries['t:tk-refused'] is newer
    assert not newer.stop.is_set()
    shell._cancel_monitor_retries()
    await newer.task


@pytest.mark.asyncio
async def test_a_new_restore_replaces_the_old_retry():
    shell, retry = await _refused_restore([True])
    shell.hold = True
    await asyncio.sleep(0)
    await shell._resubscribe_all_monitors()
    await retry.task
    # The subscribe, the refused restore, and the next connection's restore that lands
    assert len(shell.calls) == 3
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
async def test_the_real_wait_ends_early_when_the_retry_is_cancelled_during_it():
    shell = _ClientShell()
    stop = asyncio.Event()
    waiting = asyncio.ensure_future(EventMixin._monitor_retry_wait(shell, 60.0, stop))
    await asyncio.sleep(0)
    assert not waiting.done()
    stop.set()
    assert await asyncio.wait_for(waiting, timeout=5) is True
    # Not cancelled, it waits the delay out
    assert await EventMixin._monitor_retry_wait(shell, 0.001, asyncio.Event()) is False


@pytest.mark.asyncio
@pytest.mark.full
async def test_1_5_an_explicit_subscribe_goes_out_at_once_before_a_logout_and_nothing_goes_out_after_it():
    shell, restore = await _held_restore([_KEY])
    # The subscribe goes out at once, while the restore is unanswered
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    assert len(shell.calls) == 3
    # What logout does to the monitors, then the restore's late answer
    shell._end_monitor_session()
    shell._authenticated = False
    calls = len(shell.calls)
    shell.release.set_result(True)
    await restore
    await _settle()
    assert len(shell.calls) == calls


@pytest.mark.asyncio
@pytest.mark.full
async def test_1b_a_later_adds_types_stay_out_of_an_earlier_adds_request():
    shell, restore = await _held_restore([_KEY])
    shell.refuse_types = {'ops'}
    # Both adds start together, as two callers would
    summary = asyncio.ensure_future(shell.add_monitor(_KEY, ['summary']))
    ops = asyncio.ensure_future(shell.add_monitor(_KEY, ['OPS']))
    await asyncio.wait_for(summary, timeout=2)
    with pytest.raises(_Refusal):
        await asyncio.wait_for(ops, timeout=2)
    # The summary add went out with its own types and stands; only the OPS add failed
    assert shell.calls[2]['types'] == ['output', 'summary']
    assert shell.calls[3]['types'] == ['output', 'summary', 'ops']
    assert shell._monitor_keys['t:tk-refused'] == {'output': 1, 'summary': 1}
    shell.release.set_result(True)
    await restore
    await _settle()


@pytest.mark.asyncio
@pytest.mark.full
async def test_2_a_disconnect_callback_that_awaits_monitor_calls_does_not_hang(monkeypatch):
    shell, restore = await _held_restore([_KEY])
    shell._connect_subscribers = []
    shell._caller_connected = True
    shell.connected = False

    async def on_disconnected(reason, has_error):
        await shell.add_monitor(_KEY, ['summary'])
        await shell.remove_monitor(_KEY, ['summary'])
        await shell.clear_all_monitors()

    shell._caller_on_disconnected = on_disconnected

    # The transport's own teardown, which this detached shell has nothing for
    async def nothing(self, *args):
        return None

    monkeypatch.setattr(DAPClient, 'on_disconnected', nothing)
    await asyncio.wait_for(shell.on_disconnected('lost', True), timeout=2)
    assert shell._monitor_keys == {}
    shell.release.set_result(True)
    await restore


@pytest.mark.asyncio
async def test_4_an_earlier_adds_refusal_does_not_empty_a_later_adds_request():
    shell = _RetryShell(['hold'])
    key = {'token': 'tk-other'}
    first = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    while shell.release is None:
        await asyncio.sleep(0)
    remove = asyncio.ensure_future(shell.remove_monitor(key, ['output']))
    second = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    await _settle()
    shell.release.set_result(False)
    with pytest.raises(_Refusal):
        await first
    await remove
    await second
    await _settle()
    # Each call sent its own types, at the call: the second add asked for output. The three overlapped, so the
    # registry's set goes once more when they drain
    assert [call['types'] for call in shell.calls] == [['output'], [], ['output'], ['output']]


@pytest.mark.asyncio
@pytest.mark.full
async def test_b_clear_then_a_stale_retry_answered_sends_empty_once_more_exactly_once_and_not_after_a_session_change():
    for session_changes in (False, True):
        shell, retry = await _held_retry([])
        await asyncio.wait_for(shell.clear_all_monitors(), timeout=2)
        if session_changes:
            shell._end_monitor_session()
        # The retry's ['output'] is answered after the clear's []: the server may hold ['output'] now
        shell.held[0].set_result(True)
        await retry.task
        await _settle()
        empties = [call['types'] for call in shell.calls[3:]]
        assert empties == ([[]] if session_changes else [[], []]), session_changes


@pytest.mark.asyncio
@pytest.mark.full
async def test_the_resync_ends_at_most_one_in_flight_per_key_and_one_more_per_overlapping_explicit_send():
    """Three explicit sends overlap; three reconciles go out, then nothing (bound: 1 in flight, +1 per overlapping send)."""
    shell, retry = await _held_retry([True, 'hold', True, 'hold', True, 'hold'])
    for number, type_ in enumerate(['summary', 'flow', 'trace']):
        # An explicit subscribe goes out while the retry, or the reconcile before, is unanswered
        await asyncio.wait_for(shell.add_monitor(_KEY, [type_]), timeout=2)
        # The older request is answered: one reconcile, held, with every type so far
        shell.held[number].set_result(True)
        await _settle()
        assert len(shell.held) == number + 2
        assert type_ in shell.calls[-1]['types']
    # Quiet: the last reconcile is answered and nothing more goes out
    shell.held[3].set_result(True)
    await _settle()
    await retry.task
    # The subscribe, the restore, the retry, three subscribes and three reconciles
    assert len(shell.calls) == 9
    assert shell._monitor_in_flight == {}


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_refused_resync_is_reported_once_and_never_asked_again():
    shell, retry = await _held_retry([True, False])
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    shell.held[0].set_result(True)
    await retry.task
    await _settle()
    assert sum('was not reconciled' in line for line in shell.debug) == 1
    assert len(shell.calls) == 5
    assert shell._monitor_in_flight == {}


@pytest.mark.asyncio
@pytest.mark.full
async def test_the_session_guard_a_resync_in_flight_at_logout_sends_nothing_after_it():
    shell, retry = await _held_retry([True, 'hold'])
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    shell.held[0].set_result(True)
    await retry.task
    await _settle()
    # The reconcile is in flight; what logout does to the monitors, then its answer
    assert len(shell.held) == 2
    shell._end_monitor_session()
    shell.held[1].set_result(True)
    await _settle()
    assert len(shell.calls) == 5
    assert shell._monitor_in_flight == {}


def _last_sent_per_key(shell):
    """The types of the last rrext_monitor request sent for each token."""
    last = {}
    for call in shell.calls:
        last[call['token']] = call['types']
    return last


@pytest.mark.asyncio
@pytest.mark.full
async def test_round_3_1_a_clear_during_a_restore_or_a_retry_leaves_the_last_request_for_every_key_empty():
    # Two keys; the restore of the first and the clear's first [] are both held, and the restore answers first
    key_b = {'token': 'tk-b'}
    shell = _RetryShell([True, True, 'hold', 'hold'])
    await shell.add_monitor(_KEY, ['output'])
    await shell.add_monitor(key_b, ['output'])
    restore = asyncio.ensure_future(shell._resubscribe_all_monitors())
    while len(shell.held) < 1:
        await asyncio.sleep(0)
    clear = asyncio.ensure_future(shell.clear_all_monitors())
    while len(shell.held) < 2:
        await asyncio.sleep(0)
    shell.held[0].set_result(True)
    await _settle()
    shell.held[1].set_result(True)
    await asyncio.wait_for(clear, timeout=2)
    await restore
    await _settle()
    assert _last_sent_per_key(shell) == {'tk-refused': [], 'tk-b': []}

    # One key; its retry and the clear's [] are both held, and the retry answers first
    shell, retry = await _held_retry(['hold'])
    clear = asyncio.ensure_future(shell.clear_all_monitors())
    while len(shell.held) < 2:
        await asyncio.sleep(0)
    shell.held[0].set_result(True)
    await _settle()
    shell.held[1].set_result(True)
    await asyncio.wait_for(clear, timeout=2)
    await retry.task
    await _settle()
    assert _last_sent_per_key(shell) == {'tk-refused': []}


@pytest.mark.asyncio
@pytest.mark.full
async def test_round_3_2_a_restore_refused_after_an_explicit_add_that_was_refused_too_is_followed_by_the_registrys_set():
    shell, restore = await _held_restore([_KEY])
    shell.answers = [False]
    with pytest.raises(_Refusal):
        await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    # No explicit request landed, so the restore's refusal is the key's own: a retry is due. The restore and the
    # add overlapped, so the registry's set goes once when they drain, and its landing ends the retry
    shell.release.set_result(False)
    await restore
    await _settle()
    assert shell.debug[-1] == 'Monitor t:tk-refused was not restored: refused; asking again in 1 s'
    assert shell.calls[-1]['types'] == ['output']
    assert shell._monitor_retries == {}


@pytest.mark.asyncio
@pytest.mark.full
async def test_round_3_3_a_resync_left_unanswered_across_a_session_change_does_not_swallow_the_next_sessions():
    shell, retry = await _held_retry([True, 'hold'])
    await asyncio.wait_for(shell.add_monitor(_KEY, ['summary']), timeout=2)
    shell.held[0].set_result(True)
    await retry.task
    await _settle()
    assert len(shell.held) == 2
    # Logout and login: two session ends, then the login is accepted; the old reconcile stays unanswered
    shell._end_monitor_session()
    shell._end_monitor_session()
    shell._monitor_session_live = True
    shell.answers = ['hold', True, 'hold']
    restore = asyncio.ensure_future(shell._resubscribe_all_monitors())
    while len(shell.held) < 3:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(_KEY, ['flow']), timeout=2)
    shell.held[2].set_result(True)
    await restore
    await _settle()
    # The new session's reconcile went out
    assert len(shell.held) == 4
    assert shell.calls[-1]['types'] == ['output', 'summary', 'flow']
    shell.held[3].set_result(True)
    shell.held[1].set_result(True)
    await _settle()
    assert shell._monitor_in_flight == {}


@pytest.mark.asyncio
async def test_round_3_4_an_add_answered_after_a_session_change_does_not_cancel_the_next_sessions_retry():
    shell = _RetryShell(['hold'])
    shell._monitor_keys['t:tk-refused'] = {'output': 1}
    add = asyncio.ensure_future(shell.add_monitor(_KEY, ['summary']))
    while shell.release is None:
        await asyncio.sleep(0)
    stale = shell.release
    # Logout and login: two session ends, then the login is accepted; the new session's restore is refused and leaves a retry
    shell._end_monitor_session()
    shell._end_monitor_session()
    shell._monitor_session_live = True
    shell.hold = True
    shell.answers = [False]
    await shell._resubscribe_all_monitors()
    assert 't:tk-refused' in shell._monitor_retries
    # The old add is answered now: it belongs to the ended session and ends nothing
    stale.set_result(True)
    await add
    assert 't:tk-refused' in shell._monitor_retries
    shell._cancel_monitor_retries()
    await _settle()


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_key_re_added_while_the_clear_is_still_sending_keeps_the_adds_set():
    key_b = {'token': 'tk-b'}
    shell = _RetryShell(['hold'])
    shell._monitor_keys = {'t:tk-refused': {'output': 1}, 't:tk-b': {'output': 1}}
    # The clear sends the first key's [] and waits; meanwhile the next app adds tk-b, and that lands
    clear = asyncio.ensure_future(shell.clear_all_monitors())
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(key_b, ['x']), timeout=2)
    # The clear finishes: tk-b keeps the add's set on the server and in the registry
    shell.release.set_result(True)
    await asyncio.wait_for(clear, timeout=2)
    await _settle()
    assert _last_sent_per_key(shell) == {'tk-refused': [], 'tk-b': ['x']}
    assert shell._monitor_keys == {'t:tk-b': {'x': 1}}


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_clear_stops_at_a_logout_and_sends_nothing_after_it():
    shell = _RetryShell(['hold'])
    shell._monitor_keys = {'t:tk-refused': {'output': 1}, 't:tk-b': {'output': 1}}
    # The clear sends the first key's [] and waits; a logout ends the session
    clear = asyncio.ensure_future(shell.clear_all_monitors())
    while shell.release is None:
        await asyncio.sleep(0)
    shell._end_monitor_session()
    calls = len(shell.calls)
    # The first [] is answered: the clear stops, and nothing more goes out
    shell.release.set_result(True)
    await asyncio.wait_for(clear, timeout=2)
    await _settle()
    assert len(shell.calls) == calls


@pytest.mark.asyncio
async def test_a_control_ids_restore_refused_for_want_of_permission_is_not_asked_for_again():
    control = {'token': '=control/' + 'a' * 32}
    shell = _RetryShell([True, 'TASK_PERMISSION_DENIED'])
    await shell.add_monitor(control, ['output'])
    await shell._resubscribe_all_monitors()
    assert shell._monitor_retries == {}
    assert shell.debug == [
        f'Monitor t:{control["token"]} was not restored: refused; asking again cannot help (TASK_PERMISSION_DENIED), so it waits for the next login'
    ]
    assert len(shell.calls) == 2


@pytest.mark.asyncio
async def test_an_address_key_refused_for_want_of_permission_is_asked_for_again_then_reported_as_run_out():
    shell, retry = await _refused_restore(['TASK_PERMISSION_DENIED'] * 6, restore='TASK_PERMISSION_DENIED')
    assert retry is not None
    await retry.task
    assert shell.waits == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]
    assert shell.debug[0].endswith('asking again in 1 s')
    assert shell.debug[-1] == (
        'Monitor t:tk-refused was not restored after 6 attempts: refused; giving up until the next login'
    )
    assert len(shell.calls) == 8


@pytest.mark.asyncio
@pytest.mark.full
async def test_f77_a_refused_add_takes_back_only_its_own_reference():
    key = {'token': 'tk-other'}
    # add A (unanswered), add A again (lands), then the first is refused: A stays, once
    shell = _RetryShell(['hold', True])
    first = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(key, ['output']), timeout=2)
    shell.release.set_result(False)
    with pytest.raises(_Refusal):
        await first
    assert shell._monitor_keys == {'t:tk-other': {'output': 1}}

    # add A (unanswered), remove A (lands), add A (lands), then the first is refused: the later add keeps A
    shell.answers = ['hold', True, True]
    shell.release = None
    third = asyncio.ensure_future(shell.add_monitor(key, ['flow']))
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.remove_monitor(key, ['flow']), timeout=2)
    await asyncio.wait_for(shell.add_monitor(key, ['flow']), timeout=2)
    shell.release.set_result(False)
    with pytest.raises(_Refusal):
        await third
    assert shell._monitor_keys == {'t:tk-other': {'output': 1, 'flow': 1}}
    # The server holds what the last request it processed carried, the later add's
    assert shell.calls[-1]['types'] == ['output', 'flow']


@pytest.mark.asyncio
@pytest.mark.full
async def test_n2_a_remove_gives_up_a_landed_reference_so_a_refused_add_takes_back_its_own():
    key = {'token': 'tk-other'}
    # A's add (unanswered), B's add of the same type (lands), B's remove (lands), then A's add is refused
    shell = _RetryShell(['hold', True, True, True])
    first = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(key, ['output']), timeout=2)
    await asyncio.wait_for(shell.remove_monitor(key, ['output']), timeout=2)
    # The remove went out while A's add was unanswered, so it still carried A's type
    assert shell.calls[2]['types'] == ['output']
    shell.release.set_result(False)
    with pytest.raises(_Refusal):
        await first
    await _settle()
    # No reference is left without a caller, and the key's set goes once more, now empty
    assert shell._monitor_keys == {}
    assert shell.calls[-1]['types'] == []
    assert len(shell.calls) == 4


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_resync_after_a_refused_add_that_a_newer_add_overtook_is_followed_by_the_keys_current_set():
    key = {'token': 'tk-other'}
    # A's add (unanswered), B's add of the same type (lands), B's remove (lands), then A's add is refused:
    # the resync sends [], and is held
    shell = _RetryShell(['hold', True, True, 'hold', True])
    first = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(key, ['output']), timeout=2)
    await asyncio.wait_for(shell.remove_monitor(key, ['output']), timeout=2)
    shell.release.set_result(False)
    with pytest.raises(_Refusal):
        await first
    while len(shell.held) < 2:
        await asyncio.sleep(0)
    assert shell.calls[3]['types'] == []
    # C's add of flow goes out and lands while the resync is unanswered; the server then finishes the resync last
    await asyncio.wait_for(shell.add_monitor(key, ['flow']), timeout=2)
    assert shell.calls[4]['types'] == ['flow']
    shell.held[1].set_result(True)
    await _settle()
    # The server's last word for the key was the resync's []: the key's current set goes once more
    assert shell._monitor_keys == {'t:tk-other': {'flow': 1}}
    assert len(shell.calls) == 6
    assert shell.calls[5]['types'] == ['flow']
    assert shell._monitor_in_flight == {}


async def _gated_retry(answers):
    """A shell whose monitor restore was refused, its retry waiting on a gate the test opens; answers follow."""
    shell = _RetryShell([True, False] + list(answers))
    await shell.add_monitor(_KEY, ['output'])
    gate = asyncio.Event()

    async def wait(delay, stop):
        shell.waits.append(delay)
        await gate.wait()
        return stop.is_set()

    shell._monitor_retry_wait = wait
    await shell._resubscribe_all_monitors()
    return shell, gate


async def _held(shell, count):
    """Wait until ``count`` requests are held in flight."""
    while len(shell.held) < count:
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_retry_that_carried_a_refused_adds_type_and_is_answered_after_the_refusal_is_followed_by_the_set_without_it():
    shell, gate = await _gated_retry(['hold', 'hold'])
    # The add is unanswered when the retry goes out, so the retry carries its type
    add = asyncio.ensure_future(shell.add_monitor(_KEY, ['flow']))
    await _held(shell, 1)
    gate.set()
    await _held(shell, 2)
    assert shell.calls[3]['types'] == ['output', 'flow']
    shell.held[0].set_result(False)
    with pytest.raises(_Refusal):
        await add
    # The retry lands after the refusal: the server holds flow, which nobody holds any more
    shell.held[1].set_result(True)
    await _settle()
    assert len(shell.calls) > 4
    assert shell.calls[-1]['types'] == ['output']


@pytest.mark.asyncio
async def test_a_resync_waits_until_no_request_for_its_key_is_unanswered_so_it_never_carries_an_add_then_refused():
    shell, gate = await _gated_retry(['hold', 'hold'])
    gate.set()
    await _held(shell, 1)
    add = asyncio.ensure_future(shell.add_monitor(_KEY, ['flow']))
    await _held(shell, 2)
    assert shell.calls[3]['types'] == ['output', 'flow']
    # The retry is answered while the add is unanswered: nothing goes out, though the server's set is not the registry's
    shell.held[0].set_result(True)
    await _settle()
    assert len(shell.calls) == 4
    # The add is refused and the key drains. The retry and the add overlapped, so the registry's set goes once,
    # without the refused type
    shell.held[1].set_result(False)
    with pytest.raises(_Refusal):
        await add
    await _settle()
    assert len(shell.calls) == 5
    assert shell.calls[4]['types'] == ['output']
    assert shell._monitor_in_flight == {}


@pytest.mark.asyncio
async def test_a_login_restore_that_carried_an_adds_type_and_was_answered_before_its_refusal_is_followed_by_the_set_without_it():
    shell = _RetryShell([True, True, 'hold', 'hold', 'hold'])
    await shell.add_monitor({'token': 'tk-a'}, ['a'])
    await shell.add_monitor({'token': 'tk-b'}, ['b'])
    restore = asyncio.ensure_future(shell._resubscribe_all_monitors())
    await _held(shell, 1)
    # The replay is still on the first key when the add for the second goes out
    add = asyncio.ensure_future(shell.add_monitor({'token': 'tk-b'}, ['flow']))
    await _held(shell, 2)
    shell.held[0].set_result(True)
    await _held(shell, 3)
    # The replay reaches the second key and carries the add's type; it lands, then the add is refused
    assert shell.calls[4] == {'token': 'tk-b', 'types': ['b', 'flow']}
    shell.held[2].set_result(True)
    await restore
    shell.held[1].set_result(False)
    with pytest.raises(_Refusal):
        await add
    await _settle()
    second = [call['types'] for call in shell.calls if call['token'] == 'tk-b']
    assert len(second) > 3
    assert second[-1] == ['b']


@pytest.mark.asyncio
async def test_two_adds_of_one_type_refused_in_turn_after_a_retry_that_carried_the_first_was_answered_leave_the_set_without_it():
    shell, gate = await _gated_retry(['hold', 'hold', 'hold'])
    first = asyncio.ensure_future(shell.add_monitor(_KEY, ['flow']))
    await _held(shell, 1)
    gate.set()
    await _held(shell, 2)
    assert shell.calls[3]['types'] == ['output', 'flow']
    shell.held[1].set_result(True)
    await _settle()
    second = asyncio.ensure_future(shell.add_monitor(_KEY, ['flow']))
    await _held(shell, 3)
    # The first is refused while the second still holds flow, then the second is refused too
    shell.held[0].set_result(False)
    with pytest.raises(_Refusal):
        await first
    shell.held[2].set_result('TASK_NOT_REGISTERED')
    with pytest.raises(_Refusal):
        await second
    await _settle()
    assert len(shell.calls) > 5
    assert shell.calls[-1]['types'] == ['output']


async def _restore_and_add_overlap(restore_first):
    """A login restore and an add for one key in flight together, answered in the given order."""
    key = {'token': 'tk-o'}
    shell = _RetryShell([True, 'hold', 'hold'])
    await shell.add_monitor(key, ['a'])
    restore = asyncio.ensure_future(shell._resubscribe_all_monitors())
    await _held(shell, 1)
    add = asyncio.ensure_future(shell.add_monitor(key, ['b']))
    await _held(shell, 2)
    assert [call['types'] for call in shell.calls] == [['a'], ['a'], ['a', 'b']]
    first, second = (shell.held[0], shell.held[1]) if restore_first else (shell.held[1], shell.held[0])
    first.set_result(True)
    await _settle()
    second.set_result(True)
    await add
    await restore
    await _settle()
    return [call['types'] for call in shell.calls]


@pytest.mark.asyncio
async def test_a_restore_and_an_add_that_overlapped_are_followed_by_the_registrys_set_even_when_the_last_answer_matches_it():
    # The server may commit the add, then the restore, yet answer the restore first: it holds [a]
    assert await _restore_and_add_overlap(True) == [['a'], ['a'], ['a', 'b'], ['a', 'b']]


@pytest.mark.asyncio
async def test_a_restore_and_an_add_that_overlapped_answered_in_the_order_sent_are_followed_by_the_registrys_set():
    assert await _restore_and_add_overlap(False) == [['a'], ['a'], ['a', 'b'], ['a', 'b']]


@pytest.mark.asyncio
async def test_a_resync_that_lands_with_a_set_the_registry_no_longer_holds_leaves_the_restore_retry_pending():
    key = {'token': 'tk-r'}
    # The add lands, the restore is refused (a retry waits), an add of x is refused, the resync is held, a remove
    # of flow is refused, the held resync lands, the follow-up resync is refused, and the retry lands
    shell = _RetryShell([True, False, False, 'hold', False, False, True])
    await shell.add_monitor(key, ['output', 'flow'])
    gate = asyncio.Event()

    async def wait(delay, stop):
        shell.waits.append(delay)
        await gate.wait()
        return stop.is_set()

    shell._monitor_retry_wait = wait
    await shell._resubscribe_all_monitors()
    assert 't:tk-r' in shell._monitor_retries
    with pytest.raises(_Refusal):
        await shell.add_monitor(key, ['x'])
    await _held(shell, 1)
    assert shell.calls[3]['types'] == ['output', 'flow']
    # While the resync is in flight a remove of flow is refused: the registry holds [output] now
    with pytest.raises(_Refusal):
        await shell.remove_monitor(key, ['flow'])
    # The older resync lands: the server holds [output, flow], which is not the registry's set
    shell.held[0].set_result(True)
    await _settle()
    assert 't:tk-r' in shell._monitor_retries
    # The follow-up resync of [output] was refused, so the retry is what asks again
    assert shell.calls[5]['types'] == ['output']
    gate.set()
    await _settle()
    assert shell.calls[6]['types'] == ['output']
    assert shell.debug[-1] == 'Monitor t:tk-r restored on a retry'


@pytest.mark.asyncio
async def test_a_resync_goes_to_the_key_its_registry_entry_names_even_when_the_caller_changed_its_key_dict_since():
    key = {'project_id': 'proj-p', 'source': 'src'}
    shell = _RetryShell([True, 'hold', True])
    await shell.add_monitor(key, ['a'])
    remove = asyncio.ensure_future(shell.remove_monitor(key, ['a']))
    await _held(shell, 1)
    # The remove went out for proj-p; the caller then reuses its key dict for another project
    key['project_id'] = 'proj-q'
    shell.held[0].set_result(False)
    with pytest.raises(_Refusal):
        await remove
    await _settle()
    # The remove was refused; the resync that follows it up goes to proj-p, the key the registry entry names
    assert len(shell.calls) == 3
    assert shell.calls[2]['projectId'] == 'proj-p'
    assert shell.calls[2]['types'] == []


@pytest.mark.asyncio
async def test_a_resync_that_lands_ends_the_keys_pending_restore_retry():
    shell, gate = await _gated_retry([False, True])
    assert 't:tk-refused' in shell._monitor_retries
    # An add is refused while the retry waits; the key drains and the server holds nothing, so the registry's
    # set goes as a resync, and lands
    with pytest.raises(_Refusal):
        await shell.add_monitor(_KEY, ['flow'])
    await _settle()
    assert [call['types'] for call in shell.calls] == [['output'], ['output'], ['output', 'flow'], ['output']]
    # It landed with the registry's set: the retry is over, and never asks
    assert shell._monitor_retries == {}
    gate.set()
    await _settle()
    assert len(shell.calls) == 4


@pytest.mark.asyncio
async def test_a_refused_adds_key_is_brought_to_the_registrys_set_only_after_a_later_add_still_in_flight_is_answered():
    key = {'token': 'tk-s'}
    shell = _RetryShell([True, 'hold', 'hold'])
    await shell.add_monitor(key, ['x'])
    first = asyncio.ensure_future(shell.add_monitor(key, ['a']))
    await _held(shell, 1)
    second = asyncio.ensure_future(shell.add_monitor(key, ['b']))
    await _held(shell, 2)
    assert [call['types'] for call in shell.calls] == [['x'], ['x', 'a'], ['x', 'a', 'b']]
    # The first add is refused while the second, which carries its type, is in flight
    shell.held[0].set_result(False)
    with pytest.raises(_Refusal):
        await first
    await _settle()
    # The server finishes the second add last: it holds a, which nobody holds; the registry's set must follow it
    before = len(shell.calls)
    shell.held[1].set_result(True)
    await second
    await _settle()
    assert len(shell.calls) > before
    assert shell.calls[-1]['types'] == ['x', 'b']


@pytest.mark.asyncio
async def test_a_refused_remove_that_empties_a_key_is_followed_by_empty_so_the_server_drops_it_too():
    key = {'token': 'tk-s'}
    shell = _RetryShell([True, False])
    await shell.add_monitor(key, ['a'])
    with pytest.raises(_Refusal):
        await shell.remove_monitor(key, ['a'])
    await _settle()
    # The registry dropped the key; the server still held a, so [] goes once more
    assert [call['types'] for call in shell.calls] == [['a'], [], []]
    assert shell._monitor_keys == {}


async def _two_keys_clearing(answers):
    """A shell holding tk-a and tk-b, with a clear under way whose [] for tk-a is held; answers follow."""
    shell = _RetryShell([True, True, 'hold'] + list(answers))
    await shell.add_monitor({'token': 'tk-a'}, ['a'])
    await shell.add_monitor({'token': 'tk-b'}, ['b'])
    clear = asyncio.ensure_future(shell.clear_all_monitors())
    await _held(shell, 1)
    return shell, clear


def _sent_for(shell, token):
    return [call['types'] for call in shell.calls if call['token'] == token]


@pytest.mark.asyncio
async def test_a_clear_that_skipped_a_key_an_unanswered_add_put_back_sends_it_empty_once_the_add_is_refused():
    shell, clear = await _two_keys_clearing(['hold'])
    # The add puts the second key back while the clear's [] for the first is unanswered
    add = asyncio.ensure_future(shell.add_monitor({'token': 'tk-b'}, ['flow']))
    await _held(shell, 2)
    shell.held[0].set_result(True)
    await clear
    # The clear skipped the second key; the add is then refused
    assert _sent_for(shell, 'tk-b') == [['b'], ['flow']]
    shell.held[1].set_result(False)
    with pytest.raises(_Refusal):
        await add
    await _settle()
    assert _sent_for(shell, 'tk-b') == [['b'], ['flow'], []]


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_clear_that_skipped_a_key_whose_emptying_remove_was_unanswered_sends_it_empty_once_the_remove_is_refused():
    shell, clear = await _two_keys_clearing([True, 'hold'])
    # The second key is added (and lands) and removed again while the clear's [] for the first is unanswered
    await asyncio.wait_for(shell.add_monitor({'token': 'tk-b'}, ['flow']), timeout=2)
    remove = asyncio.ensure_future(shell.remove_monitor({'token': 'tk-b'}, ['flow']))
    await _held(shell, 2)
    shell.held[0].set_result(True)
    await clear
    # The clear skipped the second key; the remove is then refused, so the server still holds flow
    assert _sent_for(shell, 'tk-b') == [['b'], ['flow'], []]
    shell.held[1].set_result(False)
    with pytest.raises(_Refusal):
        await remove
    await _settle()
    assert _sent_for(shell, 'tk-b') == [['b'], ['flow'], [], []]


@pytest.mark.asyncio
@pytest.mark.full
async def test_n3_a_refused_remove_that_empties_a_key_drops_its_entry():
    key = {'token': 'tk-other'}
    shell = _RetryShell([True, False])
    await asyncio.wait_for(shell.add_monitor(key, ['output']), timeout=2)
    with pytest.raises(_Refusal):
        await asyncio.wait_for(shell.remove_monitor(key, ['output']), timeout=2)
    assert shell._monitor_keys == {}
    assert shell._monitor_adds == {}


async def _n2_refused_with(gap, keep=None):
    """N2's interleaving, with ``gap`` run between the refused add's rollback and its resync's first step.

    A's add is unanswered, B's add of the same type lands and B's remove lands; A's add is then refused, which
    starts the resync. ``gap(shell)`` is woken in the same loop turn, after the refusal is handled and before the
    resync's task takes its first step. With keep, the key holds that type (landed) first, so the set the
    rollback leaves is not empty.
    """
    key = {'token': 'tk-other'}
    shell = _RetryShell(['hold', True, True])
    if keep is not None:
        shell.answers.insert(0, True)
        await asyncio.wait_for(shell.add_monitor(key, [keep]), timeout=2)
    first = asyncio.ensure_future(shell.add_monitor(key, ['output']))
    while shell.release is None:
        await asyncio.sleep(0)
    await asyncio.wait_for(shell.add_monitor(key, ['output']), timeout=2)
    await asyncio.wait_for(shell.remove_monitor(key, ['output']), timeout=2)
    ready = asyncio.Event()

    async def competitor():
        await ready.wait()
        await gap(shell)

    racing = asyncio.ensure_future(competitor())
    await asyncio.sleep(0)
    # The refusal first, then the competitor: the resync is created behind both
    shell.release.set_result(False)
    ready.set()
    with pytest.raises(_Refusal):
        await first
    await asyncio.wait_for(racing, timeout=2)
    await _settle()
    return shell


@pytest.mark.asyncio
@pytest.mark.full
async def test_f1a_a_logout_before_the_resend_runs_means_no_send_after_it():
    calls = []

    async def logout(shell):
        shell._end_monitor_session()
        shell._authenticated = False
        calls.append(len(shell.calls))

    shell = await _n2_refused_with(logout)
    # Nothing went out after the logout
    assert len(shell.calls) == calls[0]


@pytest.mark.asyncio
@pytest.mark.full
async def test_f1b_a_clear_before_the_resend_runs_leaves_the_key_empty_on_the_server():
    async def clear(shell):
        await shell.clear_all_monitors()

    # The key keeps 'flow' through the rollback, so a resync of the set taken then would carry it after the clear
    shell = await _n2_refused_with(clear, keep='flow')
    assert shell._monitor_keys == {}
    assert [call['types'] for call in shell.calls if call['token'] == 'tk-other'][-1] == []


@pytest.mark.asyncio
@pytest.mark.full
async def test_f1c_an_add_before_the_resend_runs_is_not_overwritten_by_an_older_set():
    async def add(shell):
        await shell.add_monitor({'token': 'tk-other'}, ['flow'])

    shell = await _n2_refused_with(add)
    assert shell._monitor_keys == {'t:tk-other': {'flow': 1}}
    assert [call['types'] for call in shell.calls if call['token'] == 'tk-other'][-1] == ['flow']


def _connectable(shell, monkeypatch):
    """Let a detached shell run on_connected (the transport's own connect, or an accepted login's)."""
    shell._connect_subscribers = []
    shell._caller_on_connected = None
    shell._caller_connected = False

    async def nothing(self, *args):
        return None

    monkeypatch.setattr(DAPClient, 'on_connected', nothing)


@pytest.mark.asyncio
async def test_monitor_calls_after_a_logout_send_nothing_and_the_next_login_restores_them(monkeypatch):
    shell = _RetryShell([])
    _connectable(shell, monkeypatch)
    shell._monitor_keys = {'t:tk-a': {'output': 1}}
    # Logged out, the transport still attached: the calls record locally and send nothing
    shell._end_monitor_session()
    shell._authenticated = False
    await shell.add_monitor({'token': 'tk-b'}, ['x'])
    await shell.remove_monitor({'token': 'tk-a'}, ['output'])
    assert shell.calls == []
    # The next accepted login restores the set they left
    shell._authenticated = True
    await shell.on_connected('accepted')
    assert shell.calls == [{'token': 'tk-b', 'types': ['x']}]


@pytest.mark.asyncio
async def test_a_monitor_call_during_a_login_not_yet_accepted_sends_nothing_and_the_replay_sends_it(monkeypatch):
    shell = _RetryShell([])
    _connectable(shell, monkeypatch)
    shell._monitor_keys = {'t:tk-a': {'output': 1}}
    shell._authenticated = False
    # The transport connects before any auth: on_connected runs, and its replay sends nothing
    await shell.on_connected('transport')
    await shell.add_monitor({'token': 'tk-b'}, ['x'])
    assert shell.calls == []
    # The login is accepted: its replay sends every key
    shell._authenticated = True
    await shell.on_connected('accepted')
    assert shell.calls == [{'token': 'tk-a', 'types': ['output']}, {'token': 'tk-b', 'types': ['x']}]


@pytest.mark.asyncio
async def test_empty_types_add_and_remove_monitor_do_not_leak_or_send():
    shell = _ClientShell()
    key = {'project_id': 'proj-empty', 'source': 'webhook_1'}
    await shell.add_monitor(key, [])
    assert shell._monitor_keys == {}
    assert shell._monitor_adds == {}
    assert shell.calls == []

    # Active key: empty add/remove is also a no-op with no redundant RPC
    await shell.add_monitor(key, ['summary'])
    shell.calls.clear()
    await shell.add_monitor(key, [])
    await shell.remove_monitor(key, [])
    assert shell.calls == []
    assert list(shell._monitor_keys.values()) == [{'summary': 1}]


@pytest.mark.asyncio
async def test_monitor_methods_reject_bare_string_types_without_mutating_registry():
    """R14-C11-05-b1: passing a bare str like 'task' raises TypeError instead of splitting into chars."""
    shell = _RetryShell([True])
    with pytest.raises(TypeError):
        await shell.add_monitor({'token': 'tk-1'}, 'task')  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await shell.add_monitor({'token': 'tk-1'}, [123])  # type: ignore[list-item]
    assert shell._monitor_keys == {}
    assert shell.calls == []

    await shell.add_monitor({'token': 'tk-1'}, ['task'])
    with pytest.raises(TypeError):
        await shell.remove_monitor({'token': 'tk-1'}, 'task')  # type: ignore[arg-type]
    assert shell._monitor_keys == {'t:tk-1': {'task': 1}}

    with pytest.raises(TypeError):
        await shell.set_events('tk-1', 'task')  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await shell.set_events('tk-1', [123])  # type: ignore[list-item]


@pytest.mark.asyncio
async def test_set_events_emits_deprecation_warning_and_syncs_refcounts():
    """set_events() warns DeprecationWarning and updates _monitor_keys so add_monitor() never resurrects cleared types."""
    shell = _ClientShell()
    tok = '=control/0123456789abcdef0123456789abcdef'
    await shell.add_monitor({'token': tok}, ['summary', 'task'])
    assert shell._monitor_keys == {f't:{tok}': {'summary': 1, 'task': 1}}

    with pytest.warns(DeprecationWarning, match='add_monitor'):
        await shell.set_events(tok, [])
    assert f't:{tok}' not in shell._monitor_keys

    await shell.add_monitor({'token': tok}, ['detail'])
    assert shell._monitor_keys == {f't:{tok}': {'detail': 1}}
    assert shell.calls[-1] == {'token': tok, 'types': ['detail']}

    with pytest.warns(DeprecationWarning, match='add_monitor'):
        await shell.set_events(tok, ['summary', 'summary'])
    assert shell._monitor_keys == {f't:{tok}': {'summary': 1}}

    await shell.remove_monitor({'token': tok}, ['summary'])
    assert f't:{tok}' not in shell._monitor_keys
    assert shell.calls[-1] == {'token': tok, 'types': []}


@pytest.mark.asyncio
async def test_set_events_concurrent_with_add_monitor_clear_and_cancel():
    """Pre-await mutation keeps concurrent add_monitor/clear_all_monitors intact and cancellation does not leak in-flight count."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    gates: list[asyncio.Future] = []

    async def gated_call(command, **kwargs):
        shell.calls.append(kwargs)
        fut = asyncio.get_running_loop().create_future()
        gates.append(fut)
        await fut

    shell.call = gated_call

    # 1. set_events([]) overlaps add_monitor(['detail']): add_monitor must win, not get wiped
    with pytest.warns(DeprecationWarning):
        t1 = asyncio.create_task(shell.set_events(tok, []))
        await asyncio.sleep(0)
        t2 = asyncio.create_task(shell.add_monitor({'token': tok}, ['detail']))
        await asyncio.sleep(0)
        assert shell._monitor_keys == {key_str: {'detail': 1}}
        gates[0].set_result(None)
        gates[1].set_result(None)
        await asyncio.gather(t1, t2)
    # Drain any overlap resync
    while len(gates) > 2:
        fut = gates.pop()
        if not fut.done():
            fut.set_result(None)
        await asyncio.sleep(0)
    assert shell._monitor_keys == {key_str: {'detail': 1}}
    assert shell.calls[-1] == {'token': tok, 'types': ['detail']}

    # 2. clear_all_monitors() while set_events(['summary']) is in flight must not resurrect ['summary']
    gates.clear()
    shell.calls.clear()
    with pytest.warns(DeprecationWarning):
        t3 = asyncio.create_task(shell.set_events(tok, ['summary']))
        await asyncio.sleep(0)
        t4 = asyncio.create_task(shell.clear_all_monitors())
        await asyncio.sleep(0)
        assert key_str not in shell._monitor_keys
        for fut in list(gates):
            if not fut.done():
                fut.set_result(None)
        await asyncio.gather(t3, t4)
    while gates:
        fut = gates.pop(0)
        if not fut.done():
            fut.set_result(None)
        await asyncio.sleep(0)
    assert key_str not in shell._monitor_keys

    # 3. Cancelled set_events does not leak _monitor_in_flight: _monitor_drained triggers a resync and drains to 0
    gates.clear()
    with pytest.warns(DeprecationWarning):
        t5 = asyncio.create_task(shell.set_events(tok, ['detail']))
        await asyncio.sleep(0)
        t5.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t5
    # Resync scheduled because _monitor_in_flight reached 0 on cancel; finish it and confirm count is 0
    await asyncio.sleep(0)
    assert len(gates) == 2  # original cancelled call + reconciliation resync
    gates[-1].set_result(None)
    await asyncio.sleep(0)
    assert shell._monitor_in_flight.get(key_str, 0) == 0


@pytest.mark.asyncio
async def test_set_events_normalizes_case_and_restores_the_accepted_set_on_refusal():
    """set_events lowercases before dedup; a refused one puts back the set accepted before it, and the server keeps it."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()

    # Uppercase set_events normalizes before dedup so remove_monitor unsubscribes cleanly
    with pytest.warns(DeprecationWarning):
        await shell.set_events(tok, ['SUMMARY', 'summary'])
    assert shell._monitor_keys == {key_str: {'summary': 1}}
    assert shell.calls[-1] == {'token': tok, 'types': ['summary']}

    await shell.remove_monitor({'token': tok}, ['summary'])
    assert key_str not in shell._monitor_keys
    assert shell.calls[-1] == {'token': tok, 'types': []}

    # Refused set_events puts back the accepted ['summary']: the server still holds it, so nothing more goes
    await shell.add_monitor({'token': tok}, ['summary'])
    shell.calls.clear()

    async def rejecting_call(command, **kwargs):
        shell.calls.append(kwargs)
        if 'ops' in (kwargs.get('types') or []):
            raise RuntimeError('ops not allowed on control token')

    shell.call = rejecting_call
    with pytest.warns(DeprecationWarning):
        with pytest.raises(RuntimeError, match='ops not allowed'):
            await shell.set_events(tok, ['OPS'])
    if shell._monitor_resyncs:
        await asyncio.gather(*list(shell._monitor_resyncs))
    assert shell._monitor_keys == {key_str: {'summary': 1}}
    assert shell.calls == [{'token': tok, 'types': ['ops']}]

    # The put-back reference is the landed add's own: a remove gives it up and unsubscribes
    await shell.remove_monitor({'token': tok}, ['summary'])
    assert key_str not in shell._monitor_keys
    assert shell.calls[-1] == {'token': tok, 'types': []}

    # Refused set_events overlapping add_monitor(['flow']) drops only set_events's types and keeps ['flow']
    gates: list[asyncio.Future] = []

    async def gated_call(command, **kwargs):
        shell.calls.append(kwargs)
        fut = asyncio.get_running_loop().create_future()
        gates.append(fut)
        await fut

    shell.call = gated_call
    shell.calls.clear()
    with pytest.warns(DeprecationWarning):
        t_bad = asyncio.create_task(shell.set_events(tok, ['ops']))
        await asyncio.sleep(0)
        t_add = asyncio.create_task(shell.add_monitor({'token': tok}, ['flow']))
        await asyncio.sleep(0)
        gates[0].set_exception(RuntimeError('ops refused'))
        gates[1].set_result(None)
        with pytest.raises(RuntimeError, match='ops refused'):
            await t_bad
        await t_add
    await asyncio.sleep(0)
    while len(gates) > 2:
        fut = gates.pop()
        if not fut.done():
            fut.set_result(None)
        await asyncio.sleep(0)
    if shell._monitor_resyncs:
        await asyncio.gather(*list(shell._monitor_resyncs))
    assert shell._monitor_keys == {key_str: {'flow': 1}}

    # clear_all_monitors while set_events fails keeps the key cleared
    gates.clear()
    with pytest.warns(DeprecationWarning):
        t_bad2 = asyncio.create_task(shell.set_events(tok, ['ops']))
        await asyncio.sleep(0)
        t_clear = asyncio.create_task(shell.clear_all_monitors())
        await asyncio.sleep(0)
        gates[0].set_exception(RuntimeError('ops refused'))
        for fut in gates[1:]:
            if not fut.done():
                fut.set_result(None)
        with pytest.raises(RuntimeError, match='ops refused'):
            await t_bad2
        await t_clear
    assert key_str not in shell._monitor_keys


def _gated(shell):
    """Make every monitor request wait on a future the test settles; return the list of those futures."""
    gates: list[asyncio.Future] = []

    async def gated_call(command, **kwargs):
        shell.calls.append(kwargs)
        fut = asyncio.get_running_loop().create_future()
        gates.append(fut)
        await fut

    shell.call = gated_call
    return gates


async def _settle_gated(shell, gates):
    """Answer every request still waiting with success, resyncs included, until none is left."""
    for _ in range(20):
        await asyncio.sleep(0)
        waiting = [fut for fut in gates if not fut.done()]
        if not waiting and not shell._monitor_resyncs:
            return
        for fut in waiting:
            fut.set_result(None)
    raise AssertionError('monitor requests did not settle')


@pytest.mark.asyncio
async def test_two_overlapping_refused_set_events_keep_the_accepted_subscription():
    """Two set_events replacements both refused: the one accepted before them stays, in the registry and on the server."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    await shell.add_monitor({'token': tok}, ['summary'])
    gates = _gated(shell)
    shell.calls.clear()

    with pytest.warns(DeprecationWarning):
        r1 = asyncio.create_task(shell.set_events(tok, ['ops']))
        r2 = asyncio.create_task(shell.set_events(tok, ['ops']))
        await asyncio.sleep(0)
        # One replacement at a time: the second waits for the first
        assert len(gates) == 1
        gates[0].set_exception(RuntimeError('ops refused'))
        with pytest.raises(RuntimeError, match='ops refused'):
            await r1
        await asyncio.sleep(0)
        assert len(gates) == 2
        gates[1].set_exception(RuntimeError('ops refused'))
        with pytest.raises(RuntimeError, match='ops refused'):
            await r2
    await _settle_gated(shell, gates)

    assert shell._monitor_keys == {key_str: {'summary': 1}}
    # The server is last asked for ['summary'] (never left with [])
    assert shell.calls[-1]['types'] in (['ops'], ['summary'])
    assert {'token': tok, 'types': []} not in shell.calls


@pytest.mark.asyncio
async def test_a_remove_that_consumed_a_refused_add_is_not_undone_by_a_refused_set_events():
    """Accept A, replace with R, add C, remove C's type, then C and R are refused: no 'summary' comes back."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    await shell.add_monitor({'token': tok}, ['summary'])  # A, accepted
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        r = asyncio.create_task(shell.set_events(tok, ['flow']))  # R, pending
        await asyncio.sleep(0)
        c = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # C, pending
        await asyncio.sleep(0)
        rm = asyncio.create_task(shell.remove_monitor({'token': tok}, ['summary']))  # consumes C
        await asyncio.sleep(0)
        gates[2].set_result(None)
        await rm
        gates[1].set_exception(RuntimeError('summary refused'))
        with pytest.raises(RuntimeError, match='summary refused'):
            await c
        gates[0].set_exception(RuntimeError('flow refused'))
        with pytest.raises(RuntimeError, match='flow refused'):
            await r
    await _settle_gated(shell, gates)

    assert 'summary' not in (shell._monitor_keys.get(key_str) or {})
    assert 'summary' not in shell.calls[-1]['types']


@pytest.mark.asyncio
async def test_a_remove_of_an_accepted_add_made_during_a_refused_set_events_keeps_the_found_subscription():
    """Accept A, replace with R, add C and have it accepted, remove its type, then R is refused: 'summary' stays."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    await shell.add_monitor({'token': tok}, ['summary'])  # A, accepted
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        r = asyncio.create_task(shell.set_events(tok, ['flow']))  # R, pending
        await asyncio.sleep(0)
        c = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # C
        await asyncio.sleep(0)
        gates[1].set_result(None)
        await c  # C accepted
        rm = asyncio.create_task(shell.remove_monitor({'token': tok}, ['summary']))  # gives up C's reference
        await asyncio.sleep(0)
        gates[2].set_result(None)
        await rm
        gates[0].set_exception(RuntimeError('flow refused'))
        with pytest.raises(RuntimeError, match='flow refused'):
            await r
    await _settle_gated(shell, gates)

    # One of A and C stands: the remove took one, and R took nothing of either
    assert shell._monitor_keys == {key_str: {'summary': 1}}
    assert shell.calls[-1]['types'] == ['summary']


@pytest.mark.parametrize('c_accepted', [True, False])
@pytest.mark.asyncio
async def test_a_remove_of_a_pending_add_follows_that_add_once_a_set_events_is_refused(c_accepted):
    """Accept A, replace with R, add C, remove its type while C waits, R refused, then C settles: C's outcome decides."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    await shell.add_monitor({'token': tok}, ['summary'])  # A, accepted
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        r = asyncio.create_task(shell.set_events(tok, ['flow']))  # R, pending
        await asyncio.sleep(0)
        c = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # C, pending
        await asyncio.sleep(0)
        rm = asyncio.create_task(shell.remove_monitor({'token': tok}, ['summary']))  # gives up C's reference
        await asyncio.sleep(0)
        gates[2].set_result(None)
        await rm
        gates[0].set_exception(RuntimeError('flow refused'))
        with pytest.raises(RuntimeError, match='flow refused'):
            await r
        if c_accepted:
            gates[1].set_result(None)
            await c
        else:
            gates[1].set_exception(RuntimeError('summary refused'))
            with pytest.raises(RuntimeError, match='summary refused'):
                await c
    await _settle_gated(shell, gates)

    if c_accepted:
        assert shell._monitor_keys == {key_str: {'summary': 1}}
    else:
        assert key_str not in shell._monitor_keys


@pytest.mark.asyncio
async def test_an_add_in_flight_when_set_events_began_and_refused_meanwhile_does_not_come_back():
    """Accept flow, add summary (S, pending), replace with R, S refused, then R refused: only 'flow' stands."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    await shell.add_monitor({'token': tok}, ['flow'])
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        s = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # S, pending
        await asyncio.sleep(0)
        r = asyncio.create_task(shell.set_events(tok, ['status']))  # R, pending
        await asyncio.sleep(0)
        gates[0].set_exception(RuntimeError('summary refused'))
        with pytest.raises(RuntimeError, match='summary refused'):
            await s
        gates[1].set_exception(RuntimeError('status refused'))
        with pytest.raises(RuntimeError, match='status refused'):
            await r
    await _settle_gated(shell, gates)

    assert shell._monitor_keys == {key_str: {'flow': 1}}
    assert shell.calls[-1]['types'] == ['flow']


@pytest.mark.asyncio
async def test_an_add_in_flight_when_set_events_began_and_accepted_meanwhile_keeps_its_landed_mark():
    """B and C add summary (pending), replace with R, C accepted, R refused, remove, B refused: nothing stands."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        b = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # B, pending
        await asyncio.sleep(0)
        c = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # C, pending
        await asyncio.sleep(0)
        r = asyncio.create_task(shell.set_events(tok, ['status']))  # R, pending
        await asyncio.sleep(0)
        gates[1].set_result(None)
        await c  # C accepted
        gates[2].set_exception(RuntimeError('status refused'))
        with pytest.raises(RuntimeError, match='status refused'):
            await r
        # C landed, so the remove gives up C's reference, not B's
        rm = asyncio.create_task(shell.remove_monitor({'token': tok}, ['summary']))
        await asyncio.sleep(0)
        gates[-1].set_result(None)
        await rm
        gates[0].set_exception(RuntimeError('summary refused'))
        with pytest.raises(RuntimeError, match='summary refused'):
            await b
    await _settle_gated(shell, gates)

    assert key_str not in shell._monitor_keys
    assert shell.calls[-1]['types'] == []


@pytest.mark.asyncio
async def test_a_remove_while_set_events_is_in_flight_takes_an_add_that_landed_meanwhile():
    """B and C add summary (pending), replace with R, C accepted, remove, R refused, B refused: nothing stands."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    gates = _gated(shell)

    with pytest.warns(DeprecationWarning):
        b = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # B, pending
        await asyncio.sleep(0)
        c = asyncio.create_task(shell.add_monitor({'token': tok}, ['summary']))  # C, pending
        await asyncio.sleep(0)
        r = asyncio.create_task(shell.set_events(tok, ['status']))  # R, pending
        await asyncio.sleep(0)
        gates[1].set_result(None)
        await c  # C accepted
        # A remove while R is in flight: replayed on R's refusal, it must take C's reference, not B's
        rm = asyncio.create_task(shell.remove_monitor({'token': tok}, ['summary']))
        await asyncio.sleep(0)
        gates[-1].set_result(None)
        await rm
        gates[2].set_exception(RuntimeError('status refused'))
        with pytest.raises(RuntimeError, match='status refused'):
            await r
        gates[0].set_exception(RuntimeError('summary refused'))
        with pytest.raises(RuntimeError, match='summary refused'):
            await b
    await _settle_gated(shell, gates)

    assert key_str not in shell._monitor_keys
    assert shell.calls[-1]['types'] == []


@pytest.mark.asyncio
async def test_set_events_drops_its_key_lock_once_no_replacement_runs_or_waits():
    """_set_events_locks holds a key only while a replacement for it runs or waits, accepted or refused."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()

    with pytest.warns(DeprecationWarning):
        await shell.set_events(tok, ['summary'])
        assert shell._set_events_locks == {}

        gates = _gated(shell)
        r1 = asyncio.create_task(shell.set_events(tok, ['flow']))
        r2 = asyncio.create_task(shell.set_events(tok, ['ops']))
        await asyncio.sleep(0)
        assert list(shell._set_events_locks) == [key_str]
        gates[0].set_exception(RuntimeError('flow refused'))
        with pytest.raises(RuntimeError, match='flow refused'):
            await r1
        # The second still waits its turn, so the lock stays
        assert list(shell._set_events_locks) == [key_str]
        await asyncio.sleep(0)
        gates[1].set_result(None)
        await r2
    await _settle_gated(shell, gates)
    assert shell._set_events_locks == {}

    # Many tokens leave nothing behind
    del shell.call
    with pytest.warns(DeprecationWarning):
        for n in range(50):
            await shell.set_events(f'=control/{n:032x}', ['summary'])
    assert shell._set_events_locks == {}


@pytest.mark.asyncio
async def test_set_events_defers_send_when_monitor_requests_cannot_go():
    """set_events routes through _send_monitor: when unauthenticated/disconnected it updates the registry for replay."""
    tok = '=control/0123456789abcdef0123456789abcdef'
    key_str = f't:{tok}'
    shell = _ClientShell()
    shell._monitor_session_live = False

    with pytest.warns(DeprecationWarning):
        await shell.set_events(tok, ['SUMMARY'])
    assert shell.calls == []
    assert shell._monitor_keys == {key_str: {'summary': 1}}
