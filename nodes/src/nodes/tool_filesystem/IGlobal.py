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
File system node — control.

Reads the node's policy (``policy.py``) once from the control's configuration
when the control starts: the tool's allow-flags and path whitelist, or the
sink's target directory, conflict policy, signed-URL switch and lifetime and
path whitelist. Every one widens what a call may do in the caller's
``.node-storage`` folder, so each is the node's configuration and no call can
change it. The files themselves go through each instance's ``self.files``.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from .policy import SOURCE_TYPE, NodePolicy, node_policy


class IGlobal(IGlobalBase):
    """Hold the node's gates, path whitelist and sink settings for every call of the control."""

    #: The node's gates, whitelist and sink settings (the node's settings); every gate is off until the start reads them
    policy: NodePolicy = NodePolicy()

    def beginGlobal(self) -> None:
        """
        Read the node's policy from the control's configuration.

        Returns:
            None once the policy is read.

        Raises:
            ValueError: A setting holds a value the node refuses; the message names the setting, never its value.
        """
        if getattr(getattr(self, 'glb', None), 'logicalType', '') == SOURCE_TYPE:
            return
        self.policy = node_policy(self.config)
