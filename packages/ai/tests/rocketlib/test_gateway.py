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

"""``self.server`` from the node's side (egress proxy plan §5): a thin door onto the gateway the hosting process installs."""

from __future__ import annotations

import ast
import inspect

import pytest
import rocketlib
from rocketlib import gateway as gateway_module
from rocketlib.filters import IEndpointBase, IGlobalBase, IInstanceBase
from rocketlib.gateway import NodeServer, node_server


def _instance():
    """An instance as a node author writes one; ``server`` needs nothing the engine sets."""

    class _Node(IInstanceBase):
        pass

    return _Node()


def test_it_is_exported_beside_the_doors():
    for name in ('setNodeGateway', 'GatewayError', 'NodeServer'):
        assert name in rocketlib.__all__
        assert getattr(rocketlib, name) is getattr(gateway_module, name)


def test_every_base_has_the_one_server():
    assert isinstance(node_server, NodeServer)
    # Each base now hands back its own BindingServer, because that is where
    # credentials(type) lives, and each one DELEGATES to the one NodeServer:
    # what matters is that no base gets a server of its own, not that the
    # three are the same object
    for served in (_instance().server, IGlobalBase().server, IEndpointBase().server):
        assert served._global_server is node_server


def test_a_node_cannot_replace_it():
    with pytest.raises(AttributeError):
        _instance().server = object()


# ==== The gateway is the engine's (R389) =======================================


def test_rocketlib_never_imports_ai():
    # ai passes the gateway in; the reverse would tie the engine library to the server's package
    tree = ast.parse(inspect.getsource(gateway_module))
    imported = [
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    ]
    assert not [name for name in imported if name and name.split('.')[0] == 'ai']
