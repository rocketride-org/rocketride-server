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
ServerBus: one server process's word to every other process of the same server.

Most of what a server process knows is its own: its connections, its engines.
A few changes must reach every process, because each keeps its own copy of
something the change makes wrong: the runs it holds of a deployment, team
or org, the door handles it keeps open on a database, the IGlobals its
controls built from a connection.

The bus carries a NAMED, CLOSED set of topics (``TOPICS``), each with one
payload shape of a few short string fields. A payload names what changed
(a row id), never a secret and never a row's content: a process that hears
the message reads anything else it needs from where it always does.

One primitive, two backends, as the state store has:

- ``MemoryServerBus``: in-process delivery, the OSS backend and the
  default. One process has no other process to tell, so this is all a
  single-process server needs.
- A networked backend for a multi-process deployment (Redis pub/sub in
  SaaS) installs itself with ``install_server_bus`` at startup, in
  ``account.init_account``, before anything subscribes.

THE CONTRACT a backend keeps. ``publish(topic, payload, sender=...)`` and
``subscribe(topic, handler, on_gap=...)`` are plain synchronous methods,
safe to call from any thread; ``publish`` may block for a network round
trip, so callers run it off the server's event loop (every publisher here
sends from a worker thread). ``publish`` refuses a topic outside ``TOPICS`` or a
payload of the wrong shape with ``ServerBusError`` before sending anything,
and raises whatever its transport raises when it cannot send; it never
retries on its own. Delivery is AT MOST ONCE and best effort: a message may
be lost (a process not connected when it was sent never sees it), may
arrive twice, and carries no order across publishers. A networked backend
delivers to every subscribed process, the publisher's own included; the
envelope's ``sender`` (the publisher's id, never part of the payload) lets a
subscriber skip its own. Everything a backend receives is DATA: it hands
each received envelope to ``Subscribers.deliver_encoded`` (or a decoded one
to ``Subscribers.deliver``), which validates the topic, the sender and the
payload's exact shape, drops a bad one with a warning that names at most
the topic, and calls each handler of the topic with a ``BusMessage``. A
handler runs on a thread that is not the server's event loop (the
publisher's own thread in ``MemoryServerBus``; the backend's listener or
worker thread in a networked one) and may block briefly; one that raises is
logged by its error type and never stops the others. A backend that loses
its connection and gets it back calls ``Subscribers.gap()`` once it is
listening again, so each subscriber can say what it may have missed; the
in-process backend has no gap and never calls it.

Adding a topic is one row in ``TOPICS`` (its name and its fields' bounds)
and one subscriber where the change is applied. The four ``holds.*``
topics carry an unpublish, a team's deletion, an org's deletion and a
person leaving an org or being disabled to every process, so each releases
the runs it holds of them (``TaskServer.subscribe_server_bus``);
``deploy_events`` publishes them. The
``doors.retire_target`` topic carries a database's retirement the same way,
so every process ends the door handles open on it
(``deploy_events.retire_door_targets``). The ``credentials.changed`` topic
carries a keyring write, so every process reaches the controls it runs on
the row (``TaskServer.publish_connection_changed``). The
``credentials.unreachable`` topic carries a person who can no longer reach a
row, so every process ends that person's runs on it
(``TaskServer.reach_lost``). The ``consent.revoked``
topic carries a revoked consent grant, so every process ends the runs that
rested on it (``TaskServer.publish_consent_revoked``). The ``nodes.changed``
topic carries a seed's writing of node rows, so every process reads its
nodes' credential types again and its open screens fetch the node list again
(``seed_nodes.announce_nodes_changed``, ``TaskServer.push_services_changed``).
The Stripe webhook
broadcast and the permission-change publication are the expected next
topics.
"""

import itertools
import json
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Dict, Mapping, Optional, Tuple, Union

from rocketlib import warning

from ai.constants import (
    CONST_SERVER_BUS_MAX_FIELD_LENGTH,
    CONST_SERVER_BUS_MAX_MESSAGE_BYTES,
    CONST_SERVER_BUS_MAX_SENDER_LENGTH,
)

# ==== Topics =====================================================================

#: A keyring row was written (its secret, fields, scopes, name or status changed, or it was deleted): every
#: process reaches the controls it runs on the row, as the writing process did. Payload: ``{'row_id': <the
#: row's id>, 'revoked': '1' for a disable or a delete, else '0'}``. Never a value of the row.
TOPIC_CREDENTIALS_CHANGED = 'credentials.changed'

#: A person can no longer reach a keyring row that stays as it is (removed from the team or the org that owns it):
#: every process ends that person's live runs whose own start found the row and began before the message was heard
#: (``TaskServer.reach_lost``). One message per row. Payload: ``{'user_id': <the person's id>, 'row_id': <the row's
#: id>}``.
TOPIC_CREDENTIALS_UNREACHABLE = 'credentials.unreachable'

#: A connection owner's consent grant was revoked: every process ends the live runs it runs that rested on it
#: (``TaskServer.consent_revoked``). Payload: ``{'org_id': <the owner's org>, 'owner_kind': 'user' | 'team' | 'org',
#: 'owner_id': <the owner's id>, 'publisher_org_id': <the publishing org>, 'subject_key': <the grant's subject key,
#: ai.credentials.consent.subject_key: 64 hex digits>}``. Never a use, a name or a setting.
TOPIC_CONSENT_REVOKED = 'consent.revoked'

#: An admin answered or refused a member's waiting consent request: every process refreshes the sessions it holds
#: of that member (``TaskServer.push_account_update``), so a screen waiting on the request hears it wherever the
#: member is connected. Payload: ``{'user_id': <the member who asked>}``.
TOPIC_CONSENT_ANSWERED = 'consent.answered'

#: A deployment was disabled or removed: every process releases the holds of the runs
#: resolved through it. Payload: ``{'org_id': <its org>, 'team_id': <its audience, the wire's
#: teamId: '=user/<uid>', '=team/<tid>', '=org/<oid>' or '@public'>, 'project_id': <its pipeline>}``.
TOPIC_HOLDS_RELEASE_DEPLOYMENT = 'holds.release_deployment'

#: A version of a pipeline was deleted: every process releases the holds of the runs of that version, on every
#: rung. Payload: ``{'org_id': <the pipeline's org>, 'project_id': <its registry name>, 'version': <the deleted
#: version, in decimal>}``.
TOPIC_HOLDS_RELEASE_VERSION = 'holds.release_version'

#: A team was deleted: every process releases the holds of the team's runs, of every
#: rung. Payload: ``{'org_id': <the team's org>, 'team_id': <the team's id>}``.
TOPIC_HOLDS_RELEASE_TEAM = 'holds.release_team'

#: An organization was deleted: every process releases the holds of the org's runs, of
#: every rung. Payload: ``{'org_id': <the org's id>}``.
TOPIC_HOLDS_RELEASE_ORG = 'holds.release_org'

#: A person left an organization or was disabled: every process ends the runs with no person behind them of the
#: person's personal publications in each organization the account no longer counts them a member of. Payload:
#: ``{'user_id': <the person's id>}``.
TOPIC_HOLDS_RELEASE_PUBLISHER = 'holds.release_publisher'

#: An owner's database was retired (its team deleted, its user gone from the organization):
#: every process drops the database's cached DSN and ends the door handles open on it. Payload:
#: ``{'target_key': <the database's key, doors.targets.provisioner_key: 'user:<oid>:<uid>',
#: 'team:<tid>' or '<oid>'>}``.
TOPIC_DOORS_RETIRE_TARGET = 'doors.retire_target'

#: A process wrote node rows on the rail (a seed, which runs in a process of its own): every server process reads
#: its nodes' credential types again (``node_store.refresh_declarations``) and tells its open screens the node list
#: changed, so each fetches it again (``TaskServer.push_services_changed``). One message per seed, never one per
#: node. Payload: ``{'org_id': <the org whose nodes were written: the platform's>}``.
TOPIC_NODES_CHANGED = 'nodes.changed'

#: The longest database key ``doors.targets.provisioner_key`` makes from ids within the field bound (the bound the
#: other topics put on each id): a user's, ``'user:' + org_id + ':' + user_id``, two ids and six characters.
#: One field bound would refuse a key of two long ids, and its retirement would reach no other process.
TARGET_KEY_LENGTH = 2 * CONST_SERVER_BUS_MAX_FIELD_LENGTH + len('user::')

#: The closed set of topics. Each maps its payload's fields, exactly, to the
#: most characters each may hold; every field is a non-empty string. A
#: message on a topic not named here, or whose payload has another field, a
#: missing one, or a value that is not such a string, is never delivered.
TOPICS: Mapping[str, Mapping[str, int]] = MappingProxyType(
    {
        TOPIC_CREDENTIALS_CHANGED: MappingProxyType({'row_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH, 'revoked': 1}),
        TOPIC_CREDENTIALS_UNREACHABLE: MappingProxyType(
            {'user_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH, 'row_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}
        ),
        TOPIC_CONSENT_REVOKED: MappingProxyType(
            {
                'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'owner_kind': len('team'),
                'owner_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'publisher_org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'subject_key': 64,
            }
        ),
        TOPIC_CONSENT_ANSWERED: MappingProxyType({'user_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}),
        TOPIC_HOLDS_RELEASE_DEPLOYMENT: MappingProxyType(
            {
                'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'team_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'project_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
            }
        ),
        TOPIC_HOLDS_RELEASE_VERSION: MappingProxyType(
            {
                'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'project_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
                'version': CONST_SERVER_BUS_MAX_FIELD_LENGTH,
            }
        ),
        TOPIC_HOLDS_RELEASE_TEAM: MappingProxyType(
            {'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH, 'team_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}
        ),
        TOPIC_HOLDS_RELEASE_ORG: MappingProxyType({'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}),
        TOPIC_HOLDS_RELEASE_PUBLISHER: MappingProxyType({'user_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}),
        TOPIC_DOORS_RETIRE_TARGET: MappingProxyType({'target_key': TARGET_KEY_LENGTH}),
        TOPIC_NODES_CHANGED: MappingProxyType({'org_id': CONST_SERVER_BUS_MAX_FIELD_LENGTH}),
    }
)

# ==== Errors and messages ========================================================


class ServerBusError(ValueError):
    """A publish or subscribe the bus refuses: a topic outside ``TOPICS``, a payload of the wrong shape, a bad sender."""


@dataclass(frozen=True)
class BusMessage:
    """
    One message as a subscriber's handler receives it, already validated.

    Attributes:
        topic: One of ``TOPICS``.
        payload: Exactly the topic's fields, each a non-empty string within
            its bound; read-only.
        sender: The publishing process's id (``publish``'s ``sender``), so a
            subscriber can skip a message it sent itself.
    """

    topic: str
    payload: Mapping[str, str]
    sender: str


#: A subscriber's handler: called with each valid message on its topic.
Handler = Callable[[BusMessage], None]

#: A subscriber's gap hook: called with its topic when the bus reconnected
#: after a gap, during which messages on the topic may have been lost.
GapHandler = Callable[[str], None]

#: Returned by ``subscribe``: ends the subscription; calling it again does nothing.
Unsubscribe = Callable[[], None]


def check_message(topic: Any, payload: Any, sender: Any) -> Optional[str]:
    """
    Whether a message has the one shape its topic allows.

    The reason returned names at most the topic, and only a topic of
    ``TOPICS``: a message from the bus is data, and a log line must never
    carry what it held.

    Args:
        topic: The message's topic.
        payload: Its payload.
        sender: The publishing process's id.

    Returns:
        None when the message is valid, else why it is not, for a log line.
    """
    # Step 1: a topic of the closed set; an unknown one is not quoted
    if not isinstance(topic, str) or topic not in TOPICS:
        return 'a message on an unknown topic'

    # Step 2: a sender a subscriber can compare with its own id
    if type(sender) is not str or not sender or len(sender) > CONST_SERVER_BUS_MAX_SENDER_LENGTH:
        return f'a {topic} message with no valid sender'

    # Step 3: exactly the topic's fields, each a non-empty string within its bound
    fields = TOPICS[topic]
    if not isinstance(payload, dict) or set(payload) != set(fields):
        return f'a {topic} message whose payload is not exactly the fields {sorted(fields)}'
    for name, bound in fields.items():
        value = payload[name]
        if type(value) is not str or not value or len(value) > bound:
            return f'a {topic} message whose {name} is not a string of 1 to {bound} characters'
    return None


def encode_message(topic: str, payload: Mapping[str, Any], sender: str) -> str:
    """
    The envelope a networked backend sends: one JSON object, validated before it leaves.

    Args:
        topic: One of ``TOPICS``.
        payload: The topic's fields.
        sender: The publishing process's id.

    Returns:
        ``{"topic": ..., "sender": ..., "payload": {...}}`` as JSON text.

    Raises:
        ServerBusError: The message is not of its topic's shape, or encodes
            to more than ``CONST_SERVER_BUS_MAX_MESSAGE_BYTES``.
    """
    plain = dict(payload) if isinstance(payload, Mapping) else payload
    reason = check_message(topic, plain, sender)
    if reason is not None:
        raise ServerBusError(f'the server bus refuses {reason}')
    text = json.dumps({'topic': topic, 'sender': sender, 'payload': plain}, separators=(',', ':'))
    if len(text.encode('utf-8')) > CONST_SERVER_BUS_MAX_MESSAGE_BYTES:
        raise ServerBusError(
            f'the server bus refuses a {topic} message over {CONST_SERVER_BUS_MAX_MESSAGE_BYTES} bytes'
        )
    return text


# ==== Subscribers ================================================================


class Subscribers:
    """
    The subscriptions of one bus, and the one place a message is validated and handed out.

    Every backend keeps one and delivers through it, so no backend can hand
    a handler a message that was not checked. Thread-safe: subscriptions may
    be added and ended while messages are delivered on other threads; a
    handler is never called with the table's lock held.
    """

    def __init__(self) -> None:
        """Start with no subscription."""
        self._lock = threading.Lock()
        # subscription id -> (topic, handler, gap hook)
        self._entries: Dict[int, Tuple[str, Handler, Optional[GapHandler]]] = {}
        self._ids = itertools.count(1)

    def add(self, topic: str, handler: Handler, on_gap: Optional[GapHandler] = None) -> Unsubscribe:
        """
        Subscribe ``handler`` to ``topic``.

        Args:
            topic: One of ``TOPICS``.
            handler: Called with each valid message on the topic.
            on_gap: Called with the topic when the bus reconnected after a gap.

        Returns:
            The call that ends the subscription.

        Raises:
            ServerBusError: ``topic`` is not one of ``TOPICS``.
        """
        if not isinstance(topic, str) or topic not in TOPICS:
            raise ServerBusError('the server bus has no such topic')
        with self._lock:
            entry_id = next(self._ids)
            self._entries[entry_id] = (topic, handler, on_gap)

        def unsubscribe() -> None:
            with self._lock:
                self._entries.pop(entry_id, None)

        return unsubscribe

    def deliver(self, topic: Any, payload: Any, sender: Any) -> int:
        """
        Validate a received message and call each handler of its topic.

        Args:
            topic: The message's topic, as received.
            payload: Its payload, as received.
            sender: The publishing process's id, as received.

        Returns:
            How many handlers were called; 0 for a message dropped as malformed.
        """
        # Step 1: data, checked; a bad one is dropped naming at most its topic
        reason = check_message(topic, payload, sender)
        if reason is not None:
            warning(f'The server bus dropped {reason}')
            return 0

        # Step 2: one read-only copy for every handler, taken outside the lock
        message = BusMessage(topic=topic, payload=MappingProxyType(dict(payload)), sender=sender)
        with self._lock:
            handlers = [handler for subscribed, handler, _ in self._entries.values() if subscribed == topic]

        # Step 3: each handler; one that fails never stops the next, and is
        # logged by its type only (its text could quote what it was working on)
        for handler in handlers:
            try:
                handler(message)
            except Exception as e:  # noqa: BLE001 - a subscriber's failure is its own
                warning(f'A server bus subscriber to {topic} failed: {type(e).__name__}')
        return len(handlers)

    def deliver_encoded(self, data: Union[str, bytes]) -> int:
        """
        Decode an envelope a networked backend received (``encode_message``'s form) and deliver it.

        Args:
            data: The envelope as received.

        Returns:
            How many handlers were called; 0 for an envelope dropped as malformed.
        """
        # Step 1: bounded before it is parsed
        size = len(data) if isinstance(data, bytes) else len(str(data).encode('utf-8'))
        if size > CONST_SERVER_BUS_MAX_MESSAGE_BYTES:
            warning(f'The server bus dropped a message over {CONST_SERVER_BUS_MAX_MESSAGE_BYTES} bytes')
            return 0

        # Step 2: one JSON object of exactly the envelope's three keys; nesting
        # past the decoder's depth (RecursionError) is dropped like any other
        try:
            envelope = json.loads(data)
        except (TypeError, ValueError, UnicodeDecodeError, RecursionError):
            warning('The server bus dropped a message that is not JSON')
            return 0
        if not isinstance(envelope, dict) or set(envelope) != {'topic', 'sender', 'payload'}:
            warning('The server bus dropped a message that is not an envelope of topic, sender and payload')
            return 0

        # Step 3: its message, checked and handed out
        return self.deliver(envelope['topic'], envelope['payload'], envelope['sender'])

    def gap(self) -> None:
        """
        The bus reconnected after a gap: tell each subscription that set a gap hook.

        A backend calls it once it is listening again. Each hook is called
        with its subscription's topic; one that raises is logged by its type
        and never stops the next.
        """
        with self._lock:
            hooks = [(topic, on_gap) for topic, _, on_gap in self._entries.values() if on_gap is not None]
        for topic, on_gap in hooks:
            try:
                on_gap(topic)
            except Exception as e:  # noqa: BLE001 - a subscriber's failure is its own
                warning(f'A server bus subscriber to {topic} failed on a gap: {type(e).__name__}')


# ==== The interface ==============================================================


class ServerBus(ABC):
    """
    How one server process tells every process of the server, its own included, that something changed.

    Both methods are synchronous and safe from any thread. See the module's
    contract for delivery (at most once, may be lost, may be duplicated,
    no order across publishers) and for the thread a handler runs on.
    """

    @abstractmethod
    def publish(self, topic: str, payload: Mapping[str, Any], *, sender: str) -> None:
        """
        Send a message to every subscriber of ``topic`` in every process.

        It returns once the message is handed to the transport (in-process:
        once every local handler has run). It does not wait for, or report,
        any other process's handling.

        Args:
            topic: One of ``TOPICS``.
            payload: Exactly the topic's fields, each a non-empty string within its bound.
            sender: This process's id, carried in the envelope beside the
                payload so a subscriber can skip its own message.

        Raises:
            ServerBusError: The topic or the payload's shape is refused;
                nothing was sent.
            Exception: The transport could not send (a networked backend);
                nothing is retried.
        """

    @abstractmethod
    def subscribe(self, topic: str, handler: Handler, *, on_gap: Optional[GapHandler] = None) -> Unsubscribe:
        """
        Call ``handler`` with each valid message on ``topic``, from any process.

        Args:
            topic: One of ``TOPICS``.
            handler: Called with a ``BusMessage``, off the server's event
                loop; it may block briefly and should not raise (a raise is
                logged by type).
            on_gap: Called with ``topic`` when the bus reconnected after a
                gap, during which messages may have been lost.

        Returns:
            The call that ends the subscription; calling it again does nothing.

        Raises:
            ServerBusError: ``topic`` is not one of ``TOPICS``.
            Exception: The transport could not subscribe (a networked backend).
        """


# ==== The in-process backend =====================================================


class MemoryServerBus(ServerBus):
    """
    The OSS backend: a publish is delivered at once, on the publisher's thread, to this process's subscribers.

    One process has no other to tell, so nothing leaves it. There is no
    connection to lose, so it never reports a gap.
    """

    def __init__(self) -> None:
        """Start with no subscription."""
        self._subscribers = Subscribers()

    def publish(self, topic: str, payload: Mapping[str, Any], *, sender: str) -> None:
        """Deliver to this process's subscribers of ``topic``, after the same check a networked backend makes."""
        plain = dict(payload) if isinstance(payload, Mapping) else payload
        reason = check_message(topic, plain, sender)
        if reason is not None:
            raise ServerBusError(f'the server bus refuses {reason}')
        self._subscribers.deliver(topic, plain, sender)

    def subscribe(self, topic: str, handler: Handler, *, on_gap: Optional[GapHandler] = None) -> Unsubscribe:
        """Add a subscription to this process's table."""
        return self._subscribers.add(topic, handler, on_gap)


# ==== The process bus ============================================================

_instance: Optional[ServerBus] = None
_instance_lock = threading.Lock()


def server_bus() -> ServerBus:
    """
    The server's bus: the installed backend, else the in-process one.

    Returns:
        ServerBus: One per server process.
    """
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = MemoryServerBus()
    return _instance


def install_server_bus(bus: Optional[ServerBus]) -> None:
    """
    Make ``bus`` the server's bus (a networked backend for a multi-process deployment).

    Called once at startup (``account.init_account``); None returns to
    the in-process backend on next use. Subscriptions made on the bus it
    replaces stay there, so a subscriber subscribes only after the install.

    Args:
        bus: The backend.
    """
    global _instance
    with _instance_lock:
        _instance = bus
