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

#
# If you get stopped here with an error that engLib cannot be
# imported, most likely you are attempting to run this script
# under a standard distribution of python. Use rocketlib engine
# as this module as the built-in engLib module
#
import sys
import rocketlib

# The engine's metrics bind first, as ai.node binds them (R389): the engine
# starts no pipeline task until they are bound. Guarded: this debug entry
# also runs engine commands that need no ai at all, where ai (its web
# package's dependencies, psutil) may not be installed, or their install
# may fail (depends raises more than ImportError)
try:
    import ai.web.metrics  # noqa: F401
except Exception as e:
    print(f'dbgconn: ai.web.metrics is not importable ({e}); a pipeline task will refuse to start', file=sys.stderr)

# Call the engine to process any other commands
rocketlib.processArguments(sys.argv)
