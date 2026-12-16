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
The CrewAI nodes: the standalone agent, the manager and its subagents.

CrewAI's anonymous telemetry is off in every process that loads one of them,
whatever the environment says. On import, crewai starts an exporter to its
own collector and registers an exit hook that flushes it: crewai 1.15 waits
up to 10 s for the collector, and 1.14 waits for the exporter's whole retry
budget. A task writes its end and then finalizes Python, and the server kills
a task 5 s after its stop signal (CONST_CANCEL_WAIT_TIMEOUT_SECONDS), so where
the collector was slow or unreachable every CrewAI task stopped by that kill.
Imported on the main thread, crewai would also put its own SIGTERM handler in
place of the engine's. crewai reads the switch once, when it is imported, so
it is set here: every CrewAI node is imported through this package, before
any of its modules imports crewai.
"""

import os

os.environ['CREWAI_DISABLE_TELEMETRY'] = 'true'
