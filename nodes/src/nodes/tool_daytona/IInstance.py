# =============================================================================
# RocketRide Engine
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
Daytona tool node instance.

Exposes ``run_code`` (execute code in the sandbox), ``run_command``
(execute a shell command), ``upload_file``, ``download_file`` and
``end_sandbox`` as agent tools. They operate on the caller's own sandbox: the
instance finds it again by the id kept in the caller's node state, or creates
it on the first call that needs one, and holds the handle for this request
only. The sandbox outlives the request; Daytona deletes it once it has been
idle for the auto-stop interval, or ``end_sandbox`` deletes it at once.
"""

from __future__ import annotations

import re
import threading

from rocketlib import IInstanceBase, tool_function, warning

from ai.common.utils import normalize_tool_input

from daytona import DaytonaError, DaytonaNotFoundError, Sandbox

from .IGlobal import IGlobal

_SESSION_NOTE = (
    'The sandbox is yours: its files and installed packages persist across your calls and your later '
    'requests, until it has been idle past the auto-stop interval, when Daytona deletes it and the next '
    'call starts a fresh empty one (re-upload/reinstall if that happens). end_sandbox deletes it at once.'
)


#: A user name and password written after a URL's scheme, up to its @: the API URL may carry one, and an SDK
#: error can quote that URL whole (a parse failure)
#: To the LAST @ before the path, as the clients read the host (rpartition('@'), as Mem0's and ArangoDB's
#: _without_login do): a password may hold a raw @, and cutting at the first one would show its tail
_URL_LOGIN = re.compile(r'(?<=://)[^\s/?#]*@')


def _said(error: BaseException) -> str:
    """An error's text as a result or a warning shows it: any login written into a URL in it left out."""
    return _URL_LOGIN.sub('', str(error))


def _truncate(text: str, cap: int) -> tuple[str, bool]:
    """Cap tool output so a chatty script cannot flood the agent context."""
    if text is None:
        return '', False
    text = str(text)
    if len(text) <= cap:
        return text, False
    return text[:cap], True


def _exec_result(response, cap: int) -> dict:
    """Shape a Daytona execution response into the tool output dict."""
    output, truncated = _truncate(getattr(response, 'result', ''), cap)
    exit_code = getattr(response, 'exit_code', None)
    try:
        exit_code = int(exit_code)
    except (TypeError, ValueError):
        exit_code = -1
    return {
        'exit_code': exit_code,
        'output': output,
        'truncated': truncated,
    }


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    # This request's handle on the caller's sandbox, and the lock that finds or
    # creates it once: agents issue parallel tool calls (deepagent's
    # asyncio.gather fan-out), and an unsynchronized check-then-act would
    # create two billed sandboxes and orphan one
    _sandbox: Sandbox | None = None
    _sandbox_lock: threading.Lock | None = None

    def beginInstance(self) -> None:
        """Start the request with no sandbox handle; the first call that needs one finds or creates it."""
        # Step 1: nothing is held until a tool call needs the sandbox
        self._sandbox = None
        self._sandbox_lock = threading.Lock()

    def endInstance(self) -> None:
        """Let go of this request's handle; the sandbox itself stays for the caller's next request."""
        # Step 1: only the local handle goes. The sandbox is the caller's and
        # outlives the request; Daytona deletes it after the auto-stop interval
        self._sandbox = None

    def _state_key(self) -> str:
        """The caller's node-state key that holds the id of this configuration's sandbox."""
        return f'tool_daytona.sandbox.{self.IGlobal.area}'

    def _ttl(self) -> int:
        """Seconds the saved id is kept: the sandbox's own idle lifetime, restarted by each call that completes on it."""
        return int(self.IGlobal.auto_stop_minutes) * 60

    def _get_sandbox(self) -> Sandbox:
        """This request's sandbox: the caller's saved one when it still runs, otherwise a new one."""
        with self._sandbox_lock:
            # Step 1: a request that already holds its sandbox keeps using it
            if self._sandbox is not None:
                return self._sandbox

            # Step 2: reconnect by the id the caller's state keeps; the id is
            # remembered even when its sandbox is gone, so the claim below
            # knows which saved id it may replace
            seen = self.state.get(self._state_key())
            sandbox = self.IGlobal.find_sandbox(seen) if seen else None

            # Step 3: none to reconnect to, so create one and save its id; a
            # reconnected one's saved id starts its expiry again
            if sandbox is None:
                sandbox = self._claim(self.IGlobal.create_sandbox(), seen)
            else:
                self._remember(sandbox)
            self._sandbox = sandbox
            return sandbox

    def _claim(self, created: Sandbox, seen: str | None) -> Sandbox:
        """Save ``created`` as the caller's sandbox, unless a concurrent request of the caller saved one first.

        The create runs outside the state lock (it can take longer than the
        lock's lease), so two first requests of one caller can each create a
        sandbox. The one whose id is saved first wins; the other request uses
        the winner and deletes its own, so the caller has one sandbox. A claim
        that fails before either (the lock, the read, the lookup of the
        winner or the save raised) deletes ``created`` unless its id was
        saved after all, then raises: no sandbox is left running unowned.
        """
        key = self._state_key()
        try:
            with self.state.lock(key):
                # Step 1: an id saved since this request looked, and not by it, is a concurrent request's
                saved = self.state.get(key)
                other = self.IGlobal.find_sandbox(saved) if saved and saved not in (seen, created.id) else None

                # Step 2: no live winner: this request's sandbox becomes the caller's
                if other is None:
                    self.state.put(key, created.id, ttl=self._ttl())
                    return created
        except Exception:
            # Step 3: the claim failed before ownership was settled: the sandbox goes unless its id was saved
            self._drop_unclaimed(created)
            raise

        # Step 4: the other request won: use its sandbox and delete this one, so it never bills idle
        try:
            created.delete()
        except DaytonaError as e:
            warning(f'tool_daytona: could not delete sandbox {created.id}, created alongside {other.id}: {_said(e)}')
        return other

    def _drop_unclaimed(self, created: Sandbox) -> None:
        """Delete a sandbox this request created and could not claim, unless its id was saved after all.

        A save that raised may still have stored the id (the write went
        through and its answer was lost), and then another request of the
        caller may already use the sandbox: it is kept. When the saved id
        cannot be read either, nothing can tell, so the sandbox is left to
        its auto-stop.
        """
        # Step 1: the id the caller's state names now; unreadable, the sandbox ends by its auto-stop
        try:
            saved = self.state.get(self._state_key())
        except Exception as e:
            warning(
                f'tool_daytona: sandbox {created.id} was created but could not be saved for the caller, and '
                f'whether it was cannot be read ({_said(e)}); it ends at its auto-stop'
            )
            return

        # Step 2: the save landed: the sandbox is the caller's, and stays
        if saved == created.id:
            return

        # Step 3: nothing names it: delete it now, so it never bills idle
        try:
            created.delete()
        except DaytonaError as e:
            warning(f'tool_daytona: could not delete sandbox {created.id}, which was never saved: {_said(e)}')

    def _remember(self, sandbox: Sandbox) -> None:
        """Restart the expiry of the saved id while it still names ``sandbox``: a use restarts its idle timer too.

        The check and the write are one read-modify-write under the key's
        lock, the one the claim and ``end_sandbox`` take, so a refresh that
        ran late cannot bring back an id ``end_sandbox`` removed, or replace
        the id of a sandbox another request saved since. A saved id that is
        gone (ended, or expired) is not written back: the next request
        creates a sandbox instead of reconnecting.
        """
        # Step 1: the conditional rewrite; a refusal costs only the expiry, so
        # it is logged and the tool call's result stands
        key = self._state_key()
        try:
            with self.state.lock(key):
                if self.state.get(key) == sandbox.id:
                    self.state.put(key, sandbox.id, ttl=self._ttl())
        except Exception as e:
            warning(f'tool_daytona: could not keep the sandbox id in node state: {_said(e)}')

    def _drop(self, sandbox: Sandbox) -> None:
        """Forget a handle the server reports gone, so the next lookup creates a fresh sandbox."""
        # Step 1: only the handle this request holds; another thread may have replaced it already
        with self._sandbox_lock:
            if self._sandbox is sandbox:
                self._sandbox = None

    def _with_sandbox(self, call):
        """Run ``call(sandbox)``, recreating the sandbox once if it expired.

        The sandbox is ephemeral: after the inactivity auto-stop it is deleted
        server-side and every SDK call on the stale handle raises
        DaytonaNotFoundError. Drop the handle and retry once on a fresh
        sandbox so one idle gap doesn't brick the tool for the request.
        """
        # Step 1: the call on this request's sandbox, once more on a fresh one if it was deleted
        sandbox = self._get_sandbox()
        try:
            result = call(sandbox)
        except DaytonaNotFoundError:
            self._drop(sandbox)
            sandbox = self._get_sandbox()
            result = call(sandbox)

        # Step 2: the sandbox was just used, so its idle timer restarted: so does the saved id's expiry
        self._remember(sandbox)
        return result

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['code'],
            'properties': {
                'code': {
                    'type': 'string',
                    'description': 'Source code to execute in the sandbox. Use print() to produce output.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'exit_code': {'type': 'integer', 'description': 'Process exit code (0 = success).'},
                'output': {'type': 'string', 'description': 'Captured stdout/stderr of the execution.'},
                'truncated': {'type': 'boolean', 'description': 'True if output was cut at the configured cap.'},
                'error': {'type': 'string', 'description': 'Error message if the sandbox call failed.'},
            },
        },
        description=lambda self: (
            f'Execute code in a remote Daytona sandbox (isolated from this machine) and return its output. '
            f'{_SESSION_NOTE} '
            f'Sandbox language: {self.IGlobal.language}. Execution timeout: {self.settings.exec_timeout_secs}s.'
        ),
    )
    def run_code(self, args):
        """Execute code in the caller's Daytona sandbox."""
        # Step 1: the code, refused before any sandbox exists when it is empty
        args = normalize_tool_input(args, tool_name='daytona')
        code = args.get('code')
        if not code or not isinstance(code, str) or not code.strip():
            raise ValueError('"code" is required and must be a non-empty string')

        # Step 2: run it as the configured language's command, as the SDK's
        # code_run does; a sandbox found again by id carries the Python
        # builder whatever its language, so the command is built here
        command = self.IGlobal.toolbox.get_run_command(code)
        try:
            response = self._with_sandbox(
                lambda sandbox: sandbox.process.exec(command, timeout=self.settings.exec_timeout_secs)
            )
        except DaytonaError as e:
            return {'error': _said(e), 'exit_code': -1, 'output': '', 'truncated': False}
        return _exec_result(response, self.settings.max_output_chars)

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['command'],
            'properties': {
                'command': {
                    'type': 'string',
                    'description': 'Shell command to execute in the sandbox, e.g. "pip install requests && python app.py".',
                },
                'cwd': {
                    'type': 'string',
                    'description': 'Working directory inside the sandbox (optional).',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'exit_code': {'type': 'integer', 'description': 'Command exit code (0 = success).'},
                'output': {'type': 'string', 'description': 'Captured stdout/stderr of the command.'},
                'truncated': {'type': 'boolean', 'description': 'True if output was cut at the configured cap.'},
                'error': {'type': 'string', 'description': 'Error message if the sandbox call failed.'},
            },
        },
        description=lambda self: (
            f'Run a shell command in the remote Daytona sandbox — install dependencies, build, then run. '
            f'{_SESSION_NOTE} Execution timeout: {self.settings.exec_timeout_secs}s.'
        ),
    )
    def run_command(self, args):
        """Run a shell command in the caller's Daytona sandbox."""
        # Step 1: the command and an optional working directory, refused before any sandbox exists when malformed
        args = normalize_tool_input(args, tool_name='daytona')
        command = args.get('command')
        if not command or not isinstance(command, str) or not command.strip():
            raise ValueError('"command" is required and must be a non-empty string')
        cwd = args.get('cwd')
        if cwd is not None and not isinstance(cwd, str):
            raise ValueError('"cwd" must be a string when provided')

        # Step 2: run it under the call's timeout, in the directory when one is given
        exec_kwargs = {'timeout': self.settings.exec_timeout_secs}
        if cwd and cwd.strip():
            exec_kwargs['cwd'] = cwd.strip()
        try:
            response = self._with_sandbox(lambda sandbox: sandbox.process.exec(command, **exec_kwargs))
        except DaytonaError as e:
            return {'error': _said(e), 'exit_code': -1, 'output': '', 'truncated': False}
        return _exec_result(response, self.settings.max_output_chars)

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path', 'content'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Destination path inside the sandbox, e.g. "app/main.py".',
                },
                'content': {
                    'type': 'string',
                    'description': 'Text content to write to the file (UTF-8).',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'path': {'type': 'string', 'description': 'Path the file was written to.'},
                'error': {'type': 'string', 'description': 'Error message if the upload failed.'},
            },
        },
        description='Write a text file into the Daytona sandbox (creates or overwrites).',
    )
    def upload_file(self, args):
        """Upload a text file into the caller's sandbox."""
        # Step 1: the path and the text, refused before any sandbox exists when malformed
        args = normalize_tool_input(args, tool_name='daytona')
        path = args.get('path')
        if not path or not isinstance(path, str) or not path.strip():
            raise ValueError('"path" is required and must be a non-empty string')
        content = args.get('content')
        if content is None or not isinstance(content, str):
            raise ValueError('"content" is required and must be a string')

        # Step 2: write it as UTF-8, creating or overwriting the file
        path = path.strip()
        try:
            self._with_sandbox(lambda sandbox: sandbox.fs.upload_file(content.encode('utf-8'), path))
        except DaytonaError as e:
            return {'error': _said(e), 'success': False, 'path': path}
        return {'success': True, 'path': path}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['path'],
            'properties': {
                'path': {
                    'type': 'string',
                    'description': 'Path of the file to read from the sandbox.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'content': {'type': 'string', 'description': 'File content decoded as UTF-8.'},
                'truncated': {'type': 'boolean', 'description': 'True if content was cut at the configured cap.'},
                'error': {'type': 'string', 'description': 'Error message if the download failed.'},
            },
        },
        description='Read a text file from the Daytona sandbox.',
    )
    def download_file(self, args):
        """Download a text file from the caller's sandbox."""
        # Step 1: the path, refused before any sandbox exists when it is empty
        args = normalize_tool_input(args, tool_name='daytona')
        path = args.get('path')
        if not path or not isinstance(path, str) or not path.strip():
            raise ValueError('"path" is required and must be a non-empty string')

        # Step 2: read it, and restart the saved id's expiry as the sandbox's
        # idle timer restarts. No expired-sandbox retry here: a 404 on download
        # is ambiguous between "file missing" and "sandbox gone", and recreating
        # an empty sandbox cannot produce the file either way. run/upload calls
        # recover the session; this one just reports the miss.
        try:
            sandbox = self._get_sandbox()
            raw = sandbox.fs.download_file(path.strip())
        except DaytonaNotFoundError:
            return {
                'error': f'file not found (or the sandbox expired): {path.strip()}',
                'content': '',
                'truncated': False,
            }
        except DaytonaError as e:
            return {'error': _said(e), 'content': '', 'truncated': False}
        self._remember(sandbox)

        # Step 3: decode it as text, cut at the call's output cap
        if raw is None:
            return {'error': f'file not found: {path.strip()}', 'content': '', 'truncated': False}
        text = raw.decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
        content, truncated = _truncate(text, self.settings.max_output_chars)
        return {'content': content, 'truncated': truncated}

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'ended': {'type': 'boolean', 'description': 'True if a sandbox was deleted.'},
                'sandbox_id': {'type': 'string', 'description': 'The sandbox that was deleted.'},
                'error': {'type': 'string', 'description': 'Error message if the delete failed.'},
            },
        },
        description=(
            'Delete your Daytona sandbox now, with its files and installed packages, instead of waiting for the '
            'auto-stop interval to end it. Once it is deleted, the next call that needs a sandbox starts a fresh, '
            'empty one; a delete that fails keeps the sandbox, its files included, and calling end_sandbox again '
            'retries it.'
        ),
    )
    def end_sandbox(self, args):
        """Delete the caller's sandbox now and forget its id; a delete that fails keeps both, so a retry can end it.

        The sandbox ended is the one the caller's saved id names. A handle this
        request holds on another one is stale: its sandbox expired and another
        request of the caller saved a replacement, which is the one to end.
        """
        # Step 1: this request lets go of its handle first, so no later call of it reaches a sandbox being deleted
        with self._sandbox_lock:
            held, self._sandbox = self._sandbox, None

        # Step 2: the sandbox the caller's saved id names, looked up when this request holds no
        # handle on it. A saved id with no running sandbox behind it names nothing to end: it is
        # forgotten, and the held handle, if any, is what is left to end
        key = self._state_key()
        sandbox = held
        with self.state.lock(key):
            saved = self.state.get(key)
            if saved and (held is None or held.id != saved):
                found = self.IGlobal.find_sandbox(saved)
                if found is None:
                    self.state.delete(key)
                sandbox = found or held
        if sandbox is None:
            return {'ended': False}

        # Step 3: delete it; one Daytona already deleted counts as ended. A delete that
        # fails keeps the handle and the saved id, so the caller can call end_sandbox again
        try:
            sandbox.delete()
        except DaytonaNotFoundError:
            pass
        except DaytonaError as e:
            with self._sandbox_lock:
                if self._sandbox is None:
                    self._sandbox = sandbox
            return {'ended': False, 'sandbox_id': sandbox.id, 'error': _said(e)}

        # Step 3b: a call of this request that ran during the delete may have reconnected to it by
        # the saved id, which still named it then: that handle names a deleted sandbox, so it goes,
        # and the next call creates one. Matched by id, since a lookup returns a handle of its own
        with self._sandbox_lock:
            if self._sandbox is not None and self._sandbox.id == sandbox.id:
                self._sandbox = None

        # Step 4: the sandbox is gone: forget its id, unless a sandbox another request saved since
        # replaced it. An id left behind costs nothing: the next request finds it gone and creates one
        try:
            with self.state.lock(key):
                if self.state.get(key) == sandbox.id:
                    self.state.delete(key)
        except Exception as e:
            warning(
                f'tool_daytona: sandbox {sandbox.id} was deleted, but its id could not be removed from node state: {_said(e)}'
            )
        return {'ended': True, 'sandbox_id': sandbox.id}
