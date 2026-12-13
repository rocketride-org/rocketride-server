"""Trusted application-side orchestration for permission-aware retrieval.

Only run this service behind an authenticated endpoint. The engine model
pipeline and candidate store must not be directly accessible to end users.
"""


class RetrievalError(RuntimeError):
    """The operation failed without revealing protected content."""


class AuthorizedRetrieval:
    """Verify the caller, check each reference, then fetch authorized content."""

    def __init__(self, validator, fga, candidates, fetch, model, freshness):
        self._validator, self._fga = validator, fga
        self._candidates, self._fetch, self._model, self._freshness = candidates, fetch, model, freshness

    def answer(self, access_token, question):
        """Send only authorized, freshly checked content to the model."""
        if not isinstance(question, str) or not question.strip():
            raise ValueError('A question is required.')
        try:
            identity = self._validator.verify(access_token)
            if not isinstance(identity.subject, str) or not identity.subject:
                raise RetrievalError('Identity verification failed.')
            refs = self._candidates(question)
            permitted = []
            for ref in refs:
                if not isinstance(ref, str) or not ref or self._freshness(ref) is not True:
                    raise RetrievalError('Permission state unavailable.')
                if self._fga.check(subject='user:' + identity.subject, relation='can_view', resource=ref) is True:
                    permitted.append(ref)
            # Abort before invoking the model if any freshness or FGA check fails.
            content = []
            for ref in permitted:
                item = self._fetch(ref)
                if self._freshness(ref) is not True:
                    raise RetrievalError('Permission state unavailable.')
                if self._fga.check(subject='user:' + identity.subject, relation='can_view', resource=ref) is True:
                    content.append(item)
            return self._model(question, content)
        except RetrievalError:
            raise
        except Exception:
            raise RetrievalError('Authorized retrieval could not be completed.') from None


class AuthorizedTupleSync:
    """Protect privileged tuple synchronization with trusted authorization."""

    def __init__(self, validator, authorize_admin, writer):
        self._validator, self._authorize_admin, self._writer = validator, authorize_admin, writer

    def sync(self, access_token, *, writes=(), deletes=()):
        try:
            identity = self._validator.verify(access_token)
            if self._authorize_admin(identity) is not True:
                raise RetrievalError('Administrative authorization denied.')
            self._writer.write_tuples(writes=writes, deletes=deletes)
        except RetrievalError:
            raise
        except Exception:
            raise RetrievalError('Permission synchronization failed.') from None
