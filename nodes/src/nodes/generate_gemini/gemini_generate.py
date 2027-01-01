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
Gemini's image, speech and video generation, on the google-genai Interactions API.

One generator per kind (:data:`GENERATORS`), each yielding the parts ``MediaBase`` routes, text and
:class:`MediaPart`, in the model's order. What it relies on, from Google's pages and google-genai 2.x:

- Every kind is one ``client.interactions.create(model=, input=, response_format=, generation_config=)``.
  The model is named without the ``models/`` prefix the node's catalog keeps (the catalog's ids are
  the ones ``llm_gemini`` used, so a connection scoped to them still matches).
- The reply's ``steps`` hold ``model_output`` steps; their ``content`` blocks are text (``.text``) or a
  medium (``.type`` ``image`` / ``audio`` / ``video``, ``.mime_type``, base64 ``.data``, or ``.uri`` when
  the request asked for ``delivery: 'uri'``). Google: to keep text and images in order "iterate over
  steps"; the convenience properties (``output_image``) keep only one block.
- Speech, not streamed: "complete WAV (audio/wav) audio with a RIFF header (24 kHz, mono, 16-bit signed
  little-endian PCM)", so the bytes are a playable file as they come.
- Video: ``delivery: 'uri'``, which Google gives "to retrieve generated videos that are larger than 4MB".
  The link names a Google-hosted file, polled with ``files.get`` while it is ``PROCESSING`` and fetched
  with ``files.download`` (by the same name, on the Gemini API) once it is ``ACTIVE``; any other state ends
  the wait as a failure.

The ``create`` call is one blocking request, sent once, never retried (:func:`connect` turns the SDK's
own retry of it off) and never continued (:func:`_create`): Google documents no cancel for it
(``interactions.cancel`` is for background interactions only), so a caller's cancel takes effect when it
returns. The node needs google-genai 2.34 or later (``requirements.txt``): the resource's
``sdk_configuration`` and ``automatic_continuation`` are that version's.
"""

import base64
from typing import Any, Callable, Dict, Iterator, get_args

import filetype
from google import genai
from google.genai import errors as genai_errors
from google.genai import interactions as genai_interactions
from google.genai import types as genai_types
from rocketlib import warning

from ai.common.egress_chat import sanitize_provider_message
from ai.common.media import (
    MEDIA_KINDS,
    JobState,
    MediaCancelled,
    MediaJob,
    MediaPart,
    ProviderUnreachable,
    description_of,
)
from ai.common.schema import Question
from ai.common.util import ExplainedError
from ai.common.utils import close_async_client
from nodes.core.gemini_http import http_options

#: The prefix the node's catalog keeps on a model id and the Interactions API does not take.
MODEL_PREFIX = 'models/'

#: The longest description sent to Gemini, in characters, for every kind: a bound of ours, refused before Gemini is
#: called, so a caller cannot spend the connection's key on a text of any length (the number OpenAI's Images API
#: takes; Google's own per-model input limits still apply under it).
MAX_PROMPT_CHARS = 32000

#: The interaction statuses google-genai names (``InteractionStatus``'s words, beside which it carries any other
#: string Gemini sends): our sentence names a status only when it is one of these, never Gemini's own word.
KNOWN_STATUSES = frozenset(get_args(get_args(genai_interactions.InteractionStatus)[0]))

#: The hosted-file states google-genai names (``FileState``, which carries any other value Gemini sends under its
#: own word): our sentence names a state only when it is one of these.
KNOWN_FILE_STATES = frozenset(genai_types.FileState.__members__)

#: Seconds between two reads of a Google-hosted file's state while Google prepares it (Google's example waits 5).
FILE_POLL_INTERVAL = 5.0

#: The config of every call on a Google-hosted file (``files.get``, ``files.download``, ``files.delete``): a 60 s
#: request timeout. The SDK builds its client with no timeout, so one stalled request would block forever and a
#: cancel would never be seen. httpx applies it to each connect, read and write, so a download that keeps
#: receiving is not cut off; a read that times out is tried again by ``run_job`` within the job's window. The
#: ``interactions.create`` call has none of ours: it is the generation itself.
FILE_CALL_CONFIG: Dict[str, Any] = {'http_options': {'timeout': 60_000}}


def connect(apikey: str) -> genai.Client:
    """
    A google-genai client for the Gemini Developer API, on the same options as the Gemini LLM node.

    The ``interactions`` resource is given no retry policy, so each ``create`` is sent once: a create sent again
    could generate, and bill, twice. That resource retries a 408, 409, 429 or 5xx three times unless told
    otherwise, and the client's ``retry_options`` cannot turn it off (google-genai 2.34 maps ``attempts`` to the
    number of retries, so 0 and 1 both send twice); its ``sdk_configuration.retry_config`` is the policy every
    call of the resource takes, and None is none. The ``files`` calls are not on that resource: with no
    ``retry_options`` the client sends each once, and ``run_job`` alone tries a state read or the download again.

    Args:
        apikey: The Gemini API key of the node's Google connection (API key mode).

    Returns:
        The client; its ``interactions`` and ``files`` send through its own HTTP client.
    """
    client = genai.Client(api_key=apikey, vertexai=False, http_options=http_options())
    client.interactions.sdk_configuration.retry_config = None
    return client


def close(client: genai.Client) -> None:
    """Close a client :func:`connect` built: its sync HTTP client, then its async one."""
    client.close()
    close_async_client(client.aio)


def api_model(model: str) -> str:
    """The model id as the Interactions API names it: the catalog's id without its ``models/`` prefix."""
    return model[len(MODEL_PREFIX) :] if model.startswith(MODEL_PREFIX) else model


def _record_usage(job: MediaJob, interaction: Any) -> None:
    """
    Book the interaction's tokens on the usage counters and hand them to the answer (``job.tokens``).

    The cached tokens are taken out of the input, as the Gemini LLM node does for ``generate_content``,
    and the thinking tokens are counted as output (Google bills them at the output rate). The counters
    name the provider ``gemini``, from the node's own name, as they do the Gemini LLM node's calls.
    """
    usage = interaction.usage
    if usage is None:
        return
    cached = usage.total_cached_tokens or 0
    fresh = max(0, (usage.total_input_tokens or 0) - cached)
    output = (usage.total_output_tokens or 0) + (usage.total_thought_tokens or 0)
    job.book_tokens(input_tokens=fresh, output_tokens=output, cache_read_tokens=cached)


def _reported_failure(sentence: str, said: str) -> ExplainedError:
    """
    Our sentence for a failure Gemini reported in its reply, Gemini's own words written to the run log alone.

    Gemini's words can name a project or a request, so they are logged sanitized and never reach the answer:
    the sentence says where they are.

    Args:
        sentence: What failed, in our words (``Gemini ended the request as failed``).
        said: Gemini's own words for it; empty when it gave none.

    Returns:
        The ``ExplainedError`` (a ``provider_error``) to raise.
    """
    if not said:
        return ExplainedError(sentence)
    warning(f'Gemini: {sentence}: {sanitize_provider_message(said)}')
    return ExplainedError(f'{sentence}: the run log holds its message')


def _output_blocks(interaction: Any) -> Iterator[Any]:
    """
    The content blocks of the model's output steps, in the model's order.

    Raises:
        ExplainedError: An output step carries Gemini's error.
    """
    for step in interaction.steps or []:
        if step.type != 'model_output':
            continue
        if step.error is not None and step.error.message:
            raise _reported_failure('Gemini failed the output', step.error.message)
        yield from step.content or []


def _file_state(hosted: Any, kind: str) -> JobState:
    """
    A Google-hosted file's state as a job state: ``PROCESSING`` is still working, ``ACTIVE`` is done.

    google-genai's ``FileState`` names four states: ``STATE_UNSPECIFIED``, ``PROCESSING``, ``ACTIVE`` and
    ``FAILED``. Every state but ``PROCESSING`` ends the wait, so a state Gemini adds later cannot hold it open.
    Our sentence names a state only when it is one of those (:data:`KNOWN_FILE_STATES`): any other is Gemini's
    own word, which the answer does not repeat.

    Args:
        hosted: The ``File`` that ``files.get`` returned.
        kind: The medium, for the sentence.

    Returns:
        The job state.

    Raises:
        ExplainedError: The file is ``FAILED`` (Gemini's words in the run log alone), or in another state.
    """
    state = hosted.state.name if hosted.state is not None else ''
    if state == 'PROCESSING':
        return JobState('working')
    if state == 'ACTIVE':
        return JobState('done')
    if state == 'FAILED':
        said = hosted.error.message if hosted.error is not None else ''
        raise _reported_failure(f'Gemini failed to prepare the {kind} file (state FAILED)', said)
    named = f' ({state})' if state in KNOWN_FILE_STATES else ('' if state else ' (no state)')
    raise ExplainedError(f'Gemini reported the {kind} file in a state the node does not know{named}')


def _asked(call: Callable[[], Any]) -> Any:
    """
    Make one read of a hosted file, a 5xx or 429 from Gemini raised as the provider not reached.

    google-genai raises an HTTP error status as its own ``APIError`` (``ServerError`` for a 5xx), which
    ``run_job`` does not know as transient: as :class:`ProviderUnreachable` it is tried again for the
    job's window. Any other status is Gemini's answer and is raised as it is.

    Args:
        call: The ``files.get`` or ``files.download`` call.

    Returns:
        What the call returned.

    Raises:
        ProviderUnreachable: Gemini answered 429 or a 5xx.
    """
    try:
        return call()
    except genai_errors.APIError as e:
        if isinstance(e, genai_errors.ServerError) or e.code == 429:
            raise ProviderUnreachable(f'Gemini answered {e.code}') from e
        raise


def _hosted(client: genai.Client, job: MediaJob, kind: str, uri: str) -> bytes:
    """
    Wait for a Google-hosted file to be ready, then download it.

    The job ``run_job`` waits on is Google's preparation of the file the reply links to: polled with
    ``files.get`` (the file's name is the link's last segment, as Google's example takes it) for as long
    as Google says it is processing, then fetched with ``files.download`` by that same name. Every call goes
    to the client's own base URL (the Gemini API): the link's host is never contacted, and the file read is
    the file polled. The file has no cancel; on the caller's cancel it is deleted with ``files.delete``, since
    nothing will download it.

    Args:
        client: The node's client.
        job: This question's job.
        kind: The medium, for the status events.
        uri: The link the reply gave.

    Returns:
        The file's bytes.

    Raises:
        ExplainedError: Gemini failed the file, or reported it in a state the node does not know.
    """
    name = _hosted_name(uri)

    def download(handle: str) -> bytes:
        """Fetch the ready file by the name it was polled under, saying so in the status events."""
        with job.working(f'Downloading the {kind}', status='downloading'):
            return _asked(lambda: client.files.download(file=handle, config=FILE_CALL_CONFIG))

    return job.run_job(
        start=lambda: name,
        status=lambda handle: _file_state(_asked(lambda: client.files.get(name=handle, config=FILE_CALL_CONFIG)), kind),
        result=download,
        cancel=lambda handle: client.files.delete(name=handle, config=FILE_CALL_CONFIG),
        message=f'Gemini is preparing the {kind}',
        poll_interval=FILE_POLL_INTERVAL,
    )


def _media_part(client: genai.Client, job: MediaJob, block: Any) -> MediaPart:
    """
    One medium the model made, as the part the base routes: its bytes, inline or fetched from its link.

    Raises:
        ExplainedError: The block holds neither data nor a link, its type cannot be told, or Gemini failed
            to prepare a hosted file.
    """
    if block.data:
        data = base64.b64decode(block.data)
    elif block.uri:
        data = _hosted(client, job, block.type, block.uri)
    else:
        raise ExplainedError(f'Gemini returned the {block.type} with no data and no link')
    mime = block.mime_type or filetype.guess_mime(data)
    if not mime:
        raise ExplainedError(f'Gemini returned the {block.type} without naming its file type')
    return MediaPart(mime, data, kind=block.type)


def _create(client: genai.Client, request: Dict[str, Any]) -> Any:
    """
    Send the one request that makes the media: once, and never continued.

    google-genai continues a create that Gemini stops at its decode limit (``requires_continuation`` with a
    ``continuation_token``) by sending it again with the token, and every such hop is billed again. With
    ``automatic_continuation=False`` the reply is returned as Gemini gave it; a reply that is not
    ``completed`` then fails in our words (:func:`_parts`), so a request is one billed generation.

    Args:
        client: The node's client.
        request: The ``interactions.create`` body.

    Returns:
        The interaction Gemini answered.
    """
    return client.interactions.create(**request, automatic_continuation=False)


def _hosted_name(uri: str) -> str:
    """The Gemini file name (``files/<id>``) of a hosted file's link, as Google's example takes it: its last segment."""
    return f'files/{uri.split("/")[-1]}'


def _submit(client: genai.Client, job: MediaJob, request: Dict[str, Any], message: str) -> Any:
    """
    Send the create inside the job's wait; on a cancel that lands while it runs, delete the files its reply links.

    The wait raises :class:`MediaCancelled` as it ends when the caller cancelled during the create, before the
    reply is read; a hosted file the reply links would then stay at Google, since nothing will download it. Each
    is deleted (best effort, with ``FILE_CALL_CONFIG``) and the cancel goes on. A create that raised has no reply,
    and nothing is deleted.

    Args:
        client: The node's client.
        job: This call's job.
        request: The ``interactions.create`` body.
        message: The wait's status sentence.

    Returns:
        The interaction Gemini answered.

    Raises:
        MediaCancelled: The caller cancelled while the create ran.
    """
    interaction = None
    try:
        with job.working(message):
            interaction = _create(client, request)
    except MediaCancelled:
        if interaction is not None:
            _delete_linked(client, interaction)
        raise
    return interaction


def _delete_linked(client: genai.Client, interaction: Any) -> None:
    """Delete every Google-hosted file a reply's output links, each attempt on its own (best effort)."""
    for step in interaction.steps or []:
        if step.type != 'model_output':
            continue
        for block in step.content or []:
            if block.type not in MEDIA_KINDS or not block.uri:
                continue
            try:
                client.files.delete(name=_hosted_name(block.uri), config=FILE_CALL_CONFIG)
            except Exception as e:
                # Best effort: the caller's cancel is what is raised, and Google expires a file left behind
                warning(f'Gemini: deleting the {block.type} file of a cancelled request failed: {type(e).__name__}')


def _parts(client: genai.Client, job: MediaJob, interaction: Any) -> Iterator[Any]:
    """
    The interaction's text and media, in the model's order.

    The usage is booked first: a reply with nothing in it still spent tokens. A block that is neither
    text nor a medium (a document) is not something a media node returns and is passed over; a reply
    with nothing in it is the base's own failure ("the provider returned no <kind> and no text").

    Raises:
        ExplainedError: Gemini did not complete the interaction.
    """
    _record_usage(job, interaction)
    status = str(interaction.status)
    if status != 'completed':
        said = '; '.join(error.message for error in interaction.errors or [] if error.message)
        # A status google-genai does not name is Gemini's own word: our sentence does not repeat it
        ended = f'as {status}' if status in KNOWN_STATUSES else 'in a status the node does not know'
        raise _reported_failure(f'Gemini ended the request {ended}', said)
    for block in _output_blocks(interaction):
        if block.type == 'text' and block.text:
            yield block.text
        elif block.type in MEDIA_KINDS:
            yield _media_part(client, job, block)


def generate_image(client: genai.Client, question: Question, job: MediaJob) -> Iterator[Any]:
    """
    Make images from the question's description: the model's text and images, in its order.

    The aspect ratio and the size are sent only when set; unset, the model chooses.

    Args:
        client: The node's client.
        question: The question.
        job: This call's job: its ``model`` and its ``settings`` are the call's.
    """
    settings = job.settings
    request: Dict[str, Any] = {'model': api_model(job.model), 'input': description_of(question)}
    shape = {
        key: value
        for key, value in (('aspect_ratio', settings.aspectRatio), ('image_size', settings.imageSize))
        if value
    }
    if shape:
        request['response_format'] = {'type': 'image', **shape}
    interaction = _submit(client, job, request, 'Generating the image')
    yield from _parts(client, job, interaction)


def generate_speech(client: genai.Client, question: Question, job: MediaJob) -> Iterator[Any]:
    """
    Speak the question's text in the chosen voice: one WAV clip.

    Args:
        client: The node's client.
        question: The question.
        job: This call's job: its ``model`` and its ``settings`` are the call's.
    """
    request = {
        'model': api_model(job.model),
        'input': description_of(question),
        'response_format': {'type': 'audio', 'mime_type': 'audio/wav'},
        'generation_config': {'speech_config': [{'voice': job.settings.voice}]},
    }
    interaction = _submit(client, job, request, 'Generating the speech')
    yield from _parts(client, job, interaction)


def generate_video(client: genai.Client, question: Question, job: MediaJob) -> Iterator[Any]:
    """
    Make a video with sound from the question's description, delivered as a Google-hosted file.

    Args:
        client: The node's client.
        question: The question.
        job: This call's job: its ``model`` and its ``settings`` are the call's.
    """
    settings = job.settings
    request = {
        'model': api_model(job.model),
        'input': description_of(question),
        'response_format': {
            'type': 'video',
            'delivery': 'uri',
            'aspect_ratio': settings.aspectRatio,
            'resolution': settings.resolution,
            'duration': f'{settings.duration}s',
        },
    }
    interaction = _submit(client, job, request, 'Generating the video')
    yield from _parts(client, job, interaction)


#: Each media kind's generator: ``generator(client, question, job)``.
GENERATORS: Dict[str, Callable[..., Iterator[Any]]] = {
    'image': generate_image,
    'audio': generate_speech,
    'video': generate_video,
}
