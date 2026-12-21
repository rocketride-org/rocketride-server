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

"""The Telegram source installs its own requirements before its endpoint can run.

A source's endpoint starts polling (``scanObjects`` -> ``_run`` -> ``_startup``,
which imports ``aiohttp``) before any object reaches the node, so before any
``IGlobal.beginGlobal`` has run ``depends``. ``aiohttp`` is not among the
engine's own packages, so the endpoint module installs the node's
requirements itself, as it loads, the way the Discord source does.
"""

import importlib.util
import os
import sys
from pathlib import Path

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'telegram'


def test_loading_the_endpoint_installs_the_nodes_requirements(monkeypatch):
    """Importing IEndpoint.py calls depends() on telegram/requirements.txt."""
    installed = []

    # Record each install instead of running one
    monkeypatch.setattr(
        sys.modules['depends'], 'depends', lambda requirements, *a, **kw: installed.append(requirements)
    )

    # Load the endpoint module under a name of its own, so the package's cached copy is untouched
    spec = importlib.util.spec_from_file_location('_telegram_endpoint_requirements', NODE_DIR / 'IEndpoint.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert [os.path.normcase(os.path.realpath(p)) for p in installed] == [
        os.path.normcase(os.path.realpath(NODE_DIR / 'requirements.txt'))
    ]
