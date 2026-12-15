# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent Memory node instance.

Carries a conversation across calls: on the questions lane it adds the
session's earlier turns to the question's history and records the question;
on the answers lane it records the answer. The per-call ``session_id`` names
the session.
"""

from __future__ import annotations

import uuid

from rocketlib import IInstanceBase
from ai.common.schema import Answer, Question, QuestionHistory

from .IGlobal import IGlobal
from .memory_store import PersistentMemoryStore, StateBackend

# ==== Constants ==================================================================

#: Where the caller's namespace in the control's Redis is kept: the provider's
#: own folder in the caller's ``.node-storage``.
REDIS_NAMESPACE_PATH = 'memory_persistent/redis-namespace.json'


class IInstance(IInstanceBase):
    """
    One call's view of the caller's sessions.

    preventDefault() raises immediately, so no code may follow it — anything
    added after a preventDefault() call is unreachable at runtime.
    """

    IGlobal: IGlobal

    def _store(self) -> PersistentMemoryStore:
        """
        This call's store: the control's backend with this call's session ttl.

        A session is a conversation of ONE caller, so both backends keep it in
        the caller's scope (the doors' default): a session id names a session
        of that caller only, on whichever replica and from whichever of the
        caller's pipelines serves the call. On the ``memory`` branch the
        backend is this binding's ``self.state``, which the server keys by the
        caller. On the ``redis`` branch it is the control's pool, which every
        caller whose call reaches that Redis shares, so the call's view keeps
        the caller's sessions under the caller's namespace (plan 12 B).

        Returns:
            The store this call reads and writes.
        """
        # The caller's view of the backend: the Redis pool in the caller's namespace, else the caller's state
        redis = self.IGlobal.redis
        backend = redis.for_namespace(self._redis_namespace()) if redis is not None else StateBackend(self.state)

        # This call's knob over it
        return PersistentMemoryStore(backend, session_ttl_hours=float(self.settings.session_ttl_hours))

    def _redis_namespace(self) -> str:
        """
        The caller's namespace in the control's Redis.

        The node never keys what it keeps by the caller's identity (plan 4.1
        rule 7, 5.7): the namespace is a random id created once in the
        caller's ``.node-storage`` (the files door's default scope, which the
        server resolves to the binding's caller), under the provider's own
        folder, and read back by every later call on any replica. A file, not
        state: a session in Redis may outlive the state store's seven days.
        The first calls of the caller, from any of its pipelines on any
        replica, can all find no namespace; each proposes one with
        ``self.files.create_json``, the store's atomic create-if-absent, so
        exactly one proposal is stored and every call uses that one.

        Returns:
            The namespace id.
        """
        # 1. The namespace the caller's files hold: the usual case, a stat and a read
        files = self.files
        if files.stat(REDIS_NAMESPACE_PATH).get('exists'):
            return files.get_json(REDIS_NAMESPACE_PATH)['namespace']

        # 2. None yet: propose one; the store creates the file for exactly one proposal of all that race
        proposed = uuid.uuid4().hex
        if files.create_json(REDIS_NAMESPACE_PATH, {'namespace': proposed}):
            return proposed

        # 3. Another call's proposal stands (or this one's, when the store retried the create after
        #    it landed): the namespace is the one in the file
        return files.get_json(REDIS_NAMESPACE_PATH)['namespace']

    def _session(self) -> PersistentMemoryStore:
        """
        This call's store, with the session the per-call ``session_id`` names resumed or created.

        Returns:
            The store.

        Raises:
            ValueError: The store refuses the session id (its message says which rule it breaks).
            RuntimeError: The store cannot create the session (its message says why, such as its limit).
        """
        store = self._store()
        _ok(store.open_session(self.settings.session_id))
        return store

    def writeQuestions(self, question: Question) -> None:
        """Add the session's earlier turns to the question, record the question as a turn, then forward it.

        The turns go into ``history``, which every LLM and agent node already
        renders into its prompt, before the history the caller sent itself.
        A call that names no session forwards the question unchanged.

        Args:
            question: The question from the questions lane; it is copied, never mutated.

        Raises:
            ValueError: The call names a session for a turn-mode question, or the
                question alone is larger than one session of the memory backend holds.
        """
        session_id = self.settings.session_id
        if session_id:
            # A turn-mode question carries the whole conversation in messages: its caller keeps it
            if question.isTurn():
                raise ValueError(
                    'memory_persistent keeps the conversation of prompt questions; a turn-mode question '
                    '(messages) carries its own, so send it with no session_id'
                )
            store = self._session()
            keep = self.settings.max_history

            # The session's turns first, then the history the caller sent, on a copy: the lane
            # hands this same question to every listener
            turns = _ok(store.get_history(session_id, limit=keep))['entries']
            earlier = [QuestionHistory(role=turn['role'], content=turn['content']) for turn in turns]
            question = question.model_copy(update={'history': [*earlier, *(question.history or [])]})

            # This question is the session's next turn
            said = '\n'.join(text.text for text in question.questions or [])
            if said:
                _ok(store.append_history(session_id, {'role': 'user', 'content': said}, keep))

        # Forward the (possibly enriched) question downstream. preventDefault()
        # suppresses the engine's automatic default forward, which would
        # otherwise deliver the question a second time (the unenriched original).
        self.instance.writeQuestions(question)
        return self.preventDefault()

    def writeAnswers(self, answer: Answer) -> None:
        """Record the answer as the session's next turn, then forward it unchanged.

        A call that names no session forwards the answer and keeps nothing.

        Args:
            answer: The answer from the answers lane.

        Raises:
            ValueError: The answer alone is larger than one session of the memory backend holds.
        """
        session_id = self.settings.session_id
        if session_id:
            entry = {'role': 'assistant', 'content': answer.getText()}
            _ok(self._session().append_history(session_id, entry, self.settings.max_history))

        # Forward the answer downstream. preventDefault() suppresses the
        # engine's automatic default forward, which would otherwise deliver
        # the answer a second time.
        self.instance.writeAnswers(answer)
        return self.preventDefault()


def _ok(result: dict) -> dict:
    """
    A store answer that succeeded, else the store's reason as the call's error.

    Args:
        result: A store operation's answer (``{'ok': ..., 'error': ...}``).

    Returns:
        ``result`` when it is ``ok``.

    Raises:
        RuntimeError: It is not, naming the store's reason (a session that
            expired or cannot be created, such as at the store's limit).
    """
    if not result.get('ok'):
        raise RuntimeError(f'memory_persistent: {result["error"]}')
    return result
