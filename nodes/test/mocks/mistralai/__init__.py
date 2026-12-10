"""
Mock mistralai package for llm_mistral node testing.

When RR_MOCK is set, this replaces the real mistralai SDK so the node's chat
calls reach no API. The node imports its client from ``mistralai.client``.
"""

from .client import Mistral

__all__ = ['Mistral']
