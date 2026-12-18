# =============================================================================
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
The params of the remaining node definitions (C.26: tools, text, media and the stateful nodes).

For every definition the C.26 tools package refactored, the engine's resolved
schema flags exactly the leaves the classification names as params, with
``tool: false`` on exactly the caller-only ones, and the control's config
(``IGlobal.config``) refuses every param its default branch reaches: a param
is per call and is read from ``self.settings``. The behaviour of the moved
reads is covered beside each node's own tests.
"""

from __future__ import annotations

import pytest

from .framework.controls import assert_config_refuses, assert_params, control_config

# ==== The table ====================================================================

_RESPONSE = ['laneName']

#: The scan_cropper scan types, each with its own detection branch.
_SCANS = ('album', 'detail', 'loose', 'textured')

#: The HTTP Request tool's caller-only setting: the default headers. The methods, the URL whitelist, the
#: authentication (the API key's header among it) and the limits are the node's configuration, never a call's.
_HTTP_REQUEST_PARAMS = ['defaultHeaders']

#: The GitHub tool's caller-only option. The read-only gate, the tool allowlist, the mutation gate and the
#: rate-limit retry policy are the node's configuration, never a call's.
_GITHUB_GATES = ['graphqlMaxResponseBytes']

#: Masky's caller-only settings: the timeouts and the pipeline action.
_MASKY_CALLER_ONLY = ['timeoutSec', 'pollIntervalSec', 'action']

#: Every Masky setting but the key, the namespace and the base URL.
_MASKY_PARAMS = [
    'defaultAvatar',
    'defaultLook',
    'language',
    'includeMediaUrls',
    'output',
    'textMode',
    'quality',
    'aspectRatio',
    'fps',
    'durationSec',
    'seed',
    'silent',
    'expandPrompt',
    'sourceImageUrl',
    'speechLine',
    'engine',
    'editEngine',
    'conversation',
    'turnMode',
    'turnOutput',
    'waitForTurn',
    *_MASKY_CALLER_ONLY,
]

#: The ner model entries, each with its own confidence threshold.
_NER_MODELS = ('bertBase', 'bertLarge', 'biomedical', 'custom', 'deberta', 'distilbert', 'xlmRoberta')

#: Every check the custom guardrails profile exposes.
_GUARDRAILS_CUSTOM = (
    'policy_mode',
    'enable_prompt_injection',
    'enable_content_safety',
    'enable_pii_detection',
    'enable_hallucination_check',
    'max_input_length',
    'max_tokens_estimate',
    'expected_format',
    'blocked_topics',
    'allowed_topics',
)

#: logical type -> (every param leaf path, the tool: false ones, the stored config the default view needs)
SCHEMAS = {
    'rocketride.tts_elevenlabs': (['model', 'voice'], [], {}),
    'rocketride.tts_openai': (['model', 'voice'], [], {}),
    'rocketride.tts_rime': (['model', 'arcana.voice', 'coda.voice', 'mistv2.voice', 'mistv3.voice'], [], {}),
    'rocketride.currency_convert_explicit': (
        ['source_currency', 'target_currency', 'rate', 'rate_date', 'amount_field', 'currency_field', 'decimals'],
        [],
        {},
    ),
    'rocketride.landing_ai_extract': (['strict'], [], {}),
    'rocketride.landing_ai_parse': (['model'], ['model'], {}),
    'rocketride.tool_daytona': (['exec_timeout_secs', 'max_output_chars'], [], {'apikey': 'k1'}),
    'rocketride.prompt': (['instructions'], [], {}),
    'rocketride.video_composer': (['profile', 'fps', 'high.crf', 'standard.crf'], [], {}),
    'rocketride.extract_facts': (['fields', 'validate', 'include_provenance'], [], {}),
    'rocketride.search_hybrid': (
        ['profile', 'top_k', 'rrf_k', 'balanced.alpha', 'keyword.alpha', 'semantic.alpha'],
        [],
        {},
    ),
    'rocketride.memory_persistent': (
        [
            'max_history',
            'auto_summarize',
            'memory.session_ttl_hours',
            'redis.session_ttl_hours',
            'connection.session_ttl_hours',
        ],
        [
            'max_history',
            'auto_summarize',
            'memory.session_ttl_hours',
            'redis.session_ttl_hours',
            'connection.session_ttl_hours',
        ],
        {},
    ),
    'rocketride.local_text_output': (['exclude'], ['exclude'], {}),
    'rocketride.extract_data': (['fields'], [], {}),
    'rocketride.preprocessor_llm': (['numberOfTokens'], [], {}),
    'rocketride.twelvelabs': (['instructions'], [], {}),
    'rocketride.tool_crustdata': (['defaultLimit'], [], {}),
    'rocketride.aparavi_aql': (['db_description'], ['db_description'], {'url': 'https://aql.example'}),
    'rocketride.tool_pipe': (['tool_description', 'return_type'], ['tool_description', 'return_type'], {}),
    'rocketride.mcp_client': (
        ['serverName', 'allowedTools'],
        ['serverName', 'allowedTools'],
        {'streamable-http': {'endpoint': 'https://mcp.example'}},
    ),
    'rocketride.tool_butterbase': (['serverName'], ['serverName'], {'bearer': 'k1'}),
    'rocketride.tool_skills': (['skills', 'folder'], ['skills', 'folder'], {}),
    'rocketride.media_inspect': (
        ['request', 'event_type', 'chunk_kb', 'max_input_mb', 'silence_db', 'silence_ms', 'peak_ms', 'scene_threshold'],
        ['chunk_kb', 'max_input_mb'],
        {},
    ),
    'rocketride.tool_deepl': (['targetLang', 'formality', 'modelType'], [], {}),
    'rocketride.tool_tavily': (['maxResults', 'searchDepth', 'topic'], [], {}),
    'rocketride.tool_exa_search': (['numResults', 'useAutoprompt', 'searchType', 'includeText'], [], {}),
    'rocketride.summarization': (
        ['numberOfSummaries', 'numberOfSummaryWords', 'numberOfKeyPointWords', 'numberOfEntities'],
        [],
        {},
    ),
    'rocketride.tool_python': (['timeout', 'allowedModules'], ['timeout', 'allowedModules'], {}),
    'rocketride.tool_guild': (
        ['agent', 'resultMode', 'timeout'],
        [],
        {'apiKeyId': 'k1', 'apiKeySecret': 'k2', 'owner': 'acme', 'workspace': 'ws'},
    ),
    'rocketride.authoritative_overlay': (['regulator_type', 'cik'], ['regulator_type', 'cik'], {}),
    'rocketride.chunker': (
        ['strategy', 'sentence.chunk_size', 'sentence.chunk_overlap']
        + ['token.chunk_size', 'token.chunk_overlap', 'token.encoding_name'],
        [],
        {},
    ),
    'rocketride.normalize_facts': (
        ['label_field', 'value_field', 'default_currency', 'decimal_format', 'label_to_metric'],
        [],
        {},
    ),
    'rocketride.schema_validate': (
        ['amount_field', 'currency_field', 'metric_field', 'category_field']
        + ['category_metric_map', 'sign', 'require_provenance'],
        ['require_provenance'],
        {},
    ),
    'rocketride.preprocessor_code': (['language'], [], {}),
    'rocketride.preprocessor_langchain': (
        ['splitter', 'mode', 'strlen', 'tokens', 'CharacterTextSplitter.separator']
        + ['RecursiveCharacterTextSplitter.separators', 'SpacyTextSplitter.model'],
        ['SpacyTextSplitter.model'],
        {},
    ),
    'rocketride.scan_cropper': (
        ['profile', 'deskew', 'quality', 'qualityTolerance', 'minArea', 'maxArea', 'maxAspect', 'skew']
        + ['ratioTolerance']
        + [f'{scan}.{key}' for scan in _SCANS for key in ('detectSize', 'texture', 'minRelative', 'maxDepth')],
        [],
        {},
    ),
    'rocketride.guardrails': (
        ['profile', 'basic.policy_mode', 'strict.policy_mode', 'strict.max_tokens_estimate', 'strict.expected_format']
        + [f'custom.{key}' for key in _GUARDRAILS_CUSTOM],
        ['profile', 'basic.policy_mode', 'strict.policy_mode', 'strict.max_tokens_estimate']
        + [f'custom.{key}' for key in _GUARDRAILS_CUSTOM if key != 'expected_format'],
        {},
    ),
    'rocketride.anonymize_text': (['anonymizeChar', 'entityTypes', 'redactionStyle'], ['entityTypes'], {}),
    'rocketride.ner': (
        ['store_in_metadata'] + [f'{model}.min_confidence' for model in _NER_MODELS],
        ['store_in_metadata'],
        {},
    ),
    'rocketride.audio_transcribe': (
        ['language', 'chunk_duration', 'beam_size', 'vad_filter', 'vad_threshold']
        + ['vad_min_silence_duration_ms', 'vad_speech_pad_ms', 'vad_max_speech_duration_s'],
        [],
        {},
    ),
    'rocketride.audio_tts': (['kokoro_voice'], [], {}),
    'rocketride.embedding_openai': (['model'], ['model'], {}),
    'rocketride.embedding_transformer': (
        ['custom.truncate_dim', 'custom.document_prefix', 'custom.query_prefix'],
        ['custom.truncate_dim'],
        {'profile': 'custom', 'custom': {'model': 'sentence-transformers/all-MiniLM-L6-v2'}},
    ),
    'rocketride.embedding_video': (
        [f'extraction.{key}' for key in ('interval', 'max_frames', 'start_time', 'duration', 'maxVideoSizeMB')],
        ['extraction.max_frames', 'extraction.maxVideoSizeMB'],
        {},
    ),
    'rocketride.rerank_cohere': (['profile', 'top_n', 'min_score', 'custom.model'], [], {}),
    'rocketride.accessibility_describe': (
        ['systemPrompt', 'prompt', 'prioritizeHazards', 'spatialFormat'],
        ['systemPrompt'],
        {},
    ),
    'rocketride.search_exa': (['type', 'numResults', 'includeHighlights', 'highlightChars'], [], {}),
    'rocketride.llamaparse': (
        ['configMode', 'advanced.advanced_config', 'simple.parse_mode', 'simple.spreadsheet_extract_sub_tables']
        + [f'simple.{mode}.lvm_model' for mode in ('agentic', 'agentic_plus', 'parse_page_with_lvm')]
        + ['simple.parse_page_with_lvm.system_prompt_append'],
        ['configMode', 'advanced.advanced_config', 'simple.parse_mode']
        + [f'simple.{mode}.lvm_model' for mode in ('agentic', 'agentic_plus', 'parse_page_with_lvm')],
        {},
    ),
    'rocketride.tool_bland_ai': (['voice', 'maxDuration', 'language', 'record'], ['maxDuration', 'record'], {}),
    'rocketride.tool_cognee': (['search_type', 'top_k', 'request_timeout'], [], {}),
    'rocketride.tool_git': (['safeMode', 'readOnlyMode'], ['safeMode', 'readOnlyMode'], {}),
    'rocketride.tool_http_request': (_HTTP_REQUEST_PARAMS, _HTTP_REQUEST_PARAMS, {}),
    'rocketride.tool_github': (['defaultRepo', *_GITHUB_GATES], _GITHUB_GATES, {}),
    'rocketride.tool_laserdata_memory': (
        ['namespace', 'allow_namespace_override', 'folded', 'recall_limit', 'op_timeout'],
        ['allow_namespace_override', 'op_timeout'],
        {'local': {'connection_string': 'u:p@h:1'}},
    ),
    'rocketride.tool_masky': (_MASKY_PARAMS, _MASKY_CALLER_ONLY, {'apikey': 'k1'}),
    'rocketride.tool_mem0': (
        ['user_id', 'agent_id', 'run_id', 'app_id', 'infer', 'wait', 'ingest_timeout', 'search_limit'],
        ['agent_id', 'app_id', 'wait', 'ingest_timeout'],
        {'api_key': 'k1'},
    ),
    'rocketride.tool_n8n': (
        ['workflow', 'payloadMode', 'mode', 'sync.syncTimeout', 'async.asyncTimeout', 'readOnly'],
        ['payloadMode', 'mode', 'sync.syncTimeout', 'async.asyncTimeout', 'readOnly'],
        {},
    ),
    'rocketride.tool_xtrace_memory': (
        ['wait', 'ingest_timeout', 'extract_artifacts', 'search_mode', 'search_limit'],
        ['wait', 'ingest_timeout'],
        {},
    ),
    'rocketride.reducto': (
        ['parse_mode', 'Contains_Handwritten_Text', 'Contains_Non_English_Text', 'Summarize_Text']
        + ['options', 'advanced_options', 'experimental_options'],
        [],
        {},
    ),
    **{
        f'rocketride.response_{lane}': (_RESPONSE, _RESPONSE, {})
        for lane in ('answers', 'audio', 'documents', 'hash', 'image', 'json', 'questions', 'table', 'text', 'video')
    },
}


@pytest.mark.parametrize('logical_type', sorted(SCHEMAS))
def test_the_schema_flags_exactly_the_classified_params(logical_type):
    params, caller_only, _stored = SCHEMAS[logical_type]
    assert_params(logical_type, params, caller_only)


@pytest.mark.parametrize('logical_type', sorted(SCHEMAS))
def test_the_control_config_refuses_every_param_it_reaches(logical_type):
    config = control_config(logical_type, SCHEMAS[logical_type][2])
    reachable = sorted(key for key in config.param_keys if key in config)
    assert reachable, f'{logical_type}: no param is reachable on the default branch'
    assert_config_refuses(config, reachable)


@pytest.mark.parametrize('logical_type', ['rocketride.tool_gohighlevel', 'rocketride.tool_pipedrive'])
def test_a_crm_tool_flags_no_param_its_access_settings_are_its_configuration(logical_type):
    # Read-only mode, the tool groups and the raw-request switch are the node's settings: no call may send one
    assert_params(logical_type, [])


def test_a_definition_with_no_param_rows_flags_nothing():
    # The generic response node keeps its lanes mapping (an array of items) as config
    assert_params('rocketride.response', [])
