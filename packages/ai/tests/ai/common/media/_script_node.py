# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A media node whose ``generate`` is a test's script, on the stand-ins of ``media_fakes``.

The media base's own tests drive the base through it; a node's test uses ``media_fakes.fake_node`` on the
node's own class instead.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from ai.common.media import MediaBase
from .media_fakes import FakeClock, fake_node


class ScriptNode(MediaBase):
    """A media node whose ``generate`` runs the test's script and whose cancel hook is counted."""

    MEDIA_KIND = 'image'

    def generate(self, question, job):
        """Run the script."""
        self.generated += 1
        return self._script(question, job)

    def cancelGeneration(self, job) -> None:
        """Count the cancel hook's calls and the thread they ran on."""
        self.cancel_calls.append(threading.current_thread().name)
        if self._on_cancel is not None:
            self._on_cancel()


def make_node(
    script: Callable[[Any, Any], Any],
    *,
    lanes=('answers',),
    cancelled: Any = False,
    kind: str = 'image',
    accepts=(),
    on_cancel: Optional[Callable[[], None]] = None,
    clock: Optional[FakeClock] = None,
    **attributes: Any,
) -> ScriptNode:
    """
    A script node on the stand-ins (``media_fakes.fake_node``).

    Args:
        script: ``generate``'s body: ``script(question, job)`` returns the parts.
        lanes: The lanes listened on.
        cancelled: The cancel flag (see ``media_fakes.FakeInstance``).
        kind: The node's ``MEDIA_KIND``.
        accepts: The node's ``MEDIA_ACCEPTS``.
        on_cancel: Run inside the cancel hook.
        clock: The clock the node's jobs run on; None is the real one.
        **attributes: ``settings=`` (the node's settings view, see ``media_fakes.fake_node``) and attributes to set on
            the instance (``MEDIA_LINK_EXPIRES_IN``, ...).
    """
    return fake_node(
        ScriptNode,
        lanes=lanes,
        cancelled=cancelled,
        clock=clock,
        _script=script,
        _on_cancel=on_cancel,
        generated=0,
        cancel_calls=[],
        MEDIA_KIND=kind,
        MEDIA_ACCEPTS=tuple(accepts),
        **attributes,
    )
