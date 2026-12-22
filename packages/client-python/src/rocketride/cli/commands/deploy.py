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
Deploy lifecycle commands: ``deploy add/list/get/versions/history/
failures/publish/run/artifact/enable/disable/remove/log`` plus the ``deploy
schedule`` subgroup.

CLI verbs follow the platform vocabulary — deploy = version to server,
publish = bind to a rung — regardless of SDK method names. Every verb
here targets the DEPLOYMENT connection (ROCKETRIDE_DEPLOY_* pair) and
hard-stops when it is absent: the development connection is never a
deploy fallback. Kept in exact parity with the TypeScript CLI's
``src/cli/commands/deploy.ts``.
"""

import json
import os
import sys
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from ..utils.common import connect_client, prompt_line, run_cli_command
from ..utils.env import NO_DEPLOY_APIKEY_MESSAGE, NO_DEPLOY_TARGET_MESSAGE
from ..utils.formatters import format_when
from ..utils.output import Output

#: Rows asked for per page: the most the server's list API serves in one page
_LIST_PAGE_SIZE = 100


async def _read_all_rows(
    fetch_page: Callable[[int, int], Awaitable[Dict[str, Any]]],
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Read every page of a standard list envelope (``{rows, total, page, pageSize}``).

    The server serves a list a page at a time (50 rows unless asked, at most
    100), so one call returns only the first rows of a long listing such as a
    project's audit trail. Pages are read in order until the rows reach the
    total, or a page comes back short of its page size (the end of the list).

    Args:
        fetch_page: Reads one page, given its 1-based number and the page size.

    Returns:
        Every row in the server's order, and the total the last page reported.
    """
    rows: List[Dict[str, Any]] = []
    page = 1
    while True:
        envelope = await fetch_page(page, _LIST_PAGE_SIZE)
        page_rows = envelope.get('rows') or []
        rows.extend(page_rows)
        total = envelope.get('total')
        total = total if isinstance(total, int) else len(rows)
        # The server clamps the page size; a page shorter than the size it served is the last one
        served_size = envelope.get('pageSize') or _LIST_PAGE_SIZE
        if len(rows) >= total or len(page_rows) < served_size:
            return rows, total
        page += 1


def _print_deployment(out: Output, deployment: Dict[str, Any]) -> None:
    """
    Print one deployment row as a compact human line block.

    Args:
        out: The output channel.
        deployment: The row to print.
    """
    line = f'{deployment.get("projectId", "?")}  v{deployment.get("version", "?")}  {deployment.get("state", "?")}  {deployment.get("pipelineName", "")}'
    out.line(line.rstrip())
    if deployment.get('teamId'):
        out.line(f'  Team: {deployment["teamId"]}')
    if deployment.get('deployedAt'):
        out.line(f'  Deployed: {format_when(deployment["deployedAt"])}')


def _where_it_serves(deployment: Dict[str, Any]) -> str:
    """
    Say what one-step ``deploy add --deploy-to`` left the target serving, as the server answered.

    Args:
        deployment: The row the reply carries.

    Returns:
        One line. A publication switched off earlier stays off when it is
        pointed at a new version; a reply with no state says neither.
    """
    where = deployment.get('handle') or deployment.get('teamId') or '?'
    version = f'v{deployment.get("version", "?")}'
    state = deployment.get('state')
    if state == 'enabled':
        return f'Published to {where}: {version} is live there.'
    if not state:
        return f'{where} now points to {version}.'
    return f'{where} now points to {version}, but it is {state}, so nothing serves it.'


def _print_history_entry(out: Output, entry: Dict[str, Any]) -> None:
    """
    Print one history row; rows are self-describing by contract.

    Args:
        out: The output channel.
        entry: The audit-trail row.
    """
    actor = entry.get('actor') or {}
    who = actor.get('name') or actor.get('email') or ''
    version = f' v{entry["version"]}' if entry.get('version') is not None else ''
    team = f' team {entry["teamId"]}' if entry.get('teamId') else ''
    by = f'  by {who}' if who else ''
    out.line(f'{format_when(entry.get("at"))}  {entry.get("action", "?")}{version}{team}{by}')
    data = entry.get('data') or {}
    if data.get('comment'):
        out.line(f'  {data["comment"]}')
    if data.get('message'):
        out.line(f'  {data["message"]}')


def _print_failure(out: Output, entry: Dict[str, Any]) -> None:
    """
    Print one failure row: when, version, kind and sentence, then the real text or who started the engine.

    Args:
        out: The output channel.
        entry: The failure row (a history row with its ``data`` record).
    """
    data = entry.get('data') or {}
    version = f'  v{entry["version"]}' if entry.get('version') is not None else ''
    more = f'  (and {data["repeated"]} more)' if data.get('repeated') else ''
    out.line(f'{format_when(entry.get("at"))}{version}  {data.get("kind") or "?"}  {data.get("sentence") or ""}{more}')
    if data.get('text'):
        out.line(f'  {data["text"]}')
    elif data.get('startedBy'):
        out.line(f'  Started by {data["startedBy"]}')


def _pipe_bundle_inputs(pipe_path: str) -> List[str]:
    """
    Name every local file ``deploy add <pipe>`` reads: the pipe and its bundle.

    Deploying a pipe packs more than the ``.pipe``: the readme and icon its
    ``store`` block declares and every file the README references. The list
    is the packer's own (``pack_pipe``, which ``client.deploy.add_pipe``
    runs), so it is never a second copy of the bundle rule. Nothing is sent:
    packing reads local files only.

    A pipe that cannot be packed (its README references a missing file) has
    no list, yet the packer may have read some of its files before it
    stopped, and the command's error result must not replace one of them.
    Every file the packer reads resolves inside the pipe's own directory (its
    contained read refuses anything else), so the inputs are then the pipe
    and every file under that directory (``_files_under``).

    Args:
        pipe_path: The ``.pipe`` file as the command line named it.

    Returns:
        The pipe as typed, then each packed file under the pipe's directory;
        for a pipe that cannot be packed, the pipe and the files under its
        directory (the deploy then fails with the packer's own message,
        which names the reason).
    """
    from ..._pipe_bundle import pack_pipe

    pipe_dir = os.path.dirname(pipe_path) or '.'
    try:
        packed = pack_pipe(pipe_path)
    except Exception:  # noqa: BLE001
        # Not valid, or a bundle file is missing: the command body reports it. A path that is no
        # file was never read, so it has no bundle to protect.
        return [pipe_path, *((_files_under(pipe_dir) or []) if os.path.isfile(pipe_path) else [])]
    # The packer lists its files relative to the pipe's directory, with forward slashes
    return [pipe_path, *(os.path.join(pipe_dir, *rel.split('/')) for rel in packed.files)]


#: The most files ``_files_under`` lists: past it the walk gives up, so a pipe in a huge tree costs no long wait
_BUNDLE_WALK_LIMIT = 5000

#: Folders ``_files_under`` never enters: large, and no place a README's files live
_BUNDLE_WALK_SKIPPED = ('.git', 'node_modules')


def _files_under(folder: str) -> Optional[List[str]]:
    """
    List the regular files under a folder, for the inputs of a pipe that cannot be packed.

    Links are not followed (a linked file's target inside the tree is listed
    as itself), ``.git`` and ``node_modules`` folders are not entered, and an
    entry or folder that cannot be read is left out.

    Args:
        folder: The folder to walk.

    Returns:
        The files, or None when there are more than ``_BUNDLE_WALK_LIMIT``:
        the caller then names the pipe alone.
    """
    files: List[str] = []
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as listing:
                entries = list(listing)
        except OSError:
            # A folder that cannot be listed is left out
            continue
        for entry in entries:
            try:
                is_folder = entry.is_dir(follow_symlinks=False)
                is_file = not is_folder and entry.is_file(follow_symlinks=False)
            except OSError:
                # An entry the system cannot say anything about is left out
                continue
            if is_folder:
                if entry.name not in _BUNDLE_WALK_SKIPPED:
                    pending.append(entry.path)
            elif is_file:
                files.append(entry.path)
                if len(files) > _BUNDLE_WALK_LIMIT:
                    return None
    return files


async def _connect_deploy(args, out: Output):
    """
    Connect to the deployment target, enforcing the hard stop.

    Args:
        args: Parsed argparse namespace.
        out: The command's output channel.

    Returns:
        The connected client, or None after reporting the stop.
    """
    if not args.uri:
        out.fail(NO_DEPLOY_TARGET_MESSAGE)
        return None
    if not (args.apikey or '').strip():
        out.fail(NO_DEPLOY_APIKEY_MESSAGE)
        return None
    return await connect_client(args.uri, args.apikey)


async def run_deploy(args) -> int:
    """
    Execute one ``deploy`` subcommand.

    Args:
        args: Parsed argparse namespace (deploy_subcommand + verb args).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        subcommand = args.deploy_subcommand

        # deploy add: push a pipe/node artifact as the next registry version
        if subcommand == 'add':
            if args.kind not in ('pipe', 'node'):
                return out.fail(
                    f"Unknown artifact kind '{args.kind}'",
                    "use 'pipe' or 'node' (apps deploy via 'rocketride app deploy')",
                )
            if not os.path.exists(args.file):
                return out.fail(f'Artifact path not found: {args.file}')
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            if args.kind == 'pipe':
                # A pipeline publishes PER PIPE (plan 9): the .pipe itself,
                # plus the readme, icon and README-referenced files its store
                # block names. The argument names the file, never a folder.
                if os.path.isdir(args.file):
                    return out.fail(
                        f'{args.file} is a folder',
                        'name the pipeline file: rocketride deploy add pipelines/<id>/<id>.pipe',
                    )
                result = await client.deploy.add_pipe(args.file, comment=args.comment, deploy_to=args.deploy_to)
            else:
                with open(args.file, 'rb') as f:
                    data = f.read()
                result = await client.deploy.add(
                    None, kind='node', data=data, comment=args.comment, deploy_to=args.deploy_to
                )
            artifact = result.get('artifact') or {}
            name = f' ({artifact["name"]})' if artifact.get('name') else ''
            out.line(f'Deployed {args.kind} version v{artifact.get("version", "?")}{name}')
            if artifact.get('projectId'):
                out.line(f'Project: {artifact["projectId"]}')
            payload = {key: artifact[key] for key in ('projectId', 'version', 'name') if key in artifact}
            deployment = result.get('deployment')
            if deployment:
                # --deploy-to pointed a rung at the version in the same call
                out.line(_where_it_serves(deployment))
                payload['deployment'] = deployment
            else:
                out.line('Deploying activates nothing - publish a rung to serve it.')
            out.result(payload)
            return 0

        if subcommand == 'list':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            # Every page: the server serves the listing a page at a time
            rows, total = await _read_all_rows(
                lambda page, page_size: client.deploy.list(team_id=args.team, page=page, page_size=page_size)
            )
            if not rows:
                out.line('No deployments found')
            else:
                out.line(f'Found {len(rows)} deployment(s) (of {total}):')
                out.line('')
                for row in rows:
                    _print_deployment(out, row)
                    out.line('')
            out.result({'deployments': rows, 'total': total})
            return 0

        if subcommand == 'get':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            deployment = await client.deploy.get(args.project, args.team or '')
            _print_deployment(out, deployment)
            for source_id, schedule in (deployment.get('schedules') or {}).items():
                state = 'paused' if schedule.get('paused') else ('active' if schedule.get('cron') else 'none')
                trace, debug = schedule.get('traceLevel'), 'on' if schedule.get('debugOut') else 'off'
                detail = f'trace {"full" if trace is None else trace}, debug output {debug}'
                cron = schedule.get('cron')
                out.line(f'  Schedule {source_id}: {"-" if cron is None else cron} ({state}); {detail}')
            out.result({'deployment': deployment})
            return 0

        if subcommand == 'versions':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            # Every page: the server serves the listing a page at a time
            rows, total = await _read_all_rows(
                lambda page, page_size: client.deploy.versions(args.project, page=page, page_size=page_size)
            )
            if not rows:
                out.line('No versions found')
            else:
                out.line(f'Found {len(rows)} version(s) (of {total}):')
                for row in rows:
                    published_by = row.get('publishedBy') or {}
                    who = published_by.get('name') or published_by.get('email') or ''
                    by = f'  by {who}' if who else ''
                    comment = f'  {row["comment"]}' if row.get('comment') else ''
                    state = f'  {row["state"]}' if row.get('state') else ''
                    out.line(f'v{row.get("version", "?")}  {format_when(row.get("publishedAt"))}{state}{by}{comment}')
            out.result({'versions': rows, 'total': total})
            return 0

        if subcommand == 'history':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            # Every page: the trail is unbounded and the server serves it a page at a time
            rows, total = await _read_all_rows(
                lambda page, page_size: client.deploy.history(
                    args.project, team_id=args.team, page=page, page_size=page_size
                )
            )
            if not rows:
                out.line('No history found')
            else:
                for row in rows:
                    _print_history_entry(out, row)
            out.result({'history': rows, 'total': total})
            return 0

        # deploy failures: why a deployed engine failed or a schedule was refused
        if subcommand == 'failures':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            # Every page: the server serves the listing a page at a time
            rows, total = await _read_all_rows(
                lambda page, page_size: client.deploy.failures(
                    args.project, args.version, page=page, page_size=page_size
                )
            )
            if not rows:
                out.line('No failures found')
            else:
                for row in rows:
                    _print_failure(out, row)
            out.result({'failures': rows, 'total': total})
            return 0

        # deploy publish: the rung bind. The SDK method is named
        # deploy.deploy for legacy reasons; the CLI verb follows the
        # platform vocabulary.
        if subcommand == 'publish':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            deployment = await client.deploy.deploy(args.project, args.version, args.team or '')
            target = f' to team {args.team}' if args.team else ''
            out.line(f'Published {args.project} v{args.version}{target}.')
            _print_deployment(out, deployment)
            out.result({'deployment': deployment})
            return 0

        if subcommand == 'run':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            result = await client.deploy.run(args.project, args.source, args.team or '')
            token = f' (token {result["token"]})' if result.get('token') else ''
            out.line(f'Run started for {args.project}/{args.source}{token}.')
            out.result(result)
            return 0

        if subcommand == 'artifact':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            artifact = await client.deploy.artifact(args.project, args.version)
            if not out.json_requested:
                sys.stdout.write(json.dumps(artifact, indent=2) + '\n')
            out.result(artifact)
            return 0

        # deploy interfaces: what the publication that answers an address
        # offers a front end — its callable nodes by address and catalog
        # classType (plan 3.6). A pure read on the server; nothing starts.
        if subcommand == 'interfaces':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            answer = await client.interfaces(args.address)
            if not out.json_requested:
                rung = answer.get('rung')
                # The team as the server names it to this reader; an older server sends only its id
                where = (answer.get('handle') or answer.get('teamId')) if rung == 'team' else f'@{rung}'
                version = answer.get('version')
                out.line(
                    f'{answer.get("address")}  {"v" + str(version) if version is not None else "(your run)"}  {where}'
                )
                for pipe_address, by_class in (answer.get('interfaces') or {}).items():
                    out.line(f'  {pipe_address}')
                    for class_type, nodes in by_class.items():
                        names = ', '.join(
                            n['nodeId'] if n.get('name') in (None, '', n['nodeId']) else f'{n["nodeId"]} ({n["name"]})'
                            for n in nodes
                        )
                        out.line(f'    {class_type}: {names}')
            out.result(answer)
            return 0

        if subcommand in ('enable', 'disable', 'remove'):
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            method = getattr(client.deploy, subcommand)
            deployment = await method(args.project, args.team or '')
            out.line(f'Deployment {args.project} {subcommand}d.')
            out.result({'deployment': deployment})
            return 0

        # deploy delete: one deployed version's storage leaves the server.
        # Destructive and final (the number is never reused), so it is
        # confirmed on a terminal and needs --yes anywhere else; the server
        # refuses while a rung pins the version, it is in review, or it builds.
        if subcommand == 'delete':
            return await _run_delete(args, out)

        # deploy log: fronts the build.log read verb — error detail for a
        # failed app build lives in the scrubbed build.log beside the artifact
        if subcommand == 'log':
            client = await _connect_deploy(args, out)
            if client is None:
                return 1
            result = await client.build_log(args.app_id, args.version)
            if not out.json_requested:
                sys.stdout.write((result.get('log') or '') + '\n')
            out.result(result)
            return 0

        if subcommand == 'schedule':
            return await _run_schedule(args, out)

        return out.fail(f'Unknown deploy subcommand: {subcommand}')

    # The files `deploy add` reads are the local inputs a --json=FILE must not name: the artifact, and
    # for a pipe every file packed beside it (its readme, icon and the files the README references)
    inputs: List[str] = []
    artifact = getattr(args, 'file', None) if getattr(args, 'deploy_subcommand', None) == 'add' else None
    if artifact:
        inputs = _pipe_bundle_inputs(artifact) if getattr(args, 'kind', None) == 'pipe' else [artifact]
    return await run_cli_command(args, action, inputs=inputs)


async def _run_delete(args, out: Output) -> int:
    """
    Execute ``deploy delete <project> <version>``.

    Confirms on a terminal unless ``--yes`` was given; off a terminal (CI,
    bare ``--json``) ``--yes`` is required, so a script can never delete
    by accident. The server owns the refusals (pinned, in review, building)
    and states them by name.

    Args:
        args: Parsed argparse namespace (project, version, yes).
        out: The command's output channel.

    Returns:
        Exit code.
    """
    label = f'{args.project} v{args.version}'
    if not args.yes:
        if not out.interactive:
            return out.fail(
                f'Deleting {label} needs confirmation',
                'pass --yes to delete without a prompt',
            )
        answer = prompt_line(
            f'Delete {label} from the server? Its storage is removed and the number is never reused [y/N]',
        )
        if answer.strip().lower() not in ('y', 'yes'):
            out.line('Cancelled.')
            out.result({'deleted': False, 'cancelled': True})
            return 1
    client = await _connect_deploy(args, out)
    if client is None:
        return 1
    result = await client.deploy.delete(args.project, args.version)
    out.line(f'Deleted {label} from the server.')
    out.result(result)
    return 0


async def _run_schedule(args, out: Output) -> int:
    """
    Execute one ``deploy schedule`` subcommand.

    Args:
        args: Parsed argparse namespace (schedule_subcommand + verb args).
        out: The command's output channel.

    Returns:
        Exit code.
    """
    subcommand = args.schedule_subcommand

    if subcommand == 'set':
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        schedule = None if args.cron == 'none' else args.cron
        deployment = await client.deploy.set_schedule(
            args.project, args.source, schedule, args.team or '', ttl=args.ttl
        )
        if schedule:
            out.line(f'Schedule set for {args.project}/{args.source}: {schedule}')
        else:
            out.line(f'Schedule cleared for {args.project}/{args.source}.')
        out.result({'deployment': deployment})
        return 0

    if subcommand in ('pause', 'resume'):
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        method = client.deploy.pause_schedule if subcommand == 'pause' else client.deploy.resume_schedule
        deployment = await method(args.project, args.source, args.team or '')
        out.line(f'Schedule {subcommand}d for {args.project}/{args.source}.')
        out.result({'deployment': deployment})
        return 0

    if subcommand == 'preview':
        client = await _connect_deploy(args, out)
        if client is None:
            return 1
        preview = await client.deploy.preview(args.cron, args.count)
        if preview.get('valid') is False:
            out.line(f'Invalid: {preview.get("error", "unknown reason")}')
            out.result(preview)
            return 1
        occurrences = preview.get('next') or []
        out.line(f'Valid. Next {len(occurrences)} occurrence(s):')
        for when in occurrences:
            out.line(f'  {format_when(when)}')
        out.result(preview)
        return 0

    out.fail(f'Unknown schedule subcommand: {subcommand}')
    return 1
