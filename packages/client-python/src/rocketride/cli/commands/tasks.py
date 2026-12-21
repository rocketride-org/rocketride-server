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
Task lifecycle commands: start, stop, upload, list.

All output is plain, line-oriented, append-only text (or ``--json``) —
continuous monitoring belongs to the platform's monitor apps, not the
CLI. Kept in exact parity with the TypeScript CLI's
``src/cli/commands/tasks.ts``.
"""

import os
import time
import uuid
from typing import Any, Dict, Optional

from ..utils.common import connect_client, run_cli_command
from ..utils.config import load_pipeline_config
from ..utils.file_utils import FoundFiles, find_files, validate_files
from ..utils.formatters import format_size
from ..utils.output import Output


async def run_start(args) -> int:
    """
    Start a new pipeline and print its task token.

    Args:
        args: Parsed argparse namespace (pipeline, token, threads, args).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        # step: validate and load the pipeline configuration
        if not args.pipeline:
            return out.fail(
                'Pipeline file is required for the start command', 'pass --pipeline or set ROCKETRIDE_PIPELINE in .env'
            )
        pipeline_data = load_pipeline_config(args.pipeline)
        out.line(f'Starting pipeline from {args.pipeline}...')

        # step: connect and start
        client = await connect_client(args.uri, args.apikey)
        result = await client.use(
            pipeline=pipeline_data,
            threads=args.threads,
            token=args.token,
            args=args.pipeline_args or [],
        )
        token = result.get('token', '')
        out.line('Pipeline started.')
        out.line(f'Token: {token}')
        out.line(f'Stop it with: rocketride stop --token {token}')
        out.result({'token': token})
        return 0

    # The pipeline file is the local input a --json=FILE must not name
    return await run_cli_command(args, action, inputs=[args.pipeline])


async def run_stop(args) -> int:
    """
    Terminate a running task.

    Args:
        args: Parsed argparse namespace (token).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        if not args.token:
            return out.fail('Token is required for the stop command', 'pass --token or set ROCKETRIDE_TOKEN in .env')
        client = await connect_client(args.uri, args.apikey)
        await client.terminate(args.token)
        out.line(f'Task {args.token} terminated.')
        out.result({'token': args.token, 'terminated': True})
        return 0

    return await run_cli_command(args, action)


async def run_list(args) -> int:
    """
    List the caller's active tasks.

    Args:
        args: Parsed argparse namespace.

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        client = await connect_client(args.uri, args.apikey)
        tasks = await client.get_tasks()
        if not tasks:
            out.line('No active tasks found')
        else:
            out.line(f'Found {len(tasks)} active task(s):')
            out.line('')
            for i, task in enumerate(tasks, 1):
                out.line(f'Task {i}:')
                for label in ('Name', 'Token', 'Source', 'Status'):
                    value = task.get(label.lower())
                    out.line(f'  {label}: {"N/A" if value is None else value}')
                description = task.get('description', '')
                if description and description != 'N/A':
                    out.line(f'  Description: {description}')
                out.line('')
        out.result({'tasks': tasks})
        return 0

    return await run_cli_command(args, action)


async def run_upload(args) -> int:
    """
    Upload files to a pipeline with plain per-file progress lines.

    Args:
        args: Parsed argparse namespace (files, pipeline, token, threads,
            max_concurrent). ``threads`` sizes the pipeline this command may
            start; ``max_concurrent`` caps how many files upload at once.

    Returns:
        Exit code.
    """
    # step: expand the file arguments (files, folders, patterns) once, before the output channel
    # exists: the files found are the inputs a --json=FILE must not name, and the same list is
    # what the body uploads. An error is kept for the body, which reports it as any other failure.
    found = FoundFiles()
    find_error: Optional[Exception] = None
    try:
        found = find_files(args.files or [])
    except Exception as error:  # noqa: BLE001
        find_error = error

    # Resolve --pipeline vs --token: an explicit CLI flag overrides the other
    # option's environment default; passing both on the CLI is refused.
    pipeline_from_cli = args.pipeline is not None
    token_from_cli = args.token is not None
    if pipeline_from_cli and token_from_cli:
        pipeline: Optional[str] = args.pipeline
        token: Optional[str] = args.token
    elif pipeline_from_cli:
        pipeline = args.pipeline
        token = None
    elif token_from_cli:
        pipeline = None
        token = args.token
    else:
        pipeline = os.getenv('ROCKETRIDE_PIPELINE')
        token = os.getenv('ROCKETRIDE_TOKEN')

    async def action(out: Output) -> int:
        if pipeline_from_cli and token_from_cli:
            return out.fail(
                'Cannot specify both --pipeline and --token for the upload command',
                'pass --pipeline to start a fresh run, or --token to upload to an existing task',
            )
        if not pipeline and not token:
            return out.fail(
                'Either --pipeline or --token must be specified for the upload command',
                'pass one of them or set ROCKETRIDE_PIPELINE/ROCKETRIDE_TOKEN in .env',
            )

        # step: an argument that names no file stops the command before anything is sent
        if find_error is not None:
            raise find_error
        if found.unmatched:
            return out.fail(f'No files found matching {", ".join(found.unmatched)}', 'nothing was uploaded')
        # step: say how many hidden entries and unreadable folders the folder walks left out, in one
        # line, so none goes missing unsaid
        notes = []
        if found.hidden_skipped:
            notes.append(
                f"left out {found.hidden_skipped} hidden file(s) or folder(s) (names starting with '.') "
                'under the folders named; name a hidden file to upload it'
            )
        if found.unreadable_folders:
            notes.append(f'{found.unreadable_folders} folder(s) could not be read and were left out')
        if notes:
            out.warn('; '.join(notes))

        # step: validate the files found
        all_files = found.files
        if not all_files:
            return out.fail('No files found matching the specified patterns')
        valid_files, invalid_files = validate_files(all_files)
        for error in invalid_files:
            out.line(f'skipped  {error}')
        if not valid_files:
            return out.fail('No valid files found')
        out.line(f'Uploading {len(valid_files)} file(s)...')

        # step: per-file progress lines from upload events (append-only)
        async def on_event(message: Dict[str, Any]) -> None:
            if message.get('event', '') != 'apaevt_status_upload':
                return
            body = message.get('body', {}) or {}
            action_name = str(body.get('action', ''))
            name = os.path.basename(str(body.get('filepath', 'unknown')))
            if action_name == 'complete':
                out.line(f'uploaded {name} ({format_size(int(body.get("file_size", 0) or 0))})')
            elif action_name == 'error':
                out.line(f'failed   {name}: {body.get("error", "Unknown error")}')

        client = await connect_client(args.uri, args.apikey, on_event=on_event)

        # step: resolve the task token (start a pipeline when asked to)
        task_token = token
        manage_pipeline = bool(pipeline) and not token
        created_control = False
        minted_upload_token = False
        if manage_pipeline:
            pipeline_config = load_pipeline_config(pipeline)
            # Keep the pipeline's own project_id so chosen Agent Connections (dev:<project_id>)
            # resolve; only mint an upload-<uuid> id when a dict pipeline omits project_id.
            use_kwargs: Dict[str, Any] = {
                'pipeline': pipeline_config,
                'threads': args.threads,
                'args': args.pipeline_args or [],
            }
            if isinstance(pipeline_config, dict):
                inner = (
                    pipeline_config['pipeline']
                    if isinstance(pipeline_config.get('pipeline'), dict)
                    else pipeline_config
                )
                if not inner.get('project_id'):
                    use_kwargs['token'] = f'upload-{uuid.uuid4().hex}'
                    minted_upload_token = True
            use_result = await client.use(**use_kwargs)
            task_token = use_result.get('token', '')
            created_control = use_result.get('converged') != 'none'
            # The private address, so a caller can follow or stop this run
            out.line(f'Token: {task_token}')

        # step: send the files and collect per-file results — cleanup sits in a
        # finally so a raised send still releases the pipeline. A private
        # upload-<uuid> control terminates directly; a project_id control
        # releases its attachment so overlapping uploads cannot terminate each
        # other's unfinished transfers.
        start_time = time.time()
        try:
            results = await client.send_files(valid_files, task_token, max_concurrent=args.max_concurrent)
        finally:
            if manage_pipeline and task_token:
                try:
                    if minted_upload_token and created_control:
                        await client.terminate(task_token)
                    elif not minted_upload_token:
                        response = await client.request(
                            client.build_request(
                                'rrext_release_task',
                                token=task_token,
                                arguments={'created': created_control},
                            )
                        )
                        if isinstance(response, dict) and response.get('success') is False:
                            out.line(
                                f'warning: failed to release upload pipeline: {response.get("message") or "server refused rrext_release_task"}'
                            )
                except Exception as error:  # noqa: BLE001
                    out.line(f'warning: failed to terminate upload pipeline: {error}')
        elapsed_seconds = time.time() - start_time

        # step: summarize
        succeeded = [r for r in results if r.get('action') == 'complete']
        failed = [r for r in results if r.get('action') != 'complete']
        total_bytes = sum(int(r.get('file_size', 0) or 0) for r in succeeded)
        out.line('')
        out.line(
            f'Uploaded {len(succeeded)} of {len(results)} file(s), {format_size(total_bytes)} in {elapsed_seconds:.1f}s.'
        )
        if failed:
            out.line(f'Failed: {len(failed)} file(s).')
        payload: Dict[str, Any] = {
            'uploaded': len(succeeded),
            'failed': len(failed),
            'totalBytes': total_bytes,
            'elapsedSeconds': elapsed_seconds,
            'files': [
                {
                    'filepath': r.get('filepath'),
                    'action': r.get('action'),
                    'size': r.get('file_size'),
                    **({'error': r.get('error')} if r.get('error') else {}),
                }
                for r in results
            ],
        }
        if invalid_files:
            payload['skipped'] = invalid_files
        out.result(payload)
        return 1 if failed else 0

    # The pipeline file and the files to upload are the local inputs a --json=FILE must not name: the
    # arguments as typed first (so a refusal names a file as it was typed), then every file a folder
    # or pattern came to
    protected_pipeline = pipeline if (pipeline and (pipeline_from_cli or not token)) else None
    return await run_cli_command(args, action, inputs=[protected_pipeline, *(args.files or []), *found.files])
