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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The dispatch a ``dispatched`` source's start carries (plan package 2).

A ``request`` source's work arrives as its callers' requests, and a ``scan``
source goes and reads its own. A ``dispatched`` source has neither: the start
IS the work, so whoever starts it — a schedule fire or a run-now — must open
the run's pipe, write the payload and close it, exactly as a caller's
``submit`` does. That round trip is what this module performs.

Two doors share it (``task_scheduler._start_run`` and
``cmd_pipe._deploy_run``), and they share it in two halves, because the two
halves fail differently:

1. :func:`build_dispatch` is SYNCHRONOUS and raises. A value the pipeline no
   longer exposes, or one its leaf refuses, is refused here — where the
   run-now's caller is still listening and the scheduler can record the
   refusal — before anything is written;
2. :func:`deliver_dispatch` is the round trip, which runs as long as the
   pipeline does. Neither door can wait for it: a run-now answers its caller
   with the run's id, and the scheduler's tick must go on. So it runs in the
   background and ALWAYS stops the control when it ends — the dispatch was
   the work, and the source's node blocks forever on its shared web server,
   so a run nobody stops would hold the overlap guard shut and the schedule
   would never fire again.

The payload reaches the source's lanes the way every other source's object
does: by its MIME type (``data_conn._determine_lane``). Which type is DERIVED
from the pipeline rather than stored — the lane the artifact actually wires
from the source decides it, so a question goes out as a question when
something reads questions, and as text when something reads text.
"""

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional

if TYPE_CHECKING:
    from .task_control import TaskControl
    from .task_server import TaskServer


# ==== Constants ===============================================================

#: The MIME type that reaches the ``questions`` lane (``_determine_lane``), and
#: the shape its body takes (``client.chat``: ``{"questions": [{"text": ...}]}``).
QUESTION_MIME = 'application/rocketride-question'

#: The MIME type that reaches the ``text`` lane: the payload as it stands.
TEXT_MIME = 'text/plain'

#: The lane a dispatch prefers when the pipeline reads both: a prompt is a
#: question, and an agent reads questions.
LANE_PREFERENCE = ('questions', 'text')

#: What the dispatched object is called in the run log and the history.
DISPATCH_OBJECT_NAME = 'Dispatch'


# ==== The dispatch ==============================================================


@dataclass(frozen=True)
class Dispatch:
    """
    One start's work: the payload to write, and the parameters it runs with.

    Attributes:
        payload: The bytes written to the run's pipe.
        mime_type: Their MIME type, which chooses the lane they leave on.
        params: The resolved per-node parameter values the open applies
            (``{nodeId: {path: value}}``, from ``TaskControl.resolve_params``).
        param_names: The same values by the PUBLIC name the pipeline exposes,
            which a delivery slot's envelope carries (``data_conn``).
        name: The object's name, for the run log.
    """

    payload: bytes
    mime_type: str
    params: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    param_names: Dict[str, Any] = field(default_factory=dict)
    name: str = DISPATCH_OBJECT_NAME


def dispatch_lane(pipeline: Mapping[str, Any], source_id: str) -> str:
    """
    The lane this pipeline reads from its source, as the dispatch should address it.

    A dispatched source offers ``questions`` and ``text``. Which one carries
    the payload is the pipeline's own wiring: whatever its components read
    from the source. ``questions`` wins when both are read, because the
    prompt is a question; nothing wired reads as ``questions`` too, so a
    pipeline still being assembled dispatches the way a finished one does.

    Args:
        pipeline: The artifact (its ``components`` are read).
        source_id: The source component's id.

    Returns:
        ``'questions'`` or ``'text'``.
    """
    wired = set()
    for component in pipeline.get('components') or []:
        if not isinstance(component, Mapping):
            continue
        for link in component.get('input') or []:
            if isinstance(link, Mapping) and str(link.get('from') or '') == source_id:
                wired.add(str(link.get('lane') or ''))
    for lane in LANE_PREFERENCE:
        if lane in wired:
            return lane
    return LANE_PREFERENCE[0]


def dispatch_body(payload: str, lane: str) -> 'tuple[bytes, str]':
    """
    The bytes and MIME type that put ``payload`` on ``lane``.

    Args:
        payload: The dispatch's text (a prompt, a brief).
        lane: The lane it must reach (:func:`dispatch_lane`).

    Returns:
        ``(bytes, mimeType)``: a question envelope for ``questions``, the
        text itself for anything else.
    """
    if lane == 'questions':
        return json.dumps({'questions': [{'text': payload}]}).encode('utf-8'), QUESTION_MIME
    return payload.encode('utf-8'), TEXT_MIME


def build_dispatch(control: 'TaskControl', payload: str, values: Optional[Mapping[str, Any]] = None) -> Dispatch:
    """
    The dispatch for one start of ``control``, with its parameters admitted and resolved.

    Synchronous and raising on purpose (see the module docstring): the two
    doors call it while they can still refuse the run.

    Args:
        control: The started control the dispatch runs on.
        payload: The run's text payload (the prompt).
        values: The parameter values by public name, or None.

    Returns:
        The dispatch to deliver.

    Raises:
        TaskError: PARAM_REJECTED when a name is not a parameter of this
            pipeline, or a value is one its leaf refuses.
    """
    # Step 1: the values, by public name and then per node. Both are needed:
    # the open applies the per-node form, the delivery envelope carries the
    # public names (a tool on a slot knows no node ids)
    admitted = control.check_params(values)
    resolved = control.resolve_params(admitted)

    # Step 2: the payload, addressed to the lane the pipeline reads
    lane = dispatch_lane(control.pipeline or {}, str(control.source or ''))
    data, mime_type = dispatch_body(payload, lane)
    return Dispatch(payload=data, mime_type=mime_type, params=resolved, param_names=admitted)


# ==== The round trip =============================================================


async def deliver_dispatch(server: 'TaskServer', conn: Any, key: str, dispatch: Dispatch) -> Dict[str, Any]:
    """
    Write ``dispatch`` to the control's pipe and stop the run when it ends.

    The round trip is ``cmd_submit``'s own (``_deliver``: open with the
    params, write, close, in process through the engine's data path), called
    on the trusted dispatch connection that started the run. It returns when
    the pipeline has answered or failed.

    The stop is unconditional, in a ``finally``: the dispatch was the whole
    work, and the source's node never ends by itself (it blocks on the shared
    web server), so a run left running would hold the schedule's overlap
    guard shut forever.

    Args:
        server: The task server the control lives on.
        conn: The in-process dispatch connection that started it.
        key: The control's registry key.
        dispatch: The work to deliver.

    Returns:
        The close's body (the run's answer, or its ``error``).

    Raises:
        Whatever the round trip raised, after the control is stopped.
    """
    control = server.control_by_key(key)
    arguments = {'objinfo': {'name': dispatch.name}, 'mimetype': dispatch.mime_type}
    try:
        return await conn._deliver(control, arguments, dispatch.payload, dispatch.params, dispatch.param_names)
    finally:
        await server.stop_task(key, reason='dispatch')
