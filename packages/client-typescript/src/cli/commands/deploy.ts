/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Deploy lifecycle commands: `deploy add/list/get/versions/history/
 * failures/publish/run/artifact/enable/disable/remove/log` plus the `deploy
 * schedule` subgroup.
 *
 * CLI verbs follow the platform vocabulary — deploy = version to server,
 * publish = bind to a rung — regardless of SDK method names. Every verb
 * here targets the DEPLOYMENT connection (ROCKETRIDE_DEPLOY_* pair) and
 * hard-stops when it is absent: the development connection is never a
 * deploy fallback.
 */

import * as fs from 'fs';
import * as path from 'path';
import { Command, InvalidArgumentError } from 'commander';
import { resolveTeamArg } from '../../client/deploy-helpers';
import { Deployment, DeployFailure, DeployFailureData, DeployHistoryEntry, DeployListEnvelope } from '../../client/types';
import { Output } from '../output';
import { addDeployConnectionOptions, connectDeploy, promptLine, runCliCommand, formatWhen, parsePositiveCount } from '../common';

/**
 * A typed `--team` as the wire takes it: passed through, for the server to
 * resolve ('@me', '@public', '@<team>' by name in any case, '=team/<tid>', '@org',
 * or a row's audience; a bare team id is refused there).
 *
 * @param team - The typed team ('' = unscoped).
 * @returns The value to send.
 */
function teamArgOf(team: string | undefined): string {
	return resolveTeamArg(team ?? '', []);
}

/** Rows asked for per page: the most the server's list API serves in one page. */
const LIST_PAGE_SIZE = 100;

/**
 * Read every page of a standard list envelope (`{rows, total, page, pageSize}`).
 *
 * The server serves a list a page at a time (50 rows unless asked, at most
 * 100), so one call returns only the first rows of a long listing such as a
 * project's audit trail. Pages are read in order until the rows reach the
 * total, or a page comes back short of its page size (the end of the list).
 *
 * @param fetchPage - Reads one page, given its 1-based number and the page size.
 * @returns Every row in the server's order, and the total the last page reported.
 */
async function readAllRows<T>(fetchPage: (page: number, pageSize: number) => Promise<DeployListEnvelope<T>>): Promise<{ rows: T[]; total: number }> {
	const rows: T[] = [];
	let total = 0;
	for (let page = 1; ; page++) {
		const envelope = await fetchPage(page, LIST_PAGE_SIZE);
		const pageRows = envelope.rows || [];
		rows.push(...pageRows);
		total = typeof envelope.total === 'number' ? envelope.total : rows.length;
		// The server clamps the page size; a page shorter than the size it served is the last one
		const servedSize = envelope.pageSize || LIST_PAGE_SIZE;
		if (rows.length >= total || pageRows.length < servedSize) {
			return { rows, total };
		}
	}
}

/**
 * Print one deployment row as a compact human line block.
 *
 * @param out - The output channel.
 * @param deployment - The row to print.
 */
function printDeployment(out: Output, deployment: Deployment): void {
	out.line(`${deployment.projectId ?? '?'}  v${deployment.version ?? '?'}  ${deployment.state ?? '?'}  ${deployment.pipelineName ?? ''}`.trimEnd());
	if (deployment.teamId) {
		out.line(`  Team: ${deployment.handle || deployment.teamId}`);
	}
	if (deployment.deployedAt) {
		out.line(`  Deployed: ${formatWhen(deployment.deployedAt)}`);
	}
}

/**
 * Say what one-step `deploy add --deploy-to` left the target serving, as the
 * server answered. A publication switched off earlier stays off when it is
 * pointed at a new version; a reply with no state says neither.
 *
 * @param deployment - The row the reply carries.
 * @returns One line.
 */
function whereItServes(deployment: Deployment): string {
	const where = deployment.handle || deployment.teamId || '?';
	const version = `v${deployment.version ?? '?'}`;
	const { state } = deployment;
	if (state === 'enabled') return `Published to ${where}: ${version} is live there.`;
	if (!state) return `${where} now points to ${version}.`;
	return `${where} now points to ${version}, but it is ${state}, so nothing serves it.`;
}

/**
 * Adds the display `teamName` (the server's `handle`) to a deployment row
 * for `--json` (the raw `teamId`, its audience, stays — scripts pass it back).
 *
 * @param deployment - The row.
 * @returns The row with `teamName`.
 */
function withTeamName(deployment: Deployment): Deployment & { teamName?: string } {
	return deployment.teamId ? { ...deployment, teamName: deployment.handle || deployment.teamId } : deployment;
}

/**
 * Print one history row; rows are self-describing by contract.
 *
 * @param out - The output channel.
 * @param entry - The audit-trail row.
 */
function printHistoryEntry(out: Output, entry: DeployHistoryEntry): void {
	const actor = entry.actor as { name?: string; email?: string } | undefined;
	const who = actor?.name || actor?.email || '';
	const version = entry.version !== undefined ? ` v${entry.version}` : '';
	const team = entry.teamId ? ` team ${entry.handle || entry.teamId}` : '';
	out.line(`${formatWhen(entry.at)}  ${entry.action ?? '?'}${version}${team}${who ? `  by ${who}` : ''}`);
	const data = entry.data as { message?: string; comment?: string } | undefined;
	if (data?.comment) {
		out.line(`  ${data.comment}`);
	}
	if (data?.message) {
		out.line(`  ${data.message}`);
	}
}

/**
 * Print one failure row: when, version, kind and sentence, then the real text or who started the engine.
 *
 * @param out - The output channel.
 * @param entry - The failure row (a history row with its `data` record).
 */
function printFailure(out: Output, entry: DeployFailure): void {
	const data: DeployFailureData = entry.data ?? {};
	const version = typeof entry.version === 'number' ? `  v${entry.version}` : '';
	const more = data.repeated ? `  (and ${data.repeated} more)` : '';
	out.line(`${formatWhen(entry.at)}${version}  ${data.kind ?? '?'}  ${data.sentence ?? ''}${more}`);
	if (data.text) {
		out.line(`  ${data.text}`);
	} else if (data.startedBy) {
		out.line(`  Started by ${data.startedBy}`);
	}
}

/** Trace levels a source can run at. */
const TRACE_LEVELS = ['none', 'metadata', 'summary', 'full'] as const;

/**
 * `deploy source-config`: persist one source's trace level and debug output.
 * The server stores both settings on every call, so a setting not passed
 * keeps the source's current value rather than resetting to its default.
 *
 * @param project - The project id.
 * @param source - The source id.
 * @param options - Parsed options (`--team`, `--trace-level`, `--debug-out`).
 * @param out - Command output.
 * @returns The exit code.
 */
export async function executeDeploySourceConfig(project: string, source: string, options: { uri?: string; apikey?: string; team?: string; traceLevel?: string; debugOut?: boolean }, out: Output): Promise<number> {
	const traceLevel = options.traceLevel as (typeof TRACE_LEVELS)[number] | undefined;
	if (traceLevel !== undefined && !TRACE_LEVELS.includes(traceLevel)) {
		return out.fail(`Unknown trace level '${options.traceLevel}'`, `use one of: ${TRACE_LEVELS.join(', ')}`);
	}
	const client = await connectDeploy(options, out);
	if (!client) return 1;
	const teamId = teamArgOf(options.team);
	// step: carry over the setting the user did not pass
	const current = traceLevel === undefined || options.debugOut === undefined ? (await client.deploy.get(project, teamId)).schedules?.[source] : undefined;
	const deployment = await client.deploy.setSourceConfig(project, source, teamId, {
		traceLevel: traceLevel ?? current?.traceLevel,
		debugOut: options.debugOut ?? current?.debugOut ?? false,
	});
	const config = deployment.schedules?.[source];
	out.line(`Source ${project}/${source}: trace ${config?.traceLevel ?? traceLevel ?? 'full'}, debug output ${(config?.debugOut ?? options.debugOut) ? 'on' : 'off'}.`);
	out.result({ deployment: withTeamName(deployment) });
	return 0;
}

/**
 * Commander parser for every `<version>` argument, so a bad one is a wrong
 * command line (exit 2, nothing sent). The WHOLE argument must be a registry
 * number (an optional v prefix): parseInt would read '3.5', '3abc' and '3e1'
 * as 3 and address the wrong version.
 *
 * @param text - The argument as typed.
 * @returns The registry version.
 * @throws InvalidArgumentError - The text is not a registry version.
 */
export function versionArgument(text: string): number {
	const digits = /^v?(\d+)$/i.exec(text.trim());
	const registryVersion = digits ? Number(digits[1]) : Number.NaN;
	if (!Number.isSafeInteger(registryVersion) || registryVersion < 1) {
		throw new InvalidArgumentError('name the registry version number, e.g. 3');
	}
	return registryVersion;
}

/**
 * Execute `deploy delete <project> <version>`: one deployed version's storage
 * leaves the server.
 *
 * Destructive and final (the number is never reused), so it is confirmed on
 * a terminal unless `--yes` was given; off a terminal (CI, bare `--json`)
 * `--yes` is required, so a script can never delete by accident. The server
 * owns the refusals (pinned, in review, building) and states them by name.
 *
 * @param project - The project id (a pipe id or an app id).
 * @param registryVersion - The registry version to delete.
 * @param options - Connection options plus `yes`.
 * @param out - The command's output channel.
 * @returns The exit code.
 */
export async function executeDeployDelete(project: string, registryVersion: number, options: { uri?: string; apikey?: string; yes?: boolean }, out: Output): Promise<number> {
	const label = `${project} v${registryVersion}`;
	if (!options.yes) {
		if (!out.interactive) {
			return out.fail(`Deleting ${label} needs confirmation`, 'pass --yes to delete without a prompt');
		}
		const answer = await promptLine(`Delete ${label} from the server? Its storage is removed and the number is never reused [y/N]`);
		if (!['y', 'yes'].includes(answer.trim().toLowerCase())) {
			out.line('Cancelled.');
			out.result({ deleted: false, cancelled: true });
			return 1;
		}
	}
	const client = await connectDeploy(options, out);
	if (!client) return 1;
	const result = await client.deploy.delete(project, registryVersion);
	out.line(`Deleted ${label} from the server.`);
	out.result(result);
	return 0;
}

/**
 * Name every local file `deploy add <pipe>` reads: the pipe and its bundle.
 *
 * Deploying a pipe packs more than the `.pipe`: the readme and icon its
 * `store` block declares and every file the README references. The list is
 * the packer's own (`packPipe`, which `client.deploy.addPipe` runs), so it is
 * never a second copy of the bundle rule. Nothing is sent: packing reads
 * local files only.
 *
 * @param pipePath - The `.pipe` file as the command line named it.
 * A pipe that cannot be packed (its README references a missing file) has
 * no list, yet the packer may have read some of its files before it stopped,
 * and the command's error result must not replace one of them. Every file
 * the packer reads resolves inside the pipe's own directory (its contained
 * read refuses anything else), so the inputs are then the pipe and every
 * file under that directory ({@link filesUnder}).
 *
 * @param pipePath - The `.pipe` file as the command line named it.
 * @returns The pipe as typed, then each packed file under the pipe's
 *   directory; for a pipe that cannot be packed, the pipe and the files
 *   under its directory (the deploy then fails with the packer's own
 *   message, which names the reason).
 */
async function pipeBundleInputs(pipePath: string): Promise<string[]> {
	const pipeDir = path.dirname(pipePath);
	try {
		const { packPipe } = await import('../../app-pack/index.js');
		// The packer lists its files relative to the pipe's directory, with forward slashes
		return [pipePath, ...packPipe(pipePath).files.map((rel) => path.join(pipeDir, ...rel.split('/')))];
	} catch {
		// Not valid, or a bundle file is missing: the command body reports it. A path that is no
		// file was never read, so it has no bundle to protect.
		let isFile = false;
		try {
			isFile = fs.statSync(pipePath).isFile();
		} catch {
			// A path the system cannot stat is no file
		}
		return [pipePath, ...(isFile ? (filesUnder(pipeDir) ?? []) : [])];
	}
}

/** The most files {@link filesUnder} lists: past it the walk gives up, so a pipe in a huge tree costs no long wait. */
const BUNDLE_WALK_LIMIT = 5000;

/** Folders {@link filesUnder} never enters: large, and no place a README's files live. */
const BUNDLE_WALK_SKIPPED = ['.git', 'node_modules'];

/**
 * List the regular files under a folder, for the inputs of a pipe that cannot be packed.
 *
 * Links are not followed (a linked file's target inside the tree is listed
 * as itself), `.git` and `node_modules` folders are not entered, and an
 * entry or folder that cannot be read is left out.
 *
 * @param folder - The folder to walk.
 * @returns The files, or undefined when there are more than
 *   {@link BUNDLE_WALK_LIMIT}: the caller then names the pipe alone.
 */
function filesUnder(folder: string): string[] | undefined {
	const files: string[] = [];
	const pending = [folder];
	while (pending.length > 0) {
		const current = pending.pop() as string;
		let entries: fs.Dirent[];
		try {
			entries = fs.readdirSync(current, { withFileTypes: true });
		} catch {
			// A folder that cannot be listed is left out
			continue;
		}
		for (const entry of entries) {
			// A Dirent answers for the entry itself, so a link is neither a file nor a folder here
			if (entry.isDirectory()) {
				if (!BUNDLE_WALK_SKIPPED.includes(entry.name)) pending.push(path.join(current, entry.name));
			} else if (entry.isFile()) {
				files.push(path.join(current, entry.name));
				if (files.length > BUNDLE_WALK_LIMIT) return undefined;
			}
		}
	}
	return files;
}

/**
 * Register the `deploy` command group on the program.
 *
 * @param program - The root commander program.
 */
export function registerDeployCommands(program: Command): void {
	const deployCmd = program
		.command('deploy')
		.description('Deploy, publish, run, and schedule pipelines on the deployment target (apps: rocketride app)')
		.addHelpText(
			'after',
			`
Every verb uses the deployment target (ROCKETRIDE_DEPLOY_URI / ROCKETRIDE_DEPLOY_APIKEY)
and never falls back to the development connection.

--team and --deploy-to take @me (your personal space), @<team> (a team by name, in any case),
=team/<tid> (a team by id, as a row's teamId carries it), or @public (the store); the server
resolves them, and refuses a bare team id and the retired @team/... and @user.
Output shows each row's handle (@me, @<team>, @public); --json keeps teamId and adds teamName.

Examples:
  rocketride deploy add pipelines/ingest.pipe --deploy-to @me      deploy and point your space at it
  rocketride deploy list --team @QA                                deployments for one team
  rocketride deploy publish <project> 3 --team @QA                 point a team at version 3 (rollback too)
  rocketride deploy source-config <project> <source> --team @me --trace-level summary --debug-out
  rocketride deploy schedule set <project> <source> "0 9 * * 1-5" --team @QA`,
		);

	// ── deploy add ───────────────────────────────────────────────────────
	const addCmd = deployCmd
		.command('add <path>')
		.description('Deploy a pipeline (.pipe) or a node package as the next registry version (activates nothing without --deploy-to)')
		.option('--kind <kind>', 'Artifact kind: pipe or node', 'pipe')
		.option('--comment <text>', 'What-changed note kept in the registry')
		.option('--deploy-to <team>', 'Also point this team (@me, @<team>, =team/<tid>, or @public) at the new version in the same call')
		.action(async (file, options) => {
			// The files it reads are the local inputs a --json=FILE must not name: the artifact, and for
			// a pipe every file packed beside it (its readme, icon and the files the README references)
			const inputs = options.kind === 'pipe' ? await pipeBundleInputs(file) : [file];
			await runCliCommand(options, inputs, async (out) => {
				if (options.kind !== 'pipe' && options.kind !== 'node') {
					return out.fail(`Unknown artifact kind '${options.kind}'`, "use 'pipe' or 'node' (apps deploy via 'rocketride app deploy')");
				}
				if (!fs.existsSync(file)) {
					return out.fail(`Artifact path not found: ${file}`);
				}
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const deployTo = options.deployTo !== undefined ? teamArgOf(options.deployTo) : undefined;
				let result;
				if (options.kind === 'pipe') {
					// A pipeline publishes PER PIPE (plan §9): the .pipe itself,
					// plus the readme, icon and README-referenced files its store
					// block names. The argument names the file, never a folder.
					if (fs.statSync(file).isDirectory()) {
						return out.fail(`${file} is a folder`, 'name the pipeline file: rocketride deploy add pipelines/<id>/<id>.pipe');
					}
					result = await client.deploy.addPipe(file, { comment: options.comment, deployTo });
				} else {
					result = await client.deploy.add({ kind: 'node', data: fs.readFileSync(file), comment: options.comment, deployTo });
				}
				const artifact = result.artifact as { projectId?: string; version?: number; name?: string } | undefined;
				out.line(`Deployed ${options.kind} version v${artifact?.version ?? '?'}${artifact?.name ? ` (${artifact.name})` : ''}`);
				if (artifact?.projectId) {
					out.line(`Project: ${artifact.projectId}`);
				}
				// --deploy-to pointed a rung at the version in the same call
				const deployment = result.deployment as Deployment | undefined;
				out.line(deployment ? whereItServes(deployment) : 'Deploying activates nothing - publish a rung to serve it.');
				out.result({ projectId: artifact?.projectId, version: artifact?.version, name: artifact?.name, ...(deployment && { deployment: withTeamName(deployment) }) });
				return 0;
			});
		});
	addDeployConnectionOptions(addCmd);

	// ── deploy list ──────────────────────────────────────────────────────
	const listCmd = deployCmd
		.command('list')
		.description('List deployments')
		.option('--team <team>', 'Scope to one team (@me, @<team>, =team/<tid>, or @public)')
		.action(async (options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const teamId = options.team !== undefined ? teamArgOf(options.team) : undefined;
				// Every page: the server serves the listing a page at a time
				const envelope = await readAllRows((page, pageSize) => client.deploy.list({ teamId, page, pageSize }));
				const rows = envelope.rows;
				if (rows.length === 0) {
					out.line('No deployments found');
				} else {
					out.line(`Found ${rows.length} deployment(s) (of ${envelope.total}):`);
					out.line('');
					for (const row of rows) {
						printDeployment(out, row);
						out.line('');
					}
				}
				out.result({ deployments: rows.map((row) => withTeamName(row)), total: envelope.total });
				return 0;
			});
		});
	addDeployConnectionOptions(listCmd);

	// ── deploy get ───────────────────────────────────────────────────────
	const getCmd = deployCmd
		.command('get <project>')
		.description("Show one deployment's state")
		.option('--team <team>', 'Team the deployment belongs to (@me, @<team>, =team/<tid>, or @public)', '')
		.action(async (project, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const deployment = await client.deploy.get(project, teamArgOf(options.team));
				printDeployment(out, deployment);
				const schedules = deployment.schedules || {};
				for (const [sourceId, schedule] of Object.entries(schedules)) {
					const state = schedule.paused ? 'paused' : schedule.cron ? 'active' : 'none';
					out.line(`  Schedule ${sourceId}: ${schedule.cron ?? '-'} (${state}); trace ${schedule.traceLevel ?? 'full'}, debug output ${schedule.debugOut ? 'on' : 'off'}`);
				}
				out.result({ deployment: withTeamName(deployment) });
				return 0;
			});
		});
	addDeployConnectionOptions(getCmd);

	// ── deploy versions ──────────────────────────────────────────────────
	const versionsCmd = deployCmd
		.command('versions <project>')
		.description("List a project's registry versions")
		.action(async (project, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				// Every page: the server serves the listing a page at a time
				const envelope = await readAllRows((page, pageSize) => client.deploy.versions(project, { page, pageSize }));
				const rows = envelope.rows;
				if (rows.length === 0) {
					out.line('No versions found');
				} else {
					out.line(`Found ${rows.length} version(s) (of ${envelope.total}):`);
					for (const row of rows) {
						const publishedBy = row.publishedBy as { name?: string; email?: string } | undefined;
						const who = publishedBy?.name || publishedBy?.email || '';
						// The SDK's type does not name it; a version stored before versions had a state has none
						const { state } = row as { state?: string };
						out.line(`v${row.version ?? '?'}  ${formatWhen(row.publishedAt)}${state ? `  ${state}` : ''}${who ? `  by ${who}` : ''}${row.comment ? `  ${row.comment}` : ''}`);
					}
				}
				out.result({ versions: rows, total: envelope.total });
				return 0;
			});
		});
	addDeployConnectionOptions(versionsCmd);

	// ── deploy history ───────────────────────────────────────────────────
	const historyCmd = deployCmd
		.command('history <project>')
		.description("Show a project's deploy/publish audit trail")
		.option('--team <team>', 'Scope to one team (@me, @<team>, =team/<tid>, or @public)')
		.action(async (project, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const teamId = options.team !== undefined ? teamArgOf(options.team) : undefined;
				// Every page: the trail is unbounded and the server serves it a page at a time
				const envelope = await readAllRows((page, pageSize) => client.deploy.history(project, { teamId, page, pageSize }));
				const rows = envelope.rows;
				if (rows.length === 0) {
					out.line('No history found');
				} else {
					for (const row of rows) {
						printHistoryEntry(out, row);
					}
				}
				out.result({ history: rows, total: envelope.total });
				return 0;
			});
		});
	addDeployConnectionOptions(historyCmd);

	// ── deploy failures ──────────────────────────────────────────────────
	// The version is positional, as on `artifact` and `delete`: the program
	// takes --version anywhere on the line (it prints the CLI's own).
	const failuresCmd = deployCmd
		.command('failures <project> [version]')
		.description("Show why a project's deployed engine failed or its schedule was refused")
		.action(async (project, version, options) => {
			await runCliCommand(options, async (out) => {
				// The WHOLE argument must be a registry number (an optional v prefix), the rule `deploy delete` uses
				let registryVersion: number | undefined;
				if (version !== undefined) {
					const digits = /^v?(\d+)$/i.exec(version.trim());
					registryVersion = digits ? Number(digits[1]) : Number.NaN;
					if (!Number.isSafeInteger(registryVersion) || registryVersion < 1) {
						return out.fail(`Invalid version '${version}'`, 'name the registry version number, e.g. 3');
					}
				}
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				// Every page: the server serves the listing a page at a time
				const envelope = await readAllRows((page, pageSize) => client.deploy.failures(project, { version: registryVersion, page, pageSize }));
				const rows = envelope.rows;
				if (rows.length === 0) {
					out.line('No failures found');
				} else {
					for (const row of rows) {
						printFailure(out, row);
					}
				}
				out.result({ failures: rows, total: envelope.total });
				return 0;
			});
		});
	addDeployConnectionOptions(failuresCmd);

	// ── deploy publish ───────────────────────────────────────────────────
	// The rung bind: points a team at an existing registry version. The
	// SDK method is named `deploy.deploy` for legacy reasons; the CLI verb
	// follows the platform vocabulary.
	const publishCmd = deployCmd
		.command('publish')
		.argument('<project>', 'Project id')
		.argument('<version>', 'Registry version number', versionArgument)
		.description('Bind a team to a registry version (first publish, update, promote, rollback)')
		.option('--team <team>', 'Team to bind (@me, @<team>, =team/<tid>, or @public)', '')
		.action(async (project, versionNum, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const deployment = await client.deploy.deploy(project, versionNum, teamArgOf(options.team));
				out.line(`Published ${project} v${versionNum}${deployment.teamId ? ` to ${deployment.handle || deployment.teamId}` : ''}.`);
				printDeployment(out, deployment);
				out.result({ deployment: withTeamName(deployment) });
				return 0;
			});
		});
	addDeployConnectionOptions(publishCmd);

	// ── deploy run ───────────────────────────────────────────────────────
	const runCmd = deployCmd
		.command('run <project> <source>')
		.description("Trigger a deployment's source to run now")
		.option('--team <team>', 'Team whose deployment runs (@me, @<team>, =team/<tid>, or @public)', '')
		.action(async (project, source, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const result = await client.deploy.run(project, source, teamArgOf(options.team));
				out.line(`Run started for ${project}/${source}${result.token ? ` (token ${result.token})` : ''}.`);
				out.result(result);
				return 0;
			});
		});
	addDeployConnectionOptions(runCmd);

	// ── deploy artifact ──────────────────────────────────────────────────
	const artifactCmd = deployCmd
		.command('artifact')
		.argument('<project>', 'Project id')
		.argument('<version>', 'Registry version number', versionArgument)
		.description("Fetch one registry version's artifact JSON")
		.action(async (project, versionNum, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const artifact = await client.deploy.artifact(project, versionNum);
				if (!out.jsonRequested) {
					process.stdout.write(JSON.stringify(artifact, null, 2) + '\n');
				}
				out.result(artifact);
				return 0;
			});
		});
	addDeployConnectionOptions(artifactCmd);

	// ── deploy interfaces ────────────────────────────────────────────────
	// What the publication that answers an address offers a front end: its
	// callable nodes by address and catalog classType (plan 3.6). A pure read
	// on the server — no engine is started, nothing is billed.
	const interfacesCmd = deployCmd
		.command('interfaces <address>')
		.description("The callable nodes of the publication that answers an address, by classType (no engine started); a rooted address (@<team>/..., =team/<tid>/...) reads one rung")
		.action(async (address, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				// The address carries its own rung: a root such as
				// @Production/acme.docBrain names one team, a bare address
				// walks the caller's ladder
				const answer = await client.interfaces(address);
				if (!out.jsonRequested) {
					// The team as the server names it to this reader; an older server sends only its id
					const { handle } = answer as { handle?: string };
					const where = answer.rung === 'team' ? handle || answer.teamId : `@${answer.rung}`;
					// A live run of your own has no registry version (version is null)
					out.line(`${answer.address}  ${answer.version != null ? `v${answer.version}` : '(your run)'}  ${where}`);
					for (const [pipeAddress, byClass] of Object.entries(answer.interfaces)) {
						out.line(`  ${pipeAddress}`);
						for (const [classType, nodes] of Object.entries(byClass)) {
							out.line(`    ${classType}: ${nodes.map((n) => (n.name === n.nodeId ? n.nodeId : `${n.nodeId} (${n.name})`)).join(', ')}`);
						}
					}
				}
				out.result(answer);
				return 0;
			});
		});
	addDeployConnectionOptions(interfacesCmd);

	// ── deploy enable / disable / remove ─────────────────────────────────
	for (const [verb, description] of [
		['enable', 'Enable a disabled deployment'],
		['disable', 'Disable a deployment (whole-deployment kill switch)'],
		['remove', 'Remove a deployment (registry versions and audit history survive)'],
	] as const) {
		const cmd = deployCmd
			.command(`${verb} <project>`)
			.description(description)
			.option('--team <team>', 'Team the deployment belongs to (@me, @<team>, =team/<tid>, or @public)', '')
			.action(async (project, options) => {
				await runCliCommand(options, async (out) => {
					const client = await connectDeploy(options, out);
					if (!client) return 1;
					const deployment = await client.deploy[verb](project, teamArgOf(options.team));
					out.line(`Deployment ${project} ${verb}d.`);
					out.result({ deployment });
					return 0;
				});
			});
		addDeployConnectionOptions(cmd);
	}

	// ── deploy delete ────────────────────────────────────────────────────
	// One deployed version's storage leaves the server (apps and pipes alike).
	// Refused by the server while a rung pins it, it is in review, or its
	// build runs; confirmed here, --yes for scripts.
	const deleteCmd = deployCmd
		.command('delete')
		.argument('<project>', 'Project id')
		.argument('<version>', 'Registry version to delete (3 or v3)', versionArgument)
		.description('Delete one deployed version from the server (refused while a rung pins it, in review, or building)')
		.option('--yes', 'Skip the confirmation (required when not on a terminal)')
		.action(async (project, version, options) => {
			await runCliCommand(options, (out) => executeDeployDelete(project, version, options, out));
		});
	addDeployConnectionOptions(deleteCmd);

	// ── deploy source-config ─────────────────────────────────────────────
	// One source's execution settings — the VS Code deployment page's
	// trace level / debug output controls.
	const sourceConfigCmd = deployCmd
		.command('source-config <project> <source>')
		.description("Set one source's run settings: trace level and full debug output")
		.option('--team <team>', 'Team the deployment belongs to (@me, @<team>, =team/<tid>, or @public)', '')
		.option('--trace-level <level>', 'none, metadata, summary, or full (default: full)')
		.option('--debug-out', 'Turn full task debug output on')
		.option('--no-debug-out', 'Turn full task debug output off')
		.action(async (project, source, options) => {
			await runCliCommand(options, (out) => executeDeploySourceConfig(project, source, options, out));
		});
	addDeployConnectionOptions(sourceConfigCmd);

	// ── deploy log ───────────────────────────────────────────────────────
	// Fronts the build.log read verb: error detail for a failed app build
	// lives in the scrubbed build.log beside the artifact.
	const logCmd = deployCmd
		.command('log')
		.argument('<appId>', 'App id')
		.argument('<version>', 'Registry version number', versionArgument)
		.description("Read an app version's build log")
		.action(async (appId, versionNum, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const result = await client.buildLog(appId, versionNum);
				if (!out.jsonRequested) {
					process.stdout.write((result.log || '') + '\n');
				}
				out.result(result);
				return 0;
			});
		});
	addDeployConnectionOptions(logCmd);

	// ── deploy schedule ──────────────────────────────────────────────────
	const scheduleCmd = deployCmd.command('schedule').description('Per-source schedule operations');

	const scheduleSetCmd = scheduleCmd
		.command('set <project> <source> <cron>')
		.description("Set a source's schedule (5-field cron), or 'none' to clear it")
		.option('--team <team>', 'Team the deployment belongs to (@me, @<team>, =team/<tid>, or @public)', '')
		.option('--ttl <seconds>', 'Run window in seconds (fixed window)', parsePositiveCount)
		.action(async (project, source, cron, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const schedule = cron === 'none' ? null : cron;
				const deployment = await client.deploy.setSchedule(project, source, schedule, teamArgOf(options.team), {
					ttl: options.ttl,
				});
				out.line(schedule ? `Schedule set for ${project}/${source}: ${schedule}` : `Schedule cleared for ${project}/${source}.`);
				out.result({ deployment });
				return 0;
			});
		});
	addDeployConnectionOptions(scheduleSetCmd);

	for (const [verb, methodName, description] of [
		['pause', 'pauseSchedule', "Pause a source's schedule (cron/ttl kept, never fires)"],
		['resume', 'resumeSchedule', "Resume a source's paused schedule"],
	] as const) {
		const cmd = scheduleCmd
			.command(`${verb} <project> <source>`)
			.description(description)
			.option('--team <team>', 'Team the deployment belongs to (@me, @<team>, =team/<tid>, or @public)', '')
			.action(async (project, source, options) => {
				await runCliCommand(options, async (out) => {
					const client = await connectDeploy(options, out);
					if (!client) return 1;
					const deployment = await client.deploy[methodName](project, source, teamArgOf(options.team));
					out.line(`Schedule ${verb}d for ${project}/${source}.`);
					out.result({ deployment });
					return 0;
				});
			});
		addDeployConnectionOptions(cmd);
	}

	const schedulePreviewCmd = scheduleCmd
		.command('preview <cron>')
		.description('Validate a cron expression and show its next occurrences')
		.option('--count <num>', 'Number of occurrences to show', parsePositiveCount, 5)
		.action(async (cron, options) => {
			await runCliCommand(options, async (out) => {
				const client = await connectDeploy(options, out);
				if (!client) return 1;
				const preview = await client.deploy.preview(cron, options.count);
				if (preview.valid === false) {
					out.line(`Invalid: ${preview.error || 'unknown reason'}`);
					out.result(preview);
					return 1;
				}
				out.line(`Valid. Next ${preview.next?.length ?? 0} occurrence(s):`);
				for (const when of preview.next || []) {
					out.line(`  ${formatWhen(when)}`);
				}
				out.result(preview);
				return 0;
			});
		});
	addDeployConnectionOptions(schedulePreviewCmd);
}
