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
The RocketRide function table, ``operations.yaml``: where it is, and which rows only a self-hosted engine offers.

Its readers are the MCP server (``ai.modules.mcp.functions``), which runs the
functions, and the search index (``ai.modules.task.search_index``), which
writes a row per function. Both ask here, so neither imports the other.
"""

from pathlib import Path

#: Functions offered only on a self-hosted engine. None today: send_files takes store paths, as on any engine.
LOCAL_ENGINE_ONLY: frozenset = frozenset()


def table_path() -> Path:
    """The ``operations.yaml`` the engine reads: beside this module in a built engine, else in the source tree."""
    beside = Path(__file__).with_name('operations.yaml')
    return beside if beside.exists() else Path(__file__).resolve().parents[4] / 'client-common' / 'operations.yaml'
