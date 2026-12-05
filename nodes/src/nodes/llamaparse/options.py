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
The LlamaParse options the node's advanced JSON block may set, and why the others are refused.

The block used to be merged into the ``LlamaParse`` constructor whole (every
key but ``api_key``), so it could aim the client anywhere (``base_url``) or
hand it another client. The node now reaches LlamaParse only through its
connection at the egress proxy, so the block is read against an allow list:
the SDK's own options (llama-cloud-services 0.6.94, ``LlamaParse``'s fields in
parse/base.py). What chooses where the node itself sends (``base_url``), its
client (``custom_client``, ``check_for_updates``), the LlamaParse key
(``api_key``) and a name the pinned SDK does not have are refused, with a
sentence saying what to do instead.

The options LlamaParse itself acts on stay allowed, those that carry a secret
among them (``SECRET_OPTIONS``: a model provider's key, an Azure OpenAI
endpoint and key, a proxy URL that may hold a user and password). They are
sent to LlamaParse as part of the job and are stored in the node's settings,
as before the conversion (R459 tracks moving them to a connection), and no
sentence or log line of the node ever quotes a value of the block.

This module is pure: the validator imports it in CONFIG mode (no SDK, no
install, nothing that leaves the process), and the parser imports it to
refuse the same block at the call's start.
"""

import json
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

# ==== The options =================================================================

#: The SDK version the allow list was read from; an option it does not have reads as a pin bump.
SDK_VERSION = 'llama-cloud-services 0.6.94'

#: Every ``LlamaParse`` field (llama-cloud-services 0.6.94) the advanced block may set: what to parse and
#: how, how the job is polled, what comes back, and what LlamaParse itself reaches for the job. None of
#: them chooses where the node sends or the client it sends with.
ALLOWED_OPTIONS = frozenset(
    {
        # The job: which project it is billed to (query parameters of the upload, same host), the polling
        # cadence, the error handling, the timeouts and the result's shape
        'organization_id',
        'project_id',
        'check_interval',
        'backoff_pattern',
        'max_check_interval',
        'ignore_errors',
        'max_timeout',
        'num_workers',
        'result_type',
        'show_progress',
        'split_by_page',
        'verbose',
        # The parse itself (sent as form fields of the upload)
        'adaptive_long_table',
        'aggressive_table_extraction',
        'annotate_links',
        'auto_mode',
        'auto_mode_configuration_json',
        'auto_mode_trigger_on_image_in_page',
        'auto_mode_trigger_on_table_in_page',
        'auto_mode_trigger_on_text_in_page',
        'auto_mode_trigger_on_regexp_in_page',
        'azure_openai_api_version',
        'azure_openai_deployment_name',
        'bbox_bottom',
        'bbox_left',
        'bbox_right',
        'bbox_top',
        'compact_markdown_table',
        'continuous_mode',
        'disable_ocr',
        'disable_image_extraction',
        'do_not_cache',
        'do_not_unroll_columns',
        'extract_charts',
        'extract_layout',
        'fast_mode',
        'guess_xlsx_sheet_name',
        'high_res_ocr',
        'html_make_all_elements_visible',
        'html_remove_fixed_elements',
        'html_remove_navigation_elements',
        'ignore_document_elements_for_layout_detection',
        'inline_images_in_markdown',
        'input_s3_region',
        'invalidate_cache',
        'job_timeout_extra_time_per_page_in_seconds',
        'job_timeout_in_seconds',
        'keep_page_separator_when_merging_tables',
        'language',
        'markdown_table_multiline_header_separator',
        'max_pages',
        'merge_tables_across_pages_in_markdown',
        'output_pdf_of_document',
        'output_s3_region',
        'output_tables_as_HTML',
        'outlined_table_extraction',
        'page_error_tolerance',
        'page_prefix',
        'page_separator',
        'page_suffix',
        'parse_mode',
        'premium_mode',
        'preset',
        'preserve_layout_alignment_across_pages',
        'preserve_very_small_text',
        'presentation_out_of_bounds_content',
        'precise_bounding_box',
        'replace_failed_page_mode',
        'replace_failed_page_with_error_message_prefix',
        'replace_failed_page_with_error_message_suffix',
        'remove_hidden_text',
        'save_images',
        'skip_diagonal_text',
        'spreadsheet_extract_sub_tables',
        'spreadsheet_force_formula_computation',
        'specialized_chart_parsing_agentic',
        'specialized_chart_parsing_efficient',
        'specialized_chart_parsing_plus',
        'specialized_image_parsing',
        'strict_mode_buggy_font',
        'strict_mode_image_extraction',
        'strict_mode_image_ocr',
        'strict_mode_reconstruction',
        'structured_output',
        'structured_output_json_schema',
        'structured_output_json_schema_name',
        'system_prompt',
        'system_prompt_append',
        'take_screenshot',
        'target_pages',
        'user_prompt',
        'vendor_multimodal_model_name',
        'model',
        'partition_pages',
        'hide_headers',
        'hide_footers',
        'page_header_suffix',
        'page_header_prefix',
        'page_footer_suffix',
        'page_footer_prefix',
        'extract_printed_page_number',
        'line_level_bounding_box',
        'tier',
        'version',
        # Deprecated by the SDK, still sent as it sends them
        'bounding_box',
        'complemental_formatting_instruction',
        'content_guideline_instruction',
        'formatting_instruction',
        'gpt4o_mode',
        'is_formatting_instruction',
        'parsing_instruction',
        'use_vendor_multimodal_model',
        # The deprecated spelling the SDK still maps onto guess_xlsx_sheet_name
        'guess_xlsx_sheet_names',
        # What LlamaParse itself reaches for the job (sent as form fields of the upload, never by the
        # node): your own model provider's or Azure OpenAI's key and endpoint, the URL it calls when
        # the job ends, the proxy it fetches an input URL through, the bucket it writes the result to
        'vendor_multimodal_api_key',
        'gpt4o_api_key',
        'azure_openai_key',
        'azure_openai_endpoint',
        'webhook_url',
        'http_proxy',
        'output_s3_path_prefix',
    }
)

#: The allowed options whose value is a secret (a key, or a proxy URL that may carry a user and password):
#: never quoted in a sentence, a log line or a debug dump of the client's arguments (``masked``).
SECRET_OPTIONS = frozenset({'vendor_multimodal_api_key', 'gpt4o_api_key', 'azure_openai_key', 'http_proxy'})

#: The ``LlamaParse`` fields the advanced block may NOT set, each with why and what to do instead: the
#: LlamaParse key, and the SDK's own client. ``base_url`` is refused by ``_base_url_problem``.
REFUSED_OPTIONS: Dict[str, str] = {
    'api_key': "is a key: the LlamaParse key is the connection's (Settings > Agent Connections); remove it",
    'custom_client': "is the SDK's client, which is the node's own; remove it",
    'check_for_updates': "makes the SDK call PyPI around the node's connection; remove it",
}

#: What a value of ``SECRET_OPTIONS`` is shown as.
MASK = '***'

#: The option that chose LlamaParse's host before the connection did.
BASE_URL = 'base_url'

#: LlamaParse's own API hosts (llama-cloud-services 0.6.94 constants.py), each with the region of the
#: ``llamaparse`` connection type that serves it, as the connection's form names it.
PROVIDER_HOSTS: Dict[str, str] = {
    'api.cloud.llamaindex.ai': 'North America',
    'api.cloud.eu.llamaindex.ai': 'Europe (EU)',
}


# ==== Reading the block ===========================================================


def parse_advanced_block(text: Optional[str]) -> Dict[str, Any]:
    """
    The advanced block as a JSON object; a blank block is an empty one.

    Args:
        text: The block's JSON text.

    Returns:
        The object.

    Raises:
        ValueError: The block is not valid JSON, or is not a JSON object.
    """
    # A blank block is an empty object, as it always was
    try:
        parsed = json.loads((text or '').strip() or '{}')
    except json.JSONDecodeError as e:
        raise ValueError(f'advanced configuration is not valid JSON: {e}') from e
    if not isinstance(parsed, dict):
        raise ValueError('advanced configuration must be a JSON object')
    return parsed


def masked(arguments: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Client arguments as they may be shown or logged: each secret's value replaced by ``MASK``.

    Args:
        arguments: The ``LlamaParse`` constructor arguments, or an advanced block.

    Returns:
        A copy; ``api_key`` and every option of ``SECRET_OPTIONS`` that is set reads ``MASK``.
    """
    return {
        name: MASK if (name in SECRET_OPTIONS or name == 'api_key') and value is not None else value
        for name, value in arguments.items()
    }


def _base_url_problem(value: Any) -> str:
    """
    Why a ``base_url`` in the block is refused: the region it chose, or the Custom endpoint it belongs in.

    The node never sends to an address from its own config: LlamaParse's two
    hosts are the connection's regions, and any other address (a self-hosted
    or BYOC LlamaCloud) is the connection's Custom endpoint. Never names the
    value: a stored address may carry a secret, and the sentence is shown to
    a person and logged.

    Args:
        value: The stored ``base_url``.

    Returns:
        One sentence.
    """
    # The host, lower case and without a trailing dot; anything that does not parse has none
    try:
        host = (urlsplit(str(value).strip()).hostname or '').rstrip('.')
    except ValueError:
        host = ''
    region = PROVIDER_HOSTS.get(host)
    if region:
        return (
            f"advanced configuration sets base_url to LlamaParse's {region} host: the region is now the "
            f"connection's, so choose a LlamaParse connection for the {region} region "
            '(Settings > Agent Connections) and remove base_url'
        )
    return (
        'advanced configuration sets base_url to an address of its own: set that address as the Custom '
        "endpoint of the node's LlamaParse connection (Settings > Agent Connections) and remove base_url"
    )


def option_problems(options: Mapping[str, Any]) -> List[str]:
    """
    What in the advanced block the node will not pass to LlamaParse, one sentence per option.

    A sentence names the option, never its value.

    Args:
        options: The block, parsed (``parse_advanced_block``).

    Returns:
        The problems, in the block's order; empty when every option is allowed.
    """
    problems: List[str] = []
    for name, value in options.items():
        if name in ALLOWED_OPTIONS:
            continue
        if name == BASE_URL:
            problems.append(_base_url_problem(value))
        elif name in REFUSED_OPTIONS:
            problems.append(f'advanced configuration sets {name}, which {REFUSED_OPTIONS[name]}')
        else:
            # Named against the pinned SDK, so an option a newer LlamaParse added reads as a pin bump
            problems.append(
                f'advanced configuration sets {name}, which is not a LlamaParse option in {SDK_VERSION} '
                '(the version this node pins); remove it'
            )
    return problems
