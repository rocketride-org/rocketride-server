# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
RocketRide Chat Pipeline Configuration with Dynamic LLM Provider Selection.

This module provides a dynamic pipeline configuration for AI chat operations that
automatically selects and configures the appropriate Large Language Model (LLM)
provider based on available API keys in environment variables.

Usage:
    from chat_pipeline import connect_chat_llm, disconnect_chat_llm, get_chat_pipeline

    # The LLM node runs on a keyring connection made from the env key (for
    # Ollama, the env host), which it names. Everything after the setup is
    # inside the try, so a run that fails still removes the connection from
    # the developer's keyring
    connection = await connect_chat_llm(client)
    try:
        result = await client.use(pipeline=get_chat_pipeline(connection), token=token_override)
        ...
    finally:
        await disconnect_chat_llm(client, connection)
"""

import os
import uuid
from typing import Any, Dict, Optional, Tuple

#: The connection an LLM node needs: its credential type, its secret fields and its plain fields.
Connection = Tuple[str, Dict[str, str], Dict[str, Any]]


def _choose_llm() -> Tuple[Dict[str, Any], Connection]:
    """
    Choose the LLM node from the provider keys in the environment, and the connection it needs.

    Neither a key nor a server address goes in the node's config (the
    converted schemas refuse both): each becomes a field of a keyring
    connection (:func:`connect_chat_llm`) the node names.

    Priority Order:
    1. OpenAI (ROCKETRIDE_OPENAI_KEY)
    2. Anthropic (ROCKETRIDE_ANTHROPIC_KEY)
    3. Gemini (ROCKETRIDE_GEMINI_KEY), whose connection is a Google one in its ``apiKey`` credential
       mode, its key stored under that mode (``apiKey.apikey``)
    4. Ollama (ROCKETRIDE_OLLAMA_HOST), whose connection holds the server's address and no key

    Returns:
        ``(component, (credential type, secret fields, fields))``.
    """
    openai_key = os.environ.get('ROCKETRIDE_OPENAI_KEY')
    anthropic_key = os.environ.get('ROCKETRIDE_ANTHROPIC_KEY')
    gemini_key = os.environ.get('ROCKETRIDE_GEMINI_KEY')
    ollama_host = os.environ.get('ROCKETRIDE_OLLAMA_HOST')

    if openai_key:
        component = {
            'id': 'llm_openai_1',
            'provider': 'rocketride.llm_openai',
            'config': {'model': 'gpt-5.5'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('openai', {'apikey': openai_key}, {})
    elif anthropic_key:
        component = {
            'id': 'llm_anthropic_1',
            'provider': 'rocketride.llm_anthropic',
            'config': {'model': 'claude-sonnet-5-5'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('anthropic', {'apikey': anthropic_key}, {})
    elif gemini_key:
        component = {
            'id': 'llm_gemini_1',
            'provider': 'rocketride.llm_gemini',
            'config': {'model': 'models/gemini-helium'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('google', {'apiKey.apikey': gemini_key}, {'credentialMode': 'apiKey'})
    elif ollama_host:
        component = {
            'id': 'llm_ollama_1',
            'provider': 'rocketride.llm_ollama',
            'config': {'model': 'qwen3.8:latest'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('ollama', {}, {'serverbase': ollama_host})
    else:
        raise RuntimeError(
            'No LLM API key found. Please set one of the following environment variables:\n- ROCKETRIDE_OPENAI_KEY (for OpenAI GPT-5.5)\n- ROCKETRIDE_ANTHROPIC_KEY (for Anthropic Claude)\n- ROCKETRIDE_GEMINI_KEY (for Google Gemini)\n- ROCKETRIDE_OLLAMA_HOST (for Ollama)'
        )


def get_chat_pipeline(connection: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """
    Get the chat pipeline configuration.

    This function creates the pipeline lazily on demand, avoiding the need
    for LLM API keys to be present at module load time.

    Args:
        connection: What :func:`connect_chat_llm` answered: the LLM node names
            it (``"connection": "<name>"``); None for a pipeline shown without one.

    Returns:
        Complete pipeline configuration for chat-based LLM interactions.
    """
    llm_component, _ = _choose_llm()
    if connection is not None:
        llm_component = {**llm_component, 'config': {'connection': connection['name'], **llm_component['config']}}

    return {
        'schema': 2,
        'components': [
            {
                'id': 'chat_1',
                'provider': 'rocketride.chat',
                'config': {
                    'hideForm': True,
                    'mode': 'Source',
                    'type': 'rocketride.chat',
                },
            },
            llm_component,
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'answers', 'from': llm_component['id']}],
            },
        ],
        'source': 'chat_1',
        'project_id': '8b866c3b-6c76-42d7-8091-301be3dce0f2',
    }


async def connect_chat_llm(client: Any) -> Optional[Dict[str, str]]:
    """
    Make the chat pipeline's LLM node its connection: a keyring connection of the caller's own, from the env key.

    It is made under a name of its own, which the node names
    (:func:`get_chat_pipeline`). An Ollama connection holds the env host as
    its server address and no key; Gemini's is a Google connection in its
    ``apiKey`` mode. The connection's summary never carries the key, and
    nothing here logs it.

    Args:
        client: A connected client.

    Returns:
        ``{'id', 'name'}``: the name for the node's ``connection`` and the
        id for :func:`disconnect_chat_llm`.
    """
    _, (credential_type, secret_fields, fields) = _choose_llm()
    name = f'chat-test-{uuid.uuid4().hex[:12]}'
    # Plain fields only where the type has some (Ollama's server address, Google's credential mode)
    plain = {'fields': fields} if fields else {}
    created = await client.credentials.create(
        type=credential_type,
        scope='user',
        name=name,
        secret_fields=secret_fields,
        **plain,
    )
    return {'id': created['id'], 'name': name}


async def disconnect_chat_llm(client: Any, connection: Optional[Dict[str, str]]) -> None:
    """
    Remove the connection :func:`connect_chat_llm` made; a no-op for None.

    A removal that fails is raised: a test's teardown must not leave a
    connection behind in the developer's keyring without saying so.

    Args:
        client: The client that made it, still connected.
        connection: What :func:`connect_chat_llm` answered, or None.

    Raises:
        Exception: The keyring refused the removal.
    """
    if connection is None:
        return
    await client.credentials.delete(connection['id'])
