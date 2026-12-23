# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Persistent Memory node instance.

Keeps an agent's conversation: on the agent's ``conversation`` channel it
returns the earlier turns before a run and stores the new exchange after it.
On the data lanes it intercepts questions to attach session context, and
stores answers back into the session.
"""

from __future__ import annotations

import copy
import uuid

from rocketlib import IInstanceBase, Entry, debug, invoke_function
from rocketlib.types import IInvokeConversation
from ai.common.schema import Question, Answer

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
    _current_session_id: str | None = None

    def _store(self) -> PersistentMemoryStore:
        """
        This call's store: the control's backend with this call's history cap, summarization and session ttl.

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
        settings = self.settings
        redis = self.IGlobal.redis
        backend = redis.for_namespace(self._redis_namespace()) if redis is not None else StateBackend(self.state)

        # This call's knobs over it
        return PersistentMemoryStore(
            backend,
            max_history=settings.max_history,
            auto_summarize=settings.auto_summarize,
            session_ttl_hours=float(settings.session_ttl_hours),
            max_exchanges=settings.max_exchanges,
        )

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

    @invoke_function
    def load_conversation(self, param: IInvokeConversation.Load) -> None:
        """
        Answer an agent with the turns of the conversation this call names.

        Args:
            param: Its ``turns`` is set, oldest first; left None when the call has no ``session_id``.
        """
        session_id = self.settings.session_id
        if session_id:
            param.turns = self._store().load_turns(session_id)

    @invoke_function
    def append_conversation(self, param: IInvokeConversation.Append) -> None:
        """
        Store one exchange of an agent in the conversation this call names.

        Args:
            param: The user's question and the agent's answer.
        """
        session_id = self.settings.session_id
        if session_id:
            self._store().append_turns(session_id, param.user, param.assistant)

    def open(self, _obj: Entry) -> None:
        """Reset per-object state for the current pipeline item.

        Args:
            _obj: The object being opened (unused).
        """
        self._current_session_id = None

    def writeQuestions(self, question: Question) -> None:
        """Load session context from memory and attach to question metadata, then forward.

        If a ``session_id`` is present in the question metadata, retrieves all
        stored keys for that session and injects them as context so downstream
        nodes (e.g. LLMs) can use prior conversation state.

        Args:
            question: The question from the questions lane; it is copied, never mutated.
        """
        store = self._store()

        # Deep copy to prevent mutation of the original question
        question = copy.deepcopy(question)

        # Extract session_id from question metadata (if present)
        session_id = None
        if hasattr(question, 'metadata') and isinstance(question.metadata, dict):
            session_id = question.metadata.get('session_id')
        self._current_session_id = session_id

        if session_id:
            # Ensure session exists (resume or create).
            # Catch ValueError from malformed session_id so the pipeline
            # continues with the question forwarded unchanged.
            try:
                resume = store.resume_session(session_id)
                if not resume.get('ok'):
                    store.create_session(session_id)
            except ValueError:
                self._current_session_id = None
                debug(f'Ignoring invalid session_id in question metadata: {session_id!r}')
                self.instance.writeQuestions(question)
                return self.preventDefault()

            # Load all keys from the session
            keys_result = store.list_keys(session_id)
            if keys_result.get('ok'):
                memory_context = {}
                for key in keys_result.get('keys', []):
                    val_result = store.get(session_id, key)
                    if val_result.get('ok'):
                        memory_context[key] = val_result['value']

                if memory_context:
                    # Attach memory context to question metadata
                    if not hasattr(question, 'metadata') or question.metadata is None:
                        question.metadata = {}
                    question.metadata['memory_context'] = memory_context
                    debug(f'Attached {len(memory_context)} memory keys to question for session {session_id}')

        # Forward the (possibly enriched) question downstream. preventDefault()
        # suppresses the engine's automatic default forward, which would
        # otherwise deliver the question a second time (the unenriched original).
        self.instance.writeQuestions(question)
        return self.preventDefault()

    def writeAnswers(self, answer: Answer) -> None:
        """Store answer text in session memory for future retrieval, then forward.

        If the answer carries a ``session_id`` in its metadata, persists the
        answer text under the key ``last_answer`` (and increments a counter).

        Args:
            answer: The answer from the answers lane; it is copied, never mutated.
        """
        store = self._store()

        # Deep copy to prevent mutation
        answer = copy.deepcopy(answer)

        # Extract session_id from answer metadata
        session_id = None
        if hasattr(answer, 'metadata') and isinstance(answer.metadata, dict):
            session_id = answer.metadata.get('session_id')
        if not session_id:
            session_id = self._current_session_id

        if session_id:
            # Ensure session exists.
            # Catch ValueError from malformed session_id so the pipeline
            # continues with the answer forwarded unchanged.
            try:
                resume = store.resume_session(session_id)
                if not resume.get('ok'):
                    store.create_session(session_id)
            except ValueError:
                debug(f'Ignoring invalid session_id in answer metadata: {session_id!r}')
                self.instance.writeAnswers(answer)
                return self.preventDefault()

            # Store the answer text
            answer_text = answer.getText() if hasattr(answer, 'getText') else str(answer)
            store.put(session_id, 'last_answer', answer_text)

            # Atomic increment: in-memory backend uses a lock, Redis uses INCRBY
            store.increment(session_id, 'answer_count')

            debug(f'Stored answer in session {session_id}')

        # Forward the answer downstream. preventDefault() suppresses the
        # engine's automatic default forward, which would otherwise deliver
        # the answer a second time (a separate deep-copied object).
        self.instance.writeAnswers(answer)
        return self.preventDefault()
