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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
CLI output channel with uniform ``--json`` semantics.

Every CLI command routes its user-facing output through one Output
instance so the three output modes behave identically everywhere:

    - human (default): line-oriented, append-only text on stdout.
    - ``--json``: stdout carries EXACTLY one JSON value (the command
      result or an error envelope); human progress lines are suppressed
      so stdout stays machine-parseable.
    - ``--json=<file>``: the JSON value is written to the file and the
      human lines keep flowing on stdout. A bare ``--json`` never takes the
      next argument as the file (``--json -`` is stdout), and the file is
      never one of the local files the command reads (``input_clash``): the
      command is refused instead.

Errors print as one ``Error: <message> — <hint>`` sentence on stderr in
every mode (stderr is never JSON), and in JSON modes the payload is an
``{"error": {"message": ..., "hint": ...}}`` envelope so scripted
callers never have to parse prose.

This module is the exact behavioral twin of the TypeScript CLI's
``src/cli/output.ts`` — changes here must be mirrored there.
"""

import json
import os
import sys
from typing import Any, Iterable, Optional


class Output:
    """
    Uniform output channel for one CLI command invocation.

    Modes (from the parsed ``--json`` argument value):
        - ``None``  -> human mode
        - ``'-'``   -> JSON on stdout (bare ``--json``)
        - ``<path>`` -> JSON written to the file
    """

    def __init__(self, json_arg: Optional[str], inputs: Iterable[str] = ()):
        """
        Create the channel from the command's ``--json`` option value.

        Args:
            json_arg: ``None`` (human mode), ``'-'`` (bare ``--json``,
                JSON on stdout), or a file path (``--json=<file>``).
            inputs: The local files the command reads: the JSON file is
                never written over one of them (``input_clash``).
        """
        # Resolve the three-way mode from the argparse value
        if json_arg is None:
            self._mode = 'human'
            self._file_path = ''
        elif json_arg == '-':
            self._mode = 'stdout'
            self._file_path = ''
        else:
            self._mode = 'file'
            self._file_path = json_arg

        # The command's JSON result; set once by result()/fail()
        self._payload: Any = None
        self._has_payload = False

        # The input the JSON file would overwrite, if any: the command is refused and nothing is written
        self.input_clash = _input_clash(self._file_path, inputs) if self._mode == 'file' else ''

    @property
    def json_requested(self) -> bool:
        """Whether JSON output was requested in any form."""
        return self._mode != 'human'

    @property
    def interactive(self) -> bool:
        """Whether interactive prompts are allowed (never under bare --json)."""
        return self._mode != 'stdout' and sys.stdin.isatty()

    def line(self, text: str) -> None:
        """
        Emit one human progress/result line.

        Suppressed in bare ``--json`` mode so stdout carries nothing but
        the final JSON value.

        Args:
            text: The line to print.
        """
        if self._mode != 'stdout':
            # Flushed, so a caller reading a pipe sees each line as it happens (a long wait, a timeout)
            try:
                print(text, flush=True)
            except BrokenPipeError:
                # The reader went away (`| head -1`): the command still finishes, its later lines go nowhere
                os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())

    def warn(self, text: str) -> None:
        """
        Emit a non-fatal warning on stderr — visible in every mode, and never
        mixed into the JSON value on stdout.

        Args:
            text: The warning, as a plain sentence.
        """
        print(f'Warning: {text}', file=sys.stderr)

    def result(self, value: Any) -> None:
        """
        Record the command's JSON result payload.

        Args:
            value: JSON-serializable result of the command.
        """
        self._payload = value
        self._has_payload = True

    def fail(self, message: str, hint: str = '') -> int:
        """
        Report a command failure: one sentence + next step on stderr, and
        an error envelope as the JSON payload.

        Args:
            message: What went wrong, as a plain sentence.
            hint: The next step the user should take (may be empty).

        Returns:
            1, so callers can ``return out.fail(...)``.
        """
        # Human-readable failure always lands on stderr, never in the JSON
        print(f'Error: {message} — {hint}' if hint else f'Error: {message}', file=sys.stderr)
        error: dict = {'message': message}
        if hint:
            error['hint'] = hint
        self._payload = {'error': error}
        self._has_payload = True
        return 1

    def finish(self) -> None:
        """
        Flush the JSON payload to its destination.

        Called exactly once, after the command finishes (success or
        failure). A no-op in human mode or when no payload was recorded.
        """
        # The JSON file names one of the command's inputs: the refusal is on stderr, and the input stays as it is
        if self._mode == 'human' or not self._has_payload or self.input_clash:
            return
        text = json.dumps(self._payload, indent=2, default=str)
        if self._mode == 'stdout':
            print(text)
            return
        # finish() runs from a finally block: a raise here would discard the
        # command's exit code, so a write failure is reported, not raised
        try:
            parent = os.path.dirname(os.path.abspath(self._file_path))
            os.makedirs(parent, exist_ok=True)
            with open(self._file_path, 'w', encoding='utf-8') as f:
                f.write(text + '\n')
        except OSError as err:
            print(f'Error: cannot write JSON output to {self._file_path} — {err}', file=sys.stderr)


def _input_clash(json_file: str, inputs: Iterable[str]) -> str:
    """
    Find the local input that names the same file as the JSON file.

    The JSON result replaces its file whole, so a JSON file that is one of
    the command's inputs (``--json=a.pipe a.pipe``) would destroy that input.
    Only the local files the command declares it reads are compared; a
    remote path (a store path) is not a local file, whatever local file
    happens to share its name. Two names are the same file when both exist
    and the system says so (``os.path.samefile``, which sees through case
    and links).

    Args:
        json_file: The file ``--json=FILE`` named.
        inputs: The local files the command reads, as typed.

    Returns:
        The input as typed that names the JSON file, or '' when none does.
    """
    # Nothing on disk to overwrite yet, so no input can be lost
    if not os.path.isfile(json_file):
        return ''
    for path in inputs:
        try:
            if path and os.path.isfile(path) and os.path.samefile(path, json_file):
                return path
        except OSError:
            # A name the system cannot compare is not the JSON file
            continue
    return ''
