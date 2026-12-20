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

    # The LLM node runs on a keyring connection made from the env key, chosen
    # under the run's key (a token override is the run's project id). The
    # setup stays outside the try (it removes its own connection when it
    # fails); everything after it is inside, so a run that fails still
    # removes the connection from the developer's keyring
    connection = await connect_chat_llm(client, token_override)
    try:
        result = await client.use(pipeline=get_chat_pipeline(), token=token_override)
        ...
    finally:
        await disconnect_chat_llm(client, connection)
"""

import os
import sys
import uuid
from typing import Any, Dict, Optional, Tuple


def _choose_llm() -> Tuple[Dict[str, Any], Optional[Tuple[str, str]]]:
    """
    Choose the LLM node from the provider keys in the environment, and the connection it needs.

    A key never goes in the node's config (the converted schemas refuse one):
    it becomes a keyring connection (:func:`connect_chat_llm`) chosen for the node.

    Priority Order:
    1. OpenAI (ROCKETRIDE_OPENAI_KEY)
    2. Anthropic (ROCKETRIDE_ANTHROPIC_KEY)
    3. Gemini (ROCKETRIDE_GEMINI_KEY)
    4. Ollama (ROCKETRIDE_OLLAMA_HOST), which needs no connection

    Returns:
        ``(component, (credential type, key))``; the connection is None for Ollama.
    """
    openai_key = os.environ.get('ROCKETRIDE_OPENAI_KEY')
    anthropic_key = os.environ.get('ROCKETRIDE_ANTHROPIC_KEY')
    gemini_key = os.environ.get('ROCKETRIDE_GEMINI_KEY')
    ollama_host = os.environ.get('ROCKETRIDE_OLLAMA_HOST')

    if openai_key:
        component = {
            'id': 'llm_openai_1',
            'provider': 'rocketride.llm_openai',
            'config': {'model': 'gpt-5.2'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('openai', openai_key)
    elif anthropic_key:
        component = {
            'id': 'llm_anthropic_1',
            'provider': 'rocketride.llm_anthropic',
            'config': {'model': 'claude-sonnet-4-6'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('anthropic', anthropic_key)
    elif gemini_key:
        component = {
            'id': 'llm_gemini_1',
            'provider': 'rocketride.llm_gemini',
            'config': {'model': 'models/gemini-3.1-pro-preview'},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, ('gemini', gemini_key)
    elif ollama_host:
        component = {
            'id': 'llm_ollama_1',
            'provider': 'rocketride.llm_ollama',
            'config': {'model': 'llama3.3:latest', 'serverbase': ollama_host},
            'input': [{'lane': 'questions', 'from': 'chat_1'}],
        }
        return component, None
    else:
        raise RuntimeError(
            'No LLM API key found. Please set one of the following environment variables:\n- ROCKETRIDE_OPENAI_KEY (for OpenAI GPT-4)\n- ROCKETRIDE_ANTHROPIC_KEY (for Anthropic Claude)\n- ROCKETRIDE_GEMINI_KEY (for Google Gemini)\n- ROCKETRIDE_OLLAMA_HOST (for Ollama)'
        )


def get_chat_pipeline() -> Dict[str, Any]:
    """
    Get the chat pipeline configuration.

    This function creates the pipeline lazily on demand, avoiding the need
    for LLM API keys to be present at module load time.

    Returns:
        Complete pipeline configuration for chat-based LLM interactions.
    """
    llm_component, _ = _choose_llm()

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


async def connect_chat_llm(client: Any, project_id: str) -> Optional[str]:
    """
    Give the chat pipeline's LLM node its connection: a keyring connection made from the env key, the person's own choice for the node.

    The choice is kept under the key the run reads it under:
    ``<developerId>.<project id>``, the signed-in organization's developer id,
    where the project id is the ``token`` override when the run passes one:
    the server writes the token over the spec's
    ``project_id`` before it derives the key (``TaskServer.start_task``), so
    the pipeline's own ``project_id`` is NOT the key then. Ollama needs no
    connection. The connection's summary
    never carries the key, and nothing here logs it.

    Args:
        client: A connected client.
        project_id: The run's project id: its ``token`` override, else the pipeline's ``project_id``.

    Returns:
        The connection's id, for :func:`disconnect_chat_llm`; None when none was made.
    """
    component, connection = _choose_llm()
    if connection is None:
        return None
    credential_type, key = connection
    created = await client.credentials.create(
        type=credential_type,
        scope='user',
        name=f'chat-test-{uuid.uuid4().hex[:12]}',
        secret_fields={'apikey': key},
    )
    try:
        # The person's own choice for this use: an older connection of theirs of the type (their default) is not used
        organization = (client.get_account_info() or {}).get('organization') or {}
        await client.credentials.use(
            f'{organization.get("developerId") or ""}.{project_id}', component['id'], created['id']
        )
    except BaseException:
        # The connection was made but never chosen: it goes, so a failed setup
        # leaves nothing behind. The use failure stays the one raised; a
        # removal that fails too is reported by the connection's id (never
        # the key), so it can be removed by hand
        try:
            await disconnect_chat_llm(client, created['id'])
        except Exception as exc:
            print(
                f'[chat_pipeline] connection {created["id"]} was made but could not be removed '
                f'({type(exc).__name__}): delete it by hand',
                file=sys.stderr,
            )
        raise
    return created['id']


async def disconnect_chat_llm(client: Any, connection_id: Optional[str]) -> None:
    """
    Remove the connection :func:`connect_chat_llm` made (and with it the choice); a no-op for none.

    A removal that fails is raised: a test's teardown must not leave a
    connection behind in the developer's keyring without saying so.

    Args:
        client: The client that made it, still connected.
        connection_id: The connection's id, or None.

    Raises:
        Exception: The keyring refused the removal.
    """
    if connection_id is None:
        return
    await client.credentials.delete(connection_id)
