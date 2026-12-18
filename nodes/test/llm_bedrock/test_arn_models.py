# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A Bedrock model given as an ARN takes its provider from the custom model's Model provider (F36).

Bedrock words each provider's request and reply its own way, and langchain-aws reads
the provider from the model id; an ARN (a provisioned, custom or imported model, an
application inference profile) does not name one, so the client raised at the first
call and ARN models never worked on v3. The custom model's Model provider now names it
for an ARN; a call without one is refused in our words before anything is sent, and
saving the node says so. These build objects through the real driver and the real
langchain-aws classes; no request is sent and no key is used.
"""

from __future__ import annotations

import importlib.util
import os
import types

import pytest

pytest.importorskip('langchain_aws')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_bedrock')

#: A provisioned model's ARN: it names no provider and no model.
_PROVISIONED = 'arn:aws:bedrock:us-east-1:123456789012:provisioned-model/abc123def456'

#: A foundation model's ARN: it names the model, a Claude that caches.
_FOUNDATION_CLAUDE = 'arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-3-7-sonnet-20250219-v1:0'


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_NODE_DIR, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config(model: str, provider=None) -> dict:
    custom = {'customModel': model, 'modelTotalTokens': 200000, 'modelOutputTokens': 1024}
    if provider is not None:
        custom['modelProvider'] = provider
    return {
        'model': 'custom',
        'custom': custom,
        'accessKey': 'AKIDEXAMPLE',
        'secretKey': 'secret-example',
        'region': 'us-east-1',
    }


def _driver(model: str, provider=None):
    """The node's module and its driver, built from a resolved config as the node builds it."""
    module = _load('_llm_bedrock_arn_test', 'bedrock.py')
    schema = rocketlib.getServiceSchema('rocketride.llm_bedrock')
    assert schema is not None, 'llm_bedrock is not registered with the engine'
    return module, module.Chat('llm_bedrock', resolveConfig(schema, _config(model, provider)), {})


def _object_for(chat, settings: dict):
    """The model object a call with ``settings`` is served by (the driver's own path)."""
    with chat.calling(chat.resolve_call(settings)):
        return chat._llm_for()


def test_an_arn_with_its_provider_builds_an_object_that_words_its_requests_for_that_provider():
    """A non-Anthropic ARN is a Converse object (test_arn_converse.py); an Anthropic one stays on InvokeModel."""
    from langchain_aws import ChatBedrockConverse

    module, chat = _driver(_PROVISIONED, 'meta')

    llm = _object_for(chat, {'customModel': _PROVISIONED, 'modelProvider': 'meta', 'modelOutputTokens': 1024})

    assert isinstance(llm, ChatBedrockConverse)
    assert llm.model_id == _PROVISIONED, 'an ARN is called as given'
    assert llm.provider == 'meta'

    claude = _object_for(chat, {'customModel': _PROVISIONED, 'modelProvider': 'anthropic', 'modelOutputTokens': 1024})
    assert isinstance(claude, module._ChatBedrock) and not claude.beta_use_converse_api
    assert claude._get_provider() == 'anthropic'


def test_an_arn_without_a_provider_is_refused_in_our_words_before_anything_is_built():
    module, chat = _driver(_PROVISIONED)

    with pytest.raises(ValueError) as refused:
        _object_for(chat, {'customModel': _PROVISIONED, 'modelOutputTokens': 1024})

    assert str(refused.value) == module.NO_PROVIDER_FOR_ARN
    assert not chat._keyed, 'no model object was built'


def test_the_client_alone_cannot_word_an_arn_without_a_provider():
    """Why the setting exists: langchain-aws itself refuses an ARN that names no provider."""
    _module, chat = _driver(_PROVISIONED)
    llm = chat._build(_PROVISIONED, 1024)

    with pytest.raises(ValueError, match='Model provider should be supplied'):
        llm._get_provider()


@pytest.mark.parametrize('provider', ['', '   ', 'ai21', 'Anthropic Claude', 3])
def test_a_provider_the_client_cannot_read_is_refused_for_an_arn(provider):
    module, _chat = _driver(_PROVISIONED)

    with pytest.raises(ValueError) as refused:
        module._arn_provider(_PROVISIONED, {'modelProvider': provider})
    assert str(refused.value) == module.NO_PROVIDER_FOR_ARN


#: An imported model's ARN (Custom Model Import): with OpenAI as its provider it is a GPT-OSS.
_IMPORTED = 'arn:aws:bedrock:us-east-1:123456789012:imported-model/gptoss1234ab'


def test_an_imported_openai_model_is_refused_in_our_words_before_anything_is_built():
    """An imported GPT-OSS takes a chat-completions body that neither Converse nor the client's InvokeModel words."""
    module, chat = _driver(_IMPORTED, 'openai')

    with pytest.raises(ValueError) as refused:
        _object_for(chat, {'customModel': _IMPORTED, 'modelProvider': 'openai', 'modelOutputTokens': 1024})

    assert str(refused.value) == module.IMPORTED_GPT_OSS
    # No model id is named: the node prefixes a bare id with the Region's group (us., eu., apac.), and AWS does not
    # serve every GPT-OSS id under every prefix, so a named id could be one the node cannot call (F64)
    assert 'gpt-oss-' not in module.IMPORTED_GPT_OSS
    assert not chat._keyed, 'no model object was built'


@pytest.mark.parametrize(
    ('model', 'provider'),
    [
        (_IMPORTED, 'meta'),  # an imported Llama goes to Converse as any other ARN
        (_PROVISIONED, 'openai'),  # a provisioned OpenAI model is not an imported one
    ],
)
def test_only_an_imported_model_with_openai_as_its_provider_is_refused(model, provider):
    module, _chat = _driver(model, provider)
    assert module._arn_provider(model, {'modelProvider': provider}) == provider


def test_saving_an_imported_openai_model_warns_and_names_no_model_id(monkeypatch):
    validator, warned = _validator(monkeypatch, _config(_IMPORTED, 'openai'))
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        'Amazon Bedrock: an imported model with OpenAI as its Model provider (an imported GPT-OSS) is not '
        "supported yet: choose another model that Bedrock serves in the node's Region."
    ]

    validator, warned = _validator(monkeypatch, _config(_IMPORTED, 'meta'))
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_model_id_that_names_its_provider_never_takes_the_setting():
    """A provider set by mistake can never re-word a request to a model whose id says otherwise."""
    module, chat = _driver('anthropic.claude-3-haiku-20240307-v1:0')

    assert module._arn_provider('us.anthropic.claude-3-haiku-20240307-v1:0', {'modelProvider': 'meta'}) is None
    llm = _object_for(
        chat,
        {'customModel': 'anthropic.claude-3-haiku-20240307-v1:0', 'modelProvider': 'meta', 'modelOutputTokens': 1024},
    )
    assert llm.provider is None
    assert llm._get_provider() == 'anthropic'


def test_the_provider_is_matched_without_regard_to_case_and_keys_the_cache():
    module, chat = _driver(_PROVISIONED, 'anthropic')

    assert module._arn_provider(_PROVISIONED, {'modelProvider': ' Anthropic '}) == 'anthropic'
    meta = _object_for(chat, {'customModel': _PROVISIONED, 'modelProvider': 'meta', 'modelOutputTokens': 1024})
    anthropic = _object_for(
        chat, {'customModel': _PROVISIONED, 'modelProvider': 'anthropic', 'modelOutputTokens': 1024}
    )
    assert meta is not anthropic and (meta.provider, anthropic.provider) == ('meta', 'anthropic')


@pytest.mark.parametrize(
    ('model', 'marked'),
    [
        # An ARN that names a Claude that caches is marked as that model is
        (_FOUNDATION_CLAUDE, True),
        # One that names a Claude 3 without caching is not
        ('arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-3-haiku-20240307-v1:0', False),
        # An opaque ARN is never marked, whatever its provider: it does not say which Claude it is
        (_PROVISIONED, False),
        ('arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/xyz789', False),
    ],
)
def test_an_arn_gets_the_cache_marker_only_when_it_names_a_model_that_caches(model, marked):
    module, _chat = _driver(_PROVISIONED, 'anthropic')
    assert module._accepts_cache_marker(model) is marked


def _validator(monkeypatch, conn_config: dict):
    module = _load('_llm_bedrock_arn_validator', 'IValidator.py')
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType='rocketride.llm_bedrock', connConfig=conn_config)
    return validator, warned


def test_saving_an_arn_without_a_provider_warns_and_with_one_does_not(monkeypatch):
    """Said at save, with no call to AWS: the warning names the setting to fill."""
    validator, warned = _validator(monkeypatch, _config(_PROVISIONED))
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        'Amazon Bedrock: the model id is an ARN, which does not name its provider: set the custom '
        "model's Model provider (Anthropic, Meta, Amazon, ...)."
    ]

    validator, warned = _validator(monkeypatch, _config(_PROVISIONED, 'meta'))
    validator.validateConfig(syntaxOnly=False)
    assert warned == []

    validator, warned = _validator(monkeypatch, _config('anthropic.claude-3-haiku-20240307-v1:0'))
    validator.validateConfig(syntaxOnly=False)
    assert warned == []
