# =============================================================================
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
The doors probe's callerless sources: a scan and a listener that send one script with no caller.

The doors resolve a run with no caller through the rung it was started from
(R49; §7.3), so the leak tests need runs that have none: a
scan (``test_doors_scan``) and a listener (``test_doors_listen``, R7 C34).
Both send the script in their ``script`` setting to the pipeline as one text
message, through a pipe of the engine's own (``getPipe`` with no parent: a
new request tree with no caller), exactly as a listener hands on a message
it received. The probe (``test_doors``) downstream runs the script and, with
nobody to answer, leaves its report in the file the script's ``reportTo``
names.

The two differ only in what a source of their kind does after its work:

- the scan returns, so its run ends by itself;
- the listener keeps waiting for messages that never come, as a bot does,
  until the run is stopped (a run-now of a listener runs until it is stopped;
  a schedule of one needs a run window).

Nothing outside the engine is reached: no account, no network, no file.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any, Callable, Dict

from rocketlib import IEndpointBase, getObject

# ==== Constants ==================================================================

#: The logical type of the listener; every other logical type of this node is a scan.
LISTENER_TYPE = 'test_doors_listen'


class IEndpoint(IEndpointBase):
    """
    Sends the configured script through one pipe with no caller, then ends (scan) or waits (listener).
    """

    def _script(self) -> str:
        """
        The script the source sends.

        Returns:
            The ``script`` setting's text.

        Raises:
            ValueError: No script is set.
        """
        # The parameters group carries the setting, its namespace stripped
        try:
            parameters = self.endpoint.serviceConfig['parameters'] or {}
        except (KeyError, TypeError):
            parameters = {}
        script = str(parameters.get('script') or '').strip()
        if not script:
            raise ValueError('Test Doors Source: "script" is required')
        return script

    def validateConfig(self, syntaxOnly: bool) -> None:
        """
        Refuse a source with no script before its run starts.

        Args:
            syntaxOnly: Unused: the check is the same either way.
        """
        self._script()

    def scanObjects(self, path: str, scanCallback: Callable[[Dict[str, Any]], int]) -> None:
        """
        Send the script as one message with no caller; a listener then waits until its run is stopped.

        Args:
            path: Unused: the source scans nothing.
            scanCallback: Unused: the message goes through a pipe of the
                engine's own, as a listener's messages do.
        """
        # Step 1: one message, as a received one is handed on: a pipe with no
        # parent is a new request tree with no caller
        script = self._script()
        entry = getObject(obj={'url': f'{self.endpoint.logicalType}://{uuid.uuid4()}', 'name': 'doors probe script'})
        target = self.endpoint.target
        pipe = target.getPipe()
        try:
            pipe.open(entry)
            pipe.writeText(script)
            pipe.close()
        finally:
            target.putPipe(pipe)

        # Step 2: a scan is done; a listener waits for messages until the run is
        # stopped, which ends this process (as the Telegram listener waits)
        if self.endpoint.logicalType == LISTENER_TYPE:
            threading.Event().wait()
