"""
Mock mistralai.client for llm_mistral node testing.

The client the node builds (``Mistral(api_key=..., server_url=..., client=..., async_client=...)``),
the SDK configuration it turns telemetry off on, the context-manager exit its close calls, and
``chat.complete``, which answers a fixed stub with usage counts, as the real ``ChatCompletionResponse``
carries them.
"""

MOCK_LLM_RESPONSE = (
    'Mock LLM response. This stub is used when RR_MOCK is set so tests run without API keys or external services.'
)


class _Obj:
    """A plain attribute holder, standing in for the SDK's response models."""

    def __init__(self, **fields):
        self.__dict__.update(fields)


class _MockChat:
    """The client's ``chat`` resource: ``complete`` answers the fixed stub."""

    def complete(self, model=None, messages=None, **kwargs):
        message = _Obj(role='assistant', content=MOCK_LLM_RESPONSE)
        return _Obj(
            id='mock',
            model=model,
            choices=[_Obj(index=0, message=message, finish_reason='stop')],
            usage=_Obj(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )


class Mistral:
    """Mock Mistral client: no real API calls."""

    def __init__(self, api_key=None, server_url=None, client=None, async_client=None, **kwargs):
        self.api_key = api_key
        self.server_url = server_url
        self.sdk_configuration = _Obj(telemetry=None)
        self.chat = _MockChat()

    def __enter__(self):
        return self

    def __exit__(self, exc_type=None, exc=None, tb=None):
        return False
