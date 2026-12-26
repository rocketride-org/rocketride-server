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
The OpenAI Images API as the OpenAI Images node calls it: ``images.generate``.

What the node relies on, from OpenAI's API reference for ``POST /v1/images/generations``
(developers.openai.com/api/reference/resources/images/methods/generate, read 2026-12-24):

- ``prompt`` is "A text description of the desired image(s). The maximum length is 32000 characters."
- ``n`` "Must be between 1 and 10"; ``moderation`` is ``low`` or ``auto``; ``output_format`` is png,
  webp or jpeg (gif and svg too, with constraints of their own, not offered here); ``output_compression``
  is "only supported for the GPT image models with the ``webp`` or ``jpeg`` output formats"; a
  transparent background needs ``output_format`` png or webp.
- ``response_format`` is "Unsupported for GPT image models, which always return base64-encoded images":
  every model the node offers answers with ``data[].b64_json``. ``data[].url`` belongs to the retired
  models; a reply that carries one is still handed on as a link the base downloads.
- ``stream`` with ``partial_images`` (0 to 3) sends ``image_generation.partial_image`` events, then an
  ``image_generation.completed`` event holding the image. The node uses the partial images for progress
  only. The guide says nothing of streaming with ``n`` above 1, so a stream asks for one image.
- A request the content policy blocks answers ``error.code = "moderation_blocked"`` (type
  ``image_generation_user_error``), with an optional ``moderation_details`` object of
  ``moderation_stage`` (``input``, ``output`` or ``unknown``) and coarse ``categories``.

The openai SDK is the one the OpenAI LLM node uses (``requirements.txt``). Its ``images.generate``
types lag the API's newest values (``xhigh`` and ``max`` quality, the GPT-Image-2.5 / 2.6 model ids),
but its parameters are plain strings at run time, so the values are sent as given.
"""

import base64
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import openai as openai_sdk

from ai.common.media import MediaPart, MediaRefused, MediaUrl
from ai.common.provider_errors import first_use_error
from ai.common.util import ExplainedError
from ai.common.utils import no_cookies, openai_ignores_the_environment
from ai.common.utils.no_env_openai import OPENAI_API_BASE_URL
from ai.common.utils.outbound import httpx_kwargs

#: The longest prompt the API takes, in characters (the reference's ``prompt``).
MAX_PROMPT_CHARS = 32000

#: Each output format the node offers, its MIME type and the extension of its file name.
FORMATS = {'png': ('image/png', 'png'), 'jpeg': ('image/jpeg', 'jpg'), 'webp': ('image/webp', 'webp')}

#: The formats ``output_compression`` applies to.
COMPRESSED_FORMATS = ('jpeg', 'webp')

#: What a content-policy block's ``moderation_stage`` says was flagged.
_FLAGGED = {'input': 'the description was flagged', 'output': 'the generated image was flagged'}

#: The node's title, which starts the shared sentence of a failed call (``first_use_error``).
NODE_TITLE = 'OpenAI Images'

#: The sentence for a request the API calls the caller's to fix: what it objected to is its own words, in the run log.
USER_ERROR = (
    "OpenAI refused the image request: check the node's settings (size, quality, background, format and "
    'compression) against the model, and the description; the run log holds its message'
)


@dataclass
class ImagesRequest:
    """
    One call's request fields, checked against each other before anything is sent.

    Attributes:
        fields: The keyword arguments of ``images.generate`` beside the model and the prompt.
        partial_images: Partial images to stream for progress; 0 sends one plain request.
    """

    fields: Dict[str, Any]
    partial_images: int


@dataclass
class GeneratedImage:
    """
    One image of a reply: its base64 bytes, or a link to it.

    Attributes:
        b64_json: The image, base64-encoded (every model the node offers).
        url: A link to the image (the retired models' form).
    """

    b64_json: Optional[str]
    url: Optional[str] = None


@dataclass
class ImagesReply:
    """
    What the API returned for one call.

    Attributes:
        output_format: The format the images are in.
        images: The images, in the API's order.
        size: The images' ``WIDTHxHEIGHT``, when the API said.
        usage: The tokens the API reported, as ``{'input', 'output'}``; None when it reported none.
    """

    output_format: str
    images: List[GeneratedImage] = field(default_factory=list)
    size: Optional[str] = None
    usage: Optional[Dict[str, int]] = None


def build_client(api_key: str) -> openai_sdk.OpenAI:
    """
    A client of the OpenAI API for one call, on an HTTP client of its own.

    One call's own client, so a cancel can close it (which ends that call's request) without touching any
    other call. ``max_retries=0``: an image request lost on the way may already be generating, and billed,
    at OpenAI, so it is never sent twice.

    Args:
        api_key: The key of the node's OpenAI connection.

    Returns:
        The client; the caller closes it.
    """
    http_client = openai_sdk.DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies())
    try:
        client = openai_sdk.OpenAI(
            api_key=api_key, base_url=OPENAI_API_BASE_URL, max_retries=0, http_client=http_client
        )
        # No organization, project or extra header from the engine's environment rides on the key
        return openai_ignores_the_environment(client)
    except BaseException:
        # No client owns the HTTP client yet, so nothing else would close it
        http_client.close()
        raise


def images_request(settings: Any) -> ImagesRequest:
    """
    This call's request fields from its settings, refused when they cannot go together.

    The schema bounds each value by itself (its enum, its minimum and maximum); these are the rules
    between two of them that the API states.

    Args:
        settings: The call's settings (``job.settings``).

    Returns:
        The request.

    Raises:
        MediaRefused: A transparent background in jpeg, or partial images with more than one image.
    """
    output_format = str(settings.outputFormat)
    background = str(settings.background)
    count = int(settings.n)
    partial_images = int(settings.partialImages)
    if background == 'transparent' and output_format not in ('png', 'webp'):
        raise MediaRefused(f'A transparent background needs the png or webp format, not {output_format}')
    if partial_images and count > 1:
        raise MediaRefused('Partial images stream one image: set Images to 1, or Partial images to 0')

    fields: Dict[str, Any] = {
        'n': count,
        'size': str(settings.size),
        'quality': str(settings.quality),
        'background': background,
        'output_format': output_format,
        'moderation': str(settings.moderation),
    }
    if output_format in COMPRESSED_FORMATS:
        fields['output_compression'] = int(settings.outputCompression)
    return ImagesRequest(fields=fields, partial_images=partial_images)


def _tokens(usage: Any) -> Optional[Dict[str, int]]:
    """The usage the API reported, in the answer's ``tokens`` words; None when it reported none."""
    if usage is None:
        return None
    return {'input': int(usage.input_tokens), 'output': int(usage.output_tokens)}


def generate_images(
    client: openai_sdk.OpenAI,
    model: str,
    prompt: str,
    request: ImagesRequest,
    on_partial: Callable[[int, Optional[int]], None],
) -> ImagesReply:
    """
    Ask the API for the images, in one request.

    With partial images asked for, the request streams: each partial image is a step of progress
    (``on_partial(step, total)``) and is dropped, and the completed event holds the image. Fewer partial
    images than asked may come ("if the full image is generated more quickly").

    Args:
        client: This call's client (:func:`build_client`).
        model: The model id.
        prompt: The description.
        request: The checked request (:func:`images_request`).
        on_partial: Told of each partial image (the job's ``progress``).

    Returns:
        The reply.

    Raises:
        openai.OpenAIError: The API refused or failed the request (see :func:`provider_error`).
    """
    fields = request.fields
    if not request.partial_images:
        response = client.images.generate(model=model, prompt=prompt, **fields)
        return ImagesReply(
            output_format=response.output_format or fields['output_format'],
            images=[GeneratedImage(image.b64_json, image.url) for image in response.data or []],
            size=response.size,
            usage=_tokens(response.usage),
        )

    reply = ImagesReply(output_format=fields['output_format'])
    stream = client.images.generate(
        model=model, prompt=prompt, stream=True, partial_images=request.partial_images, **fields
    )
    with stream:
        for event in stream:
            if event.type == 'image_generation.partial_image':
                on_partial(event.partial_image_index + 1, request.partial_images)
            elif event.type == 'image_generation.completed':
                reply.images.append(GeneratedImage(event.b64_json))
                reply.output_format = event.output_format or reply.output_format
                reply.size = event.size
                reply.usage = _tokens(event.usage)
    return reply


def image_parts(reply: ImagesReply) -> List[MediaPart]:
    """
    Each image of the reply as a part for the base, in the API's order.

    Base64 becomes the bytes; a URL becomes a link the base streams (its MIME type the response's). An
    entry with neither carries nothing and is left out: a reply with no image at all is the base's
    "returned no image" failure.

    Args:
        reply: The API's reply.

    Returns:
        The parts.

    Raises:
        ValueError: The reply names a format the node did not ask for and has no MIME type for.
    """
    if reply.output_format not in FORMATS:
        raise ValueError(f'OpenAI answered in the {reply.output_format!r} format, which the node does not ask for')
    mime_type, extension = FORMATS[reply.output_format]
    description = _dimensions(reply.size)
    parts: List[MediaPart] = []
    for image in reply.images:
        if image.b64_json:
            parts.append(MediaPart(mime_type, base64.b64decode(image.b64_json), description=description))
        elif image.url:
            parts.append(MediaPart(None, MediaUrl(image.url), description=description))
    for number, part in enumerate(parts, start=1):
        part.name = f'image.{extension}' if len(parts) == 1 else f'image-{number}.{extension}'
    return parts


def _dimensions(size: Optional[str]) -> Optional[Dict[str, int]]:
    """``{'width', 'height'}`` from the reply's ``WIDTHxHEIGHT``; None when it gave none or another word."""
    width, _, height = (size or '').partition('x')
    if not (width.isdigit() and height.isdigit()):
        return None
    return {'width': int(width), 'height': int(height)}


def _blocked(error: openai_sdk.APIError) -> str:
    """
    The sentence for a content-policy block: what was flagged, when the API says which.

    The stage the API names (``moderation_stage``) chooses our words for it; its categories are the
    API's own words and stay in the run log.
    """
    body = error.body if isinstance(error.body, dict) else {}
    details = body.get('moderation_details')
    details = details if isinstance(details, dict) else {}
    flagged = _FLAGGED.get(details.get('moderation_stage'))
    sentence = "OpenAI's content policy blocked this image"
    if flagged:
        sentence += f': {flagged}'
    return f'{sentence}. Change the description and try again.'


def provider_error(error: Exception) -> Optional[Exception]:
    """
    What an SDK error becomes on the Answer: an ``ExplainedError`` in our own words, the API's words in the run log.

    - a content-policy block (``moderation_blocked``) is ``invalid_request``: what was flagged, and to
      change the description;
    - any other error the API calls the caller's to fix (``image_generation_user_error``, a 400: a size,
      quality or format the model does not take) is ``invalid_request``: to check the node's settings;
      what the API objected to is its own words, so it is in the run log, not the sentence;
    - any other error of the API (a refused key, a model the key may not use, a rate or quota limit, a
      server error) is ``provider_error``, the shared sentence of an OpenAI-SDK call
      (``first_use_error``): the node, OpenAI, the kind of failure and where to fix it.

    None of the sentences carries the API's words, which can echo the key or name the organization:
    the node raises the sentence from the SDK's error, and the media base writes that cause, sanitized,
    to the run log. A streamed request's error event is a plain ``APIError`` carrying the same code and
    type, so the code and type are read before the HTTP status.

    Args:
        error: What the call raised.

    Returns:
        The exception to raise in its place, or None (an error that is not the API's) to raise error
        itself, which the base names by its type.
    """
    if not isinstance(error, openai_sdk.APIError):
        return None
    if error.code == 'moderation_blocked':
        return ExplainedError(_blocked(error), code='invalid_request')
    if error.type == 'image_generation_user_error' or isinstance(error, openai_sdk.BadRequestError):
        return ExplainedError(USER_ERROR, code='invalid_request')
    return first_use_error(error, NODE_TITLE, 'OpenAI')
