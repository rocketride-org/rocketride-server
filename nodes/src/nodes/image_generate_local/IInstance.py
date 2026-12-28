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
Instance handler for the local image generation node.

A media node (``ai.common.media.MediaBase``): the question's text is the
prompt, and the one part it yields is the PNG the ``ImageGenerator`` facade drew.
The base does the rest: the refusals, the file under the caller's ``.tmp`` and its
link, the image lane, the inline value, the status events, the cancel and the
``generate_media`` tool. The model and every generation setting are this
call's (``job.settings``), so one control serves calls for either model.

A model's first use downloads its files (several GB) and loads them; the status
events say which of the two is happening, with the bytes of the download, so a
long first call never looks hung.
"""

from contextlib import contextmanager
from typing import Any, Dict, Iterator

from rocketlib.config import ConfigView

from ai.common.media import MediaBase, MediaJob, MediaPart, MediaRefused, description_of
from ai.common.models.vision.image_generation import (
    LOAD_DOWNLOADING,
    LOAD_LOADING,
    LOAD_REMOTE,
    MAX_PROMPT_CHARS,
    MIME_TYPE,
    LoadProgress,
    resolve_parameters,
)
from .IGlobal import IGlobal

#: What the status events say while the model is made ready, before the facade says which phase it is in
GETTING_READY = 'Getting the image model ready'

#: What they say while the model's files download on its first use, and the sentence after the bytes
DOWNLOADING = 'Downloading the image model for its first use'
DOWNLOADING_NOTE = 'Later images start right away.'


def say_load(job: MediaJob, progress: LoadProgress) -> None:
    """
    Carry one phase of the model's load into the job's status events.

    The download is the ``downloading`` status with its bytes (events at the job's interval, never one per
    file); the load is ``loading``, onto the GPU or into memory; under a model server the load is said once,
    as nothing of it can be seen from here.

    Args:
        job: This call's job.
        progress: The phase the facade reports.
    """
    if progress.phase == LOAD_DOWNLOADING:
        # The facade reports 0 bytes once, before the first file: the download starts there
        if not progress.done:
            job.status('downloading', DOWNLOADING, note=DOWNLOADING_NOTE)
        job.progress_bytes(progress.done or 0, progress.total)
    elif progress.phase == LOAD_LOADING:
        where = 'onto the GPU' if str(progress.device).startswith('cuda') else 'into memory'
        job.status('loading', f'Loading the image model {where}')
    elif progress.phase == LOAD_REMOTE:
        job.status('loading', 'Loading the image model on the model server')


@contextmanager
def say_wait(job: MediaJob, message: str) -> Iterator[None]:
    """
    Say a wait before the image is sent, as ``queued``, and the generation again the moment it ends.

    Args:
        job: This call's job.
        message: What the wait is for (the facade's ``WAITING_FOR_ABANDONED``).
    """
    with job.working(message, status='queued'):
        yield
    # The block put the outer status back: say it now, not at the next interval
    job.emit()


class IInstance(MediaBase):
    """Generates one image from the question's description, on the GPU or on the model server."""

    IGlobal: IGlobal
    MEDIA_KIND = 'image'

    def _parameters(self, settings: ConfigView) -> Dict[str, Any]:
        """
        This call's settings, checked against the facade's bounds before any model is loaded.

        The schema's own limits (each side 512 to 1536, the steps, the guidance,
        the seed, the model list) are enforced before the node runs: the server
        refuses a per-call value outside them. What the schema cannot say (a side
        a multiple of 8, at most 1024 x 1024 pixels in all) is checked here by the
        facade's own rule. An empty negative prompt is none; a negative seed is a
        fresh random seed for each image. The settings view gives an integer
        field as an int (a whole ``1024.0`` off the wire included), as the facade
        takes it.

        Args:
            settings: This call's settings (``job.settings``).

        Returns:
            The keyword arguments of ``ImageGenerator.generate``: negative_prompt,
            width, height, steps, guidance_scale and seed.

        Raises:
            MediaRefused: A setting outside the facade's bounds (a side not a
                multiple of 8, more than 1024x1024 pixels in all, ...).
        """
        negative = str(settings.negative_prompt or '').strip() or None
        seed = settings.seed
        if isinstance(seed, int) and not isinstance(seed, bool) and seed < 0:
            seed = None
        try:
            return resolve_parameters(
                negative_prompt=negative,
                width=settings.width,
                height=settings.height,
                steps=settings.steps,
                guidance_scale=settings.guidance_scale,
                seed=seed,
            )
        except ValueError as e:
            raise MediaRefused(str(e)) from e

    def generate(self, question, job: MediaJob):
        """
        Draw the image the question describes and yield it as one PNG part.

        The settings and the description are checked first, so a call's mistake
        is refused before a model is loaded. A facade not built yet is built
        inside the base's ``loading`` wait, its phases said as they come (the
        download of a first local use with its bytes, then the load); then it is
        called inside the ``generating`` wait, with its steps. Status events flow
        and a cancel is seen throughout: the facade ends a download's wait at
        once, stops at the next step locally, or abandons the model server's
        reply, and the base turns its ``ImageGenerationCancelled`` into the one
        cancel. Under a model server an image of a caller whose cancelled image
        the server still draws waits for it first, said as ``queued``.

        Args:
            question: The question; its text is the prompt.
            job: This call's job; its ``settings`` are the call's.

        Yields:
            One ``MediaPart`` holding the PNG bytes.

        Raises:
            MediaRefused: A size the model cannot draw, or a description that is too long.
        """
        settings = job.settings
        model = settings.model
        job.model = model
        params = self._parameters(settings)
        prompt = description_of(question)
        if len(prompt) > MAX_PROMPT_CHARS:
            raise MediaRefused(f'The description is at most {MAX_PROMPT_CHARS} characters, got {len(prompt)}')

        generator = self.IGlobal.built(model)
        if generator is None:
            with job.working(GETTING_READY, status='loading'):
                generator = self.IGlobal.generator_for(
                    model, on_load=lambda progress: say_load(job, progress), is_cancelled=job.is_cancelled
                )

        with job.working('Generating the image'):
            # The facade takes its own inference lock: never hold generator.lock around this call. The
            # caller is billing's (org, user): under a model server it counts the caller's cancelled images
            # still drawn, and a wait for one is said as queued
            png = generator.generate(
                prompt,
                **params,
                on_step=job.progress if generator.reports_steps else None,
                is_cancelled=job.is_cancelled,
                caller=(self.caller.orgId, self.caller.userId),
                waiting=lambda message: say_wait(job, message),
            )

        yield MediaPart(
            MIME_TYPE,
            png,
            name='image.png',
            description={'width': params['width'], 'height': params['height']},
        )
