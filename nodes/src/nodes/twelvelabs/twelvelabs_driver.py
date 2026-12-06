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
TwelveLabs node - the driver: one video in, the text TwelveLabs generates for it out.

The video goes up as a TwelveLabs asset (a direct upload through the node's
connection at the egress proxy), is analyzed by its asset id, and the asset is
deleted again. No index is made: ``analyze`` takes an asset directly.

A direct upload carries at most 200 MB. Above that TwelveLabs takes a video only
as a multipart upload to presigned URLs on another host, which would leave
around the proxy and its connection, so the node refuses such a video in words
before anything is sent, and never calls the SDK's ``multipart_upload``.
"""

import os
import time
from typing import Any, List, Optional

from rocketlib import debug, warning

from .IGlobal import REQUEST_TIMEOUT

#: The most a direct asset upload carries: TwelveLabs' limit for a local video or audio file.
MAX_UPLOAD_BYTES = 200 * 1000 * 1000

#: How long an asset may stay ``processing`` before the node gives up on it, by the clock (the polls'
#: own retrieves count toward it, not only the sleeps between them).
MAX_WAIT_SECONDS = 15 * 60

#: The warning logged when TwelveLabs stopped an analysis at its response length limit and sent the partial text.
TRUNCATED_WARNING = (
    'TwelveLabs: the analysis stopped at the response length limit (finish_reason length): the text is partial'
)

#: How often the asset's status is asked for while it is processing.
POLL_SECONDS = 5

#: The model every analysis names. It is named, never left to TwelveLabs' default, so a change of that default
#: cannot change a pipe's output unseen: pegasus1.5 is analyze's documented default in SDK 1.3.8. The index the
#: node made before asked for pegasus1.2, which only the index path offered.
MODEL_NAME = 'pegasus1.5'


def error_warning(code: Optional[str]) -> str:
    """
    The warning for an analysis that came back with an error and text, not stopped at the length limit.

    Args:
        code: TwelveLabs' error code (``AnalyzeTaskError.code``), which it may omit.

    Returns:
        The warning the node logs; it quotes the code only, never TwelveLabs' message.
    """
    return (
        f'TwelveLabs: the analysis came back with an error ({code or "no code given"}) and with text: '
        'the text may be incomplete'
    )


def too_large_message(name: str, size: int) -> str:
    """
    The refusal for a video above the direct-upload limit: the limit, the video, and what to do.

    Args:
        name: The object's name as the pipe knows it, or '' when it has none.
        size: The video's size in bytes.

    Returns:
        The sentence the node raises.
    """
    video = f'the video "{name}"' if name else 'this video'
    return (
        f'TwelveLabs: {video} is {size / 1_000_000:.1f} MB, and the node uploads at most 200 MB per video '
        "(TwelveLabs' limit for a direct upload): shorten or compress it below 200 MB."
    )


def _time_left(deadline: float) -> float:
    """
    The seconds left before the processing cap, by the monotonic clock.

    Args:
        deadline: The ``time.monotonic()`` reading at which the cap ends.

    Returns:
        The seconds left, always more than zero.

    Raises:
        RuntimeError: The cap has passed.
    """
    left = deadline - time.monotonic()
    if left <= 0:
        raise RuntimeError(f'TwelveLabs did not finish processing this video within {MAX_WAIT_SECONDS // 60} minutes')
    return left


def process_video(client: Any, video_path: str, instructions: List[str], name: str = '') -> str:
    """
    Upload a video to TwelveLabs as an asset, analyze it, and return the generated text.

    The asset is deleted again whether or not the analysis succeeds.

    Args:
        client:       The control's TwelveLabs client, on its connection at the egress proxy.
        video_path:   Path to the local video file to analyze.
        instructions: List of instruction strings joined into the generation prompt.
        name:         The object's name, used only to name the video in a refusal.

    Returns:
        Generated text from TwelveLabs; with a warning logged, partial text when the analysis stopped at the
        response length limit (``finish_reason`` ``length``), or the text that came with any other error.

    Raises:
        ValueError: The video is larger than a direct upload carries.
        RuntimeError: TwelveLabs could not process the video, did not finish processing it within
            ``MAX_WAIT_SECONDS`` by the clock, or answered the analysis with an error and no text.
    """
    from twelvelabs import VideoContext_AssetId

    # Refused before anything is sent: a larger file would need the presigned-URL
    # upload, which goes to another host around the proxy
    size = os.path.getsize(video_path)
    if size > MAX_UPLOAD_BYTES:
        raise ValueError(too_large_message(name, size))

    prompt = '\n'.join(instructions) if instructions else 'Describe this video.'

    asset_id = None

    try:
        debug(f'TwelveLabs: uploading video "{video_path}" ({size} bytes)')
        with open(video_path, 'rb') as video_file:
            asset = client.assets.create(method='direct', file=video_file, filename=os.path.basename(video_path))
        asset_id = asset.id
        debug(f'TwelveLabs: uploaded asset {asset_id}, status={asset.status}')

        # The platform processes an upload after answering: wait until it is ready. The cap is the clock's,
        # not a count of sleeps: each sleep and each retrieve's timeout is held to what is left of it
        deadline = time.monotonic() + MAX_WAIT_SECONDS
        while asset.status != 'ready':
            if asset.status == 'failed':
                raise RuntimeError(
                    'TwelveLabs could not process this video: the uploaded file is invalid, corrupt or unreadable'
                )
            time.sleep(min(POLL_SECONDS, _time_left(deadline)))
            # The client's own per-request timeout, or less when less is left of the cap: never more
            timeout = min(REQUEST_TIMEOUT, _time_left(deadline))
            asset = client.assets.retrieve(asset_id, request_options={'timeout_in_seconds': timeout})
            debug(f'TwelveLabs: asset {asset_id} status={asset.status}')

        # A ready answer that came after the cap does not start an analysis: the SDK's retries can outlast the
        # retrieve's timeout, so the clock is read again here
        _time_left(deadline)

        debug(f'TwelveLabs: generating text, asset_id={asset_id}')
        result = client.analyze(model_name=MODEL_NAME, video=VideoContext_AssetId(asset_id=asset_id), prompt=prompt)
        finish_reason = getattr(result, 'finish_reason', None)
        if result.error is not None:
            # The provider's own words go to the log only, never into the node's message or warning
            debug(f'TwelveLabs: analysis error {result.error.code} ({finish_reason}): {result.error.message}')
            # In SDK 1.3.8 a synchronous analysis's error is a warning, the partial text in data
            # (types/analyze_task_error.py): a real failure is an HTTP error the SDK raises. So text that came
            # is kept and only an error with no text fails the video
            if not result.data:
                raise RuntimeError(
                    f'TwelveLabs could not analyze this video ({result.error.code or "no reason given"})'
                )
        # The SDK says to read finish_reason for truncation, never the error's text (types/analyze_task_error.py);
        # an error with text and any other finish_reason is said by its code, not called a length limit
        if finish_reason == 'length':
            warning(TRUNCATED_WARNING)
        elif result.error is not None:
            warning(error_warning(result.error.code))
        generated_text = result.data or ''
        debug(f'TwelveLabs: generated text length={len(generated_text)}')
        return generated_text

    except Exception as e:
        debug(f'TwelveLabs: Error: {e}')
        raise
    finally:
        if asset_id:
            try:
                debug(f'TwelveLabs: deleting asset {asset_id}')
                client.assets.delete(asset_id)
            except Exception as e:
                debug(f'TwelveLabs: failed to delete asset: {e}')
