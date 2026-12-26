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
Instance handler for the OpenAI Images node.

A media node (``ai.common.media.MediaBase``): the question's text is the
prompt, one request to OpenAI's Images API makes the images, and each one is
yielded as a part in the API's order. The base does the rest: the refusals, the
file under the caller's ``.tmp`` and its link, the image lane, the inline value,
the status events, the cancel and the ``generate_media`` tool. The model and
every request field are this call's settings (``job.settings``), so one
control serves calls for every model.
"""

from ai.common.media import MediaBase, MediaJob, MediaRefused, description_of
from .IGlobal import IGlobal


class IInstance(MediaBase):
    """Generates images from the question's description with OpenAI's Images API."""

    IGlobal: IGlobal
    MEDIA_KIND = 'image'

    def generate(self, question, job: MediaJob):
        """
        Make the images the question describes and yield each as a part.

        The model is checked against the connection, then the request fields and the
        prompt, so a call's mistake is refused before OpenAI is asked. The request is one
        blocking call inside the base's wait, so status events flow while it runs (and
        partial images, when asked for, count as steps).

        Args:
            question: The question; its text is the prompt.
            job: This call's job; its ``settings`` are the call's.

        Yields:
            One ``MediaPart`` per image: the bytes, or the link the API returned.

        Raises:
            CredentialRefused: The node's connection does not allow the model (code ``not_allowed``).
            MediaRefused: A prompt that is too long, or settings that cannot go together.
            ExplainedError: OpenAI refused the request (its content policy, or a request the caller
                must fix: ``invalid_request``), or failed it (the key, the model for this key, the rate:
                ``provider_error``), in our own words (``openai_images.provider_error``).
        """
        # The SDK's module, imported once beginGlobal has installed it
        from .openai_images import MAX_PROMPT_CHARS, generate_images, image_parts, images_request, provider_error

        settings = job.settings
        model = settings.model
        job.model = model
        # The model is one the node's connection allows, or nothing is sent
        self.IGlobal.connection.require('model', model)
        request = images_request(settings)
        prompt = description_of(question)
        if len(prompt) > MAX_PROMPT_CHARS:
            raise MediaRefused(f'The description is at most {MAX_PROMPT_CHARS} characters, got {len(prompt)}')

        client = self.IGlobal.open_client()
        # OpenAI has no cancel for an image request, so a cancel can only abandon it: closing this call's
        # client ends the request on our side, and OpenAI may still finish the image and bill it
        unregister = job.on_cancel(client.close)
        try:
            with job.working('Generating the image' if request.fields['n'] == 1 else 'Generating the images'):
                try:
                    reply = generate_images(client, model, prompt, request, on_partial=job.progress)
                except Exception as e:
                    # After a cancel the base turns whatever this raises into the one cancel
                    mapped = provider_error(e)
                    if mapped is None:
                        raise
                    raise mapped from e
        finally:
            unregister()
            client.close()

        if reply.usage:
            # Booked under openai, from the node's own name, as the OpenAI LLM node's calls are
            job.book_tokens(input_tokens=reply.usage['input'], output_tokens=reply.usage['output'])
        yield from image_parts(reply)
