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
import { Command, InvalidArgumentError } from 'commander';
import { resolveTeamArg } from '../../client/deploy-helpers';
import { Deployment, DeployFailure, DeployFailureData, DeployHistoryEntry } from '../../client/types';
import { Output } from '../output';
import { addDeployConnectionOptions, connectDeploy, promptLine, runCliCommand, formatWhen, parsePositiveCount } from '../common';
import { askParams, collectOption } from './agent';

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
 * The parameter values `deploy source-config` stores, from its options.
 *
 * `--param` and `--param-json` replace the stored map with the one they
 * give; `--clear-params` replaces it with an empty one and takes neither of
 * the others; none of the three leaves the stored map as it is.
 *
 * @param given - The raw `--param` values, or undefined when not given.
 * @param givenJson - The raw `--param-json` values, or undefined.
 * @param clear - Whether `--clear-params` was given.
 * @returns `{ params }` (undefined = keep what is stored), or `{ problem }`.
 */
export function storedParams(given: readonly string[] | undefined, givenJson: readonly string[] | undefined, clear: boolean | undefined): { params: Record<string, unknown> | undefined } | { problem: string } {
	if (clear) {
		if (given !== undefined || givenJson !== undefined) return { problem: '--clear-params cannot be combined with --param or --param-json' };
		return { params: {} };
	}
	if (given === undefined && givenJson === undefined) return { params: undefined };
	return askParams(given, givenJson);
}

/**
 * `deploy source-config`: persist one source's trace level and debug output.
 * The server stores both settings on every call, so a setting not passed
 * keeps the source's current value rather than resetting to its default.
 *
 * @param project - The project id.
 * @param source - The source id.
 * @param options - Parsed options (`--team`, `--trace-level`, `--debug-out`,
 *                  and the stored dispatch: `--payload`, `--param`,
 *                  `--param-json`, `--clear-params`).
 * @param out - Command output.
 * @returns The exit code.
 */
export async function executeDeploySourceConfig(project: string, source: string, options: { uri?: string; apikey?: string; team?: string; traceLevel?: string; debugOut?: boolean; payload?: string; param?: string[]; paramJson?: string[]; clearParams?: boolean }, out: Output): Promise<number> {
	const traceLevel = options.traceLevel as (typeof TRACE_LEVELS)[number] | undefined;
	if (traceLevel !== undefined && !TRACE_LEVELS.includes(traceLevel)) {
		return out.fail(`Unknown trace level '${options.traceLevel}'`, `use one of: ${TRACE_LEVELS.join(', ')}`);
	}
	// step: the DISPATCH a dispatched source's every firing carries (the
	// question, and the parameter values to ask it with). Given means
	// written; absent leaves what is stored, as every other setting here does
	const dispatch = storedParams(options.param, options.paramJson, options.clearParams);
	if ('problem' in dispatch) return out.fail(dispatch.problem);
	const params = dispatch.params;

	const client = await connectDeploy(options, out);
	if (!client) return 1;
	const teamId = teamArgOf(options.team);
	// step: carry over the setting the user did not pass
	const current = traceLevel === undefined || options.debugOut === undefined ? (await client.deploy.get(project, teamId)).schedules?.[source] : undefined;
	const deployment = await client.deploy.setSourceConfig(project, source, teamId, {
		traceLevel: traceLevel ?? current?.traceLevel,
		debugOut: options.debugOut ?? current?.debugOut ?? false,
		...(options.payload !== undefined ? { payload: options.payload } : {}),
		...(params !== undefined ? { params } : {}),
	});
	const config = deployment.schedules?.[source];
	out.line(`Source ${project}/${source}: trace ${config?.traceLevel ?? traceLevel ?? 'full'}, debug output ${(config?.debugOut ?? options.debugOut) ? 'on' : 'off'}.`);
	if (config?.payload !== undefined || config?.params !== undefined) {
		const names = Object.keys(config?.params ?? {});
		out.line(`Each firing asks: ${config?.payload ? JSON.stringify(config.payload) : '(nothing stored)'}${names.length ? `, with ${names.join(', ')}` : ''}.`);
	}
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
		.description('Deploy a pipeline (.pipe) or a node package as the next registry version (deploying activates nothing)')
		.option('--kind <kind>', 'Artifact kind: pipe or node', 'pipe')
		.option('--comment <text>', 'What-changed note kept in the registry')
		.option('--deploy-to <team>', 'Also point this team (@me, @<team>, =team/<tid>, or @public) at the new version in the same call')
		.action(async (file, options) => {
			await runCliCommand(options, async (out) => {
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
				out.line('Deploying activates nothing - publish a rung to serve it.');
				out.result({ projectId: artifact?.projectId, version: artifact?.version, name: artifact?.name });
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
				const envelope = await client.deploy.list({ teamId: options.team !== undefined ? teamArgOf(options.team) : undefined });
				const rows = envelope.rows || [];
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
				const envelope = await client.deploy.versions(project);
				const rows = envelope.rows || [];
				if (rows.length === 0) {
					out.line('No versions found');
				} else {
					out.line(`Found ${rows.length} version(s) (of ${envelope.total}):`);
					for (const row of rows) {
						const publishedBy = row.publishedBy as { name?: string; email?: string } | undefined;
						const who = publishedBy?.name || publishedBy?.email || '';
						out.line(`v${row.version ?? '?'}  ${formatWhen(row.publishedAt)}${who ? `  by ${who}` : ''}${row.comment ? `  ${row.comment}` : ''}`);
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
				const envelope = await client.deploy.history(project, { teamId: options.team !== undefined ? teamArgOf(options.team) : undefined });
				const rows = envelope.rows || [];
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
				const envelope = await client.deploy.failures(project, { version: registryVersion });
				const rows = envelope.rows || [];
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
					const where = answer.rung === 'team' ? `@team ${answer.teamId}` : `@${answer.rung}`;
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
		.option('--payload <text>', "The question every firing of a dispatched source asks ('' clears it)")
		// One value per flag, as agent ask takes them. Omitting all three
		// parameter options keeps the stored values; --clear-params empties them
		.option('--param <name=value>', 'A parameter value every firing runs with, stored as text; repeatable (replaces the stored values)', collectOption)
		.option('--param-json <name=json>', 'A parameter value given as JSON (a number, true, null, [..], "text"); repeatable (replaces the stored values)', collectOption)
		.option('--clear-params', 'Clear the stored parameter values (not with --param or --param-json)')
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
