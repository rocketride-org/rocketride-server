# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The listeners the service writes into a task file are ones the C++ engine knows (R343).

The engine's reader (``engine-lib/engLib/egress/egress.cpp``, ``Listeners``)
mirrors ``ai.egress.client.LISTENERS``. When the service gained its grpc and
mariadb listeners the C++ list did not, and the engine refused the whole
section, so every C++ node ran with no proxy. The engine now skips a name it
does not know, but a node can only reach a listener the engine has a name
for, so the lists must still agree: this reads the C++ array from its source.
"""

from __future__ import annotations

import re
from pathlib import Path

from ai.egress import client, service

from .prerequisite import missing

#: The engine's egress reader, beside these tests in the repository.
ENGINE_SOURCE = Path(__file__).resolve().parents[4] / 'server' / 'engine-lib' / 'engLib' / 'egress' / 'egress.cpp'


def _engine_listeners() -> list:
    """The names in the C++ ``Listeners`` array, in order."""
    if not ENGINE_SOURCE.is_file():
        missing(f'the engine source is not beside these tests: no {ENGINE_SOURCE}')
    text = ENGINE_SOURCE.read_text(encoding='utf-8')
    found = re.search(r'Listeners\s*\{([^}]*)\}', text)
    assert found, f'no Listeners array in {ENGINE_SOURCE}'
    return re.findall(r'"([^"]+)"', found.group(1))


def test_every_listener_the_service_writes_is_one_the_engine_knows():
    assert set(service.LISTENERS) <= set(_engine_listeners())


def test_the_engines_listeners_are_the_clients_in_its_order():
    assert _engine_listeners() == list(client.LISTENERS)
