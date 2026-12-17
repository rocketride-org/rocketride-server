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
Instance handler for the delivery test node: each slot's call records the run it was handed.

The node declares an Agent source's two delivery slots among its classes and
implements the call of each name, as a real delivery node (Gmail) does, but
sends nothing anywhere: it appends what it received to ``DELIVERED`` in the
process it runs in, so a test that runs the engine in its own process reads
it there. A run whose public parameters carry ``failDelivery`` makes the call
raise instead, so a test can see a delivery that fails.
"""

from typing import Any, Dict, List

from rocketlib import IInstanceBase, invoke_function

#: Every delivery this process's instances received, in order: ``{'slot': ..., 'envelope': ...}``.
DELIVERED: List[Dict[str, Any]] = []


class IInstance(IInstanceBase):
    """
    A delivery node that records instead of sending.
    """

    @invoke_function
    def onComplete(self, param: Any) -> Dict[str, Any]:
        """
        Record a finished run (the ``onComplete`` slot's call).

        Args:
            param: The call; its ``input`` is ``{params, results}``.

        Returns:
            What was recorded.
        """
        return self._record('onComplete', param)

    @invoke_function
    def onError(self, param: Any) -> Dict[str, Any]:
        """
        Record a failed run (the ``onError`` slot's call).

        Args:
            param: The call; its ``input`` is ``{params, error}``.

        Returns:
            What was recorded.
        """
        return self._record('onError', param)

    def _record(self, slot: str, param: Any) -> Dict[str, Any]:
        """
        Append one delivery to ``DELIVERED``, or raise when the run asks the delivery to fail.

        Args:
            slot: The slot whose call this is.
            param: The call.

        Returns:
            What was recorded.

        Raises:
            RuntimeError: The run's parameters carry ``failDelivery``.
        """
        envelope = self._get_param_field(param, 'input')
        envelope = envelope if isinstance(envelope, dict) else {}
        params = envelope.get('params') if isinstance(envelope.get('params'), dict) else {}
        if params.get('failDelivery'):
            raise RuntimeError(f'the {slot} delivery was asked to fail')
        record = {'slot': slot, 'envelope': envelope}
        DELIVERED.append(record)
        return record
