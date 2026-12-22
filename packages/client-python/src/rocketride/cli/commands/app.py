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
App lifecycle commands: ``app create/deploy/verify``.

``app deploy`` is a DEPLOYMENT-TARGET verb (ROCKETRIDE_DEPLOY_* pair,
hard stop when absent); with ``--publish`` it waits for the server build,
publishes, and prints the link that opens the app. ``app create`` is a
DEV-workspace operation that vendors platform packages from the
development server. ``app verify`` needs no connection at all. Kept in
exact parity with the TypeScript CLI's ``src/cli/commands/app.ts``.
"""

import asyncio
import json
import os
import re
import sys
import urllib.parse
from typing import Optional

from rocketride_common.provision import to_http_base

from ..._app_pack import app_slug_of
from ...deploy_helpers import parse_registry_version, registry_id_of
from ..utils.common import connect_client, run_cli_command
from ..utils.env import NO_DEPLOY_APIKEY_MESSAGE, NO_DEPLOY_TARGET_MESSAGE
from ..utils.output import Output
from .auth import web_app_url_for


def normalize_publish_target(target: str) -> str:
    """
    A typed publish target as the wire takes it; mirrors the TypeScript CLI's normalizePublishTarget.

    The words 'me', 'org' and 'public' may be typed without their '@'; every
    other value passes through unchanged, for the server to read.

    Args:
        target: The typed target.

    Returns:
        The wire target.

    Raises:
        ValueError: When nothing was typed.
    """
    typed = target.strip()
    if not typed:
        raise ValueError('A publish target is required: @me, @<team>, =team/<tid>, @org or @public')
    return f'@{typed}' if typed in ('me', 'org', 'public') else typed


def _manifest_id_at(app_dir: str) -> Optional[str]:
    """
    The ``appManifest.id`` of the app folder's package.json, or None when it has none.

    Raises:
        ValueError: When the package.json is there but cannot be parsed, naming why.
    """
    try:
        with open(os.path.join(app_dir, 'package.json'), 'r', encoding='utf-8') as f:
            pkg = json.load(f)
    except OSError:
        return None
    except ValueError as err:
        raise ValueError(f"Could not read the app's package.json: {err}") from err
    manifest = (pkg.get('appManifest') if isinstance(pkg, dict) else None) or {}
    app_id = manifest.get('id') if isinstance(manifest, dict) else None
    return app_id if isinstance(app_id, str) and app_id else None


def _link_origin(uri: str) -> str:
    """
    The origin of the address the client connects to, as the TypeScript CLI's ``new URL(...)`` reads it.

    Default scheme and port added, then only the authority's host and port kept: no ``user:password@``,
    no path, query or fragment (an ``@`` there names no host). The host is lower-cased, IDNA-encoded and,
    when IPv6, bracketed; a port that is the scheme's default is dropped.

    Args:
        uri: The deploy target's address as given.

    Returns:
        ``scheme://host[:port]``.
    """
    from rocketride import RocketRideClient

    address = urllib.parse.urlsplit(RocketRideClient.normalize_uri(uri.strip()))
    host = address.hostname or ''
    try:
        host = host.encode('idna').decode('ascii')
    except UnicodeError:
        # Not IDNA-encodable: kept as typed (the WHATWG parser would refuse it, and so the connect)
        pass
    if ':' in host:
        host = f'[{host}]'
    port = address.port
    default = {'http': 80, 'ws': 80, 'https': 443, 'wss': 443}.get(address.scheme)
    return f'{address.scheme}://{host}' + (f':{port}' if port is not None and port != default else '')


async def _publish_when_built(
    client, app_id: str, registry_version: int, target: str, out: Output, *, uri: str, via: str
) -> dict:
    """
    Wait for a version's server build, then bind it to the target, ending with the link that opens it.

    The twin of the TypeScript CLI's publishWhenBuilt, shared by every verb that publishes. The link
    needs the full ``<developerId>.<slug>`` id (the deploy reply does not carry it), so a bare slug is
    composed here, once. A wait that timed out or lost the version, a failed build, and a refused
    publish raise with a ``hint`` naming the state left behind.

    Args:
        client: Connected deploy client.
        app_id: App slug or full id.
        registry_version: The version to publish.
        target: Wire target ('@me', '@<team>', '=team/<tid>', '@org', '@public').
        out: Command output.
        uri: The deploy target's address, for the link.
        via: The verb publishing ('deploy' or 'publish'), so a hint names its step.

    Returns:
        ``{'publish': <binding row>, 'url': <link>}``.
    """
    full_id = app_id
    if '.' not in app_id:
        full_id = registry_id_of(app_id, (await client.developer_status()).get('developerId')) or app_id
    flag = '--publish' if via == 'deploy' else '--to'

    def fail(message: str, hint: str) -> RuntimeError:
        err = RuntimeError(message)
        err.hint = hint
        return err

    def on_status(status: str) -> None:
        if status != 'ok':
            out.line(f'  build v{registry_version}: {status or "pending"}...')

    def not_published() -> str:
        typed = f'"{target}"' if re.search(r'\s', target) else target
        step = (
            f'run this deploy again with --publish {typed}'
            if via == 'deploy'
            else f'publish it with: rocketride app publish {full_id} {registry_version} --to {typed}'
        )
        return f'{full_id} v{registry_version} is deployed but not published; {step}'

    try:
        await client.wait_for_app_build(full_id, registry_version, on_status=on_status)
    except (asyncio.CancelledError, KeyboardInterrupt):
        # Ctrl+C during the wait: say what it leaves behind (--json reads it too), then end as interrupted
        out.fail('Interrupted while waiting for the server build', not_published())
        raise
    except RuntimeError as err:
        # A wait that timed out or lost the version says what state it left
        if re.match(r'(Timed out waiting for version |Version \d+ of .* not found$)', str(err)):
            # A typed version that is not on the rail was never deployed: point at the rail instead
            if via == 'publish' and not str(err).startswith('Timed out'):
                raise fail(str(err), f'see the versions with: rocketride app versions {full_id}') from err
            raise fail(str(err), not_published()) from err
        # The SDK raises this for a failed build status or a failed version state alike
        if 'failed its server build' not in str(err):
            raise
        # The SDK's message names an SDK call: print the log here and name the CLI step
        # (the log is a courtesy; when it cannot be read, the failed build is still what is reported).
        # It goes to stderr, beside the error, so a --json caller reads it too
        try:
            log = (await client.build_log(full_id, registry_version)).get('log') or ''
        except Exception:
            log = ''
        if log:
            print(log, file=sys.stderr)
        raise fail(
            f'Version {registry_version} of {full_id} failed its server build', 'fix the app and deploy it again'
        ) from err
    try:
        publish = (await client.publish_app(full_id, registry_version, target)).get('publish')
    except Exception as err:
        # A refused @public has its cause in the server's sentence (store review, public pages);
        # trying again would be refused the same way, so no step is offered for it
        state = f'{full_id} v{registry_version} is deployed and built but not published'
        if target != '@public':
            state += f'; {via} again with {flag} @me, @<team>, =team/<tid> or @org'
        raise fail(str(err), state) from err
    out.line(f'Published {full_id} v{registry_version} to {target}.')
    url = f'{web_app_url_for(to_http_base(_link_origin(uri)))}?appid={full_id}'
    out.line(f'Open: {url}')
    if target == '@me':
        out.line(f'Only you can open it. To share it with a team, {via} with {flag} @<team>.')
    return {'publish': publish, 'url': url}


async def run_app(args) -> int:
    """
    Execute one ``app`` subcommand.

    Args:
        args: Parsed argparse namespace (app_subcommand + verb args).

    Returns:
        Exit code.
    """

    async def action(out: Output) -> int:
        subcommand = args.app_subcommand

        # app deploy: deployment-target verb — the ROCKETRIDE_DEPLOY_*
        # pair, never the development connection as a fallback
        if subcommand == 'deploy':
            # Same order as the TypeScript executeAppDeploy: --publish target, folder, then URI + key
            target = normalize_publish_target(args.publish) if args.publish is not None else None
            app_dir = os.path.join(args.workspace or os.getcwd(), args.folder)
            if not os.path.isdir(app_dir):
                return out.fail(f'{args.folder} has no working copy here to deploy', 'pass the app folder')
            # The slug, as the TypeScript CLI's findApp reads it: an old manifest's prefix is ignored
            try:
                app_id = app_slug_of(_manifest_id_at(app_dir))
            except ValueError as err:
                return out.fail(str(err))
            if not app_id:
                return out.fail(
                    f'"{args.folder}" has no package.json with an appManifest.id',
                    'create an app folder with: rocketride app create <slug>',
                )
            if not args.uri:
                return out.fail(NO_DEPLOY_TARGET_MESSAGE)
            if not (args.apikey or '').strip():
                return out.fail(NO_DEPLOY_APIKEY_MESSAGE)
            client = await connect_client(args.uri, args.apikey)
            # The server files the app as <developerId>.<slug>: read the id first, so an
            # organization without one stops before anything is packed or uploaded
            developer_id = (await client.developer_status()).get('developerId')
            if not developer_id:
                return out.fail(
                    'Your organization has no developer id yet; every app is deployed under one',
                    'an org admin sets it once with: npx rocketride app developer register <id>',
                )
            full_id = registry_id_of(app_id, developer_id)
            on_progress = (lambda line: out.line(f'  {line}')) if args.verbose else None
            result = await client.deploy.add_app(
                args.folder,
                workspace_root=args.workspace,
                comment=args.comment,
                on_progress=on_progress,
            )
            # The app branch answers with the new rail entry
            entry = result.get('artifact') or {}
            version = entry.get('registryVersion')
            app_version = f' (app {entry["appVersion"]})' if entry.get('appVersion') else ''
            out.line(
                f'Deployed {app_id} v{version if version is not None else "?"}{app_version}; server build {entry.get("buildStatus") or "queued"}.'
            )
            payload = {
                'appId': app_id,
                'registryVersion': version,
                'appVersion': entry.get('appVersion'),
                'buildStatus': entry.get('buildStatus'),
            }
            if target:
                if version is None:
                    return out.fail(
                        'The deploy reply carries no registry version, so nothing was published', 'deploy again'
                    )
                payload.update(
                    await _publish_when_built(
                        client, full_id, parse_registry_version(version), target, out, uri=args.uri, via='deploy'
                    )
                )
            else:
                out.line('Deploying activates nothing — to publish, run this deploy again with --publish @me')
            out.result({key: value for key, value in payload.items() if value is not None})
            return 0

        # app create: scaffold a new app — the programmatic twin of the
        # App Builder wizard; vendoring reads the DEVELOPMENT server
        if subcommand == 'create':
            from ..._app_scaffold import create_app_workspace

            server_base_url = to_http_base(args.uri) if args.uri else None
            created = create_app_workspace(
                args.workspace or os.getcwd(),
                args.slug,
                template=args.template,
                display_name=args.name,
                sidebar=bool(args.sidebar),
                status_footer=args.status_footer,
                doc_tabs=bool(args.doc_tabs),
                install=args.install,
                server_base_url=server_base_url,
                on_progress=lambda line: out.line(f'  {line}'),
            )
            out.line(f'Created {created["appId"]} at {created["folder"]}')
            out.line(
                f'Open {created["folder"]}/{args.slug}.rrapp in VS Code for the App Builder, or edit {created["folder"]}/src/App.tsx directly.'
            )
            out.result({'appId': created['appId'], 'folder': created['folder']})
            return 0

        # app verify: local precheck, no server connection at all
        if subcommand == 'verify':
            from ..._app_pack import verify_app_source

            report = verify_app_source(args.workspace or os.getcwd(), args.folder)
            for check in report.checks:
                out.line(f'{"OK  " if check.ok else "FAIL"}  {check.id}: {check.note}')
            if report.ok:
                out.line(f'Ready to deploy: {report.file_count} files, {report.uncompressed_bytes} bytes uncompressed.')
            else:
                out.line('Not ready - fix the FAIL lines above.')
            out.result(
                {
                    'ok': report.ok,
                    'checks': [{'id': c.id, 'ok': c.ok, 'note': c.note} for c in report.checks],
                    'fileCount': report.file_count,
                    'uncompressedBytes': report.uncompressed_bytes,
                }
            )
            return 0 if report.ok else 1

        return out.fail(f'Unknown app subcommand: {subcommand}')

    return await run_cli_command(args, action)
