"""
Mock mistral_common.tokens.tokenizers.mistral for llm_vision_mistral node testing.

The node builds one tokenizer per model with ``MistralTokenizer.from_model(model, strict=True)``, falls back to
``MistralTokenizer.v3()`` for a model it does not know, and counts tokens as ``len(tokenizer.encode(text))``. This
stand-in answers all three, counting a token per word, and reads no tokenizer file.
"""


class MistralTokenizer:
    """A tokenizer that counts a token per whitespace-separated word."""

    def __init__(self, model: str = 'v3'):
        self.model = model

    @classmethod
    def from_model(cls, model: str, strict: bool = False) -> 'MistralTokenizer':
        """The tokenizer of ``model``; every model is known here."""
        return cls(model)

    @classmethod
    def v3(cls, **kwargs) -> 'MistralTokenizer':
        """The v3 tokenizer, the node's fallback."""
        return cls('v3')

    def encode(self, text, *args, **kwargs) -> list:
        """One token id per word of ``text``."""
        return list(range(len(str(text).split())))
