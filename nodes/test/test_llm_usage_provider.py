# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Every LLM and vision node names itself on the usage counters of its calls.

A call's ``llm.<kind>:<provider>:<model>`` counters name the NODE that made
it: ``ChatBase`` keeps the provider name the node's IGlobal builds it with
(``self.config.node.provider``, the node's protocol) as ``usage_provider``,
minus its ``llm_`` / ``image_`` kind and ``vision_`` part. The nodes that
call another provider's client (the OpenAI-compatible ones on
``ChatOpenAI``) are covered too: each is named for itself, never "openai".

The sweep reads every node directory with an ``llm_`` or ``image_vision_``
protocol: each protocol maps to its provider's name (never empty, never a
kind, never the client library), the IGlobal builds its Chat with the
node's provider name, and the Chat hands it to ChatBase. A provider's text
node and its vision node share the name (``llm_openai`` and
``image_vision_openai`` are both ``openai``; so are gemini, mistral and
ollama): the usage is that provider's either way. Every other node's name
is its own. The media nodes that book a provider's tokens are named the same
way (``rocketride.audio_generate_gemini`` is ``gemini``).
"""

import ast
import re
from pathlib import Path

import pytest

from ai.common.llm_adapter import usage_provider_name

_NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _protocols(node_dir: Path) -> list:
    """The protocols a node directory's service files declare, without ``://``."""
    found = []
    for services in sorted(node_dir.glob('services*.json')):
        text = services.read_text(encoding='utf-8')
        found += [match.rstrip(':/') for match in re.findall(r'"protocol"\s*:\s*"([^"]+)"', text)]
    return found


def _llm_nodes() -> list:
    """Every node directory with an LLM or vision protocol, with its protocols."""
    nodes = []
    for node_dir in sorted(path for path in _NODES.iterdir() if path.is_dir()):
        protocols = [p for p in _protocols(node_dir) if p.startswith(('rocketride.llm_', 'rocketride.image_vision_'))]
        if protocols:
            nodes.append((node_dir, protocols))
    return nodes


_LLM_NODES = _llm_nodes()


def _is_the_provider(node) -> bool:
    """Whether an expression is self.config.node.provider."""
    return ast.unparse(node) == 'self.config.node.provider'


def _chat_gets_the_provider(iglobal: Path) -> bool:
    """
    Whether the IGlobal builds its Chat with the node's own provider name as the first argument.

    The name may be passed as it is or through a local of the same function that
    is only ever assigned that name (provider = self.config.node.provider), so
    the check reads the code's structure rather than its text; a local assigned
    anything else anywhere in the function does not count.
    """
    tree = ast.parse(iglobal.read_text(encoding='utf-8'))
    calls = 0
    for function in (node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))):
        # Each local's assignments in this function: a name counts only if every one is the provider
        assigned: dict = {}
        for node in ast.walk(function):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assigned.setdefault(target.id, []).append(_is_the_provider(node.value))
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
                assigned.setdefault(node.target.id, []).append(
                    isinstance(node, ast.AnnAssign) and node.value is not None and _is_the_provider(node.value)
                )
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.NamedExpr, ast.withitem)):
                bound = node.optional_vars if isinstance(node, ast.withitem) else node.target
                for target in ast.walk(bound) if bound is not None else ():
                    if isinstance(target, ast.Name):
                        assigned.setdefault(target.id, []).append(False)
        aliases = {name for name, values in assigned.items() if values and all(values)}
        for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
            if not (isinstance(call.func, ast.Name) and call.func.id == 'Chat'):
                continue
            calls += 1
            first = call.args[0] if call.args else None
            if first is None or not (_is_the_provider(first) or (isinstance(first, ast.Name) and first.id in aliases)):
                return False
    return calls > 0


def test_the_sweep_sees_every_llm_and_vision_node_including_the_openai_compatible_ones():
    names = {node_dir.name for node_dir, _protocols in _LLM_NODES}
    assert {'llm_openai', 'llm_anthropic', 'llm_vision_openai', 'llm_vision_gemini'} <= names
    # The nodes that call through ChatOpenAI against their own endpoints
    assert {'llm_deepseek', 'llm_qwen', 'llm_kimi', 'llm_glm', 'llm_gmi_cloud', 'llm_baidu_qianfan'} <= names
    assert {'llm_minimax', 'llm_perplexity', 'llm_openai_api', 'llm_ollama'} <= names
    assert all(path.name.startswith('llm_') for path, _protocols in _LLM_NODES)


@pytest.mark.parametrize('node_dir, protocols', _LLM_NODES, ids=[path.name for path, _p in _LLM_NODES])
def test_each_llm_node_names_itself_on_its_usage_counters(node_dir, protocols):
    # Each protocol is its provider's name: never empty, never a kind, never the client library
    for protocol in protocols:
        named = usage_provider_name(protocol)
        assert named and not named.startswith(('llm_', 'image_', 'vision_')), (protocol, named)
        assert named != 'openai' or protocol in ('rocketride.llm_openai', 'rocketride.image_vision_openai'), (
            protocol,
            named,
        )

    # The IGlobal builds its Chat with the node's own provider name
    assert _chat_gets_the_provider(node_dir / 'IGlobal.py'), node_dir.name

    # The Chat hands that name on to ChatBase, which keeps it as usage_provider
    chats = [
        p.read_text(encoding='utf-8')
        for p in node_dir.glob('*.py')
        if p.name not in ('IGlobal.py', 'IInstance.py', 'IValidator.py', '__init__.py')
    ]
    assert any(re.search(r'super\(\)\.__init__\(\s*provider\s*,', text) for text in chats), node_dir.name


def test_chatbase_keeps_the_name_it_is_built_with():
    from ai.common.chat import ChatBase

    for protocol in {p for _d, protocols in _LLM_NODES for p in protocols}:
        assert ChatBase(protocol, {'model': 'm'}, {}).usage_provider == usage_provider_name(protocol)


def test_only_a_providers_text_and_vision_nodes_share_a_name():
    """openai, gemini, mistral and ollama each name a text node and a vision node; no other two protocols share one."""
    by_name: dict = {}
    for _node_dir, protocols in _LLM_NODES:
        for protocol in protocols:
            by_name.setdefault(usage_provider_name(protocol), set()).add(protocol)
    shared = {name: sorted(protocols) for name, protocols in by_name.items() if len(protocols) > 1}
    assert shared == {
        'gemini': ['rocketride.image_vision_gemini', 'rocketride.llm_gemini'],
        'mistral': ['rocketride.image_vision_mistral', 'rocketride.llm_mistral'],
        'ollama': ['rocketride.image_vision_ollama', 'rocketride.llm_ollama'],
        'openai': ['rocketride.image_vision_openai', 'rocketride.llm_openai'],
    }


def test_the_media_nodes_book_under_their_providers_name_as_its_llm_node_does():
    """The three Gemini media services book under gemini and OpenAI Images under openai, as the LLM nodes do."""
    protocols = [
        protocol
        for node in ('generate_gemini', 'image_generate_openai', 'image_generate_local')
        for protocol in _protocols(_NODES / node)
    ]
    assert {protocol: usage_provider_name(protocol) for protocol in protocols} == {
        'rocketride.image_generate_gemini': 'gemini',
        'rocketride.audio_generate_gemini': 'gemini',
        'rocketride.video_generate_gemini': 'gemini',
        'rocketride.image_generate_openai': 'openai',
        'rocketride.image_generate_local': 'local',
    }
    # The same names the LLM nodes' calls book under
    llm = {usage_provider_name(p) for _d, protocols in _LLM_NODES for p in protocols}
    assert {'gemini', 'openai'} <= llm
