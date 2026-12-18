"""
Mock anthropic package for LLM node testing.

When RR_MOCK is set, this replaces the real anthropic SDK so validateConfig
in llm_anthropic does not call real APIs.
"""


class APIError(Exception):
    pass


class APIStatusError(APIError):
    pass


class APIConnectionError(APIError):
    pass


class APITimeoutError(APIError):
    pass


class RateLimitError(APIError):
    pass


class AuthenticationError(APIError):
    pass


class BadRequestError(APIError):
    pass


class PermissionDeniedError(APIError):
    pass


class NotFoundError(APIError):
    pass


class InternalServerError(APIError):
    pass


class _MockMessages:
    def create(self, model=None, max_tokens=None, messages=None, **kwargs):
        return type('Obj', (), {'content': [], 'id': 'mock', 'model': model})()


class Anthropic:
    """Mock Anthropic client - no real API calls."""

    def __init__(self, api_key=None, **kwargs):
        self.api_key = api_key

    @property
    def messages(self):
        return _MockMessages()


class DefaultHttpxClient:
    """Mock of the SDK's default HTTP client: a chat builds its own and closes it when it ends."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.is_closed = False

    def close(self):
        self.is_closed = True


class DefaultAsyncHttpxClient:
    """Mock of the SDK's default async HTTP client: a chat builds its own and closes it when it ends."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.is_closed = False

    async def aclose(self):
        self.is_closed = True
