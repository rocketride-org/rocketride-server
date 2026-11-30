# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""tool_masky on ONE IGlobal shared by several callers.

The engine gives every caller whose resolved configuration is identical the
same IGlobal, possibly across organizations. These tests put two callers (two
instances with different callers) on one IGlobal and check that neither sees
the other's images, jobs or conversations, that parallel tool calls of one call
share one view, and that no call leaves anything on the IGlobal or its driver.
The live action's conversation, with the Conversation setting blank, is the
caller's: kept in the caller's node state, reused by their later requests,
replaced when Masky no longer has it. No engine, no network: the driver gets a
fake client.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import threading
import time
import types
from pathlib import Path

import pytest

from ._stubs import NODE_DIR, FakeState, PreventDefault, scoped_stubs

_LINT_SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'lint-node-code.py'

with scoped_stubs():
    from tool_masky import IGlobal as IGlobalMod  # noqa: E402
    from tool_masky import IInstance as IInstanceMod  # noqa: E402
    from tool_masky.masky_core import MaskyError  # noqa: E402
    from tool_masky.masky_driver import MaskyDriver  # noqa: E402

IMAGE_URL = 'https://firebasestorage.googleapis.com/x.png?alt=media&token=t'
AUDIO_URL = 'https://storage.googleapis.com/b/a.mp3?Expires=1792193106&GoogleAccessId=x&Signature=y'

#: The settings every test call starts from: live action, a default avatar, a cheap speak-mode turn.
CALL_SETTINGS = {
    'include_media_urls': True,
    'max_credits_per_call': 1.0,
    'default_avatar': 'A',
    'default_look': '',
    'language': 'en',
    'timeout_sec': 5,
    'poll_interval_sec': 1,
    'read_only': False,
    'allow_delete': False,
    'allow_public_sharing': False,
    'action': 'live',
    'conversation': '',
    'turn_mode': 'speak',
    'turn_output': 'audio',
    'wait_for_turn': False,
}

#: The registries a call fills; none of them may appear on the IGlobal's driver.
REGISTRIES = ('_images', '_jobs', '_conversations', '_owners')


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeClient:
    """One Masky account (the configuration's key) answering every caller; each new conversation is distinct."""

    def __init__(self):
        """Start with no conversations created, none deleted, and no calls recorded."""
        self.calls = []
        self.created = 0
        self.gone = set()

    def _record(self, name, *args):
        """Remember one request by name and arguments."""
        self.calls.append((name, *args))

    def get_video_pricing(self, *, timeout=5):
        """Masky's pricing is unreachable: the driver falls back to its table."""
        raise MaskyError('Masky pricing is unreachable (ConnectionError).')

    def generate_image(self, body):
        """A generated image, returned at once."""
        self._record('generate_image', body)
        return {'imageUrl': IMAGE_URL, 'aspectRatio': '1:1', 'creditCost': 0.005}

    def speak(self, avatar_id, body):
        """A speak job Masky accepted and queued."""
        self._record('speak', avatar_id, body)
        return 202, {'async': True, 'generationId': 'G1'}

    def get_speak(self, generation_id):
        """The queued speak job, finished as audio."""
        self._record('get_speak', generation_id)
        return {
            'generation': {
                'generationId': generation_id,
                'status': 'audio',
                'output': 'audio',
                'audioUrl': AUDIO_URL,
                'warnings': [],
                'createdAt': 1000,
                'updatedAt': 4000,
            }
        }

    def list_avatars(self):
        """The account's one avatar, owned by user U."""
        self._record('list_avatars')
        avatar = {'avatarId': 'A', 'avatarOwnerUserId': 'U', 'displayName': 'Me'}
        return {'avatars': [avatar], 'owner': {'userId': 'U'}}

    def list_public_avatars(self):
        """No public avatars."""
        self._record('list_public_avatars')
        return []

    def lookup(self, user):
        """A handle that resolves to avatar A2 of user U2."""
        self._record('lookup', user)
        return {'found': True, 'avatars': [{'avatarId': 'A2', 'avatarOwnerUserId': 'U2', 'isDefaultAvatar': True}]}

    def list_images(self, avatar_id, owner=None):
        """One primary look for any avatar."""
        self._record('list_images', avatar_id, owner)
        return {'images': [{'url': 'https://lh3.googleusercontent.com/a/p=s96-c', 'assetId': None, 'isPrimary': True}]}

    def create_conversation(self, owner, avatar_id):
        """A new conversation with its own id and slug on every call."""
        # Numbered in creation order, so a test can tell whose conversation a turn went to
        self._record('create_conversation', owner, avatar_id)
        self.created += 1
        n = self.created
        return {
            'conversationId': f'C{n}',
            'shareSlug': f'c-{n}',
            'shareUrl': f'https://masky.ai/c-{n}',
            'liveUrl': f'https://masky.ai/live/c-{n}?token=tok',
        }

    def send_turn(self, conversation_id, body):
        """Masky accepts the turn as T1."""
        self._record('send_turn', conversation_id, body)
        return {'turn': {'id': 'T1', 'role': 'user', 'userText': body['userText'], 'status': 'pending'}, 'async': True}

    def get_conversation(self, slug):
        """The conversation (its id from its slug) with turn T1 already rendered as audio; 404 once deleted."""
        self._record('get_conversation', slug)
        if slug in self.gone:
            raise MaskyError(f'Masky found nothing at /conversations/by-slug/{slug}. Check the id.', status=404)
        n = slug.rsplit('-', 1)[-1]
        return {
            'conversationId': f'C{n}',
            'shareUrl': f'https://masky.ai/{slug}',
            'liveUrl': f'https://masky.ai/live/{slug}?token=tok',
            'turns': [{'id': 'T1', 'status': 'audio', 'output': 'audio', 'audioUrl': AUDIO_URL}],
        }

    def close(self):
        """Nothing to release."""


class FakeInstance:
    """The engine side of a binding: records what the node writes on text."""

    def __init__(self):
        """Start with nothing written."""
        self.texts = []

    def writeText(self, text):
        """Record one text written downstream."""
        self.texts.append(text)


def _shared_global(client):
    """One IGlobal whose driver serves every caller of the configuration, built as beginGlobal builds it."""
    # The real IGlobal holding the one driver beginGlobal would build from the configuration's key
    iglobal = IGlobalMod.IGlobal()
    iglobal.driver = MaskyDriver(server_name='masky', client=client)
    return iglobal


def _caller(iglobal, user, org, state=None, **settings):
    """One caller's request (``user`` in ``org``) on the shared ``iglobal``, with its call's settings.

    ``state`` is the caller's node state; a later request of the same caller is
    built with the same one, as the server keeps it for the caller.
    """
    # Bound to the one shared IGlobal, as the engine binds every caller of the configuration
    inst = IInstanceMod.IInstance()
    inst.IGlobal = iglobal

    # Who the binding serves (the node may read it for decisions and logs, never store by it), the
    # caller's state, the call's settings as read_settings returns them, and the text lane the receipts go to
    inst.caller = types.SimpleNamespace(userId=user, orgId=org, controlId='')
    if state is not None:
        inst.state = state
    inst._settings_map = {**CALL_SETTINGS, **settings}
    inst.instance = FakeInstance()
    return inst


def _tool(inst, name, **args):
    """Run one agent tool through the instance's own view of the driver, as ``invoke`` does."""
    return inst._driver()._tool_invoke(tool_name=f'masky.{name}', input_obj=args)


def _live(inst, text):
    """Send one record through the live action; return the receipt the call wrote on text."""
    # The text lane never forwards the incoming record, so the step always ends in preventDefault
    with pytest.raises(PreventDefault):
        inst.writeText(text)
    return json.loads(inst.instance.texts[-1])


def _assert_nothing_on_the_global(iglobal):
    """The IGlobal holds only its driver, and the driver holds no call's registries or conversation."""
    # Nothing but the driver was set on the IGlobal, and every registry a call fills is still empty there
    assert set(vars(iglobal)) == {'driver'}
    for name in REGISTRIES:
        assert getattr(iglobal.driver, name) == {}, name
    assert iglobal.driver._pipeline_conversation is None


# ---------------------------------------------------------------------------
# Two callers, one IGlobal
# ---------------------------------------------------------------------------


def test_a_callers_image_is_never_found_by_another_caller():
    """An image id resolves for the call that rendered it and for no other caller of the IGlobal."""
    # Step 1: two callers of different organizations on one IGlobal
    iglobal = _shared_global(FakeClient())
    alice = _caller(iglobal, 'user-a', 'org-a')
    bob = _caller(iglobal, 'user-b', 'org-b')

    # Step 2: alice renders an image and finds it again by its id
    image_id = _tool(alice, 'generate_image', prompt='a cat')['generation_id']
    assert _tool(alice, 'get_generation', generation_id=image_id)['media']['url'] == IMAGE_URL

    # Step 3: bob, holding the same id, is told it is not his call's, and never gets alice's signed URL
    with pytest.raises(MaskyError, match='not from the current run'):
        _tool(bob, 'get_generation', generation_id=image_id)
    _assert_nothing_on_the_global(iglobal)


def test_a_callers_job_details_stay_with_its_call():
    """The estimate a call made for its job is that call's; another caller checking the id asks Masky only."""
    # Step 1: two callers on one IGlobal; alice starts a speak job without waiting
    iglobal = _shared_global(FakeClient())
    alice = _caller(iglobal, 'user-a', 'org-a')
    bob = _caller(iglobal, 'user-b', 'org-b')
    job_id = _tool(alice, 'speak', text='hello there', output='audio')['generation_id']

    # Step 2: alice's view remembers the job and its estimate; bob's view does not
    assert list(alice._driver()._jobs) == [job_id]
    assert bob._driver()._jobs == {}

    # Step 3: alice's check carries her estimate; bob's check reaches Masky and carries none of hers
    assert _tool(alice, 'get_generation', generation_id=job_id)['estimated_credits'] is not None
    assert _tool(bob, 'get_generation', generation_id=job_id)['estimated_credits'] is None
    _assert_nothing_on_the_global(iglobal)


def test_a_callers_conversation_is_not_resolved_for_another_caller():
    """A conversation alice created is known by id only to alice's call; bob gets no slug from her registry."""
    # Step 1: two callers on one IGlobal; alice creates a live conversation
    iglobal = _shared_global(FakeClient())
    alice = _caller(iglobal, 'user-a', 'org-a')
    bob = _caller(iglobal, 'user-b', 'org-b')
    created = _tool(alice, 'create_conversation')

    # Step 2: alice sends a turn by the conversation's id alone; her call knows its slug and waits for it
    turn = {'conversation_id': created['conversation_id'], 'text': 'hi', 'mode': 'speak', 'wait_for_agent': True}
    mine = _tool(alice, 'send_turn', **turn)
    assert mine['conversation_slug'] == created['conversation_slug'] and not mine.get('unconfirmed')

    # Step 3: bob sends the same id; his call has no record of it, so it learns no slug and does not wait
    theirs = _tool(bob, 'send_turn', **turn)
    assert theirs['conversation_slug'] is None and theirs['unconfirmed'] is True
    assert 'pass the conversation slug' in theirs['warnings'][0]
    assert bob._driver()._conversations == {}
    _assert_nothing_on_the_global(iglobal)


def test_a_callers_resolved_avatar_owner_stays_with_its_call():
    """The owner a handle resolved to is kept by the call that resolved it, never on the shared driver."""
    # Step 1: two callers on one IGlobal; alice lists the looks of an avatar named by handle
    client = FakeClient()
    iglobal = _shared_global(client)
    alice = _caller(iglobal, 'user-a', 'org-a')
    bob = _caller(iglobal, 'user-b', 'org-b')
    assert _tool(alice, 'list_looks', avatar_id='@someone')['avatar_id'] == 'A2'

    # Step 2: alice's view holds the owner; bob's view and the shared driver hold nothing
    assert alice._driver()._owners == {'A2': 'U2'}
    assert bob._driver()._owners == {}
    _assert_nothing_on_the_global(iglobal)


def test_each_callers_live_records_go_to_its_own_conversation():
    """With no Conversation set, each caller's live action gets a conversation of its own, never another's."""
    # Step 1: two callers on one IGlobal, both using the live action with a blank Conversation
    client = FakeClient()
    iglobal = _shared_global(client)
    alice = _caller(iglobal, 'user-a', 'org-a')
    bob = _caller(iglobal, 'user-b', 'org-b')

    # Step 2: each sends a record; each receipt names a different conversation
    mine = _live(alice, 'Hello there.')
    theirs = _live(bob, 'Good morning.')
    assert mine['conversation_slug'] == 'c-1' and theirs['conversation_slug'] == 'c-2'

    # Step 3: each turn went into its own caller's conversation
    turns = [args for name, *args in client.calls if name == 'send_turn']
    assert [(conversation, body['userText']) for conversation, body in turns] == [
        ('C1', 'Hello there.'),
        ('C2', 'Good morning.'),
    ]

    # Step 4: a second record of alice's call reuses her conversation, not bob's
    assert _live(alice, 'And again.')['conversation_slug'] == 'c-1'
    _assert_nothing_on_the_global(iglobal)


def test_every_kind_of_call_leaves_nothing_on_the_global():
    """After two callers' images, jobs, conversations, owners and live records, the IGlobal holds only its driver."""
    # Step 1: two callers on one IGlobal, each making one of everything the node remembers
    iglobal = _shared_global(FakeClient())
    callers = [_caller(iglobal, 'user-a', 'org-a'), _caller(iglobal, 'user-b', 'org-b')]
    for inst in callers:
        _tool(inst, 'generate_image', prompt='a cat')
        _tool(inst, 'speak', text='hello there', output='audio')
        _tool(inst, 'create_conversation')
        _tool(inst, 'list_looks', avatar_id='@someone')
        _live(inst, 'Hello there.')

    # Step 2: every call's view holds its own registries, distinct from the other's and from the driver's
    first, second = (inst._driver() for inst in callers)
    for name in (*REGISTRIES, '_lock'):
        assert getattr(first, name) is not getattr(second, name), name
        assert getattr(first, name) is not getattr(iglobal.driver, name), name
    assert first._pipeline_conversation['conversation_slug'] != second._pipeline_conversation['conversation_slug']

    # Step 3: the IGlobal holds only its driver, and the driver none of what the calls made
    _assert_nothing_on_the_global(iglobal)


# ---------------------------------------------------------------------------
# The caller's live conversation, kept in the caller's node state
# ---------------------------------------------------------------------------


def _saved(state):
    """The one conversation record the caller's state holds, with its key."""
    [(key, raw)] = state.values.items()
    return key, json.loads(raw)


def test_a_callers_later_request_reuses_their_saved_conversation():
    """A caller's second request sends to the conversation their first one created, and creates none."""
    # Step 1: alice's first request creates her conversation and saves it in her state
    client = FakeClient()
    iglobal = _shared_global(client)
    state = FakeState()
    assert _live(_caller(iglobal, 'user-a', 'org-a', state), 'Hello there.')['conversation_slug'] == 'c-1'
    key, record = _saved(state)
    assert key.startswith('tool_masky.conversation.') and record == {'slug': 'c-1', 'id': 'C1'}

    # Step 2: her next request (a new instance, the same state) finds it again by its slug
    receipt = _live(_caller(iglobal, 'user-a', 'org-a', state), 'And again.')
    assert receipt['conversation_slug'] == 'c-1' and client.created == 1
    assert ('get_conversation', 'c-1') in client.calls

    # Step 3: both turns went into the one conversation
    turns = [args[0] for name, *args in client.calls if name == 'send_turn']
    assert turns == ['C1', 'C1']
    _assert_nothing_on_the_global(iglobal)


def test_two_callers_keep_their_own_conversations_across_requests():
    """Each caller's requests go to that caller's conversation, never the other's."""
    # Step 1: two callers on one IGlobal, each with their own state, each making a first request
    client = FakeClient()
    iglobal = _shared_global(client)
    alice_state, bob_state = FakeState(), FakeState()
    assert _live(_caller(iglobal, 'user-a', 'org-a', alice_state), 'one')['conversation_slug'] == 'c-1'
    assert _live(_caller(iglobal, 'user-b', 'org-b', bob_state), 'two')['conversation_slug'] == 'c-2'

    # Step 2: each caller's later request goes back to their own conversation
    assert _live(_caller(iglobal, 'user-b', 'org-b', bob_state), 'three')['conversation_slug'] == 'c-2'
    assert _live(_caller(iglobal, 'user-a', 'org-a', alice_state), 'four')['conversation_slug'] == 'c-1'
    assert client.created == 2
    assert _saved(alice_state)[1]['slug'] == 'c-1' and _saved(bob_state)[1]['slug'] == 'c-2'
    _assert_nothing_on_the_global(iglobal)


def test_a_conversation_masky_no_longer_has_is_replaced_and_the_new_one_saved():
    """A saved conversation Masky answers 404 for is replaced by a new one, saved in its place."""
    # Step 1: the caller's state names a conversation that was deleted on Masky
    client = FakeClient()
    iglobal = _shared_global(client)
    state = FakeState()
    _live(_caller(iglobal, 'user-a', 'org-a', state), 'first')
    client.gone.add('c-1')

    # Step 2: the next request creates a new conversation and saves it instead
    assert _live(_caller(iglobal, 'user-a', 'org-a', state), 'second')['conversation_slug'] == 'c-2'
    assert _saved(state)[1] == {'slug': 'c-2', 'id': 'C2'} and client.created == 2


class _LockWatchingState(FakeState):
    """A caller's state that records, for every read and write, whether that key's lock was held."""

    def __init__(self):
        """Start empty, no key held, no access seen."""
        super().__init__()
        self.held = set()
        self.accesses = []

    def get(self, key, default=None):
        """Read, noting whether the key's lock was held."""
        self.accesses.append(('get', key, key in self.held))
        return super().get(key, default)

    def put(self, key, value, ttl=None):
        """Write, noting whether the key's lock was held."""
        self.accesses.append(('put', key, key in self.held))
        super().put(key, value, ttl)

    @contextlib.contextmanager
    def lock(self, key, timeout=10.0):
        """Hold the key for the block, marked held while it runs."""
        with super().lock(key, timeout):
            self.held.add(key)
            try:
                yield
            finally:
                self.held.discard(key)


def test_the_saved_conversation_is_read_and_written_under_the_lock_and_kept_a_week():
    """The read, the check and the save are one read-modify-write; each use keeps it seven more days."""
    # Step 1: one live call on a state that watches the lock around each access
    state = _LockWatchingState()
    _live(_caller(_shared_global(FakeClient()), 'user-a', 'org-a', state), 'hello')
    key, _ = _saved(state)

    # Step 2: the read and the save both ran while the key's lock was held, under one lock
    on_key = [(op, held) for op, name, held in state.accesses if name == key]
    assert ('get', True) in on_key and ('put', True) in on_key and all(held for _, held in on_key)
    assert state.locked == [key] and state.ttls == {key: 7 * 24 * 3600}


def test_a_configured_conversation_wins_and_the_callers_state_is_untouched():
    """With a Conversation configured, every record goes to it and nothing is saved for the caller."""
    client = FakeClient()
    state = FakeState()
    inst = _caller(_shared_global(client), 'user-a', 'org-a', state, conversation='c-7')
    assert _live(inst, 'hello')['conversation_slug'] == 'c-7'
    assert client.created == 0 and state.values == {} and state.locked == []


def test_a_caller_with_another_avatar_gets_another_conversation():
    """A conversation shows one avatar, so a call with another default avatar keeps one of its own."""
    client = FakeClient()
    iglobal = _shared_global(client)
    state = FakeState()
    _live(_caller(iglobal, 'user-a', 'org-a', state), 'one')
    other = _caller(iglobal, 'user-a', 'org-a', state, default_avatar='@someone')
    assert _live(other, 'two')['conversation_slug'] == 'c-2'
    assert len(state.values) == 2 and ('create_conversation', 'U2', 'A2') in client.calls


def test_the_node_passes_its_lints():
    """The node lint finds nothing: state keys carry the provider, and nothing is released in flush or close."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_masky', _LINT_SCRIPT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(NODE_DIR)] == []


# ---------------------------------------------------------------------------
# One call, several threads
# ---------------------------------------------------------------------------


def test_parallel_tool_calls_of_one_call_share_one_view(monkeypatch):
    """Threads of one call asking for the view at the same moment get one view, built once."""
    # Step 1: a for_call slow enough that every thread would build its own view without the lock
    iglobal = _shared_global(FakeClient())
    inst = _caller(iglobal, 'user-a', 'org-a')
    built = []
    original = iglobal.driver.for_call

    def slow_for_call(settings):
        """Build the view as the driver does, slowly, counting each build."""
        # The pause holds every racing thread inside the build; each build is recorded
        time.sleep(0.02)
        view = original(settings)
        built.append(view)
        return view

    monkeypatch.setattr(iglobal.driver, 'for_call', slow_for_call)

    # Step 2: eight threads of the one call ask for the view together
    barrier = threading.Barrier(8)
    views = []

    def ask():
        """Wait for the others, then take the call's view."""
        barrier.wait()
        views.append(inst._driver())

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # Step 3: one view was built and every thread holds it, so their registries are one
    assert len(built) == 1
    assert all(view is built[0] for view in views) and len(views) == 8
