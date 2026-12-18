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
Global handler for the credential masking test node: it fetches its connection and keeps the key.

At its build it writes the key to its process's stdout and stderr, one line each: the first text the server sees
after the key was handed out, which must already reach every reader masked.
"""

import sys

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """
    The caller's IGlobal: the connection's key, fetched once, and nothing else.
    """

    def beginGlobal(self) -> None:
        """Fetch the connection, keep its key, and print it once on each of the process's streams."""
        creds = self.server.credentials('exa')
        self.key = str(creds.fields['apikey'])
        print(f'test_credentials begin stdout {self.key}', flush=True)
        print(f'test_credentials begin stderr {self.key}', file=sys.stderr, flush=True)

    def endGlobal(self) -> None:
        """Print the key once more as the IGlobal ends, then let it go."""
        print(f'test_credentials end stdout {getattr(self, "key", "")}', flush=True)
        self.key = ''
