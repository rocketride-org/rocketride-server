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
The openai SDK clients a node builds, or has LangChain build, sending only what the node's connection names.

The openai SDK fills three things from the engine's environment when its
client is built, even with an explicit key and base URL:

- ``OPENAI_ORG_ID`` becomes an ``OpenAI-Organization`` header, and LangChain's
  OpenAI classes also take ``OPENAI_ORGANIZATION`` for it. Neither the SDK nor
  LangChain can be told "no organization": ``None`` (and, in LangChain, any
  empty value) means "read the environment", and an empty string is sent as
  an empty header.
- ``OPENAI_PROJECT_ID`` becomes an ``OpenAI-Project`` header, with the same
  ``None`` rule.
- ``OPENAI_CUSTOM_HEADERS`` is parsed into headers that are sent with every
  request, after the ``Authorization`` header the key makes, so it can replace
  that header. No argument stops it.

Each of these rides on a request that carries the caller's key, to whatever
server the connection names. All three are read only while the client is
built; every request reads the client's ``organization``, ``project`` and
custom headers afresh. So :func:`openai_ignores_the_environment` sets them,
once the client is built, to what the node gave it: no organization, no
project, and only the headers the node passed.
"""

from typing import Any, Mapping, Optional

__all__ = ['OPENAI_API_BASE_URL', 'openai_ignores_the_environment']

#: The base URL of OpenAI's own API: what a node passes as ``base_url`` when its connection names no other
#: server. Passing it explicitly, never ``None``, keeps the SDK from reading ``OPENAI_BASE_URL`` from the
#: engine's environment, the same rule as the headers above.
OPENAI_API_BASE_URL = 'https://api.openai.com/v1'

#: Where LangChain's OpenAI classes (ChatOpenAI, ChatXAI, OpenAIEmbeddings) keep the SDK clients they build.
_LANGCHAIN_CLIENTS = ('root_client', 'root_async_client', 'client', 'async_client')


def _sdk_client(value: Any, kinds: tuple) -> Optional[Any]:
    """The openai client ``value`` is, or the one an SDK resource (``client.chat.completions``) belongs to."""
    if isinstance(value, kinds):
        return value
    owner = getattr(value, '_client', None)
    return owner if isinstance(owner, kinds) else None


def _hold(client: Any, headers: Mapping[str, str]) -> None:
    """Give one openai client no organization, no project and only ``headers`` of its own."""
    if not hasattr(client, '_custom_headers'):
        # The SDK no longer keeps its headers where this looks: fail rather than send the environment's
        raise AttributeError(f'{type(client).__name__} keeps no custom headers where expected; the openai SDK changed')
    client.organization = None
    client.project = None
    # OPENAI_ADMIN_KEY lands here from the environment; the node's connection names no admin key
    client.admin_api_key = None
    client._custom_headers = dict(headers)


def openai_ignores_the_environment(target: Any, default_headers: Optional[Mapping[str, str]] = None) -> Any:
    """
    Hold the openai clients of ``target`` to the node's own values, never the engine's environment.

    ``target`` is an ``openai.OpenAI`` / ``openai.AsyncOpenAI`` client the node
    built, or a LangChain object that built its own (``ChatOpenAI`` and its
    subclasses, ``ChatXAI``, ``OpenAIEmbeddings``). Every openai client it holds
    is left with no ``OpenAI-Organization`` header, no ``OpenAI-Project``
    header, and no custom header but those the node passed: for an SDK client,
    ``default_headers``; for a LangChain object, its own ``default_headers``.
    A LangChain object's ``openai_organization`` is cleared too, so it names
    no organization anywhere else either.

    Called right after the client is built, before its first request. Anything
    that holds no openai client is returned as it is.

    A held client must not be copied: ``client.copy()`` and its alias
    ``client.with_options()`` build the copy through ``__init__``, which reads
    the environment again, so the copy sends what the environment names. A
    node that needs other options builds a new client and holds it too.

    Args:
        target: The SDK client or the LangChain object.
        default_headers: For an SDK client, the ``default_headers`` the node
            built it with. A LangChain object's own are used instead.

    Returns:
        ``target``, so a node can hold it as it builds it.

    Raises:
        AttributeError: The openai SDK keeps its custom headers somewhere else,
            or a LangChain OpenAI object holds no openai client where this
            looks, so it cannot be held and must not be used.
    """
    try:
        # The classes from the module that defines them: a stand-in put on the package's name is not one
        from openai._client import AsyncOpenAI, OpenAI
    except ImportError:
        return target
    kinds = (OpenAI, AsyncOpenAI)

    client = _sdk_client(target, kinds)
    if client is not None:
        _hold(client, default_headers or {})
        return target

    headers = getattr(target, 'default_headers', None) or {}
    held = set()
    for name in _LANGCHAIN_CLIENTS:
        client = _sdk_client(getattr(target, name, None), kinds)
        if client is not None and id(client) not in held:
            _hold(client, headers)
            held.add(id(client))
    if not held and _is_langchain_openai(target):
        # A LangChain OpenAI object whose clients are not where this looks: fail rather than send the environment's
        raise AttributeError(f'{type(target).__name__} exposes no openai client where expected; LangChain changed')
    if held and getattr(target, 'openai_organization', None) is not None:
        target.openai_organization = None
    return target


def _is_langchain_openai(target: Any) -> bool:
    """Whether ``target`` is one of LangChain's OpenAI classes (chat, embeddings, and their subclasses such as ChatXAI)."""
    kinds = [
        kind
        for kind in (
            _langchain_class('langchain_openai.chat_models.base', 'BaseChatOpenAI'),
            _langchain_class('langchain_openai.embeddings.base', 'OpenAIEmbeddings'),
        )
        if kind is not None
    ]
    return bool(kinds) and isinstance(target, tuple(kinds))


def _langchain_class(module: str, name: str) -> Optional[type]:
    """
    One of LangChain's classes, or None when its module has never loaded and cannot be.

    A module this process has never loaded that fails to load, for any reason, holds no class, so
    nothing is an instance of it: None. ImportError alone is not enough, because langchain_openai
    builds classes from ``openai`` attributes as it is first imported (``openai.DefaultAsyncHttpxClient``),
    so an ``openai`` that lacks one (a stand-in a test installed) fails that first import with
    AttributeError. A module that has loaded is different: an object of its class can exist, so a
    lookup that fails there is a real fault (LangChain moved the class) and is raised.

    Args:
        module: The module that defines the class.
        name: The class's name.

    Returns:
        The class, or None.

    Raises:
        Exception: The module had loaded and the class cannot be had from it.
    """
    import importlib
    import sys

    loaded = module in sys.modules
    try:
        return getattr(importlib.import_module(module), name)
    except Exception:
        if loaded:
            raise
        return None
