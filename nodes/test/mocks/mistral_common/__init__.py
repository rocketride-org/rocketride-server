"""
Mock mistral_common package for llm_vision_mistral node testing.

When RR_MOCK is set, this replaces the real mistral_common so the node's token counting loads no tokenizer files.
The node imports ``MistralTokenizer`` from ``mistral_common.tokens.tokenizers.mistral``.
"""
