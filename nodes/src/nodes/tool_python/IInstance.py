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
Python tool node instance.

Exposes a single ``execute`` tool that runs agent-supplied Python code in a
restricted in-process sandbox.
"""

from __future__ import annotations

from rocketlib import IInstanceBase, tool_function
from ai.common.sandbox import execute_sandboxed, _TIMEOUT, _DEFAULT_ALLOWED_MODULES, _WITHHELD

from .IGlobal import IGlobal, sandbox_limits


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['code'],
            'properties': {
                'code': {
                    'type': 'string',
                    'description': 'Python source code to execute. Use print() to produce output. Assign to a variable named "result" to return structured data. Only whitelisted modules can be imported — check the tool description for the list.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'stdout': {'type': 'string', 'description': 'Captured print() output from the script.'},
                'stderr': {'type': 'string', 'description': 'Error traceback if the script raised an exception.'},
                'exit_code': {
                    'type': 'integer',
                    'description': 'Exit code (0 = success, 1 = exception, -1 = timeout).',
                },
                'timed_out': {'type': 'boolean', 'description': 'True if the script was killed due to timeout.'},
                'result': {'description': 'Value of the "result" variable if set by the script.'},
            },
        },
        description=lambda self: (
            f'Execute Python code in a sandboxed environment and return stdout/stderr. '
            f'Use print() to produce visible output. Assign to a variable named "result" '
            f'to return structured data (dict, list, etc.). '
            f'Timeout: {sandbox_limits(self.settings)[1] or _TIMEOUT}s. '
            f'Allowed imports: {", ".join(sorted(_DEFAULT_ALLOWED_MODULES | (sandbox_limits(self.settings)[0] or set())))}. '
            f'All other imports will raise ImportError. '
            f'Not available even from the allowed modules: {", ".join(sorted(_WITHHELD))}. '
            f'Reading a name a default module does not offer, these included, raises an error; when the '
            f'sandbox has an alternative, the error also says what to use instead. '
            f'type() takes one argument in the sandbox; to define a class use a class statement, '
            f'collections.namedtuple or typing.NamedTuple. '
            f'For list, tuple, dict, set and frozenset, a type a library call hands out (such as '
            f"typing.get_origin(typing.List[int])) is Python's own class, not the sandbox's: test it with "
            f'issubclass(origin, list), which is true for a subclass too, not with == or is. '
            f'A value read from a module cannot be changed by assignment, del or an in-place operator. For a data '
            f'structure (a list, dict or set, nested ones included) copy it first with copy.deepcopy(x) (import copy) '
            f'and change the copy, which leaves the module value as it was. A module, or a class the script did not '
            f'define, stays refused, as copying keeps a class as it is; make a value of your own instead. '
            f'An in-place operator on anything but a list or dict (a set, Counter, bytearray) gives a new value, '
            f'so another name for the same object keeps the old one; deque += list and OrderedDict |= pairs raise '
            f'TypeError (use extend/update). '
            f'A class that creates classes (a metaclass) is not available. '
            f'The sandbox has no network, filesystem or subprocess access beyond what the allowed imports provide. '
            f'For web requests use the HTTP request tool (tool_http_request node) if it is connected. '
            f'For code that needs network access or extra packages use the Daytona tool (tool_daytona node) if it is connected.'
        ),
    )
    def execute(self, args):
        """Execute Python code in a sandboxed environment."""
        if not isinstance(args, dict):
            raise ValueError('Tool input must be a JSON object (dict)')
        code = args.get('code')
        if not code or not isinstance(code, str) or not code.strip():
            raise ValueError('"code" is required and must be a non-empty string')
        allowed_modules, timeout = sandbox_limits(self.settings)  # this call's sandbox
        return execute_sandboxed(code, allowed_modules=allowed_modules, timeout=timeout)
