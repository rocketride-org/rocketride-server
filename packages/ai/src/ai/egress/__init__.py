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
The egress proxy: the only way a node reaches anything outside its engine.

It runs inside the EaaS server process on a thread, an event loop and a worker
pool of its own, and keeps every credential out of the engines: a node holds a
label (:mod:`ai.egress.label`) naming its control, an account and the scopes it
asks for, and the proxy puts the real key into the request on its way out. The
design is the egress proxy plan (``egress-proxy-plan.md``, DRAFT 4).

This package is built standalone first: nothing in it imports the task or
database modules, so it can be tested on its own and wired to ``TaskControl``
and the engine's task file once the shared-IGlobal work it depends on has
merged.
"""

from .destination import DestinationRefused, check_address, resolve_destination
from .label import Label, LabelError, parse_label

__all__ = [
    'DestinationRefused',
    'Label',
    'LabelError',
    'check_address',
    'parse_label',
    'resolve_destination',
]
