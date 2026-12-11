"""
Small shared utility modules.

Public surface:
- ``safe_str`` — convert any value to a string without raising.
- ``flatten_content_blocks`` — split a provider response's ``content``
  (string, or Anthropic-style typed blocks) into visible text and reasoning.
- ``normalize_tool_input``, ``validate_tool_input_schema``, and the
  ``require_*`` / ``optional_*`` / ``require_dict`` / ``int_arg`` validators
  — strict parsing of LLM-supplied tool arguments.
- ``parse_bool``, ``config_int`` — loose parsing of human-edited node
  configuration values.
- ``normalize_bound_tools``, ``langchain_messages_to_transcript`` —
  helpers for LangChain-based agent drivers.
- ``decode_data_url`` — decode an uploaded ``data-url`` value to (bytes, mime).
- ``guess_filename`` — derive a typed ``upload.<ext>`` filename from a buffer
  via the optional ``filetype`` package (lazy; node-provided dependency).
- ``source_quality``, ``matched_quality`` — recover the quality a JPEG was written at,
  and choose one to re-encode at. Standard library only, so nodes whose tests run without
  cv2 or Pillow can still reach it.
- ``pick_torch_device``, ``pick_torch_dtype``, ``resolve_pipeline_device`` —
  select a Torch device/dtype for local-inference nodes.
- ``probe_hardware``, ``parse_hardware_requirement``, ``check_hardware`` — predict the
  machine class Torch would use (without importing it) and check ``requiresHardware``.
- ``post_with_retry`` / ``get_with_retry`` — HTTP POST/GET with retry/backoff.
- ``colorize_depth``, ``decode_ndarray``, ``encode_ndarray``, ``image_to_bytes``
  — image/ndarray (de)serialization helpers.
- ``validate_public_url`` — reject non-public/SSRF-prone URLs.
- ``stub_matplotlib_pyplot``, ``register_debugger_thread`` — process-wide hooks
  node code may not perform itself (plan 4.3: no ``sys.modules`` of another package).
- ``resolve_public_addresses``, ``pinned_session`` — DNS-pinned HTTP to
  public hosts only (no rebinding gap); ``HostResolutionError`` marks a host
  that did not resolve.
- ``clients_ignore_the_environment`` — hold the httpx clients a driver builds
  for itself to the node's connection: no proxy and no trust root from the
  engine's environment.
- ``openai_ignores_the_environment`` — hold the openai SDK clients a node
  builds, or LangChain builds for it, to the node's own values: no
  organization, project or custom header from the engine's environment.
- ``no_cookies`` — a cookie store that keeps none, for a client one caller
  shares across its requests; ``cookies_refused`` is its policy, for a client
  that holds a store already, and ``no_cookie_session`` a ``requests`` session
  that keeps none inside a redirect chain as well as across calls.
- ``close_async_client`` — close an async HTTP client (``aclose()``) from
  synchronous code, such as a chat's ``close()``.
- ``url_matches_pattern``, ``check_allow_pattern`` — fail-closed URL
  allow-list regexes that must pin the scheme and host;
  ``canonicalize_url``, ``url_has_dot_segments`` — the URL form to match
  them against (and send).
- ``ConnectionOrigin``, ``ConnectionOriginError`` — the https host, port and
  path a connection names, and the check that holds every URL its key
  travels to them (``connection_origin``).
- ``refuse_key_in_clear``, ``key_in_clear``, ``is_loopback_host``, ``is_credential_header``,
  ``CleartextCredentialError`` — one rule for every node: a key or password
  goes over plain http:// only to this machine (``cleartext``).
- ``refuse_url_userinfo`` — refuse an address that carries a user name or password before its host;
  the credential belongs in its own field (``cleartext``).

Implementations live in submodules (``string_utils``, ``content_blocks``,
``tool_args``,
``config_utils``, ``agent_tools``, ``file_utils``, ``cuda_utils``, ``hardware``,
``http_retry``, ``image_utils``, ``url_utils``, ``process_hooks``,
``pinned_http``, ``no_env_http``, ``no_env_openai``, ``async_close``, ``url_policy``, ``connection_origin``,
``cleartext``); this
package re-exports them so
the canonical import path is ``from ai.common.utils import <name>``.
"""

from .agent_tools import langchain_messages_to_transcript, normalize_bound_tools
from .async_close import close_async_client
from .cleartext import (
    CleartextCredentialError,
    is_credential_header,
    is_loopback_host,
    key_in_clear,
    login_in_clear,
    refuse_key_in_clear,
    refuse_url_userinfo,
)
from .config_utils import config_int, parse_bool
from .connection_origin import ConnectionOrigin, ConnectionOriginError
from .content_blocks import flatten_content_blocks
from .file_utils import decode_data_url, guess_filename
from .cuda_utils import pick_torch_device, pick_torch_dtype, resolve_pipeline_device
from .hardware import check_hardware, parse_hardware_requirement, probe_hardware
from .http_retry import get_with_retry, post_with_retry
from .json_numbers import json_number
from .image_utils import (
    colorize_depth,
    decode_ndarray,
    encode_ndarray,
    image_to_bytes,
    matched_quality,
    source_quality,
)
from .no_env_http import clients_ignore_the_environment, cookies_refused, no_cookie_session, no_cookies
from .no_env_openai import openai_ignores_the_environment
from .pinned_http import HostResolutionError, pinned_session, resolve_public_addresses
from .process_hooks import register_debugger_thread, stub_matplotlib_pyplot
from .string_utils import safe_str
from .tool_args import (
    int_arg,
    normalize_tool_input,
    optional_bool,
    optional_int,
    optional_str,
    optional_str_list,
    require_bool,
    require_dict,
    require_int,
    require_str,
    require_str_list,
    validate_tool_input_schema,
)
from .url_policy import canonicalize_url, check_allow_pattern, url_has_dot_segments, url_matches_pattern
from .url_utils import validate_public_url

__all__ = [
    'CleartextCredentialError',
    'ConnectionOrigin',
    'ConnectionOriginError',
    'HostResolutionError',
    'canonicalize_url',
    'check_allow_pattern',
    'colorize_depth',
    'check_hardware',
    'clients_ignore_the_environment',
    'close_async_client',
    'config_int',
    'cookies_refused',
    'decode_data_url',
    'flatten_content_blocks',
    'guess_filename',
    'get_with_retry',
    'int_arg',
    'is_credential_header',
    'is_loopback_host',
    'json_number',
    'key_in_clear',
    'login_in_clear',
    'decode_ndarray',
    'encode_ndarray',
    'image_to_bytes',
    'langchain_messages_to_transcript',
    'matched_quality',
    'normalize_bound_tools',
    'no_cookie_session',
    'no_cookies',
    'normalize_tool_input',
    'openai_ignores_the_environment',
    'post_with_retry',
    'probe_hardware',
    'optional_bool',
    'optional_int',
    'optional_str',
    'optional_str_list',
    'parse_bool',
    'parse_hardware_requirement',
    'pick_torch_device',
    'pick_torch_dtype',
    'pinned_session',
    'refuse_key_in_clear',
    'refuse_url_userinfo',
    'register_debugger_thread',
    'require_bool',
    'require_dict',
    'require_int',
    'require_str',
    'require_str_list',
    'resolve_pipeline_device',
    'resolve_public_addresses',
    'safe_str',
    'source_quality',
    'url_has_dot_segments',
    'url_matches_pattern',
    'stub_matplotlib_pyplot',
    'validate_public_url',
    'validate_tool_input_schema',
]
