// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// ROCKETRIDE CLIENT TOOL — rocketride_client, which calls any client method by the guide's name, and the runs it started
// =============================================================================

/**
 * `rocketride_client` calls one client method by the name `ROCKETRIDE_typescript_API.md` gives it, with
 * its arguments in order, and returns the result as JSON; the guide is the manual.
 * - Each call is prepared first and named as its act, so the approval list (`approval.ts`) rates it
 *   before the client is touched. Methods that need a callback, bytes or a live object are refused.
 * - `{ "filepath": ... }` for `use`, `submit`, `restart`, `validate` and `deploy.add` is read from the run's workspace
 *   view, unsaved edits included, and passed as `pipeline`.
 * - Results go through `toolText`, except `getService(s)` (static schemas, not redacted) and the run
 *   token of a `use`, `submit` or `deploy.run` result, which stays readable.
 */

import { Question, type RocketRideClient } from 'rocketride';

import { isEnvFile } from '../../vfs/envFiles';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { DEVELOPER_REQUIRED_GUIDANCE, isDeveloperRequiredRefusal } from '../../../tools/pipelines/developerRequired';
import { AgentTool, AgentToolkit, RefusedError, type ToolStep } from '../tools';
import type { RunRecord } from '../turn';
import { clip, isJsonObject, isWalkable, messageOf, pipelineArg, redactSecrets, requireClient, textArg, toolText, type ClientGetter, type JsonObject } from './common';
import { envRefusal } from './filesystem';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The methods that cannot work over JSON, each with the JSON way to do the job. */
const NOT_JSON: Record<string, string> = {
	pipe: 'it returns a live data pipe; send text with send(token, text)',
	sendFiles: 'it needs browser File objects; send text with send(token, text)',
	addMonitor: 'it delivers events to a callback nothing reads; poll getTaskStatus(token) instead',
	'log.openEventStream': 'it returns a live stream; read the log with log.read or log.segment',
	'database.sequelize': 'it needs a constructor; run SQL with database.query',
	'database.transaction': 'it returns a live transaction; run SQL with database.query',
};

/** The methods whose first argument may name a workspace pipeline by `filepath`. */
export const PIPELINE_METHODS = new Set(['use', 'submit', 'restart', 'validate', 'deploy.add']);

/** The methods that start a run. They take a pipeline only by `filepath`, so what runs is a file the user can see and undo, validated on save. */
const RUN_METHODS = new Set(['use', 'submit', 'restart']);

/**
 * How a status read says the control is gone: the server answers that it no longer exists
 * (task_server.control_by_id), or that it is not found. Any other failure (a dropped connection) does
 * not say the run stopped.
 */
const GONE_CONTROL = /no longer exists|not found/i;

/** The methods whose top-level `token` is the run token, kept readable. */
const RUN_TOKEN_METHODS = new Set(['use', 'submit', 'deploy.run']);

/** The methods that may run an app's own pipe by reference (`{ app: { appId, pipe, version } }`). */
const APP_REF_METHODS = new Set(['use', 'submit']);

/** The guide that documents every client method. */
const GUIDE = '.rocketride/docs/ROCKETRIDE_typescript_API.md';

/** What a cut result tells the model to do. */
const RESULT_HINT = 'ask for less, such as one item or a smaller page';

/** What a cut catalog tells the model to do. */
const CATALOG_HINT = 'getService(name) gives one service in full';

/** What a cut service schema tells the model. */
const SERVICE_HINT = 'the rest of this service is not available; validate reports what a config is missing';

/** What the model reads about the RocketRide client, joined into the prompt with the toolkit. */
const INSTRUCTIONS = `## RocketRide client

- Call any RocketRide client method with rocketride_client, named as .rocketride/docs/ROCKETRIDE_typescript_API.md names it, with its arguments in order in params, because that guide documents every method.
- Skip the guide's install, environment and connect steps, because the client is already connected and signed in as the user.
- Pass a workspace pipeline as {"filepath": "pipelines/<name>.pipe"}, because the tool reads it from the workspace, unsaved edits included.
- Credentials come from Agent Connections: a node with a credentials block takes no key in the pipeline. When a node has no usable connection, ask the user to choose one with ask_user kind "connection", passing node (its component id, such as llm_openai_1) and, optionally, agent (the pipeline's agent key, agentKey, as credentials.overview() lists it among its uses).
- Make file changes with the file tools, because they keep the editor in step and validate every .pipe save.`;

/** What the model reads about `rocketride_client`: what to pass, what is refused, one example. */
const DESCRIPTION = `Call one RocketRide client method and return its result as JSON.

- method: the method as ROCKETRIDE_typescript_API.md names it, for example "validate", "use", "getTaskStatus", "deploy.add" or "log.read".
- params: its arguments in order; leave it out when there are none.
- For use, submit, restart, validate and deploy.add, pass a workspace pipeline as {"filepath": "pipelines/<name>.pipe"}.
- For use and submit, a deployed app's own pipe runs by reference as {"app": {"appId": "<developerId>.<slug>", "pipe": "pipelines/<name>.pipe", "version": <n>}}.
- Methods that hand out credentials, the raw call and request, and the fs* store methods are refused; the error says what to use instead.
- Secret values in results show as [redacted], and long results are cut.

Example: rocketride_client { "method": "use", "params": [{ "filepath": "pipelines/chat.pipe" }] } starts the pipeline and returns its token.`;

// =============================================================================
// METHOD NAMES
// =============================================================================

/**
 * The method a call names, checked before the client is touched.
 *
 * @returns The method as the tool calls it: trimmed, with one leading `client.` dropped.
 * @throws When the name is empty, private, not a method's shape, or cannot work over JSON; the message says what to call instead.
 */
function methodName(text: string): string {
	if (!text) throw new Error(`Pass method: a client method as ${GUIDE} names it, such as "validate" or "deploy.add".`);

	const name = text.startsWith('client.') ? text.slice('client.'.length) : text;
	const segments = name.split('.');
	if (segments.some((segment) => segment.startsWith('_'))) throw new Error(`'${name}' is private to the client. Use a method from ${GUIDE}.`);
	if (segments.length > 2 || segments.includes('')) {
		throw new Error(`'${name}' is not a RocketRide client method: only account, billing, credentials, database, deploy and log hold methods of their own, as in "deploy.add".`);
	}

	if (Object.hasOwn(NOT_JSON, name)) throw new Error(`${name} can't work over JSON: ${NOT_JSON[name]}.`);
	return name;
}

/**
 * Finds the function a checked name points at, and the object it must be called on.
 *
 * @param method - A name `methodName` passed.
 * @returns The object that holds the method (the client or a sub-client) and the method.
 * @throws When the name does not resolve to a client method.
 */
function resolveMethod(client: RocketRideClient, method: string): { owner: object; fn: (...params: unknown[]) => unknown } {
	const segments = method.split('.');
	const last = segments[segments.length - 1];
	const owner = segments.length === 2 ? (client as unknown as Record<string, unknown>)[segments[0]] : client;
	const fn = typeof owner === 'object' && owner !== null && !(last in Object.prototype) ? (owner as Record<string, unknown>)[last] : undefined;
	if (typeof owner !== 'object' || owner === null || typeof fn !== 'function') {
		throw new Error(`'${method}' is not a RocketRide client method. Use a name from ${GUIDE}, such as "validate", "use" or "deploy.add".`);
	}
	return { owner, fn: fn as (...params: unknown[]) => unknown };
}

// =============================================================================
// ARGUMENTS
// =============================================================================

/**
 * The method's arguments, in order.
 *
 * @param raw - The call's `params` argument.
 * @returns The arguments; empty when none were given.
 * @throws When `params` is not an array: wrapping it would hand its fields to the wrong arguments.
 */
function paramsOf(raw: unknown): unknown[] {
	if (raw === undefined || raw === null) return [];
	if (Array.isArray(raw)) return raw;
	throw new Error(`params must be an array of the method's arguments in order, such as [{"filepath": "pipelines/chat.pipe"}] for use, or ["<projectId>", "<teamId>"] for deploy.get.`);
}

/**
 * Reads a workspace pipeline named by `filepath` and passes it as `pipeline`,
 * so the user's unsaved edits are what runs. A `use`, `submit` or `restart`
 * given an inline pipeline is refused; `use` and `submit` may name a deployed app's own pipe by
 * reference (`{ app: { appId, pipe, version } }`), which the server loads from that version. For
 * `deploy.add`, a pipe without a name or project id is refused here, before the registry sees it.
 *
 * @returns The arguments as the client takes them, and the workspace path of the file read, when one was.
 * @throws RefusedError for a `.env` file (never read); when the file cannot be read, a run is given an inline pipeline or an incomplete app reference, or `deploy.add`'s pipeline has no name or project id; the message says how to fix it.
 */
async function withPipelineFile(method: string, params: unknown[], vfs: IWorkspaceFileSystem): Promise<{ params: unknown[]; path?: string }> {
	if (!PIPELINE_METHODS.has(method) || !isJsonObject(params[0])) return { params };

	let options: JsonObject = params[0];
	let path: string | undefined;
	const { filepath, ...rest } = options;
	const inline = options.pipeline !== undefined && options.pipeline !== null;
	if (inline && RUN_METHODS.has(method)) throw new Error(`${method} runs only a pipeline saved in the workspace. Write it to pipelines/<name>.pipe with write_file, then pass {"filepath": "pipelines/<name>.pipe"} in place of "pipeline".`);
	// step: an app's pipe by reference runs what a deployed version shipped, so it needs the whole reference
	if (options.app !== undefined && options.app !== null && RUN_METHODS.has(method)) checkAppRef(method, options.app);
	if (typeof filepath === 'string' && !inline) {
		// step: spelled as the read below spells it (pipelineArg trims), so the check sees the file that is read
		const given = filepath.trim();
		// step: a .env file is never read, whatever the method, as the file tools refuse it
		if (isEnvFile(given)) throw new RefusedError(`${method} refused: ${envRefusal(given)}`);
		const read = await pipelineArg({ path: given }, vfs);
		options = { ...rest, pipeline: read.pipeline };
		path = read.path;
	}

	if (method === 'deploy.add' && isJsonObject(options.pipeline) && (options.kind === undefined || options.kind === 'pipe')) {
		const { pipeline } = options;
		const name = typeof pipeline.name === 'string' ? pipeline.name.trim() : '';
		const projectId = typeof pipeline.project_id === 'string' ? pipeline.project_id.trim() : '';
		if (!name) throw new Error('The pipeline needs a name: the registry shows it on every deploy surface. Add "name" to the pipeline, then call deploy.add again.');
		if (!projectId) throw new Error('The pipeline needs a project_id: it names the project the version belongs to. Add "project_id" to the pipeline, then call deploy.add again.');
	}
	return { params: options === params[0] ? params : [options, ...params.slice(1)], path };
}

/**
 * Checks an app pipe reference for `use` or `submit`: outside an app's own client the server needs all
 * three of `appId` (the registry id), `pipe` and `version` (a deployed version it serves the user).
 *
 * @throws When the method can't take one (restart), or a field is missing; the message says what to pass.
 */
function checkAppRef(method: string, app: unknown): void {
	if (!APP_REF_METHODS.has(method)) throw new Error(`${method} can't take an app's pipe: terminate the run and use {"app": ...} again.`);
	const shape = '{"app": {"appId": "<developerId>.<slug>", "pipe": "pipelines/<name>.pipe", "version": <n>}}';
	if (!isJsonObject(app)) throw new Error(`Pass an app's pipe as ${shape}.`);
	const { appId, pipe, version } = app;
	if (typeof appId !== 'string' || !appId.includes('.')) throw new Error(`app.appId must be the app's registry id, <developerId>.<slug>; developerStatus gives the developer id. Pass ${shape}.`);
	if (typeof pipe !== 'string' || !pipe.trim()) throw new Error(`app.pipe must be the pipe's path in the app's deployed source, such as pipelines/summarize.pipe. Pass ${shape}.`);
	if (typeof version !== 'number' || !Number.isInteger(version) || version < 1) throw new Error(`app.version must be a deployed version of the app (listDeployments lists them). Pass ${shape}.`);
}

/**
 * chat's arguments as the client takes them: the question as a `Question`, which JSON can't carry.
 * A plain string, and each string in `questions`, is a question's text. `onSSE` is a callback, so it is left out.
 *
 * @throws When the question is neither text nor an object; the message names the shape that works.
 */
function chatParams([options]: unknown[]): unknown[] {
	const given = isJsonObject(options) ? options.question : undefined;
	const data = typeof given === 'string' ? { questions: [given] } : given;
	if (!isJsonObject(options) || !isJsonObject(data)) {
		throw new Error('Pass chat one argument, {"token": ..., "question": {"questions":[{"text":"..."}]}}, with the run token from use. The question can also be plain text.');
	}
	const questions = Array.isArray(data.questions) ? data.questions.map((q) => (typeof q === 'string' ? { text: q } : q)) : data.questions;
	return [{ token: options.token, question: Question.fromDict({ ...data, questions }) }];
}

// =============================================================================
// RESULTS
// =============================================================================

/**
 * Whether a value is plain data that prints as JSON: no functions, no class
 * instances. A class instance such as a data pipe holds the client, and
 * printing it would print the client's key.
 *
 * @returns True for primitives, null, undefined, and arrays and plain objects of those.
 */
function isPlainData(value: unknown): boolean {
	if (value === null || value === undefined) return true;
	if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return true;
	return isWalkable(value) && Object.values(value).every(isPlainData);
}

/**
 * The engine's catalog as the model reads it: every service whole, without the SVG icon table,
 * which the model has no use for. The model sees the catalog's summary and peeks the services it needs.
 */
function catalogOf(result: unknown): unknown {
	if (!isJsonObject(result)) return result;
	const { icons: _icons, ...catalog } = result;
	return catalog;
}

/**
 * Turns a method's result into the text the tool returns.
 *
 * @param hide - Hides the values the run's file tools hid, before the cut.
 * @returns The result as JSON, secrets stripped and clipped, with the exceptions in the module comment.
 * @throws When the result is a live object, which cannot be shown as JSON.
 */
function resultText(method: string, result: unknown, hide: (text: string) => string): string {
	if (result === undefined) return `${method} finished with no result.`;
	if (!isPlainData(result)) throw new Error(`${method} returned a live object, which can't be shown as JSON. Call a method that returns data; ${GUIDE} lists them.`);

	// Static node metadata with no user data in it, so it is not redacted: redaction
	// would also hide the type and title of every field whose name looks secret.
	if (method === 'getServices') return clip(JSON.stringify(catalogOf(result), null, 1), CATALOG_HINT);
	if (method === 'getService') return clip(JSON.stringify(result, null, 1), SERVICE_HINT);

	if (RUN_TOKEN_METHODS.has(method) && isJsonObject(result) && typeof result.token === 'string') {
		const { token, ...rest } = result;
		return clip(hide(JSON.stringify({ token, ...redactSecrets(rest, hide) }, null, 1)), RESULT_HINT);
	}
	return toolText(result, RESULT_HINT, hide);
}

// =============================================================================
// TOOLKIT
// =============================================================================

/** The RocketRide client toolkit: one tool, `rocketride_client`, that calls any client method by the guide's name. */
export class RocketRideClientToolkit extends AgentToolkit {
	readonly name = 'rocketride-client';
	readonly instructions = INSTRUCTIONS;

	/** Returns the connected client, or null. */
	private readonly client: ClientGetter;
	/** The workspace view a `filepath` is read from. */
	private readonly vfs: IWorkspaceFileSystem;
	/** Hides the values the run's file tools hid. */
	private readonly hide: (text: string) => string;
	/** Hears each call that worked, to record the runs this conversation starts. */
	private readonly runs?: Pick<RunLedger, 'afterCall'>;

	/**
	 * Builds the toolkit.
	 *
	 * @param runs - The run ledger, when the run keeps one.
	 */
	constructor(client: ClientGetter, vfs: IWorkspaceFileSystem, hide = (text: string): string => text, runs?: Pick<RunLedger, 'afterCall'>) {
		super();
		this.client = client;
		this.vfs = vfs;
		this.hide = hide;
		this.runs = runs;
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: 'rocketride_client',
				description: DESCRIPTION,
				parameters: {
					type: 'object',
					properties: {
						method: { type: 'string', description: 'The client method as ROCKETRIDE_typescript_API.md names it, for example validate, use or deploy.add' },
						params: { type: 'array', items: {}, description: "The method's arguments in order; defaults to []" },
					},
					required: ['method'],
					additionalProperties: false,
				},
				prepare: (args) => this.prepareCall(args),
			}),
		];
	}

	/**
	 * Gets a call ready and names the exact call as the act, so the approval list rates it before the
	 * client is touched; the run makes the call.
	 * @param args - `method`, and `params` when the method takes any.
	 * @throws When the call can't be made; the message says how to fix it.
	 */
	private async prepareCall(args: Record<string, unknown>): Promise<ToolStep> {
		const method = methodName(textArg(args, 'method'));
		const given = paramsOf(args.params);
		const { owner, fn } = resolveMethod(requireClient(this.client), method);
		const { params, path } = await withPipelineFile(method, given, this.vfs);
		const clientParams = method === 'chat' ? chatParams(params) : params;
		// step: a run's act (use, submit, restart) names the file it read, so the approval list can ask when the agent wrote it; the client call carries the pipeline only
		const actParams = RUN_METHODS.has(method) && path !== undefined && isJsonObject(clientParams[0]) ? [{ ...clientParams[0], filepath: path }, ...clientParams.slice(1)] : clientParams;
		return {
			act: { name: method, params: actParams },
			run: async () => {
				let result: unknown;
				try {
					result = await fn.apply(owner, clientParams);
				} catch (err) {
					const reason = messageOf(err);
					// An organization with no developer id runs nothing: the model is
					// told what the user must do, as Play's own offer tells the user
					if (isDeveloperRequiredRefusal(err)) throw new Error(`${method} failed: ${reason}. ${DEVELOPER_REQUIRED_GUIDANCE}`);
					throw new Error(`${method} failed: ${reason}.`);
				}
				const note = await this.runs?.afterCall(method, params, result);
				const text = resultText(method, result, this.hide);
				return note ? `${text}\n${note}` : text;
			},
		};
	}
}

// =============================================================================
// RUNS — the pipeline runs this conversation started, and whether a run is one
// =============================================================================

/**
 * Says which runs this conversation started, so send, chat and tool reach them with no card, and
 * terminate and restart act on them without asking in Auto mode or with their grant on (approval.ts).
 * - A `use` the engine answers with `reused: false`, or a `submit` answered `resolved: '@spec'` and
 *   `converged: 'started'`, created a control; its status is read at once and recorded (control id,
 *   project_id, source, startTime, scope, conversation). A `deploy.run`, and a submit by name, is
 *   never recorded: its control may be anyone's.
 * - Ownership is the control id alone: ids are random and never reused, while a control's startTime
 *   changes when its engine restarts or wakes from idle. Before a send, chat or tool goes free, and
 *   right before an unasked terminate or restart, `recheck` reads the status again: the control must
 *   still answer, in the scope it started in.
 * - An edited spec starts a NEW control (the old one lives until its idle ttl), so a fresh control for
 *   a project and source this conversation ran in an earlier turn supersedes that one, which is
 *   terminated through the approvals when they let it through without a card (else it stays up and the
 *   model is told). A control this turn started is never superseded automatically.
 * Records live in the session file, so a reloaded conversation still owns its runs.
 */

// =============================================================================
// TYPES
// =============================================================================

/** The run a call names: its token, or for restart, its project and source (and a team for a team's deployed run), or a pipe address. */
export interface RunTarget {
	token?: string;
	projectId?: string;
	source?: string;
	teamId?: string;
	/** A pipe address the server resolves (submit by name): it can answer with any run, so it is never this conversation's. */
	address?: string;
}

/** The run restart({ token, projectId, source, teamId }) names. */
export function restartTarget(o: unknown): RunTarget {
	if (!isJsonObject(o)) return {};
	const pick = (value: unknown): string | undefined => (typeof value === 'string' && value ? value : undefined);
	return { token: pick(o.token), projectId: pick(o.projectId), source: pick(o.source), teamId: pick(o.teamId) };
}

/** The run send(token, ...) and terminate(token) name. */
export function byToken(token: unknown): RunTarget {
	return { token: typeof token === 'string' && token ? token : undefined };
}

/** What the approvals ask about runs. */
export interface RunOwnership {
	/**
	 * The record of the run a call targets, when this conversation started it.
	 *
	 * @returns The record, or undefined for a run started elsewhere or not verified.
	 */
	owned(target: RunTarget): RunRecord | undefined;
	/**
	 * Reads the run's status again, before a call on the run goes without a card.
	 *
	 * @param record - The record approve() found.
	 * @returns null when the run is still the one recorded, else why not.
	 */
	recheck(record: RunRecord): Promise<string | null>;
}

/** What the ledger needs from its run. */
export interface RunLedgerOptions {
	/** The real client, for status reads. */
	client: ClientGetter;
	/** The scope the run started in ('' for the user's own files). */
	scopeKey: string;
	/** The host's scope now: a team switch changes it. */
	currentScope: () => string;
	/** The conversation (session id). */
	conversationId: string;
	/**
	 * Stops a superseded run through the approvals, never with a card (Approvals.runUnasked on a
	 * `terminate` act): true once it ran, false when the approvals would ask or refuse. Absent: no
	 * superseded run is stopped, and the model is told it is still up.
	 */
	terminate?: (token: string) => Promise<boolean>;
}

// =============================================================================
// THE LEDGER
// =============================================================================

/** One run's view of the conversation's runs. */
export class RunLedger implements RunOwnership {
	/** The records this run added, in order. */
	readonly started: RunRecord[] = [];

	/**
	 * @param records - The conversation's records; the ledger adds to and refreshes this array in place.
	 * @param o - The client, the scopes and the conversation.
	 */
	constructor(
		readonly records: RunRecord[],
		private readonly o: RunLedgerOptions
	) {}

	owned(target: RunTarget): RunRecord | undefined {
		// a team's deployed run, or a run an address resolves to, is never one this conversation started with use
		if (target.teamId || target.address) return undefined;
		// the control id alone: a project and source can name another control (restart needs the id anyway)
		return target.token ? this.records.find((r) => r.token === target.token) : undefined;
	}

	async recheck(record: RunRecord): Promise<string | null> {
		if (this.o.currentScope() !== record.scopeKey) return 'the workspace switched to another team since it started';
		try {
			await this.status(record.token);
		} catch (err) {
			return `its status could not be read (${messageOf(err)})`;
		}
		return null;
	}

	/**
	 * Hears a rocketride_client call that worked: a fresh `use` or `submit` is recorded (and stops the
	 * earlier control it supersedes), and a restart refreshes the record of the run it named.
	 *
	 * @returns A note for the model when an earlier run was stopped, else undefined.
	 */
	async afterCall(method: string, params: readonly unknown[], result: unknown): Promise<string | undefined> {
		if (method === 'use' || method === 'submit') return this.recordStart(result);
		if (method === 'restart') {
			const record = this.owned(restartTarget(params[0]));
			if (record) await this.refresh(record);
		}
		return undefined;
	}

	/**
	 * Records a control that `use`, or a `submit` of a pipeline, created, from a status read. An
	 * earlier control this conversation started in an EARLIER turn for the same project and source is
	 * superseded: the engine never applies an edited spec to it, and it would live on until its idle
	 * ttl, so it is terminated through the approvals and its record dropped. In Auto, or with the runStops
	 * grant, that happens with no card even when the user has attached to the earlier run since; the note
	 * and the grant's description say so. A control started in this turn is never superseded: two runs of
	 * edited copies in one turn must not stop each other.
	 *
	 * @returns A note naming the runs stopped, and those left up, or undefined.
	 */
	private async recordStart(result: unknown): Promise<string | undefined> {
		if (!isJsonObject(result) || typeof result.token !== 'string') return undefined;
		if (result.reused !== false && !(result.resolved === '@spec' && result.converged === 'started')) return undefined;
		const { token } = result;
		let record: RunRecord;
		try {
			const status = await this.status(token);
			record = { token, projectId: status.project_id, source: status.source, startTime: status.startTime, scopeKey: this.o.scopeKey, conversationId: this.o.conversationId };
		} catch (err) {
			console.log(`[agent] run ${token} started, but its status could not be read, so it is not recorded as this conversation's: ${messageOf(err)}`);
			return undefined;
		}
		// step: only an earlier turn's run of the same pipeline is superseded; this turn's are left alone
		const superseded = this.records.filter((r) => r.token !== token && r.projectId === record.projectId && r.source === record.source && r.scopeKey === record.scopeKey && !this.started.includes(r));
		const at = this.records.findIndex((r) => r.token === token);
		if (at >= 0) this.records.splice(at, 1);
		this.records.push(record);
		this.started.push(record);
		const { gone, kept } = await this.terminateSuperseded(superseded);
		const notes: string[] = [];
		if (gone.length) notes.push(`Stopped this conversation's earlier run of the same pipeline (${gone.join(', ')}), even if the user had attached to it since; the new run replaces it, so use its token from now on.`);
		if (kept.length) notes.push(`This conversation's earlier run of the same pipeline is still up (${kept.join(', ')}); the new run replaces it, so stop the old one with terminate when you no longer need it.`);
		return notes.length ? notes.join(' ') : undefined;
	}

	/**
	 * Terminates earlier controls this conversation started, through the approvals with no card, and
	 * drops their records. One whose terminate fails is dropped only when its status read says it is gone
	 * (GONE_CONTROL); one the approvals would ask about, one that still answers, and one whose status can't
	 * be read keep their records.
	 *
	 * @returns The control ids that are gone now, and those left up.
	 */
	private async terminateSuperseded(old: RunRecord[]): Promise<{ gone: string[]; kept: string[] }> {
		const gone: string[] = [];
		const kept: string[] = [];
		const terminate = this.o.terminate;
		for (const record of old) {
			try {
				// step: Ask mode without the runStops grant would need a card, so the run is left up and the model told
				if (!terminate || !(await terminate(record.token))) {
					kept.push(record.token);
					continue;
				}
			} catch (err) {
				// step: a control the server says no longer exists is gone already; one that still answers, or whose
				// status could not be read for another reason (a dropped connection), leaves it recorded and up
				const gone = await this.status(record.token).then(
					() => false,
					(statusErr: unknown) => GONE_CONTROL.test(messageOf(statusErr))
				);
				if (!gone) {
					console.log(`[agent] the superseded run ${record.token} could not be confirmed stopped: ${messageOf(err)}`);
					kept.push(record.token);
					continue;
				}
			}
			const at = this.records.indexOf(record);
			if (at >= 0) this.records.splice(at, 1);
			gone.push(record.token);
		}
		return { gone, kept };
	}

	/** Refreshes a record after a restart; one whose status cannot be read stays as it was, and its recheck then fails. */
	private async refresh(record: RunRecord): Promise<void> {
		try {
			const status = await this.status(record.token);
			Object.assign(record, { projectId: status.project_id, source: status.source, startTime: status.startTime });
		} catch (err) {
			console.log(`[agent] run ${record.token} restarted, but its status could not be read: ${messageOf(err)}`);
		}
	}

	/** The run's status, from the real client. */
	private status(token: string): ReturnType<RocketRideClient['getTaskStatus']> {
		const client = this.o.client();
		if (!client) return Promise.reject(new Error('not connected'));
		return client.getTaskStatus(token);
	}
}
