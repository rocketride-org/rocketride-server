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
 *   view, unsaved edits included, and passed as `pipeline`. A `deploy.add` with `deployTo` sends the saved
 *   pipeline and its README as the zip the server needs to make it live, packed by the host (`packPipe`).
 * - Results go through `toolText`, except `getService(s)` (static schemas, not redacted) and the run
 *   token of a `use`, `submit` or `deploy.run` result, which stays readable. A media item an answer
 *   holds inline keeps everything but its bytes (withoutMediaBytes).
 * - A call the server refuses only because its uses wait for their owners' answers asks the user
 *   through the conversation's consent dialog (`allow`), and is made once more when they allowed it.
 */

import { Question, type ConsentQuestion, type RocketRideClient } from 'rocketride';

import { isEnvFile } from '../../vfs/envFiles';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { consentQuestionOf, refusalDialogOf } from '../../../tools/pipelines/authRequired';
import { DEVELOPER_REQUIRED_GUIDANCE, isDeveloperRequiredRefusal } from '../../../tools/pipelines/developerRequired';
import { MEDIA_KINDS } from '../model';
import { AgentTool, AgentToolkit, RefusedError, type ToolStep } from '../tools';
import type { RunRecord } from '../turn';
import { clip, isJsonObject, isWalkable, messageOf, pipelineArg, redactSecrets, requireClient, textArg, toolText, unwrap, workspacePath, type ClientGetter, type JsonObject } from './common';
import { envRefusal } from './filesystem';
import { readPipelineMedia } from './media';
import { AGENT_TRACE_LEVEL, requestTrace, tracedWires } from './runTrace';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The methods that cannot work over JSON, each with the JSON way to do the job. */
const NOT_JSON: Record<string, string> = {
	pipe: 'it returns a live data pipe; send text with send(token, text)',
	sendFiles: 'it needs browser File objects; send text with send(token, text), or ask the user to drop the file into the pipeline\'s Playground',
	addMonitor: 'it delivers events to a callback nothing reads; poll getTaskStatus(token) instead',
	'log.openEventStream': 'it returns a live stream; read the log with log.read or log.segment',
	'database.sequelize': 'it needs a constructor; run SQL with database.query',
	'database.transaction': 'it returns a live transaction; run SQL with database.query',
};

/** The methods whose first argument may name a workspace pipeline by `filepath`. */
export const PIPELINE_METHODS = new Set(['use', 'submit', 'restart', 'validate', 'deploy.add']);

/** The methods that start a run. They take a pipeline only by `filepath`, so what runs is a file the user can see and undo, validated on save. */
export const RUN_METHODS = new Set(['use', 'submit', 'restart']);

/**
 * What a rocketride_client call, as the model planned it, does to a run, for the order of a wave (wave/loop.ts): a
 * `request` sends into a run (requestRun), a `start` may put a pipeline on a run of this conversation's (use,
 * restart, a submit that starts one: submitStartsPipeline). A submit by name puts no pipeline on any run, so it is
 * neither.
 *
 * @param method - The planned `method`, `client.` prefix allowed.
 * @param params - The planned `params`.
 * @returns The role, or undefined for any other call.
 */
export function runRole(method: unknown, params: unknown): 'start' | 'request' | undefined {
	const name = plannedMethod(method);
	const planned: readonly unknown[] = Array.isArray(params) ? params : [];
	if (requestRun(name, planned)) return 'request';
	if (name === 'submit') return submitStartsPipeline(planned[0]) ? 'start' : undefined;
	return RUN_METHODS.has(name) ? 'start' : undefined;
}

/** A planned `method` as the toolkit reads it (textArg trims, methodName takes `client.` off), so "use " is `use` too. */
export function plannedMethod(method: unknown): string {
	return String(method).trim().replace(/^client\./, '');
}

/** The methods whose top-level `token` is the run token, kept readable. */
const RUN_TOKEN_METHODS = new Set(['use', 'submit', 'deploy.run']);

/** The methods that may run an app's own pipe by reference (`{ app: { appId, pipe, version } }`). */
const APP_REF_METHODS = new Set(['use', 'submit']);

/** The guide that documents every client method. */
const GUIDE = '.rocketride/docs/ROCKETRIDE_typescript_API.md';

/** What the model reads when the user closed the consent dialog of a refused run without allowing it; the finish rule knows the call by it. */
export const NOT_ALLOWED = 'the user did not allow the run to use their connections, so nothing ran. Do not start it again unless they ask';

/** What a cut result tells the model to do. */
const RESULT_HINT = 'ask for less, such as one item or a smaller page';

/** What a cut catalog tells the model to do. */
const CATALOG_HINT = 'getService(name) gives one service in full';

/** What a cut service schema tells the model. */
const SERVICE_HINT = 'the rest of this service is not available; validate reports what a config is missing';

/** What the model reads about the RocketRide client, joined into the prompt with the toolkit. */
const INSTRUCTIONS = `## RocketRide client

- Call any RocketRide client method with rocketride_client, with its arguments in order in params. The Guides section shows the common calls; .rocketride/docs/ROCKETRIDE_typescript_API.md documents the rest.
- Skip the guide's install, environment and connect steps, because the client is already connected and signed in as the user.
- Pass a workspace pipeline as {"filepath": "pipelines/<id>/<id>.pipe"}, because the tool reads it from the workspace, unsaved edits included.
- A node with a credentials block names its connection in its config as "connection": "<name>" and takes no key in the pipeline. When validate or a refused run says a node's connection is missing or cannot serve it, ask the user with ask_user kind "connection", passing node (its component id, such as llm_openai_1), type (its connection type) and name (the name the node gives).
- credentials.create, credentials.update and credentials.delete always stop for the user's OK.
- A send or chat to a run you started can end with "Trace of this request": what each step received and which wired inputs received nothing. Read it before you change anything, and when the answer is empty or wrong, fix the first step that received nothing. For the content itself, start the run with "pipelineTraceLevel": "full".
- An open app may be running its own pipelines. To test one of those, start your own copy: use with its filepath and "token": "<project_id>-test", then terminate that copy. The app's run goes on beside it, so never stop it, or ask the user to, for a test.
- Make file changes with the file tools, because they keep the editor in step and validate every .pipe save.`;

/** What the model reads about `rocketride_client`: what to pass, what is refused, one example. */
const DESCRIPTION = `Call one RocketRide client method and return its result as JSON.

- method: the method as ROCKETRIDE_typescript_API.md names it, for example "validate", "use", "getTaskStatus", "deploy.add" or "log.read".
- params: its arguments in order; leave it out when there are none.
- For use, submit, restart, validate and deploy.add, pass a workspace pipeline as {"filepath": "pipelines/<id>/<id>.pipe"}.
- To give a run its input: for a chat source, {"method": "chat", "params": [{"token": "<run token>", "question": "<text>"}]}; for a webhook or dropper source, {"method": "send", "params": ["<run token>", "<text>"]}.
- Deploy a pipeline in one call: {"method": "deploy.add", "params": [{"filepath": "pipelines/<id>/<id>.pipe", "deployTo": "@me"}]} stores a version and makes it live. To go live it needs a real README named in its store block, so write pipelines/<id>/README.md first. deploy.addPipe and deploy.createPipe need a local disk and fail here.
- For use and submit, a deployed app's own pipe runs by reference as {"app": {"appId": "<developerId>.<slug>", "pipe": "pipelines/<name>.pipe", "version": <n>}}.
- Methods that hand out credentials, the raw call and request, and the fs* store methods are refused; the error says what to use instead.
- Secret values in results show as [redacted], and long results are cut.

Example: rocketride_client { "method": "use", "params": [{ "filepath": "pipelines/chat/chat.pipe" }] } starts the pipeline and returns its token.`;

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

/** The host's pipeline packer (`AgentHost.packPipe`): the pipeline as it goes into the zip, and the zip. */
type PackPipe = (path: string) => Promise<{ pipeline: JsonObject; data: Uint8Array }>;

/**
 * Reads a workspace pipeline named by `filepath` and passes it as `pipeline`,
 * so the user's unsaved edits are what runs. A `use`, `submit` or `restart`
 * given an inline pipeline is refused; `use` and `submit` may name a deployed app's own pipe by
 * reference (`{ app: { appId, pipe, version } }`), which the server loads from that version. For
 * `deploy.add`, a pipe with no name or project id is refused here, before the registry sees it; so is one
 * given `deployTo` that is inline, since the server would not make it live. One that passes with
 * `deployTo` is sent as the host packs it (`pack`): the saved file with its README, zipped.
 *
 * @returns The arguments as the client takes them, and the workspace path of the file read, when one was.
 * @throws RefusedError for a `.env` file (never read); when the file cannot be read, a run is given an inline pipeline or an incomplete app reference, or `deploy.add` is given a pipeline it refuses; the message says how to fix it.
 */
async function withPipelineFile(method: string, params: unknown[], vfs: IWorkspaceFileSystem, pack?: PackPipe): Promise<{ params: unknown[]; path?: string }> {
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

	if (method === 'deploy.add' && isJsonObject(options.pipeline) && (options.kind ?? 'pipe') === 'pipe') {
		const { pipeline } = options;
		const name = typeof pipeline.name === 'string' ? pipeline.name.trim() : '';
		const projectId = typeof pipeline.project_id === 'string' ? pipeline.project_id.trim() : '';
		if (!name) throw new Error('The pipeline needs a name: the registry shows it on every deploy surface. Add "name" to the pipeline, then call deploy.add again.');
		if (!projectId) throw new Error('The pipeline needs a project_id: it names the project the version belongs to. Add "project_id" to the pipeline, then call deploy.add again.');
		// step: only going live needs the README (the server refuses a deployTo without one); an add that only stores goes as it is
		if (options.deployTo) {
			if (path === undefined) throw new Error('deploy.add with deployTo takes a pipeline saved in the workspace, because its README is uploaded with it. Write both to pipelines/<id>/, then pass {"filepath": "pipelines/<id>/<id>.pipe"} in place of "pipeline".');
			if (!pack) throw new Error('Nothing was stored: deploy.add with deployTo is not available here, because this host cannot pack a pipeline with its README.');
			// step: the packer sends the saved file, so text an open editor has not saved would be left out
			if (vfs.isDirty(path)) throw new Error(`Nothing was stored: ${path} has unsaved changes in an open editor, and deploy.add with deployTo sends the saved file. Ask the user to save it, then call deploy.add again.`);
			options = { ...options, ...(await pack(path)) };
		}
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

	const shown = withoutMediaBytes(result);
	if (RUN_TOKEN_METHODS.has(method) && isJsonObject(shown) && typeof shown.token === 'string') {
		const { token, ...rest } = shown;
		return clip(hide(JSON.stringify({ token, ...redactSecrets(rest, hide) }, null, 1)), RESULT_HINT);
	}
	return toolText(shown, RESULT_HINT, hide);
}

/** What stands in a tool result for an answer's inline media bytes. */
function bytesLeftOut(chars: number): string {
	return `[${chars} characters of base64 left out: ask without mediaReturn "inline" to get the item as a stored file's path]`;
}

/**
 * A run's result with the inline bytes of every media item in its answers left out: an image, audio or
 * video item the node returned inline (`data`, base64) keeps its type and anything else it holds, so the
 * model learns what came back without the bytes reaching a tool result. Anything else is returned as it is.
 */
function withoutMediaBytes(result: unknown): unknown {
	if (!isJsonObject(result) || !Array.isArray(result.answers)) return result;
	const answers = result.answers.map((entry: unknown) => {
		if (!isJsonObject(entry) || !Array.isArray(entry.answer)) return entry;
		const items = entry.answer.map((item: unknown) => {
			if (!isJsonObject(item) || !MEDIA_KINDS.some((kind) => kind === item.type) || !isJsonObject(item.value) || typeof item.value.data !== 'string') return item;
			return { ...item, value: { ...item.value, data: bytesLeftOut(item.value.data.length) } };
		});
		return { ...entry, answer: items };
	});
	return { ...result, answers };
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
	private readonly runs?: Pick<RunLedger, 'afterCall' | 'owned'>;
	/** Asks the user the consent question a refused run carries; resolves true once they allowed it. */
	private readonly allow?: (question: ConsentQuestion) => Promise<boolean>;
	/** Gives the running call one more use of the checked client once the user allowed it (the run's approvals). */
	private readonly renew?: (method: string, params: readonly unknown[]) => boolean;
	/** Packs a saved pipeline with its README for a `deploy.add` that goes live (the host's packer). */
	private readonly pack?: PackPipe;

	/**
	 * Builds the toolkit.
	 *
	 * @param runs - The run ledger, when the run keeps one.
	 * @param allow - Asks the user a refused run's consent question, when the conversation can show it; without it the refusal is the call's failure.
	 * @param renew - The run's approvals' renew, so the retry of an asked call the user allowed passes the checked client.
	 * @param pack - The host's pipeline packer (`host.packPipe`); without it a `deploy.add` with `deployTo` is refused.
	 */
	constructor(client: ClientGetter, vfs: IWorkspaceFileSystem, hide = (text: string): string => text, runs?: Pick<RunLedger, 'afterCall' | 'owned'>, allow?: (question: ConsentQuestion) => Promise<boolean>, renew?: (method: string, params: readonly unknown[]) => boolean, pack?: PackPipe) {
		super();
		this.client = client;
		this.vfs = vfs;
		this.hide = hide;
		this.runs = runs;
		this.allow = allow;
		this.renew = renew;
		this.pack = pack;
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
		const { params, path } = await withPipelineFile(method, given, this.vfs, this.pack);
		const version = path === undefined ? undefined : this.vfs.version(path);
		const shaped = method === 'chat' ? chatParams(params) : params;
		// step: a run the agent starts records its flow, so each answer can say what every step received
		const clientParams = method === 'use' && isJsonObject(shaped[0]) && isJsonObject(shaped[0].pipeline) && shaped[0].pipelineTraceLevel === undefined ? [{ ...shaped[0], pipelineTraceLevel: AGENT_TRACE_LEVEL }, ...shaped.slice(1)] : shaped;
		// step: a run's act (use, submit, restart) names the file it read, so the approval list can ask when the agent wrote it; the client call carries the pipeline only
		const actParams = RUN_METHODS.has(method) && path !== undefined && isJsonObject(clientParams[0]) ? [{ ...clientParams[0], filepath: path }, ...clientParams.slice(1)] : clientParams;
		return {
			act: { name: method, params: actParams },
			run: async () => {
				// step: read before the call, since another request to the run may move the log position while this one is out
				const into = requestRun(method, clientParams);
				const run = into && this.runs?.owned(into);
				const from = run?.logSeq;
				const result = await this.call(method, clientParams, () => fn.apply(owner, clientParams));
				// step: a file saved since it was read is not what the run loaded, so the run is recorded as a run of no file
				const unsaved = (): boolean => path === undefined || this.vfs.version(path) === version;
				await this.runs?.afterCall(method, unsaved() ? actParams : clientParams, result, unsaved);
				return resultText(method, result, this.hide) + (await this.traceNote(run, from, result));
			},
		};
	}

	/**
	 * The account of the request a `send`, `chat` or submit by token made to a run this conversation started with a trace
	 * (a `tool` call answers with no trace id, so it gets none):
	 * what each step received, what failed and which wired inputs stayed empty (runTrace.ts).
	 *
	 * @param run - The run the request went to, when it is this conversation's.
	 * @param from - Where the run's log stood before the request.
	 * @returns The account, set off from the result, or '' when there is none.
	 */
	private async traceNote(run: RunRecord | undefined, from: number | undefined, result: unknown): Promise<string> {
		const client = this.client();
		if (!run?.wires || !client || !isJsonObject(result) || typeof result.traceId !== 'string') return '';
		// hide goes in with the request: the account cuts its errors and values, and a value is hidden before its cut
		return this.hide(await requestTrace(client, run, result.traceId, from, undefined, this.hide));
	}

	/**
	 * Makes a prepared call. A run the server refused only because its uses wait for their owners'
	 * answers asks the user the question it carries (the conversation shows the consent dialog), and
	 * is made once more when they allowed it: the answer renews the call's approval for that one retry.
	 *
	 * @param method - The method, for the failure's words.
	 * @param params - The call's arguments, as the client gets them.
	 * @param make - Makes the call.
	 * @returns The call's result.
	 * @throws When the call fails, is refused again, or the user did not allow the run; the message says which.
	 */
	private async call(method: string, params: readonly unknown[], make: () => unknown): Promise<unknown> {
		try {
			return await make();
		} catch (err) {
			const question = this.allow && refusalDialogOf(err) === 'consent' ? consentQuestionOf(err) : null;
			if (!question || !this.allow) throw callFailure(method, err);
			if (!(await this.allow(question))) throw new Error(`${method} failed: ${NOT_ALLOWED}.`);
			this.renew?.(method, params);
			try {
				return await make();
			} catch (again) {
				throw callFailure(method, again);
			}
		}
	}
}

/**
 * What the model reads when a call failed.
 *
 * @param method - The method.
 * @param err - What the call threw.
 * @returns `<method> failed: <reason>.`, with what the user must do when their organization has no developer id, and what the model must do when a version has no real README.
 */
function callFailure(method: string, err: unknown): Error {
	const reason = messageOf(err);
	// An organization with no developer id runs nothing: the model is
	// told what the user must do, as Play's own offer tells the user
	if (isDeveloperRequiredRefusal(err)) return new Error(`${method} failed: ${reason}. ${DEVELOPER_REQUIRED_GUIDANCE}`);
	// step: the server's README refusal (pipe_bundle.py readme_refusal) names doors this agent and its user may not have, so say what works here
	if (reason.includes("can't go live without a README")) return new Error(`${method} failed: ${reason}. From here, do it yourself: write a real README.md beside the .pipe, name it in the store block, then call deploy.add with its filepath and deployTo. A stored version never gains a README, so that makes a new one.`);
	return new Error(`${method} failed: ${reason}.`);
}

// =============================================================================
// RUNS — the pipeline runs this conversation started, and whether a run is one
// =============================================================================

/**
 * Says which runs this conversation acts on as its own, so send, chat and tool reach them with no card,
 * and terminate and restart act on them without asking in Auto mode or with their grant on (approval.ts).
 * - A `use`, or a `submit` that sent a pipeline (a workspace file, or an app's pipe by reference), is
 *   recorded from a status read right after it (control id, project_id, source, startTime, scope,
 *   conversation) when its reply names a control that is this conversation's: one the call created
 *   (`converged: 'started'`), one already in the records, or one the user let the call put its pipeline
 *   on (`adopt`, from the approval of a call that lands on a live run this conversation did not start).
 * - The server answers a control that already served the caller with `converged: 'none'` (and a `use`
 *   with `reused: true`), whether it restarted it in place with the pipeline sent or attached to it as it
 *   runs (an identical pipeline, or `useExisting`); the reply does not say which. So a control outside
 *   the records that no approval adopted is never recorded from such a reply. A `deploy.run`, and a
 *   submit by name, is never recorded: what serves a name may be a run someone else started.
 * - Ownership is the control id alone: ids are random and never reused, while a control's startTime
 *   changes when its engine restarts or wakes from idle. Before a send, chat or tool goes free, and
 *   right before an unasked terminate or restart, `recheck` reads the status again: the control must
 *   still answer, in the scope it started in.
 * - A caller has one control per pipe, and a pipeline sent again with changes restarts it in place
 *   under the same token, so a reply replaces the record of its own token and leaves every other
 *   record as it is. Nothing is stopped for the agent: a run stops when it is terminated or its idle
 *   ttl ends.
 * - A record says whether the run's pipeline holds a media node (`media`, read from the pipeline the call
 *   sent, or from the run's control when it sent none): every request into such a run counts as a
 *   generate_media call (approval.ts, MEDIA_CAP), so a run cannot carry generations past the cap. Only this
 *   conversation's calls set it: a restart by anyone else (the user's Play, an app's code) is not seen, and the
 *   mark stays what the conversation's last call left.
 * Records live in the session file, so a reloaded conversation still owns its runs.
 */

// =============================================================================
// TYPES
// =============================================================================

/** Whether a pipeline has no response node, so a run of it that worked replies with nothing: one that only stores, or sends on. */
function repliesNothing(pipeline: JsonObject): boolean {
	const { components } = unwrap(pipeline);
	return Array.isArray(components) && components.length > 0 && !components.some((c) => isJsonObject(c) && /(^|\.)response(_|$)/i.test(String(c.provider)));
}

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

/**
 * Whether a submit's options start a pipeline, rather than send their data into a run the server already has: they
 * carry one (a workspace file: `filepath` as the model plans it, read into `pipeline` before the call; or an app's
 * pipe by reference, `app`) and name no run by `name` or `token`.
 */
function submitStartsPipeline(o: unknown): boolean {
	if (!isJsonObject(o) || o.token !== undefined || (o.name !== undefined && o.name !== null)) return false;
	return typeof o.filepath === 'string' || isJsonObject(o.pipeline) || isJsonObject(o.app);
}

/** The run chat({ token, ... }) names. */
export function optionsRun([o]: readonly unknown[]): RunTarget {
	return byToken(isJsonObject(o) ? o.token : undefined);
}

/** The run tool({ address, token }) acts on: the client sends `address ?? token`, so an address beside a token wins. */
export function toolRun([o]: readonly unknown[]): RunTarget {
	return byToken(isJsonObject(o) ? (o.address ?? o.token) : undefined);
}

/**
 * The run a call sends a request into, and so into its nodes: send's token, chat's and tool's run, and a submit by
 * token (its data goes to the running pipeline as send's does). The one list of requests: the approvals rate and
 * hold them by it (approval.ts), the wave orders them (runRole), the ledger never takes one for a start (afterCall),
 * and a request's trace and test run are read for the run it names.
 *
 * @returns The run, with no token when the call names none (a chat by name); undefined for any other call.
 */
export function requestRun(method: string, params: readonly unknown[]): RunTarget | undefined {
	const [o] = params;
	if (method === 'send') return byToken(o);
	if (method === 'chat') return optionsRun(params);
	if (method === 'tool') return toolRun(params);
	return method === 'submit' && isJsonObject(o) && o.token !== undefined ? byToken(o.token) : undefined;
}

/** The workspace file a use, submit or restart names in its options, spelled as its read spells it (`./pipelines/a.pipe` is `pipelines/a.pipe`); undefined for an app's own pipe, and for a path the read refuses. */
export function fileOf(o: unknown): string | undefined {
	if (!isJsonObject(o) || typeof o.filepath !== 'string') return undefined;
	try {
		return workspacePath(o.filepath.trim());
	} catch {
		return undefined;
	}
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
	/**
	 * The user let a call put its pipeline on a live run this conversation did not start: while the call
	 * runs, a reply that names that run records it as this conversation's.
	 *
	 * @param token - The run's control id.
	 * @returns Ends the adoption; called once the call settled, whatever its outcome.
	 */
	adopt(token: string): () => void;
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
}

// =============================================================================
// THE LEDGER
// =============================================================================

/** One run's view of the conversation's runs. */
export class RunLedger implements RunOwnership {
	/** The records this run added, in order. */
	readonly started: RunRecord[] = [];
	/** The runs calls still running were let put their pipeline on (adopt), each with how many such calls hold it. */
	private readonly adopted = new Map<string, number>();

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

	adopt(token: string): () => void {
		this.adopted.set(token, (this.adopted.get(token) ?? 0) + 1);
		let held = true;
		return () => {
			if (!held) return;
			held = false;
			const left = (this.adopted.get(token) ?? 1) - 1;
			if (left > 0) this.adopted.set(token, left);
			else this.adopted.delete(token);
		};
	}

	/**
	 * Hears a rocketride_client call that worked: a `use`, or a `submit` that sent a pipeline, is recorded
	 * when its reply names a control that is this conversation's (recordStart), and a restart refreshes the
	 * record of the run it named.
	 *
	 * @param unsaved - Whether the file the call read is still as it read it (recordStart).
	 */
	async afterCall(method: string, params: readonly unknown[], result: unknown, unsaved: () => boolean = () => true): Promise<void> {
		if (method === 'use' || (method === 'submit' && submitStartsPipeline(params[0]))) return this.recordStart(result, params[0], unsaved);
		if (method === 'restart') {
			const record = this.owned(restartTarget(params[0]));
			if (record) await this.refresh(record, params[0]);
		}
	}

	/**
	 * Records the control a call's reply names, from a status read, when it is this conversation's: one the
	 * call created (`converged: 'started'`), one already recorded (restarted in place, or attached as it
	 * runs: the reply does not say which, and either way the record is read again), or one adopted for the
	 * call. A record of the same token is replaced; every other record stays as it is. The wires are kept only
	 * for a run known to record a trace: a run the call attached to keeps the level it was started with. A run
	 * that ignored the pipeline sent goes on running another one, so it is no run of the file. When the status
	 * cannot be read, no record is written, and a record of the same token keeps its fields but takes the media mark
	 * of what the run now runs, so a failed read never leaves a run that now makes media unmarked.
	 *
	 * @param options - The call's first argument, as its act names it: with the `filepath` it read.
	 * @param unsaved - Whether that file is still as the call read it. Asked again once the status is read: a save
	 *   that lands in that wait finds no record to take the file off.
	 */
	private async recordStart(result: unknown, options: unknown, unsaved: () => boolean): Promise<void> {
		if (!isJsonObject(result) || typeof result.token !== 'string') return;
		const { token } = result;
		const earlier = this.owned(byToken(token));
		if (result.converged !== 'started' && !this.adopted.has(token) && !earlier) return;
		const ignored = Array.isArray(result.ignored) && result.ignored.includes('pipeline');
		const path = ignored ? undefined : fileOf(options);
		const wires = ignored ? earlier?.wires : result.converged === 'started' || earlier?.wires ? tracedWires(options) : undefined;
		// step: a run that ignored the pipeline sent goes on running its own, so that one says whether it makes media
		const sent = !ignored && isJsonObject(options) && isJsonObject(options.pipeline) ? options.pipeline : undefined;
		// step: makesMedia never throws (a read it cannot make says media), so the mark is known whether or not the status is
		const [status, media] = await Promise.all([this.status(token).catch((err: unknown) => new Error(messageOf(err))), this.makesMedia(token, sent)]);
		if (status instanceof Error) {
			// step: the call reached the recorded run, which may now run another pipeline: its mark is what it runs now, so a failed read never lifts the cap
			if (earlier) {
				if (media) earlier.media = true;
				else delete earlier.media;
			}
			console.log(`[agent] run ${token} answered, but its status could not be read, so no new record of it is written${earlier ? '; its record takes the media mark of what it runs now' : ''}: ${status.message}`);
			return;
		}
		const record: RunRecord = { token, projectId: status.project_id, source: status.source, startTime: status.startTime, scopeKey: this.o.scopeKey, conversationId: this.o.conversationId, path: unsaved() ? path : undefined, wires, logSeq: earlier?.logSeq, ...(media ? { media } : {}), ...(sent && repliesNothing(sent) ? { silent: true } : {}) };
		// step: the token's earlier record, from this turn or an earlier one, gives way to the new one
		const replace = (records: RunRecord[]): void => {
			const at = records.findIndex((r) => r.token === token);
			if (at >= 0) records.splice(at, 1);
			records.push(record);
		};
		replace(this.records);
		replace(this.started);
	}

	/**
	 * Refreshes a record after a restart, which keeps the run's trace level, and its pipeline when it sent none; one
	 * whose status cannot be read stays as it was, and its recheck then fails. A pipeline sent says again whether the
	 * run makes media.
	 */
	private async refresh(record: RunRecord, options: unknown): Promise<void> {
		if (isJsonObject(options) && isJsonObject(options.pipeline)) {
			record.path = fileOf(options);
			record.silent = repliesNothing(options.pipeline) || undefined;
			if (record.wires) record.wires = tracedWires({ pipelineTraceLevel: AGENT_TRACE_LEVEL, ...options });
			if (await this.makesMedia(record.token, options.pipeline)) record.media = true;
			else delete record.media;
		}
		try {
			const status = await this.status(record.token);
			Object.assign(record, { projectId: status.project_id, source: status.source, startTime: status.startTime });
		} catch (err) {
			console.log(`[agent] run ${record.token} restarted, but its status could not be read: ${messageOf(err)}`);
		}
	}

	/**
	 * Whether a run's pipeline holds a node that may make media (media.ts readPipelineMedia): the pipeline the call
	 * sent, else the one the run's control holds (an app's pipe by reference sends none, and a run that ignored the
	 * pipeline sent runs its own). A pipeline with no component holds none, and the services list is not read for it.
	 * A pipeline or a services list that cannot be read counts as holding one, so a failed read never lifts the cap;
	 * this never throws.
	 *
	 * @param sent - The pipeline the call sent and the run took; undefined when there is none.
	 */
	private async makesMedia(token: string, sent: JsonObject | undefined): Promise<boolean> {
		const client = this.o.client();
		try {
			if (!client) throw new Error('not connected');
			return (await readPipelineMedia(client, sent ?? (await client.getTaskPipeline(token)))).length > 0;
		} catch (err) {
			console.log(`[agent] whether run ${token} makes media could not be read, so its requests count as generations: ${messageOf(err)}`);
			return true;
		}
	}

	/** The run's status, from the real client; a client that throws as it is called rejects too, so a caller catches every failure alike. */
	private async status(token: string): Promise<Awaited<ReturnType<RocketRideClient['getTaskStatus']>>> {
		const client = this.o.client();
		if (!client) throw new Error('not connected');
		return client.getTaskStatus(token);
	}
}
