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

"""
Instance handler for the credential masking test node: the text it receives says how it writes its key out.

- ``leak``: the key on every text path a node has (stdout, stderr, a warning, an error, a status message), then the
  key once more as the node's output DATA, which the server must deliver as it was written.
- ``raise``: an exception quoting the key, which the caller receives as the request's error.

Any other text passes through unchanged.
"""

import sys

from rocketlib import IInstanceBase, error, monitorStatus, warning


class IInstance(IInstanceBase):
    """
    Writes the connection's key out the way the incoming text asks.
    """

    def writeText(self, text: str):
        """
        Write the key out as ``text`` asks (see the module).

        Args:
            text: ``leak`` or ``raise``; anything else is passed on as it is.

        Raises:
            RuntimeError: For ``raise``, quoting the key.
        """
        key = self.IGlobal.key
        if text == 'leak':
            print(f'test_credentials leak stdout {key}', flush=True)
            print(f'test_credentials leak stderr {key}', file=sys.stderr, flush=True)
            warning(f'test_credentials leak warning {key}')
            error(f'test_credentials leak error {key}')
            monitorStatus(f'test_credentials leak status {key}')
            # Pipeline data: never masked, so a value equal to a secret arrives as the node wrote it
            self.instance.writeText(f'test_credentials data {key}')
        elif text == 'raise':
            raise RuntimeError(f'test_credentials raise {key}')
        else:
            self.instance.writeText(text)
