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
Bedrock binding for the ChatLLM.
"""

from importlib.metadata import PackageNotFoundError, version
from typing import Any, Dict, Optional
from ai.common.chat import ChatBase
from ai.common.util import ExplainedError
from ai.common.llm_native_stream import PROMPT_CACHE_PREFIX_VAR, apply_prompt_cache_breakpoint
from botocore.config import Config
from langchain_aws import ChatBedrock, ChatBedrockConverse
from langchain_aws.utils import create_aws_client
from packaging.version import InvalidVersion, Version
from pydantic import SecretStr

#: Why the node will not start without both AWS keys: a blank one would leave the
#: credentials to boto3's default chain (the environment, ~/.aws, the instance role).
NO_AWS_KEYS = "Amazon Bedrock: no AWS key: set the AWS connection's Access key ID and Secret access key."

#: Why the node will not start without the connection's Region: a blank one would leave the Region to
#: boto3's own lookup (AWS_REGION, AWS_DEFAULT_REGION, ~/.aws/config), the host's and not the caller's.
NO_AWS_REGION = "Amazon Bedrock: no AWS Region: set the AWS connection's Region."

#: Why a call on a model given as an ARN is refused before anything is sent: Bedrock words each provider's
#: request and reply its own way, and an ARN does not say whose model it is (F36).
NO_PROVIDER_FOR_ARN = (
    "Amazon Bedrock: the model id is an ARN, which does not name its provider: set the custom model's "
    'Model provider (Anthropic, Meta, Amazon, ...).'
)

#: Why a call on an imported model with OpenAI as its Model provider is refused before anything is sent: an
#: imported GPT-OSS model (Custom Model Import) is served neither by Converse nor by the InvokeModel body the
#: Bedrock client words for OpenAI; it takes an OpenAI chat-completions body, which the node does not send yet.
IMPORTED_GPT_OSS = (
    'Amazon Bedrock: an imported model with OpenAI as its Model provider (an imported GPT-OSS) is not supported '
    "yet: choose another model that Bedrock serves in the AWS connection's Region."
)

#: The resource type an imported model's ARN names (``arn:aws:bedrock:<region>:<account>:imported-model/<id>``).
_IMPORTED_MODEL = ':imported-model/'

#: The choices of the custom model's Model provider. An Anthropic ARN is called through InvokeModel, as every
#: Claude is; any other through the Converse API (``_build``), which words one request and reply for all of
#: them, so the model's own prompt format (a Llama 2 or a Llama 3 template, a Command or a Command R body),
#: which an opaque ARN does not reveal, is Bedrock's to apply.
MODEL_PROVIDERS = ('anthropic', 'amazon', 'cohere', 'deepseek', 'meta', 'mistral', 'openai', 'qwen', 'writer')

#: The one provider whose ARN stays on InvokeModel: its request carries the prompt-cache marker and is metered
#: from Bedrock's own counts (``_ChatBedrock``).
_INVOKE_MODEL_PROVIDER = 'anthropic'

#: The boto3 client settings every model object is built with. Signing with the node's
#: keys is chosen in code, so botocore never prefers an AWS_BEARER_TOKEN_BEDROCK from
#: the environment over them, and the endpoint is AWS's own for the region, never one
#: an AWS_ENDPOINT_URL* variable or the shared config file names.
_CLIENT_CONFIG = Config(auth_scheme_preference='sigv4', ignore_configured_endpoint_urls=True)

#: The Bedrock runtime endpoint the model objects call: None, AWS's own for the region, everywhere but
#: in this node's tests, which set it on the module they load to reach a local stand-in for Bedrock. Nothing
#: the node reads (no setting, no environment variable) can change it.
_ENDPOINT_URL: Optional[str] = None

#: The most bytes of one media item sent inline, by kind, before base64. An image, for every model: the
#: Converse API's message content takes images whose "size, height, and width must be no more than 3.75 MB,
#: 8000 px, and 8000 px" (Bedrock API reference, Message), the same as Claude's "5 MB (base64-encoded) on
#: Amazon Bedrock" (platform.claude.com/docs/en/build-with-claude/vision). A video: "a base64-encoded string
#: as long as the encoded file is less than 25MB" (Bedrock API reference, VideoSource)
MEDIA_INPUT_LIMITS = {'image': 3_750_000, 'video': 18_750_000}

#: The cross-region inference-profile prefixes Bedrock names a model with. A model id that already
#: carries one, or an ARN, is called as given; any other id gets the region's prefix.
_PROFILE_PREFIXES = ('us.', 'us-gov.', 'eu.', 'apac.', 'jp.', 'au.', 'ca.', 'global.')


#: Why a call is refused before anything is sent when its model has no inference profile that serves the
#: AWS connection's Region: Bedrock would refuse the id the node could build.
NO_PROFILE_FOR_REGION = (
    'Amazon Bedrock: the model {model} has no cross-region inference profile for the Region {region} '
    '(it is served through {profiles}): choose another model, or a connection in another Region, or enter the '
    'profile id itself, such as {example}, as a Custom model.'
)


def _names_its_profile(model: str) -> bool:
    """Tell whether a model id is called as given: an ARN, or an id that already names an inference profile."""
    return model.startswith('arn:') or model.startswith(_PROFILE_PREFIXES)


def _bedrock_model_id(model: str, prefix: str) -> str:
    """
    The model id to call: as given when it is an ARN or already names an inference profile, else prefixed.

    Args:
        model: The call's model, as the node's settings name it.
        prefix: The cross-region prefix to call it through (``us.``, ``eu.``, ``jp.``, ...).

    Returns:
        The id Bedrock is called with, never prefixed twice (``us.us.``, ``us.arn:``).
    """
    if _names_its_profile(model):
        return model
    return prefix + model


def _region_geographies(region: str) -> tuple:
    """
    The cross-region inference geographies a request from ``region`` may go through, nearest first.

    Tokyo and Osaka have the ``jp`` profiles and Sydney and Melbourne the ``au`` ones; every Asia Pacific
    region also has ``apac`` for the models that offer it (AWS model cards, "Geo inference details").

    Args:
        region: The AWS connection's Region.

    Returns:
        The geography names, as the inference-profile prefixes spell them; empty for a region in none.
    """
    if region.startswith(('us-', 'ca-')):
        return ('us',)
    if region.startswith('eu-'):
        return ('eu',)
    if region in ('ap-northeast-1', 'ap-northeast-3'):
        return ('jp', 'apac')
    if region in ('ap-southeast-2', 'ap-southeast-4'):
        return ('au', 'apac')
    if region.startswith('ap-'):
        return ('apac',)
    return ()


def _profile_prefix(model: str, region: str, profiles: Any) -> str:
    """
    The inference-profile prefix a call on ``model`` from ``region`` goes through.

    A model's branch lists the profiles it is offered through (``inferenceProfiles``); the nearest of the
    region's geographies it has is chosen. A ``global`` profile is never chosen for the node: it routes a
    request anywhere in the world, so it is the caller's to name (a Custom model ``global.<id>``). A model
    whose branch lists none (a retired one) keeps the prefix the region's first two letters give it.

    Args:
        model: The call's model id.
        region: The AWS connection's Region.
        profiles: The model branch's ``inferenceProfiles``, or None.

    Returns:
        The prefix, with its dot (``jp.``).

    Raises:
        ExplainedError: ``NO_PROFILE_FOR_REGION`` (``invalid_request``: refused before anything is sent), for a
            model that lists no profile of the region's geographies.
    """
    if not profiles:
        return 'eu.' if region[:2] == 'eu' else 'apac.' if region[:2] == 'ap' else 'us.'
    for geography in _region_geographies(region):
        if geography in profiles:
            return f'{geography}.'
    names = ', '.join(f'{name}.' for name in profiles)
    example = f'{"global" if "global" in profiles else profiles[0]}.{model}'
    raise ExplainedError(
        NO_PROFILE_FOR_REGION.format(model=model, region=region, profiles=names, example=example),
        code='invalid_request',
    )


def _arn_provider(model_id: str, settings: Any) -> Optional[str]:
    """
    The provider a call on ``model_id`` names to Bedrock: the custom model's Model provider, for an ARN only.

    A model id names its provider itself (``anthropic.claude-...``, ``us.meta.llama...``) and the Bedrock
    client reads it from there, so the setting is not passed for one: a provider set by mistake can never
    re-word a request to a model whose id says otherwise. An ARN does not say whose model it is.

    Args:
        model_id: The id the call is made with (``_bedrock_model_id``).
        settings: The call's settings view (``ChatCall.settings``).

    Returns:
        The provider for an ARN; None for any other id.

    Raises:
        ExplainedError: ``invalid_request``, refused before anything is sent: ``NO_PROVIDER_FOR_ARN``, for an ARN
            whose call names no provider, or one the client cannot read (not in ``MODEL_PROVIDERS``);
            ``IMPORTED_GPT_OSS``, for an imported model whose provider is OpenAI.
    """
    if not model_id.startswith('arn:'):
        return None
    provider = settings.get('modelProvider') if hasattr(settings, 'get') else None
    if not isinstance(provider, str) or provider.strip().lower() not in MODEL_PROVIDERS:
        raise ExplainedError(NO_PROVIDER_FOR_ARN, code='invalid_request')
    provider = provider.strip().lower()
    # An imported OpenAI model is a GPT-OSS, whose chat-completions body neither API here words
    if provider == 'openai' and _IMPORTED_MODEL in model_id:
        raise ExplainedError(IMPORTED_GPT_OSS, code='invalid_request')
    return provider


# ==== First use: what AWS refused, in one sentence per kind ========================
#
# Save time no longer calls Bedrock (R418), so the first call is where a refused key, a region that is no
# region, a model the region lacks, throttling, a timeout or an unreachable endpoint shows. Each is named in
# one fixed sentence saying which field to check; AWS's own text and the endpoint URL never reach it, and
# stay on the raised error's cause (and in the log ChatBase already wrote).

#: The key AWS does not accept: unknown, a wrong secret, a bad or expired signature.
FIRST_USE_KEY_REFUSED = (
    "Amazon Bedrock: AWS refused the key: check the AWS connection's Access key ID, Secret access key and Session "
    'token.'
)
#: A key AWS accepts that may not call this model.
FIRST_USE_ACCESS_DENIED = (
    'Amazon Bedrock: the key may not use this model: give its IAM user Bedrock access, and enable the model '
    "in the Bedrock console for the AWS connection's Region."
)
#: A region botocore does not know.
FIRST_USE_UNKNOWN_REGION = (
    "Amazon Bedrock: the AWS connection's Region is not an AWS region: check the AWS connection's Region."
)
#: A model id Bedrock does not serve in the region, or not on demand there.
FIRST_USE_MODEL_UNAVAILABLE = (
    "Amazon Bedrock: the model is not available in this region: check the node's Model and the AWS connection's Region."
)
#: Throttling or a quota.
FIRST_USE_THROTTLED = (
    "Amazon Bedrock: AWS throttled the request: try again shortly, or raise the account's Bedrock quota."
)
#: No answer in time.
FIRST_USE_TIMED_OUT = (
    "Amazon Bedrock: Bedrock did not answer in time: try again, and check the AWS connection's Region and the network."
)
#: No connection at all, TLS refused included.
FIRST_USE_UNREACHABLE = "Amazon Bedrock: could not reach Bedrock: check the AWS connection's Region and the network."

_KEY_REFUSED_CODES = frozenset(
    {
        'UnrecognizedClientException',
        'InvalidSignatureException',
        'InvalidClientTokenId',
        'SignatureDoesNotMatch',
        'IncompleteSignature',
        'ExpiredTokenException',
    }
)
_THROTTLED_CODES = frozenset({'ThrottlingException', 'TooManyRequestsException', 'ServiceQuotaExceededException'})

#: The words of a ValidationException that is about the model id (unknown, or not served on demand there).
_MODEL_VALIDATION_WORDS = ('model identifier', 'on-demand throughput', 'inference profile')


def _first_use_sentence(error: BaseException) -> Optional[str]:
    """
    The one sentence a failed Bedrock call is shown as, or None when it is none of the kinds named here.

    langchain-aws re-raises some botocore errors wrapped, so the cause chain is walked.

    Args:
        error: What the model call raised.

    Returns:
        The sentence, or None.
    """
    from botocore.exceptions import (
        ClientError,
        ConnectTimeoutError,
        EndpointConnectionError,
        InvalidRegionError,
        NoRegionError,
        ReadTimeoutError,
        SSLError,
    )

    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (InvalidRegionError, NoRegionError)):
            return FIRST_USE_UNKNOWN_REGION
        # The timeouts and SSLError are connection errors too, so they are tested first
        if isinstance(current, (ConnectTimeoutError, ReadTimeoutError)):
            return FIRST_USE_TIMED_OUT
        if isinstance(current, (SSLError, EndpointConnectionError)):
            return FIRST_USE_UNREACHABLE
        if isinstance(current, ClientError):
            details = (getattr(current, 'response', None) or {}).get('Error') or {}
            code = str(details.get('Code') or '')
            if code in _KEY_REFUSED_CODES:
                return FIRST_USE_KEY_REFUSED
            if code == 'AccessDeniedException':
                return FIRST_USE_ACCESS_DENIED
            if code in _THROTTLED_CODES:
                return FIRST_USE_THROTTLED
            message = str(details.get('Message') or '').lower()
            if code == 'ResourceNotFoundException' or (
                code == 'ValidationException' and any(words in message for words in _MODEL_VALIDATION_WORDS)
            ):
                return FIRST_USE_MODEL_UNAVAILABLE
            return None
        current = current.__cause__ or current.__context__
    return None


# Claude 3 models on Bedrock that accept a cache marker. Every Claude from 4 on does.
# The other Claude 3 models and Claude 2 reject the request with a ValidationException,
# and Claude 3.5 Sonnet v2 has caching only as a preview, so they never get the marker.
_CACHEABLE_CLAUDE_3 = ('claude-3-7-sonnet', 'claude-3-5-haiku')


def _accepts_cache_marker(model_id: str) -> bool:
    """Return True when Bedrock accepts a cache_control marker for *model_id*.

    Listing the old models that lack caching, rather than the new ones that have it,
    keeps every Claude released after this code cached without a change here.

    An ARN is read the same way: one that names its model (a foundation-model or
    system inference-profile ARN, ``...:foundation-model/anthropic.claude-...``) is
    marked as that model is. One that does not (a provisioned, custom or imported
    model, an application inference profile) is never marked, even with Anthropic as
    its Model provider: the provider does not say which Claude it is, and a Claude 3
    without caching rejects the marker, failing the call (F36).
    """
    model_id = (model_id or '').lower()
    if 'anthropic.claude-' not in model_id:
        return False
    if 'claude-3-' in model_id:
        return any(name in model_id for name in _CACHEABLE_CLAUDE_3)
    return 'claude-v' not in model_id and 'claude-instant' not in model_id


def _langchain_adds_cache(installed: Optional[str] = None) -> bool:
    """Return True when langchain-aws already counts the cached tokens in ChatBedrock's input_tokens.

    From 1.9.0 on it adds them on the InvokeModel paths, invoke and stream alike
    (langchain-aws PR #1373); before, it passed Bedrock's count on as is. A version
    that cannot be read is taken to be a current release.

    Args:
        installed (Optional[str]): The langchain-aws version to check; the installed
            one when omitted.

    Returns:
        bool: True when that version includes the cached tokens itself.
    """
    try:
        return Version(installed or version('langchain-aws')) >= Version('1.9.0')
    except (PackageNotFoundError, InvalidVersion):
        return True


_LANGCHAIN_ADDS_CACHE = _langchain_adds_cache()


def _count_cache_as_input(usage: Any, fresh: Any = None) -> None:
    """Make ``input_tokens`` in a ChatBedrock ``usage_metadata`` count the cached tokens once.

    Bedrock's input count leaves out tokens read from or written to the cache (AWS:
    total input = inputTokens + cacheReadInputTokens + cacheWriteInputTokens).
    LangChain counts the whole prompt as input_tokens, and the token meter subtracts
    the cache detail from it, so the cached tokens must be in input_tokens exactly once.

    An invoke reply keeps Bedrock's own count as ``llm_output['usage']['prompt_tokens']``,
    so input_tokens is rebuilt from it, whatever langchain-aws put there. A streamed
    reply keeps only the converted usage, so the cache is added only when the installed
    langchain-aws leaves it out.

    Args:
        usage (Any): The message's ``usage_metadata``, changed in place; anything but a
            dict is left alone.
        fresh (Any): Bedrock's own input count, or None when the reply does not keep it.
    """
    if not isinstance(usage, dict):
        return
    details = usage.get('input_token_details') or {}
    try:
        cached = int(details.get('cache_read') or 0) + int(details.get('cache_creation') or 0)
        if fresh is not None:
            usage['input_tokens'] = int(fresh) + cached
        elif cached and not _LANGCHAIN_ADDS_CACHE:
            usage['input_tokens'] = int(usage.get('input_tokens') or 0) + cached
        else:
            return
        usage['total_tokens'] = usage['input_tokens'] + int(usage.get('output_tokens') or 0)
    except (TypeError, ValueError):
        pass  # metering is best effort; never fail a reply that was already paid for


class _ChatBedrock(ChatBedrock):
    """ChatBedrock that marks the cacheable start of a Claude prompt and meters cached tokens.

    Both request paths (invoke and stream) build the Anthropic message list and pass
    it to these two methods, so the marker is placed in one spot for both.
    """

    def _prepare_input_and_invoke(self, prompt=None, system=None, messages=None, **kwargs):
        self._mark_cache_prefix(messages)
        return super()._prepare_input_and_invoke(prompt=prompt, system=system, messages=messages, **kwargs)

    def _prepare_input_and_invoke_stream(self, prompt=None, system=None, messages=None, **kwargs):
        self._mark_cache_prefix(messages)
        return super()._prepare_input_and_invoke_stream(prompt=prompt, system=system, messages=messages, **kwargs)

    def _mark_cache_prefix(self, messages) -> None:
        if messages and _accepts_cache_marker(self.model_id):
            apply_prompt_cache_breakpoint({'messages': messages}, PROMPT_CACHE_PREFIX_VAR.get())

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        # A Claude reply built from the stream (streaming=True) has no llm_output;
        # _stream already counted its chunks.
        fresh = ((result.llm_output or {}).get('usage') or {}).get('prompt_tokens')
        if not self.beta_use_converse_api and fresh is not None:  # the Converse path already counts them
            for generation in result.generations:
                _count_cache_as_input(getattr(generation.message, 'usage_metadata', None), fresh)
        return result

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        for chunk in super()._stream(messages, stop=stop, run_manager=run_manager, **kwargs):
            if not self.beta_use_converse_api:
                _count_cache_as_input(getattr(chunk.message, 'usage_metadata', None))
            yield chunk


class Chat(ChatBase):
    """
    Create a Bedrock chat bot.

    langchain-aws fixes the model id and the output window of a ``ChatBedrock``
    when it is built, and words the window per model family in the request
    body, so the driver keeps a bounded keyed cache of ``_ChatBedrock`` objects,
    one per (model id, output window) a call asks for, all over the same two
    boto3 clients built from the connection's keys and Region.
    """

    # Bedrock's own caching of Claude prompts is best effort. The driver marks the end
    # of the prompt's unchanging start so that part is eligible on every call; models
    # other than Claude never get the marker.
    SUPPORTS_PROMPT_CACHE_PREFIX = True

    def __init__(
        self,
        provider: str,
        connConfig: Dict[str, Any],
        bag: Dict[str, Any],
        access_key: str,
        secret_key: str,
        session_token: Optional[str] = None,
        *,
        region: Optional[str],
    ):
        """
        Initialize the Bedrock chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            access_key: The access key ID of the node's AWS connection, fetched by the IGlobal.
            secret_key: The secret access key of that connection.
            session_token: The connection's session token, for temporary credentials from AWS STS; None or empty
                for a long-term key.
            region: The AWS Region of that connection, such as ``us-east-1``: every request goes there.

        Raises:
            ValueError: A key or the Region is blank.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # The connection's keys, as it holds them; no session token for a long-term key
        self._access_key = access_key
        self._secret_key = secret_key
        self._session_token = session_token or None

        # Both keys or no chat: a blank one would let boto3 find credentials of its own
        # (the environment, ~/.aws, the instance role) and sign with those (R424)
        if not str(self._access_key or '').strip() or not str(self._secret_key or '').strip():
            raise ValueError(NO_AWS_KEYS)

        # The connection's Region, or no chat: a blank one would let boto3 take the host's
        # (AWS_REGION, AWS_DEFAULT_REGION, ~/.aws/config). Each call's model picks its
        # inference profile for it (_llm_for)
        self.region = str(region or '').strip()
        if not self.region:
            raise ValueError(NO_AWS_REGION)

        # The two boto3 clients every model object shares, built once from the connection's keys and
        # Region and closed by close(); a region botocore refuses is named in the same sentence
        # a first call would name it in. A start that fails half way closes what it built: the
        # engine calls no endGlobal after a failed beginGlobal
        try:
            runtime = self._create_client('bedrock-runtime')
            try:
                self._bedrock_client = self._create_client('bedrock')
            except Exception:
                runtime.close()
                raise
            self._client = runtime
        except Exception as e:
            sentence = _first_use_sentence(e)
            if sentence is None:
                raise
            raise ValueError(sentence) from e

    def _llm_for(self) -> Any:
        """Return the model object of this call's model and output window (keyed cache): see ``_build``."""
        call = self.call
        # The inference profile the model has for the connection's Region; a model it cannot serve there is
        # refused here, before anything is sent
        model = str(call.model)
        prefix = (
            ''
            if _names_its_profile(model)
            else _profile_prefix(model, self.region, call.settings.get('inferenceProfiles'))
        )
        model_id = _bedrock_model_id(model, prefix)
        # An ARN names no provider: the call's Model provider does, and a call without one is refused here,
        # before anything is sent (F36); the provider keys the cache with the id it words requests for
        provider = _arn_provider(model_id, call.settings)
        # The temperature the model accepts: none for a model whose provider fixes it (its branch's
        # fixedTemperature), else 0; the object carries it, so it keys the cache too
        temperature = self.temperature_kwargs(0)
        return self._keyed_handle(
            ('llm', model_id, call.output_tokens, provider, tuple(temperature.items())),
            lambda: self._build(model_id, call.output_tokens, provider, temperature),
        )

    def _build(
        self,
        model_id: str,
        output_tokens: int,
        provider: Optional[str] = None,
        temperature: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Build one model's object on the chat's two boto3 clients.

        A model id that names its provider, and an Anthropic ARN, get a ``_ChatBedrock`` (InvokeModel), unless
        langchain-aws chooses the Converse API for it (as for Nova): that model gets a ``ChatBedrockConverse``.
        So does an ARN of any other provider: an opaque ARN does not say which of a provider's models it is, and
        InvokeModel words each one's prompt its own way (a Llama 2 template is not a Llama 3 one), while Converse
        words them all alike. Each Converse object is built here, not through ``ChatBedrock``'s own switch to
        Converse, which builds a new object on every call without the node's arguments, so it would read
        ``AWS_BEARER_TOKEN_BEDROCK`` and build a Bedrock client from it.

        A boto3 client signs with the credentials and region it was made with; the chat
        builds its two once from the connection's keys and Region (``__init__``)
        and hands them to every object, so no object builds one of its own. Runs under the
        keyed cache's lock, like every build.

        Args:
            model_id: The id Bedrock is called with (``_bedrock_model_id``).
            output_tokens: The call's output window.
            provider: The Model provider of an ARN (``_arn_provider``); None for any other id.
            temperature: The temperature the object carries (``ChatBase.temperature_kwargs``):
                ``{'temperature': 0}``, or empty for a model whose provider fixes it.

        Returns:
            The model object.
        """
        # Step 1: the chat's clients, built once from the connection's keys and Region
        client, bedrock_client = self._client, self._bedrock_client
        # Step 2: what every object is built with. The session token is the connection's, or None for a long-term
        # key: left out, langchain-aws reads AWS_SESSION_TOKEN. The clients are the driver's, so nothing an object
        # reads from the environment signs or routes a request
        common: Dict[str, Any] = {
            'model': model_id,
            'aws_access_key_id': self._access_key,
            'aws_secret_access_key': self._secret_key,
            'aws_session_token': self._session_token,
            'config': _CLIENT_CONFIG,
            **(temperature or {}),
            'max_tokens': output_tokens,
            'custom_get_token_ids': self._estimate_token_ids,
            'client': client,
            'bedrock_client': bedrock_client,
        }
        if provider is not None and provider != _INVOKE_MODEL_PROVIDER:
            # Step 3a: a non-Anthropic ARN, on the Converse API, the provider named (it cannot read one from an
            # ARN). Its API key is given as empty, not None: ChatBedrockConverse takes None as "not given" and
            # reads AWS_BEARER_TOKEN_BEDROCK (langchain-core's gateway settings), and an empty key is no key
            llm = ChatBedrockConverse(
                **common,
                provider=provider,
                api_key=SecretStr(''),
                base_url=_ENDPOINT_URL,
                region_name=self.region,
            )
        else:
            # Step 3b: InvokeModel. The Bedrock API key is given as None: left out, langchain-aws reads
            # AWS_BEARER_TOKEN_BEDROCK. For an ARN, whose model it is (_arn_provider), and InvokeModel said
            # outright, so ChatBedrock's own choice of API, which reads an application inference profile's model
            # from Bedrock, is skipped. Its base class still reads that model (GetInferenceProfile) for every
            # application inference profile, to know which Claude it is: the node cannot tell it from the ARN, so
            # it does not set base_model_id. For any other id, None lets the client read the provider from it, and
            # it chooses the API as before
            arn: Dict[str, Any] = {'beta_use_converse_api': False} if provider is not None else {}
            llm = _ChatBedrock(
                **common,
                **arn,
                provider=provider,
                api_key=None,
                endpoint_url=_ENDPOINT_URL,
                region=self.region,
            )
            if llm.beta_use_converse_api:
                # Step 4: langchain-aws chose the Converse API for this model (a Nova id). It would answer every
                # call through a Converse object it builds on the spot without the node's Bedrock client or an
                # API key (langchain_aws/chat_models/bedrock.py:1662), so that object reads
                # AWS_BEARER_TOKEN_BEDROCK or the LangSmith gateway's variables and builds a Bedrock client of its
                # own from them (bedrock_converse.py:1124-1139), one per call, never closed. Its choice is kept;
                # the object is built here instead, once, on the chat's two clients, as for an ARN on Converse. Its
                # provider is left empty, as langchain-aws leaves it, so Converse reads it from the model id
                # (bedrock_converse.py:1029-1035). _ChatBedrock's cache marker and metering apply to InvokeModel
                # only, so nothing of the node's is lost
                llm = ChatBedrockConverse(
                    **common,
                    provider='',
                    api_key=SecretStr(''),
                    base_url=_ENDPOINT_URL,
                    region_name=self.region,
                )
        return llm

    def _create_client(self, service: str) -> Any:
        """Return one boto3 client of the connection's keys and Region for ``service``.

        Built as langchain-aws builds its own (``create_aws_client``), with the connection's keys and its session
        token (none for a long-term key), no API key (so no bearer token), the node's client settings (SigV4, no
        configured endpoint) and the node's endpoint (AWS's own for the region).
        """
        return create_aws_client(
            service,
            region_name=self.region,
            aws_access_key_id=SecretStr(self._access_key),
            aws_secret_access_key=SecretStr(self._secret_key),
            aws_session_token=SecretStr(self._session_token) if self._session_token else None,
            endpoint_url=_ENDPOINT_URL,
            config=_CLIENT_CONFIG,
            api_key=None,
        )

    def close(self) -> None:
        """Close the chat's two boto3 clients, the second even when the first fails to; nothing is sent on them after this."""
        try:
            self._client.close()
        finally:
            self._bedrock_client.close()

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what AWS refused, and which of the node's fields to check, in one fixed sentence (R418).

        Args:
            error: What the model call raised.

        Returns:
            An ``ExplainedError`` with the sentence, caused by ``error``; the base's mapping of ``error`` when it
            is none of the kinds named here.
        """
        sentence = _first_use_sentence(error)
        if sentence is None:
            return super().map_exception(error)
        mapped = ExplainedError(sentence)
        mapped.__cause__ = error
        return mapped

    def call_kwargs(self) -> Dict[str, Any]:
        """Return nothing to bind: the cached object already carries the call's model and output window."""
        return {}

    def media_input_limit(self, kind: str) -> int:
        """
        Return the most bytes one media item of `kind` may hold, as Bedrock takes it inline (``MEDIA_INPUT_LIMITS``).

        Args:
            kind: ``image``, ``audio`` or ``video``.

        Returns:
            Bedrock's limit for an image or a video; the shared default for any other kind.
        """
        return MEDIA_INPUT_LIMITS.get(kind) or super().media_input_limit(kind)

    def getTokens(self, value: str) -> int:
        """Count tokens with the four-characters-a-token estimate, the same for every model."""
        return len(self._estimate_token_ids(value))

    @staticmethod
    def _estimate_token_ids(text: str) -> list:
        """Estimate token ids at about four characters a token.

        Without this, LangChain counts tokens with the GPT-2 tokenizer from the
        transformers package, which neither the engine nor this node installs (and
        which downloads the tokenizer on first use), so on an engine without it
        every chat failed before it was sent. The count feeds ChatBase's size
        warnings and, through getTokenCounter, nodes that cut documents to fit the
        model (summarization, preprocessor_llm). GPT-2 does not match these
        models' tokenizers either; the Anthropic node uses this same estimate.
        """
        return [0] * max(1, (len(text) + 3) // 4)
