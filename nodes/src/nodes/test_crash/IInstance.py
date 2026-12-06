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
Instance handler for the crash test node: the text it receives says how its task process ends.

Each way is one a real node can die of, and the server has to tell them apart:
a crash it reports with a dump, an exit it reports without one, and a stop it
did not ask for.
"""

import ctypes
import os
import signal
import sys

from rocketlib import IInstanceBase

# prctl's option that reads the process's dumpable flag (linux/prctl.h)
_PR_GET_DUMPABLE = 3


def _dumpable() -> int:
    """
    The engine process's dumpable flag, as the kernel holds it.

    Returns:
        prctl(PR_GET_DUMPABLE): 0 when the process is not dumpable, 1 or 2
        when it is; -1 off Linux, where there is no such flag.
    """
    if not sys.platform.startswith('linux'):
        return -1
    return ctypes.CDLL(None, use_errno=True).prctl(_PR_GET_DUMPABLE, 0, 0, 0, 0)


class IInstance(IInstanceBase):
    """
    Ends the task process the way the incoming text names. Any other text does nothing.
    """

    def writeText(self, text: str):
        """
        End the process as ``text`` asks.

        - ``segv``: a read of address 0. (``ctypes.string_at(0)`` would only
          raise ``OSError`` on Windows, where ctypes guards its foreign calls.)
        - ``segv-1536m``: the same, holding 1.5 GiB of written memory first,
          so a core dump of the process would take seconds (R348). It says
          the process's dumpable flag first, on a line of its own
          (``DUMPABLE <n>``), so a test reads the flag itself.
        - ``abort``: ``os.abort()``.
        - ``failfast``: Windows ``RaiseFailFastException``, which skips every
          handler in the process.
        - ``sigkill``: ``SIGKILL``, which no handler sees either.
        - ``exit``: ``os._exit(-1)``, an exit and not a crash.
        - ``sigterm``: a cancel the server did not ask for.

        Args:
            text: The way to end, one of the names above.
        """
        if text == 'segv':
            ctypes.c_int.from_address(0).value
        elif text == 'segv-1536m':
            # The crash test's own stdout line, read before the segfault below ends the process
            # (test_task_crash.py): written straight to fd 1, unbuffered, so the crash cannot lose it.
            # Not a log line, so not rocketlib's debug / warning / error, which go to the job log
            os.write(1, f'DUMPABLE {_dumpable()}\n'.encode())
            held = bytearray(1536 * 1024 * 1024)
            for i in range(0, len(held), 4096):
                held[i] = 1  # every page written, so every page would be dumped
            ctypes.c_int.from_address(0).value
        elif text == 'abort':
            os.abort()
        elif text == 'failfast':
            ctypes.windll.kernel32.RaiseFailFastException(None, None, 0)
        elif text == 'sigkill':
            os.kill(os.getpid(), signal.SIGKILL)
        elif text == 'exit':
            os._exit(-1)
        elif text == 'sigterm':
            os.kill(os.getpid(), signal.SIGTERM)
