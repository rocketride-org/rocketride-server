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
The module the real astrapy builds its HTTP clients in, as the mock carries it: the ``httpx`` name.

In the real astrapy, ``APICommander`` builds one ``httpx`` client per handle and takes none from
its caller, so the node holds those clients to its connection by giving this module an ``httpx``
whose clients are built with ``trust_env=False`` (``ai.common.utils.clients_ignore_the_environment``).
The name is what that needs, and the node is right to refuse a module that has none: the mock
would then be hiding that astrapy had moved its clients somewhere else.

The mock's own handles send nothing, so no client is ever built from this name here. It is the
real ``httpx``, not a stand-in, so what the node does to it is what it does in production.
"""

import httpx

__all__ = ['httpx']
