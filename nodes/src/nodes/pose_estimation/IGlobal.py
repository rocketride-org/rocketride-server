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
Global handler for the Pose Estimation node.

The control's model picks the RTMPose size, which is the bundle loaded here
once per control. The keypoint threshold and the person cap are per-call
parameters: the instance reads them from its settings and passes them to
``PoseEstimator.estimate``.
"""

from rocketlib import IGlobalBase

from ai.common.models.vision.pose import PROFILE_TO_MODE, PoseEstimator


class IGlobal(IGlobalBase):
    """One control's pose estimator: the loaded bundle and the lock that serializes local inference."""

    pose_estimator = None
    device_lock = None

    def beginGlobal(self):
        """Build the shared PoseEstimator facade for the control's model.

        The facade's own threshold and person cap stay at their defaults:
        every call passes its own.
        """
        # device=None -> model server when --modelserver is set, else local.
        self.pose_estimator = PoseEstimator(mode=PROFILE_TO_MODE[self.config.model], device=None)

        # Local inference serializes on the model's own lock: one copy of the weights serves every
        # control naming it (ai.common.models.shared). With --modelserver it is a no-op
        self.device_lock = self.pose_estimator.lock

    def endGlobal(self):
        """Disconnect the facade and release shared state on teardown."""
        if self.pose_estimator is not None:
            self.pose_estimator.disconnect()
        self.pose_estimator = None
        self.device_lock = None
