"""
Mock openai package for LLM node testing.

When RR_MOCK is set, this replaces the real openai SDK so validateConfig
and any direct OpenAI usage in llm_openai, llm_perplexity, llm_deepseek do not
call real APIs.
"""


class APIError(Exception):
    pass


class APIStatusError(APIError):
    pass


class AuthenticationError(APIError):
    pass


class RateLimitError(APIError):
    pass


class APIConnectionError(APIError):
    pass


class APITimeoutError(APIConnectionError):
    pass


class OpenAIError(APIError):
    pass


class _MockChatCompletions:
    def create(self, model=None, messages=None, max_tokens=None, max_completion_tokens=None, **kwargs):
        # One answer, as the API shapes it: a node that reads choices[0].message.content (llm_vision_openai) gets
        # the same mock text the LangChain-based nodes' mock returns, and usage counts its tokens
        message = type('Message', (), {'role': 'assistant', 'content': 'Mock LLM response'})()
        choice = type('Choice', (), {'index': 0, 'message': message, 'finish_reason': 'stop'})()
        usage = type('Usage', (), {'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13})()
        return type('Obj', (), {'choices': [choice], 'usage': usage, 'model': model})()


class _MockChat:
    completions = _MockChatCompletions()


class OpenAI:
    """Mock OpenAI client - no real API calls."""

    def __init__(self, api_key=None, **kwargs):
        self.api_key = api_key

    @property
    def chat(self):
        return _MockChat()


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
