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
// APPROVAL — which agent actions run, which ask the user first, which never run
// =============================================================================

/**
 * One list rates every action an agent tool can take outside its workspace edits:
 * each RocketRide client method by the guide's name (`publishApp`,
 * `deploy.setSchedule`) plus `delete_file` and `deploy_app`. Each entry is free, ask or never; a
 * name the list lacks asks. The model never rates its own risk, and the list's
 * type comes from the client's type, so tsc refuses a missing or extra method and
 * an ask on a sync method (it can't wait for a card). An ask shows a "Needs your
 * OK" card unless Auto or the entry's grant is on; an entry marked `always` (adding,
 * changing or deleting a connection, publishing a node) shows it whatever they say, and so does a node
 * or pipeline version put in front of anyone but the user (Approvals.rated). Either runs terminate/restart
 * without a card only on a run this conversation started, rechecked right before
 * the call; on any other run Auto refuses and a grant still shows the card.
 * An entry with a cap (`unasked`: generate_media) goes through Auto or its grant
 * with no card only that many times per run; past it each call shows its card.
 * send, chat and tool are free on such a run only after the same recheck. The
 * checked client (`Approvals.client`) refuses an ask method the running call did
 * not announce, so a tool that forgets stays fail closed. This checks the agent's
 * own calls, not a security boundary: the app preview holds the user's token.
 * Two checks sit on top of the list: a pipeline run of code the user never let
 * run asks (runsCode), and a tool that boots an app's code in a preview asks once
 * per app folder per turn (Approvals.bootApproved).
 */

import { appSlugOf, type CredentialTypeInfo, type RocketRideClient } from 'rocketride';
import { connectionWithType } from 'shell';
import type { ChatAskAnswer, ChatAskCard, ChatAsking } from 'shell';

import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { cleanName, usedConnection, whoseOf } from '../connections';
import { grantsFrom, type ApprovalPrefs, type ApprovalSettings, type BootApproval, type Grant } from '../host';
import { RefusedError, type ToolAct, type UserTime } from '../tools';
import type { RunRecord } from '../turn';
import { brief, isJsonObject, messageOf, requireClient, type ClientGetter } from './common';
import { AGENT_ORIGIN, agentMarkedUnder, beforeBootCard, buildWritesUnder, FILE_URL_TOOL, isBuildWrite, markAgentPath } from './filesystem';
import { readApps } from './inventory';
import { GENERATE_MEDIA_TOOL, GENERATIONS_UNASKED_PER_TURN, readPipelineMedia, sentPipeline } from './media';
import { moduleOf } from './nodePackage';
import { byToken, optionsRun, requestRun, restartTarget, toolRun, type RunOwnership, type RunTarget } from './rocketrideClient';

// =============================================================================
// TYPES
// =============================================================================

/** Any function. `never[]` parameters let every method signature match. */
type Fn = (...args: never[]) => unknown;

/** The names of an object's public methods (keyof drops private and protected members). */
type MethodsOf<T> = { [K in keyof T & string]: T[K] extends Fn ? K : never }[keyof T & string];

/** The client's sub-clients: its public object-valued fields (`deploy`, `account`). `_`-named fields are its internals. */
type SubClient = { [K in keyof RocketRideClient & string]: K extends `_${string}` ? never : RocketRideClient[K] extends Fn ? never : RocketRideClient[K] extends object ? K : never }[keyof RocketRideClient & string];

/** Every public client method, named as rocketride_client takes it: `use`, `deploy.add`. */
type ClientMethod = MethodsOf<RocketRideClient> | { [S in SubClient]: `${S}.${MethodsOf<RocketRideClient[S]>}` }[SubClient];

/** The method a name points at. */
type MethodAt<M extends string> = M extends `${infer S extends SubClient}.${infer L}` ? RocketRideClient[S][L & keyof RocketRideClient[S]] : RocketRideClient[M & keyof RocketRideClient];

/** The display names a card uses. Each falls back to the id it was given, and waits at most LOOKUP_LIMIT_MS. */
interface Names {
	/**
	 * `Daybook (acme.daybook)`, or the id. With `folder` (a folder-targeted act: a boot or a deploy) the name is
	 * that folder's app's own, and the id alone when that folder has no name; never another folder's.
	 */
	app(appId: unknown, folder?: unknown): Promise<string>;
	/** `Staging`, or the id. */
	team(teamId: unknown): Promise<string>;
	/** The deployed pipeline's name, or the project id. */
	deployment(projectId: unknown, teamId: unknown): Promise<string>;
	/** A schedule's next few runs, as dates, or '' when the server can't say. */
	nextRuns(schedule: string): Promise<string>;
	/** A pipeline run: `chat_1 (=control/3f1c09ab…)` from its status, or its token, project and source. */
	run(target: RunTarget): Promise<string>;
	/** A connection: `Sales DB (MySQL, the organization's)` from its record, or its id. */
	connection(credentialId: unknown): Promise<string>;
	/** A connection's name, or its id. */
	connectionName(credentialId: unknown): Promise<string>;
	/** A connection type's display name, or the type. */
	connectionType(type: unknown): Promise<string>;
	/**
	 * The connections a pipeline will use, one line per node that names one: `Sales DB · MySQL (yours)`, or
	 * that no connection of the name is available to the person. None when they cannot be read.
	 */
	connectionsOf(pipeline: unknown): Promise<string[]>;
	/** The media nodes a pipeline holds, by title (media.ts readPipelineMedia); null when the engine's node list cannot be read in time. */
	mediaIn(pipeline: unknown): Promise<string[] | null>;
}

/** What a card shows before the shell adds its buttons: `calls` lists what the run will use, one line each, under the detail. */
type Card = Pick<ChatAskCard, 'title' | 'detail' | 'calls'>;

/** Builds a card from a call's own arguments. They come from the model, so a builder reads them defensively. */
type CardBuilder = (params: readonly unknown[], names: Names) => Promise<Card>;

/** An entry that never runs, and what to do instead. */
interface NeverRule {
	readonly tier: 'never';
	/** The tail of the refusal the model reads. */
	readonly why: string;
}

interface AskRule {
	readonly tier: 'ask';
	/** The card, in the user's words, from the call's own arguments. */
	readonly card: CardBuilder;
	/** The grant that lets it run without a card. Only routine kinds have one. */
	readonly grant?: Grant;
	/** True for arguments that make the call free (deploy.add with no deployTo points no team at the version; send to a run this conversation started). */
	readonly freeWhen?: (params: readonly unknown[], runs: RunOwnership | undefined) => boolean;
	/** The pipeline run the call acts on. Auto or the grant lets it through only for a run this conversation started. */
	readonly target?: (params: readonly unknown[]) => RunTarget;
	/** True for an ask the user answers every time: neither Auto nor any grant lets it through. */
	readonly always?: true;
	/**
	 * The cap these acts are counted against: the most of them (calls, whatever each returns) Auto or the grant lets through with no
	 * card in one run (one turn), and the sentence the card adds past it: from then on each one shows its card, with no "Always
	 * allow" (Approvals.letThrough). Every act whose rule names the same cap shares its one count.
	 */
	readonly unasked?: UnaskedCap;
}

/** A cap on the acts Auto or a grant lets through with no card in one run (AskRule.unasked). */
interface UnaskedCap {
	readonly max: number;
	readonly past: string;
}

/** How the list rates one name. */
type Rule = 'free' | NeverRule | AskRule;

/** How the list rates a sync method: it can't wait for a card. */
type SyncRule = 'free' | NeverRule;

/** One row per public client method, and only those: tsc refuses a missing method, a name the client lacks, and an ask on a sync method. */
type ClientPolicy = { readonly [M in ClientMethod]: MethodAt<M> extends (...args: never[]) => PromiseLike<unknown> ? Rule : SyncRule };

/** What one run's approvals need. */
export interface ApprovalsOptions {
	/** The real client. Toolkits get the checked view (`Approvals.client`); card names read through this one. */
	client: ClientGetter;
	/** The workspace view, for app names on cards. */
	vfs: IWorkspaceFileSystem;
	/** Shows a "Needs your OK" card in the chat: the turn's ask. Absent: nothing that needs asking runs in Ask mode. */
	ask?: (card: ChatAskCard) => ChatAsking;
	/** The user's mode and grants. Absent: Ask, nothing granted. */
	settings?: ApprovalSettings;
	/** The run's stop signal: once aborted no card waits and no asked method runs. */
	signal: AbortSignal;
	/** Which pipeline runs this conversation started. Absent: none, so every call on a run asks, and Auto refuses it. */
	runs?: RunOwnership;
	/**
	 * The run's tool clocks: a card asked from inside a running tool (confirmBoot) holds them while it waits
	 * for the user, as an unsaved-changes question does, so the wait is not the tool's time. Absent: they run on.
	 */
	userTime?: UserTime;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Ask mode, nothing granted: what a run without settings gets. */
const DEFAULT_PREFS: ApprovalPrefs = { mode: 'ask', grants: grantsFrom(() => false) };

/** The "Always allow" button's label per grant. */
const ALWAYS_LABELS: Readonly<Record<Grant, string>> = {
	schedules: 'Always allow schedule changes',
	deploymentToggles: 'Always allow turning deployments on and off',
	appUse: 'Always allow using your apps',
	fileDeletes: 'Always allow deleting files',
	appDeploys: 'Always allow deploying new app versions',
	runStops: 'Always allow stopping pipeline runs',
	runRestarts: 'Always allow restarting pipeline runs',
	profilingStarts: 'Always allow starting server profiling',
	profilingStops: 'Always allow stopping server profiling',
	templateSaves: 'Always allow saving pipeline templates',
	templateDeletes: 'Always allow deleting pipeline templates',
	logSaves: 'Always allow saving run logs',
	sqlQueries: 'Always allow running SQL on pipeline databases',
	mediaGenerations: 'Always allow generating images, audio and video',
};

/** The act that runs an app's code in a preview signed in as the user (Approvals.bootApproved). No tool names it; its params are [appId, folder]. */
const BOOT_ACT = 'boot_app';

/** The tools whose act boots an app's code under the user's token; their params start [appId, folder] (appCheck.ts, appUse.ts, showView.ts). */
const BOOT_TOOLS = new Set(['check_app', 'use_app', 'show_view']);

/**
 * The boot tools that open the user's own App Builder (show_view): the user's own code runs there as it
 * does whenever they open it, so the boot asks only when the folder's code is the agent's (agentMade).
 */
const OPENS_USER_VIEW = new Set(['show_view']);

/** The tool act that clicks and types in an app's preview (appUse.ts); its params start [appId, folder], as a boot's do. */
const USE_APP = 'use_app';

/** The tool act that scaffolds an app; one the approvals let through marks its folder as the agent's (markAgentPath). Its params are [folder path]. */
const CREATE_APP = 'create_app';

/** The client methods that run a pipeline: from a workspace file (the act carries it as `filepath`, rocketrideClient.ts) or an app's pipe by reference (`{ app }`). */
const PIPELINE_RUNS = new Set(['use', 'submit', 'restart']);

/** The tool act that deploys an app; one the approvals let through marks the app as the agent's (deployedBy). */
const DEPLOY_APP = 'deploy_app';

/** The tool act that publishes a custom node: it always asks, and lets through the one node upload it makes (passKey). */
export const PUBLISH_NODE = 'publish_node';

/** True for a deploy.add that uploads a custom node. */
const isNodeUpload = (name: string, params: readonly unknown[]): boolean => name === 'deploy.add' && isJsonObject(params[0]) && params[0].kind === 'node';

/** The app slugs the agent deployed (deploy_app) in this workspace view's life, the session: a grant never covers running their code. */
const deployedBy = new WeakMap<IWorkspaceFileSystem, Set<string>>();

/** The longest a card waits for one name lookup, in milliseconds. */
const LOOKUP_LIMIT_MS = 2_000;

/** The longest a boot card waits for the builds waiting on it to resolve what they will read (beforeBootCard), in milliseconds. */
const BOOT_CARD_PREPARE_MS = 10_000;

/** How many upcoming runs a schedule card shows. */
const NEXT_RUNS = 3;

/** The tails of the never refusals. */
const CONNECTION = "the client is the user's own connection, already signed in; leave it as it is";
const SIGNED_IN = 'the client is already connected and signed in as the user';
const PLUMBING = "it is the client's protocol plumbing, not part of its API";
const RAW = 'call the client method that wraps the command instead';
const FILES = "the fs methods write the store directly, skipping the file tools' checks and save-time validation; use the file tools";
const ACCOUNT = 'ask the user to make account, team and member changes themselves';
const BILLING = 'ask the user to go through billing themselves';
const ACCOUNT_DETAILS = 'use getOrgId, account.getOrg or account.listTeams for account details';
const STORED_ENV = "stored environment variables have been removed and nothing reads them; a node takes a secret from its connection (Settings › Agent Connections), and any other value is written in the node's setting";
const MONITORS = 'monitors belong to the open app; poll getTaskStatus(token) instead';
/** The methods rocketride_client refuses before this list runs (its NOT_JSON). */
const NOT_JSON = "it can't work over JSON; rocketride_client's refusal names the JSON way to do the job";

// =============================================================================
// TEXTS — what the model reads as the call's error
// =============================================================================

function blocked(name: string, why: string): string {
	return `${name} is blocked: ${why}.`;
}

/** How the error of a call whose card the user declined starts; nothing else says it. */
export const DECLINED = 'The user declined: ';

function declined(title: string): string {
	return `${DECLINED}${title}. Don't retry it; ask the user what they want instead.`;
}

/** The run was stopped before the user answered. */
function notAnswered(title: string): string {
	return `Not done: the user stopped the run before answering: ${title}.`;
}

function noChat(title: string): string {
	return `Not done: ${title} needs the user's OK, and there is no chat to ask in.`;
}

/** The backstop: an ask method the running call never announced. */
function unannounced(name: string): string {
	return `${name} needs the user's OK, and the call that reached it didn't say it would make it, so it was refused. Call it with rocketride_client, which asks.`;
}

function afterStop(name: string): string {
	return `Not done: the run was stopped, so ${name} was not called.`;
}

/** What each call that names a run does to it, in words. */
const RUN_VERBS: Readonly<Record<string, string>> = { terminate: 'stop', restart: 'restart', send: 'send data to', chat: 'chat with', tool: 'call a tool on', submit: 'run' };

function verbOf(name: string): string {
	return (Object.hasOwn(RUN_VERBS, name) && RUN_VERBS[name]) || 'act on';
}

/**
 * Auto met a call on a run this conversation did not start: often the one an open app started for itself. A test
 * needs no OK, since a copy under another token is a run of its own (task_server use: the token is its project).
 */
function notOwned(name: string, run: string): string {
	return `Not done: this conversation did not start the pipeline run ${run}, and in Auto mode the agent only acts on its own runs. The user's open app may be using it, so never ask the user to stop it for a test. To test the pipeline, start your own copy: use with its filepath and "token": "<project_id>-test" (another ending when that one is running too), send your test to the token it returns, and terminate that copy after. Only when the user asked for this very run: Call ask_user to ask the user whether to ${verbOf(name)} it: they can do it themselves, or switch to Ask first and approve it.`;
}

/** The recheck before an unasked call on a run found the run is no longer the one this conversation started. */
function noLongerOwned(name: string, run: string, why: string): string {
	return `Not done: the pipeline run ${run} is no longer the one this conversation started (${why}), so the agent does not ${verbOf(name)} it without asking. Call ask_user to ask the user whether to ${verbOf(name)} it.`;
}

// =============================================================================
// THE LIST
// =============================================================================

const FREE = 'free';

function never(why: string): NeverRule {
	return { tier: 'never', why };
}

function ask(card: CardBuilder, extra: Pick<AskRule, 'grant' | 'freeWhen' | 'target' | 'always' | 'unasked'> = {}): AskRule {
	return { tier: 'ask', card, ...extra };
}

/** A call that feeds a pipeline run: free on a run this conversation started, a card naming the run on any other. */
function onRun(target: (params: readonly unknown[]) => RunTarget, card: (params: readonly unknown[], run: string) => Card): AskRule {
	return ask(async (params, n) => card(params, await n.run(target(params))), { target, freeWhen: (params, runs) => runs?.owned(target(params)) !== undefined });
}

/**
 * The one list: every public client method, by the name rocketride_client
 * takes. Reads and pipeline work on the conversation's own runs are free.
 */
const CLIENT_POLICY: ClientPolicy = {
	// The connection and the client's plumbing
	connect: never(SIGNED_IN),
	login: never(SIGNED_IN),
	logout: never(CONNECTION),
	disconnect: never(CONNECTION),
	attach: never(CONNECTION),
	detach: never(CONNECTION),
	_dapConnect: never(CONNECTION),
	identify: never(CONNECTION),
	setEnv: never("credentials come from Agent Connections (a node with a credentials block takes no key); setEnv changes the open app's client"),
	getAccountInfo: never(ACCOUNT_DETAILS),
	getApiKey: never('the client is already signed in as the user, so you never need the key'),
	call: never(RAW),
	request: never(RAW),
	_sendFrame: never(RAW),
	onEvent: never(PLUMBING),
	onConnected: never(PLUMBING),
	onConnectError: never(PLUMBING),
	onDisconnected: never(PLUMBING),
	onReceive: never(PLUMBING),
	raiseException: never(PLUMBING),
	debugMessage: never(PLUMBING),
	debugProtocol: never(PLUMBING),
	didFail: never(PLUMBING),
	getWebResponse: never(PLUMBING),
	buildRequest: never(PLUMBING),
	buildResponse: never(PLUMBING),
	buildEvent: never(PLUMBING),
	buildError: never(PLUMBING),
	buildException: never(PLUMBING),
	isAttached: FREE,
	isAuthenticated: FREE,
	isConnected: FREE,
	getConnectionInfo: FREE,
	getOrgId: FREE,
	ping: FREE,

	// Pipelines: run, talk to, watch
	validate: FREE,
	interfaces: FREE,
	// rocketride_client refuses a use, submit or restart with an inline pipeline, so they run only workspace files or a deployed app's pipe.
	// On top of these rows, a use, submit or restart of a file the agent wrote or edited (a user save over it does not clear that), or of an app's pipe by reference, asks (runsCode).
	// A submit by name runs whatever the address resolves to: a card in Ask, refused in Auto.
	// A use or submit of a file that lands on a live run this conversation did not start is rated as that run's restart or that send (Approvals.foreignRun)
	use: FREE,
	// A submit by token sends its data into that run, as send does, so it is rated as send is: free on a run this conversation started, a card naming the run on any other
	submit: ask(
		async ([o], n) => {
			if (isJsonObject(o) && o.token !== undefined) return sendCard([o.token, o.data], await n.run(byToken(o.token)));
			return { title: `Run the pipeline ${await n.run(submitRun([o]))}`, detail: isJsonObject(o) && o.data !== undefined ? `With ${quoted(o.data)}` : undefined };
		},
		{
			target: submitRun,
			freeWhen: ([o], runs) => !isJsonObject(o) || (o.name === undefined && (o.token === undefined || runs?.owned(byToken(o.token)) !== undefined)),
		}
	),
	send: onRun(([token]) => byToken(token), sendCard),
	sendFiles: never(NOT_JSON),
	pipe: never(NOT_JSON),
	chat: onRun(optionsRun, ([o], run) => ({ title: `Ask the pipeline run ${run} a question`, detail: quoted(questionOf(o)) })),
	tool: onRun(toolRun, ([o], run) => ({ title: `Call the tool ${field(o, 'tool')} on the pipeline run ${run}`, detail: isJsonObject(o) && o.input !== undefined ? `With ${text(o.input)}` : undefined })),
	getTasks: FREE,
	getTaskStatus: FREE,
	getTaskToken: FREE,
	getTaskPipeline: FREE,
	addMonitor: never(MONITORS),
	setEvents: never(MONITORS),
	subscribeEvents: never(MONITORS),
	subscribeConnected: never(MONITORS),
	terminate: ask(async ([token], n) => ({ title: `Stop the pipeline run ${await n.run({ token: text(token) })}` }), { grant: 'runStops', target: ([token]) => byToken(token) }),
	restart: ask(async ([o], n) => ({ title: `Restart the pipeline run ${await n.run(restartTarget(o))}`, detail: 'It stops and starts again with the pipeline sent.' }), { grant: 'runRestarts', target: ([o]) => restartTarget(o) }),
	removeMonitor: never(MONITORS),
	clearAllMonitors: never(MONITORS),

	// Server state
	getServices: FREE,
	getService: FREE,
	getDashboard: FREE,
	listConnections: FREE,
	listTasks: FREE,
	cprofileStatus: FREE,
	cprofileReport: FREE,
	cprofileReportTree: FREE,
	cprofileThreads: FREE,
	cprofileStart: ask(async () => ({ title: 'Start profiling the server' }), { grant: 'profilingStarts' }),
	cprofileStop: ask(async () => ({ title: 'Stop profiling the server' }), { grant: 'profilingStops' }),

	// Templates and saved logs, in the user's server-side store
	getTemplate: FREE,
	getAllTemplates: FREE,
	getLog: FREE,
	listLogs: FREE,
	saveTemplate: ask(async ([o]) => ({ title: `Save the pipeline template ${field(o, 'templateId')}`, detail: 'A template with that id is overwritten.' }), { grant: 'templateSaves' }),
	deleteTemplate: ask(async ([o]) => ({ title: `Delete the pipeline template ${field(o, 'templateId')}` }), { grant: 'templateDeletes' }),
	saveLog: ask(async () => ({ title: 'Save a run log to your store' }), { grant: 'logSaves' }),
	deleteLog: ask(async ([o]) => ({ title: `Delete the saved run log ${field(o, 'name')}` })),

	// The store: every fs method
	fsOpen: never(FILES),
	fsRead: never(FILES),
	fsWrite: never(FILES),
	fsClose: never(FILES),
	fsDelete: never(FILES),
	fsListDir: never(FILES),
	fsMkdir: never(FILES),
	fsRmdir: never(FILES),
	fsStat: never(FILES),
	fsRename: never(FILES),
	fsGetUrl: never(FILES),
	fsReadMany: never(FILES),
	fsReadString: never(FILES),
	fsWriteString: never(FILES),
	fsReadJson: never(FILES),
	fsReadJsonVersioned: never(FILES),
	fsWriteJson: never(FILES),
	fsWriteJsonVersioned: never(FILES),
	fsUpload: never(FILES),
	// step: it uploads a question's attachments to the store, so it is an fs write like the rest
	resolveAttachments: never(FILES),

	// Apps: versions, review, publishing
	listDeployments: FREE,
	buildLog: FREE,
	whereApp: FREE,
	waitForAppBuild: FREE,
	developerStatus: FREE,
	registerDeveloper: never(ACCOUNT),
	publishApp: ask(publishCard),
	submitApp: ask(async ([appId, version], n) => ({ title: `Submit ${await n.app(appId)} v${text(version)} for review`, detail: 'It goes public only after an admin approves it.' })),
	withdrawApp: ask(async ([appId, version], n) => ({ title: `Withdraw ${await n.app(appId)} v${text(version)} from review` })),
	replyApp: ask(async ([appId, message], n) => ({ title: `Reply to the review of ${await n.app(appId)}`, detail: quoted(message) })),
	removeAppPublish: ask(async ([appId, target], n) => ({ title: `Unpublish ${await n.app(appId)} from ${(await audience(target, n)).words}`, detail: 'People there can no longer open it.' })),
	disableAppPublish: ask(async ([appId, target], n) => ({ title: `Turn off ${await n.app(appId)} for ${(await audience(target, n)).words}` })),

	'account.getOrg': FREE,
	'account.listKeys': FREE,
	'account.listMembers': FREE,
	'account.listTeams': FREE,
	'account.getTeamDetail': FREE,
	'account.deleteOrgPrecheck': FREE,
	'account.listMyAppRequests': FREE,
	'account.listAppRequests': FREE,
	'account.getInbox': FREE,
	'account.getProfile': never(ACCOUNT_DETAILS),
	'account.getEnvironmentKeys': never(STORED_ENV),
	'account.getEnv': never(STORED_ENV),
	'account.createKey': never('ask the user to create API keys in their settings'),
	'account.setDevTeam': ask(async ([teamId], n) => ({ title: `Make team ${await n.team(teamId)} your home team`, detail: 'It moves to the front of your team order: dev runs bill to it, and the workspace reloads.' })),
	'account.updateProfile': never(ACCOUNT),
	'account.setDefaultOrg': never(ACCOUNT),
	'account.deleteAccount': never(ACCOUNT),
	'account.updateOrgName': never(ACCOUNT),
	'account.createOrg': never(ACCOUNT),
	'account.leaveOrg': never(ACCOUNT),
	'account.deleteOrg': never(ACCOUNT),
	'account.revokeKey': never(ACCOUNT),
	'account.invite': never(ACCOUNT),
	'account.inviteMember': never(ACCOUNT),
	'account.resendInvite': never(ACCOUNT),
	'account.askForApp': never(ACCOUNT),
	'account.cancelAppRequest': never(ACCOUNT),
	'account.declineAppRequest': never(ACCOUNT),
	'account.updateMemberRole': never(ACCOUNT),
	'account.removeMember': never(ACCOUNT),
	'account.createTeam': never(ACCOUNT),
	'account.deleteTeam': never(ACCOUNT),
	'account.addTeamMember': never(ACCOUNT),
	'account.updateTeamMemberPerms': never(ACCOUNT),
	'account.removeTeamMember': never(ACCOUNT),
	'account.setEnv': never(STORED_ENV),
	'account.setTeamOrder': never(ACCOUNT),
	'account.setDesktop': never(ACCOUNT),

	'billing.getDetails': FREE,
	'billing.getProductPrices': FREE,
	'billing.validatePromoCode': FREE,
	'billing.getCreditBalance': FREE,
	'billing.listCreditPacks': FREE,
	'billing.getTransactions': FREE,
	'billing.getTransactionDistinct': FREE,
	'billing.getUsageByUser': FREE,
	'billing.getUsageByTeam': FREE,
	'billing.getUsageByPublication': FREE,
	'billing.getUsageDay': FREE,
	'billing.getUsageDays': FREE,
	'billing.getUsageMonth': FREE,
	'billing.getHistory': FREE,
	'billing.getLots': FREE,
	'billing.getEarnings': FREE,
	'billing.getPayouts': FREE,
	'billing.getShares': FREE,
	'billing.confirmPending': never(BILLING),
	'billing.createCheckoutSession': never(BILLING),
	'billing.createCreditCheckout': never(BILLING),
	'billing.createTopupCheckout': never(BILLING),
	'billing.purchaseTopup': never(BILLING),
	'billing.createPortalSession': never('ask the user to open billing themselves'),
	'billing.redeemPromoCode': never(BILLING),
	'billing.cancelSubscription': never(BILLING),
	'billing.upgradeSubscription': never(BILLING),

	// Connections: reading them is free; adding, changing and deleting one is the user's to answer every time
	'credentials.context': FREE,
	'credentials.types': FREE,
	'credentials.list': FREE,
	'credentials.get': FREE,
	'credentials.test': FREE,
	'credentials.create': ask(createConnectionCard, { always: true }),
	'credentials.update': ask(updateConnectionCard, { always: true }),
	'credentials.delete': ask(async ([credentialId], n) => ({ title: `Delete the connection ${await n.connection(credentialId)}`, detail: 'Pipelines that name it will no longer find it.' }), { always: true }),

	// Consent: reading the answers is free; giving, asking for, revoking or refusing one is the user's every time
	'consent.list': FREE,
	'consent.answer': ask(async ([o]) => ({ title: `Allow ${consentWho(o)} to use ${consentUses(o)}`, detail: `${consentKeysHanded(o)}It is not asked again for these uses until the answer is revoked.` }), { always: true }),
	'consent.request': ask(async ([o]) => ({ title: `Ask an admin to allow ${consentWho(o)} to use ${consentUses(o)}`, detail: 'Nothing runs until an admin answers.' }), { always: true }),
	'consent.revoke': ask(async ([id]) => ({ title: `Revoke the consent answer ${text(id)}`, detail: 'What it allowed is asked again before its next run.' }), { always: true }),
	'consent.refuse': ask(async ([id]) => ({ title: `Refuse the consent request ${text(id)}`, detail: 'Nothing it asked for is allowed.' }), { always: true }),

	// database: SQL on a database node of a pipeline the agent runs
	'database.query': ask(async ([o]) => ({ title: 'Run SQL on a pipeline database', detail: brief(field(o, 'sql')) }), { grant: 'sqlQueries' }),
	'database.beginTransaction': FREE,
	'database.commit': FREE,
	'database.rollback': FREE,
	'database.dialect': FREE,
	'database.dialectName': FREE,
	'database.sequelize': never(NOT_JSON),
	'database.transaction': never(NOT_JSON),

	'deploy.add': ask(deployToCard, { freeWhen: ([o]) => !isJsonObject(o) || o.deployTo === undefined }),
	'deploy.addApp': FREE,
	'deploy.createApp': FREE,
	'deploy.addPipe': ask(async ([pipePath, o], n) => deployAndPublish(text(pipePath), isJsonObject(o) ? o.deployTo : undefined, n), { freeWhen: ([, o]) => !isJsonObject(o) || o.deployTo === undefined }),
	'deploy.createPipe': FREE,
	'deploy.verifyApp': FREE,
	'deploy.list': FREE,
	'deploy.get': FREE,
	'deploy.versions': FREE,
	'deploy.artifact': FREE,
	'deploy.history': FREE,
	'deploy.failures': FREE,
	'deploy.preview': FREE,
	'deploy.uses': FREE,
	'deploy.deploy': ask(publishVersionCard),
	'deploy.delete': ask(async ([projectId, version], n) => ({ title: `Delete v${text(version)} of ${await n.deployment(projectId, undefined)}`, detail: 'The version is gone from the server for good.' })),
	'deploy.remove': ask(async ([projectId, teamId], n) => ({ title: `Remove ${await n.deployment(projectId, teamId)} from ${(await audience(teamId, n)).words}`, detail: 'Its schedules stop and it no longer runs there.' })),
	'deploy.enable': ask(async ([projectId, teamId], n) => ({ title: `Turn on ${await n.deployment(projectId, teamId)} for ${(await audience(teamId, n)).words}` }), { grant: 'deploymentToggles' }),
	'deploy.disable': ask(async ([projectId, teamId], n) => ({ title: `Turn off ${await n.deployment(projectId, teamId)} for ${(await audience(teamId, n)).words}`, detail: 'Nothing runs there until it is turned on again.' }), { grant: 'deploymentToggles' }),
	'deploy.setSchedule': ask(scheduleCard, { grant: 'schedules' }),
	'deploy.pauseSchedule': ask(async ([projectId, sourceId, teamId], n) => ({ title: `Pause the schedule of ${await n.deployment(projectId, teamId)} (${text(sourceId)}) for ${(await audience(teamId, n)).words}` }), { grant: 'schedules' }),
	'deploy.resumeSchedule': ask(async ([projectId, sourceId, teamId], n) => ({ title: `Resume the schedule of ${await n.deployment(projectId, teamId)} (${text(sourceId)}) for ${(await audience(teamId, n)).words}` }), { grant: 'schedules' }),
	'deploy.run': ask(async ([projectId, sourceId, teamId], n) => ({ title: `Run ${await n.deployment(projectId, teamId)} (${text(sourceId)}) for ${(await audience(teamId, n)).words} now` })),
	'deploy.setSourceConfig': ask(async ([projectId, sourceId, teamId], n) => ({ title: `Change tracing of ${await n.deployment(projectId, teamId)} (${text(sourceId)}) for ${(await audience(teamId, n)).words}` })),

	'log.openEventStream': never(NOT_JSON),
	'log.chapters': FREE,
	'log.streams': FREE,
	'log.read': FREE,
	'log.segment': FREE,
	'log.delete': ask(async ([stream]) => ({ title: `Delete run logs of ${field(stream, 'source')} in ${field(stream, 'projectId')}` })),
};

/** The list by plain name, for lookups at run time. */
const CLIENT_RULES: Readonly<Record<string, Rule>> = CLIENT_POLICY;

/**
 * The cap on generations in one turn (media.ts GENERATIONS_UNASKED_PER_TURN), and the sentence a card adds past it.
 * generate_media is counted against it, and so is every request sent into a run whose pipeline makes media
 * (RunRecord.media), and a submit that starts such a pipeline with data (Approvals.withMedia): one count for all of them.
 */
const MEDIA_CAP: UnaskedCap = { max: GENERATIONS_UNASKED_PER_TURN, past: `This turn already generated ${GENERATIONS_UNASKED_PER_TURN} times without asking, the most it does before asking each time.` };

/**
 * Whether a run's pipeline may make media, as a read of it says: it holds a node that may (`media`), it holds none
 * (`none`), or it could not be read, so it counts as making media (`unread`).
 */
type MediaRead = 'media' | 'none' | 'unread';

/**
 * What a card of a request into a run that counts as making media adds. A record's mark (RunRecord.media) does not
 * say whether a node or a failed read set it, so its sentence says only that the run may make media.
 */
const MEDIA_NOTES: Readonly<Record<Exclude<MediaRead, 'none'>, string>> = {
	media: "The run's pipeline may generate media and spend your provider credit.",
	unread: "The run's pipeline could not be read, so this counts as generating media.",
};

/**
 * What the card of a run of a pipeline that holds nodes that may make media adds: the nodes by title, or that its
 * node list could not be read. A node may be named for what its catalog entry declares, or only for having no entry
 * or sitting outside RocketRide's own namespace (modelEngine.ts makesMedia), so the sentence says "may".
 */
function holdsMedia(nodes: readonly string[] | null): string {
	if (nodes === null) return "The engine's node list could not be read, so this run counts as generating media.";
	return `It holds ${[...new Set(nodes)].join(', ')}, which may generate media and spend your provider credit.`;
}

/** The tool acts: tools rated by their own name, not by a client method (delete_file skips the client; deploy_app's deploy.add is free). Their params are their target. */
const TOOL_LIST: Readonly<Record<string, Rule>> = {
	// params are [path] (filesystem.ts), always a file under the caller's own .tmp, where the media tools store what they make (prepareUrl
	// refuses any other path): such a file holds nothing of the workspace and no secret of it, and a link changes nothing, so it is free, with no grant
	[FILE_URL_TOOL]: FREE,
	// the turn's Undo puts a deleted file back, but a turn that deletes a folder can't be undone (undo.ts), so a folder has no grant
	delete_file: ask(async ([path]) => ({ title: `Delete ${text(path)}`, detail: "The turn's Undo can put it back." }), { grant: 'fileDeletes' }),
	delete_folder: ask(async ([path]) => ({ title: `Delete the folder ${text(path)} and everything in it`, detail: 'There is no undo.' })),
	// params are [appId, folder] (appTools.ts): the card names the exact folder that is packed. A folder whose id another folder also claims asks even under the grant (Approvals.rated)
	deploy_app: ask(async ([appId, folder], n) => ({ title: `Deploy ${text(folder)} as a new version of ${await n.app(appId, folder)}`, detail: 'The server builds it.' }), { grant: 'appDeploys' }),
	// params are [appId, folder] (Approvals.bootApproved): check_app and use_app run the app's code in a preview signed in as the user; one approval per folder
	// holds for the turn until anything under the folder changes. The grant never covers an app the agent wrote or deployed (Approvals.rated)
	[BOOT_ACT]: ask(async ([appId, folder], n) => ({ title: `Run ${await n.app(appId, folder)}'s code in a preview signed in as you`, detail: `The code in ${text(folder)} can run your pipelines, read your files and change your data.` }), { grant: 'appUse' }),
	// params are [appId, folder] (appCheck.ts): the boot approval above is its only card
	check_app: FREE,
	// params are [node id, folder, target, the package's bytes] (nodeTools.ts): the node's code runs inside the user's pipeline runs, so it asks every time
	[PUBLISH_NODE]: ask(async ([id, folder]) => ({ title: `Publish the node ${text(id)} to you`, detail: `The code in ${text(folder)} will run inside your pipelines. Only you can use it.` }), { always: true }),
	// params are [appId, folder] (showView.ts): the user's own builder; the boot approval above asks only for code the agent wrote or made (OPENS_USER_VIEW)
	show_view: FREE,
	// params are [folder path] (appTools.ts): free; letting it through marks the folder as the agent's (Approvals.approve)
	[CREATE_APP]: FREE,
	// params are [appId, folder, ...action kinds] (appUse.ts actOf), after the boot approval above: a read (no kinds), or only waiting for text, changes nothing on the page, so it is free; a click, type, select or press asks.
	// As for the boot, the grant never covers clicking in an app the agent wrote or deployed (Approvals.rated)
	[USE_APP]: ask(async ([appId, folder], n) => ({ title: `Use ${await n.app(appId, folder)}`, detail: 'Rocket will click and type in its own copy of the app. Buttons run your real pipelines and can change your data.' }), {
		grant: 'appUse',
		freeWhen: ([, , ...kinds]) => kinds.every((kind) => kind === 'wait_for'),
	}),
	// params are [what ("an image"), node title, model, description, connection line or null for a node that takes none] (media.ts): a generation
	// spends the user's provider credit and writes a file to their storage, so it asks unless granted, and past a few in one turn it asks anyway
	[GENERATE_MEDIA_TOOL]: ask(
		async ([what, node, model, description, connection]) => ({
			title: `Generate ${text(what)} with ${text(node)} (${text(model)})`,
			detail: `${quoted(description)} ${connection === null ? 'The engine runs the model.' : `It runs on your connection ${text(connection)}, and the provider may charge for it.`} The file is kept in your storage under .tmp.`,
		}),
		{ grant: 'mediaGenerations', unasked: MEDIA_CAP }
	),
};

/** What a name the list lacks gets: ask, with a plain card. */
function unlisted(name: string): AskRule {
	return ask(async (params) => ({ title: `Call ${name}`, detail: `With ${brief(JSON.stringify(params) ?? '[]')}` }));
}

/**
 * How one call is rated.
 *
 * @param name - The client method, or the tool act when `acts` is set.
 * @param acts - Whether a tool act may match (the approve step); the checked client only rates client methods.
 * @returns Its rule for these arguments; an ask whose arguments make it free is free.
 */
function rate(name: string, params: readonly unknown[], acts: boolean, runs: RunOwnership | undefined, vfs: IWorkspaceFileSystem | undefined): Rule {
	if (isNodeUpload(name, params)) return { tier: 'never', why: 'Publish a node with publish_node' };
	const rule = listedRule(name, acts);
	const listed = rule !== FREE && rule.tier === 'ask' && rule.freeWhen?.(params, runs) ? FREE : rule;
	const code = runsCode(name, params, vfs);
	return code ? onTopOf(listed, code) : listed;
}

/** The ask a pipeline run adds for the code it runs, on top of its method's own rule. */
interface CodeAsk {
	readonly card: CardBuilder;
	/** The grant that covers it, when the code is not the agent's (Approvals.rated takes it away when it is). */
	readonly grant?: Grant;
}

/** What Approvals.decide is given beside the act. */
interface DecideOptions {
	/** The code ask of the use or submit a foreign restart or send stands for (approve), put on top of the act's rule. */
	readonly code?: CodeAsk;
	/** Asked from inside a running call (confirmBoot, afterStarts): the card's wait holds the tool clocks (userTime). */
	readonly inTool?: boolean;
	/** The pipeline the use or submit sends, for the foreign restart or send that stands for it: its card's media note is read from it. */
	readonly sent?: unknown;
	/** The run's mark as approve() read it, for a request into this conversation's run; unset, the record is read when the act is rated. */
	readonly marked?: boolean;
}

/**
 * The one place that decides whether a pipeline run (use, submit, restart) runs code the user has not
 * let run: a workspace file the agent wrote or edited last, or wrote or edited before a user save over
 * it (agentMarkedUnder), or an app's deployed pipe by reference.
 * Only the act carries `filepath` (rocketrideClient.ts); the client call carries the pipeline read from
 * it, so on the checked client's backstop a file run rates as its method does and the approve step is
 * where it asks. An app reference rides the client call too, so the backstop asks for its pass as well.
 *
 * @returns The ask to add, or null when the run's code adds none (validate never runs one, so it is not here).
 */
function runsCode(name: string, params: readonly unknown[], vfs: IWorkspaceFileSystem | undefined): CodeAsk | null {
	const [o] = params;
	if (!PIPELINE_RUNS.has(name) || !isJsonObject(o)) return null;
	if (o.app !== undefined && o.app !== null) {
		return {
			card: async ([given], n) => {
				const app = isJsonObject(given) ? given.app : undefined;
				return { title: `Run ${field(app, 'pipe')} from ${await n.app(isJsonObject(app) ? app.appId : undefined)} v${field(app, 'version')}`, detail: "It runs the app's deployed pipe as you, and can call services and change your data." };
			},
			grant: 'appUse',
		};
	}
	// step: the agent's mark (markAgentPath) stays after a user saves over its edit, since the agent's change is still in the file
	if (typeof o.filepath === 'string' && vfs && (vfs.lastWriter(o.filepath) === AGENT_ORIGIN || agentMarkedUnder(vfs, o.filepath))) {
		const file = o.filepath;
		return {
			card: async ([given], n) => {
				// step: the card lists the connections the pipeline will use, one per node that names one, as its calls
				const uses = await n.connectionsOf(isJsonObject(given) ? given.pipeline : undefined);
				return { title: `Run the pipeline ${file}`, detail: `Rocket wrote or edited ${file}; it runs as you and can call services and change your data.`, ...(uses.length ? { calls: uses } : {}) };
			},
		};
	}
	return null;
}

/**
 * A method's rule with a code ask on top: a never stays never; a free call takes the code's card and
 * grant; an ask keeps its own card, target and Auto rule, adds the code's detail and calls, and loses its
 * grant (a grant for a routine restart does not cover code the user never let run).
 */
function onTopOf(rule: Rule, code: CodeAsk): Rule {
	if (rule === FREE) return ask(code.card, { grant: code.grant });
	if (rule.tier === 'never') return rule;
	const own = rule;
	return ask(
		async (params, n) => {
			const [base, extra] = await Promise.all([own.card(params, n), code.card(params, n)]);
			const calls = [...(base.calls ?? []), ...(extra.calls ?? [])];
			return { title: base.title, detail: [base.detail, `${extra.title}.`, extra.detail].filter(Boolean).join(' '), ...(calls.length ? { calls } : {}) };
		},
		{ target: own.target }
	);
}

/** A workspace path spelled one way: `/` separators, no slash at either end. */
function normPath(path: string): string {
	return path.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
}

/** The folder and every path the view lists under it. */
function pathsUnder(vfs: IWorkspaceFileSystem, folder: string): string[] {
	const root = normPath(folder);
	return [root, ...vfs.listEntries().map((entry) => normPath(entry.path)).filter((path) => path.startsWith(`${root}/`))];
}

/**
 * Whether the folder's code is the agent's: it changed a listed path under the folder last (a write, edit,
 * new folder, or a move into it; lastWriter covers a renamed folder above a path), or it scaffolded the
 * folder, deleted or moved away something under it (agentMarkedUnder: a deleted path is no longer listed).
 */
function agentTouched(vfs: IWorkspaceFileSystem, folder: string): boolean {
	return agentMarkedUnder(vfs, folder) || pathsUnder(vfs, folder).some((path) => vfs.lastWriter(path) === AGENT_ORIGIN);
}

/**
 * A folder's fingerprint when its code was let run: each listed path's version, and each path a build wrote
 * under it (buildWritesUnder) listed or not, so a build-written file deleted since is still seen to move.
 */
export type FolderStamp = ReadonlyMap<string, number>;

export function folderStamp(vfs: IWorkspaceFileSystem, folder: string): FolderStamp {
	return new Map([...pathsUnder(vfs, folder), ...buildWritesUnder(vfs, folder)].map((path) => [path, vfs.version(path)]));
}

/**
 * Whether anything under a folder changed since its stamp: a path, stamped or listed now, whose version
 * moved, whoever wrote it. A version counts every write, delete and rename of the path and of the folders
 * above it, and a deleted path keeps its count. The last writer can't decide it: an agent edit that the
 * user then saves over leaves the user as the last writer with the agent's change still in the file.
 * One move is part of what was approved and does not count: the write the build made right after the
 * approval (isBuildWrite, the dependency versions it settled), as long as the path is still at it. A path a
 * build wrote counts even once it is gone from the listing (buildWritesUnder): deleting a lock file the build
 * made after the approval moves its version, and asks again.
 */
export function changedSince(vfs: IWorkspaceFileSystem, folder: string, stamp: FolderStamp): boolean {
	const paths = new Set([...stamp.keys(), ...pathsUnder(vfs, folder), ...buildWritesUnder(vfs, folder)]);
	for (const path of paths) {
		const now = vfs.version(path);
		const stamped = stamp.get(path);
		if (now !== stamped && !isBuildWrite(vfs, path, stamped, now)) return true;
	}
	return false;
}

/**
 * The arguments the client call gets, for the pass: a run's act carries the file it read as
 * `filepath` (rocketrideClient.ts), which the call does not; withPipelineFile never passes a string
 * `filepath` on to the client, so dropping it is exact.
 */
function callParams(act: ToolAct): readonly unknown[] {
	const [o, ...rest] = act.params;
	if (!PIPELINE_RUNS.has(act.name) || !isJsonObject(o) || typeof o.filepath !== 'string') return act.params;
	const { filepath: _filepath, ...call } = o;
	return [call, ...rest];
}

/** A call's rule as listed, before its arguments can make an ask free. */
function listedRule(name: string, acts: boolean): Rule {
	return (acts && Object.hasOwn(TOOL_LIST, name) ? TOOL_LIST[name] : undefined) ?? (Object.hasOwn(CLIENT_RULES, name) ? CLIENT_RULES[name] : unlisted(name));
}

/** Whether the settings let an ask run without a card: Auto, or its grant on; never for an ask the user always answers. */
function allowed(rule: AskRule, prefs: ApprovalPrefs): boolean {
	if (rule.always) return false;
	return prefs.mode === 'auto' || (rule.grant !== undefined && prefs.grants[rule.grant]);
}

/** An ask for running code the agent wrote or deployed (agentMade): no grant covers it, so only Auto lets it through with no card (Approvals.rated). */
function agentCodeRule(rule: AskRule): AskRule {
	return { ...rule, grant: undefined };
}

/**
 * Whether the settings let the boot of code the agent wrote or deployed through with no card now: the boot
 * act's rule as Approvals.rated rates it for such code (agentCodeRule), let through as approve() lets any ask
 * through (allowed). So Auto does, and the appUse grant alone never does. The App Builder's standing approval
 * of a folder the agent opened (devSession.ts) holds only while this answers true.
 */
export function agentBootLetThrough(prefs: ApprovalPrefs): boolean {
	const rule = listedRule(BOOT_ACT, true);
	return rule !== FREE && rule.tier === 'ask' && allowed(agentCodeRule(rule), prefs);
}

// =============================================================================
// CARDS — the action and its target, in the user's words
// =============================================================================

/** publishApp(appId, version, target): "Publish <app> v<n> to <audience>", with what it does. */
async function publishCard([appId, version, target]: readonly unknown[], names: Names): Promise<Card> {
	const to = await audience(target, names);
	return { title: `Publish ${await names.app(appId)} v${text(version)} to ${to.words}`, detail: to.effect };
}

/** deploy.add({ pipeline, deployTo }) with deployTo: the deploy creates a version, and the publish makes it available to deployTo's audience. */
async function deployToCard([o]: readonly unknown[], names: Names): Promise<Card> {
	const pipeline = isJsonObject(o) && isJsonObject(o.pipeline) && typeof o.pipeline.name === 'string' ? o.pipeline.name : 'the pipeline';
	return deployAndPublish(pipeline, isJsonObject(o) ? o.deployTo : undefined, names);
}

/** deploy.deploy(projectId, version, target): the version already exists; publishing makes it available to the target's audience. */
async function publishVersionCard([projectId, version, target]: readonly unknown[], names: Names): Promise<Card> {
	const to = await audience(target, names);
	return { title: `Publish v${text(version)} of ${await names.deployment(projectId, target)} to ${to.words}`, detail: `Publishing makes this version available to ${to.words} from now on.` };
}

/**
 * credentials.create({ type, scope, teamId, name }): the connection, its type and who it is for; one for a team
 * or the organization says everyone there can use it. Its fields and secrets are never shown.
 */
async function createConnectionCard([o]: readonly unknown[], names: Names): Promise<Card> {
	const title = `Add the ${await names.connectionType(isJsonObject(o) ? o.type : undefined)} connection ${field(o, 'name')}`;
	const scope = isJsonObject(o) ? o.scope : undefined;
	if (scope === 'org') return { title: `${title} for the organization`, detail: 'Everyone in the organization can use this connection in any pipeline they run.' };
	if (scope === 'team') {
		const teamId = isJsonObject(o) ? o.teamId : undefined;
		const team = teamId === undefined ? 'your home team' : `team ${await names.team(teamId)}`;
		return { title: `${title} for ${team}`, detail: `Everyone in ${team} can use this connection in any pipeline they run.` };
	}
	return { title: `${title} for you` };
}

/** The parts of a connection an update changes, in the user's words, by the update's argument. */
const CONNECTION_PARTS: Readonly<Record<string, string>> = { name: 'name', fields: 'settings', destination: 'settings', secretFields: 'secrets', clearSecretFields: 'secrets', status: 'status', scopes: 'what it allows' };

/**
 * credentials.update(credentialId, changes): the connection, and which of its parts change; a rename says that
 * pipelines naming the old name will no longer find it. No value it sends is shown.
 */
async function updateConnectionCard([credentialId, changes]: readonly unknown[], names: Names): Promise<Card> {
	const title = `Change the connection ${await names.connection(credentialId)}`;
	const keys = isJsonObject(changes) ? Object.keys(changes) : [];
	const parts = [...new Set(keys.flatMap((key) => (Object.hasOwn(CONNECTION_PARTS, key) ? [CONNECTION_PARTS[key]] : [])))];
	const changed = parts.length ? `It changes its ${parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`}.` : undefined;
	const renamed = keys.includes('name') ? `Pipelines that name ${await names.connectionName(credentialId)} will no longer find this connection.` : undefined;
	return { title, detail: [changed, renamed].filter(Boolean).join(' ') || undefined };
}

/** A one-step deploy and publish (deploy.add, deploy.addPipe with deployTo): the deploy creates a version; publishing makes it available to the audience. */
async function deployAndPublish(pipeline: string, deployTo: unknown, names: Names): Promise<Card> {
	const to = await audience(deployTo, names);
	return { title: `Deploy a new version of ${pipeline} and publish it to ${to.words}`, detail: `Deploying creates the version; publishing makes it available to ${to.words} from now on.` };
}

/**
 * deploy.setSchedule(projectId, sourceId, schedule, teamId): what the schedule
 * becomes, and its next runs when the server can say.
 */
async function scheduleCard([projectId, sourceId, schedule, teamId]: readonly unknown[], names: Names): Promise<Card> {
	const where = `${await names.deployment(projectId, teamId)} (${text(sourceId)}) for ${(await audience(teamId, names)).words}`;
	if (schedule === null) return { title: `Clear the schedule of ${where}`, detail: 'It stops running on a schedule.' };
	const next = await names.nextRuns(text(schedule));
	return { title: `Schedule ${where} to run ${text(schedule)}`, detail: next ? `Next runs: ${next}.` : undefined };
}

/** A publish target in the user's words, and what binding it does. */
async function audience(target: unknown, names: Names): Promise<{ words: string; effect?: string }> {
	if (target === '@me' || target === '@user') return { words: 'you', effect: 'Only you can open it.' };
	if (target === '@public') return { words: 'everyone', effect: 'It is approved, so it goes live to everyone straight away.' };
	// a team by name (@<name>) or by id (=team/<tid>); @org is a root, and no team is named spec (the word is reserved)
	const team = typeof target === 'string' && target !== '@org' && target !== '@spec' ? /^(?:@|=team\/)(.+)$/.exec(target)?.[1] : undefined;
	if (team) return { words: `team ${await names.team(team)}`, effect: 'Everyone on that team can open it.' };
	return { words: text(target) };
}

/** A model-supplied argument as card text: a string as it is, anything else as short JSON. */
function text(value: unknown): string {
	return typeof value === 'string' ? value : brief(JSON.stringify(value) ?? String(value));
}

/** One field of an options argument, as card text. */
function field(options: unknown, name: string): string {
	return text(isJsonObject(options) ? options[name] : undefined);
}

/**
 * Which of this conversation's runs a start may put its pipeline on. A restart: the run its token names, else its
 * project and source. A use or submit with a pipeline: a live run of the pipeline's project and source, as the server
 * lands one (Approvals.foreignRun), read as the client sends it (sentPipeline). An app's pipe by reference sends no
 * pipeline to say, so it may land on any of them. A submit by name sends none and puts none on a run, and a
 * pipeline with no `project_id` is refused by the server, so neither lands on one.
 */
function landsOn(act: ToolAct): (record: RunRecord) => boolean {
	const [o] = act.params;
	if (act.name === 'restart') {
		const target = restartTarget(o);
		return (record) => (target.token ? record.token === target.token : record.projectId === target.projectId && (target.source === undefined || record.source === target.source));
	}
	if (!isJsonObject(o) || isJsonObject(o.app)) return () => true;
	const pipeline = sentPipeline(o.pipeline);
	const project = landingProject(act.name, o, pipeline);
	if (project === undefined) return () => false;
	if (typeof project !== 'string') return () => true;
	const source = o.source ?? (isJsonObject(pipeline) ? pipeline.source : undefined);
	return (record) => record.projectId === project && (source === undefined || record.source === source);
}

/**
 * The project a use or submit lands on, as the server takes it: a use's `token`, which it runs the pipeline as
 * (task_server use: the token replaces the pipeline's `project_id`), else the pipeline's own `project_id`. A
 * submit's `token` names a running control instead, so it is never read here.
 *
 * @param pipeline - The pipeline the call sends, read as the client sends it (sentPipeline).
 */
function landingProject(name: string, o: Record<string, unknown>, pipeline: unknown): unknown {
	if (name === 'use' && o.token !== undefined) return o.token;
	return isJsonObject(pipeline) ? pipeline.project_id : undefined;
}

/**
 * The rule of a request into a run that may make media (RunRecord.media, or a run another conversation or person
 * started whose pipeline holds a node that may, or cannot be read): generate_media's grant and cap, the run as its
 * target (so Auto and the grant let it through only on this conversation's run, rechecked; any other run asks in
 * Ask and is refused in Auto), and the call's own card, which names the run and says why it counts (MEDIA_NOTES).
 *
 * @param read - Why the run counts: a node that may make media, or a pipeline that could not be read.
 */
function mediaRequestRule(name: string, read: Exclude<MediaRead, 'none'>): AskRule {
	const own = listedRule(name, false);
	const card = own !== FREE && own.tier === 'ask' ? own.card : unlisted(name).card;
	return ask(
		async (params, n) => {
			const base = await card(params, n);
			return { ...base, detail: [base.detail, MEDIA_NOTES[read]].filter(Boolean).join(' ') };
		},
		{ grant: 'mediaGenerations', target: (params) => requestRun(name, params) ?? {}, unasked: MEDIA_CAP }
	);
}

/**
 * A pipeline run's rule (use, submit, restart) once its pipeline holds media nodes, or could not be read to say it
 * holds none: a card it shows says so, and a submit that sends data with the pipeline it starts is a request into
 * it, so it counts against MEDIA_CAP, under generate_media's grant when nothing else asks for it.
 *
 * @param nodes - The media nodes it holds, by title; null when the engine's node list could not be read.
 * @param sends - Whether the call sends data into the run it starts (a submit with data).
 */
function startsMedia(rule: Rule, nodes: readonly string[] | null, sends: boolean): Rule {
	const note = holdsMedia(nodes);
	if (rule === FREE) {
		if (!sends) return FREE;
		return ask(async ([o]) => ({ title: `Run the pipeline ${field(o, 'filepath')}`, detail: [isJsonObject(o) ? `With ${quoted(o.data)}` : undefined, note].filter(Boolean).join(' ') }), { grant: 'mediaGenerations', unasked: MEDIA_CAP });
	}
	if (rule.tier === 'never') return rule;
	const own = rule.card;
	const card: CardBuilder = async (params, n) => {
		const base = await own(params, n);
		return { ...base, detail: [base.detail, note].filter(Boolean).join(' ') };
	};
	return { ...rule, card, ...(sends ? { unasked: MEDIA_CAP } : {}) };
}

/** The run a submit names: the running pipeline its token names, else the address its name gives, which the server resolves. */
function submitRun([o]: readonly unknown[]): RunTarget {
	if (isJsonObject(o) && o.token !== undefined) return byToken(o.token);
	return { address: isJsonObject(o) && typeof o.name === 'string' && o.name ? o.name : undefined };
}

/** The card of data sent into a run (send, and a submit by token): `[token, data]`, and the run's name. */
function sendCard([, data]: readonly unknown[], run: string): Card {
	return { title: `Send data to the pipeline run ${run}`, detail: quoted(data) };
}

/** chat's question as card text: the text of each question it asks. */
function questionOf(o: unknown): string {
	const question = isJsonObject(o) ? o.question : undefined;
	const questions = isJsonObject(question) && Array.isArray(question.questions) ? question.questions : [];
	return questions.map((q) => field(q, 'text')).join(' ');
}

/** A control id (`=control/<32 hex>`) cut short for a card: its prefix and first 8 characters. */
function shortToken(token: string): string {
	const keep = (token.startsWith('=control/') ? '=control/'.length : 0) + 8;
	return token.length > keep ? `${token.slice(0, keep)}…` : token;
}

/** A message as a quoted, short card detail. */
/**
 * Who a consent answer or request is for, as its card names it: the subject's name, or every agent of
 * its publisher for an answer with `scope: 'publisher'`.
 *
 * @param o - The call's parameters object.
 * @returns The words.
 */
function consentWho(o: unknown): string {
	const subject = isJsonObject(o) ? o.subject : undefined;
	if (isJsonObject(o) && o.scope === 'publisher') return `every agent of ${field(subject, 'publisher')}`;
	return field(subject, 'name');
}

/**
 * The connections a consent answer or request names, by name, as its card lists them.
 *
 * @param o - The call's parameters object.
 * @returns `A`, `A and B`, or `A, B and C`.
 */
function consentUses(o: unknown): string {
	const uses = isJsonObject(o) && Array.isArray(o.uses) ? o.uses : [];
	const names = uses.map((use) => field(use, 'name'));
	if (names.length < 2) return names[0] ?? 'no connection';
	return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
}

/**
 * What a consent answer hands over beyond the use itself: each use by a node
 * that is not a platform node gives that node the connection's key. A use that
 * does not say it is a platform node counts as one that is not, as the server stores it.
 *
 * @param o - The call's parameters object.
 * @returns One sentence per such use, each ending in a space; empty when there is none.
 */
function consentKeysHanded(o: unknown): string {
	const uses = isJsonObject(o) && Array.isArray(o.uses) ? o.uses : [];
	return uses
		.filter((use) => isJsonObject(use) && use.platformNode !== true)
		.map((use) => `${field(use, 'provider')} is not a platform node: it receives the key of ${field(use, 'name')} itself. `)
		.join('');
}

function quoted(message: unknown): string {
	return `"${brief(text(message))}"`;
}

/**
 * Whether a task row is a run another person owns: a user's run whose owner is not the signed-in user.
 * The server lands a call that sends a pipeline only on a run whose caller is the caller, and a user's
 * run is called by its owner. A row that names no owner, a run a team or an org owns, and any row while
 * the signed-in user is not known are not counted as another person's.
 *
 * @param row - A row of getTasks.
 * @param me - The signed-in user's id, or undefined when it is not known.
 * @returns True when the row is another person's run.
 */
function anotherPersonsRun(row: Record<string, unknown>, me: string | undefined): boolean {
	const kind = row.ownerKind ?? 'user';
	return !!me && kind === 'user' && typeof row.ownerId === 'string' && row.ownerId !== '' && row.ownerId !== me;
}

/**
 * Resolves with a lookup's answer, or with the fallback when the lookup fails,
 * answers nothing, takes longer than `limitMs` (LOOKUP_LIMIT_MS by default), or the run is stopped.
 */
function capped<T>(lookup: () => Promise<T>, fallback: T, signal: AbortSignal, limitMs = LOOKUP_LIMIT_MS): Promise<T> {
	if (signal.aborted) return Promise.resolve(fallback);
	return new Promise((resolve) => {
		const settle = (answer: T): void => {
			clearTimeout(timer);
			signal.removeEventListener('abort', stop);
			resolve(answer || fallback);
		};
		const stop = (): void => settle(fallback);
		const timer = setTimeout(stop, limitMs);
		signal.addEventListener('abort', stop, { once: true });
		Promise.resolve().then(lookup).then(settle, stop);
	});
}

/**
 * The connections a pipeline will use, one line per node whose config names one and whose service takes one:
 * the name, the type's label, and whose the connection the name finds is for the person
 * (`Sales DB · MySQL (the organization's)`), or that no connection of the name is available to them. Reads
 * nothing for a pipeline whose nodes name none. The pipeline is read as the client sends it (sentPipeline).
 */
async function connectionLines(client: RocketRideClient, pipeline: unknown): Promise<string[]> {
	const sent = sentPipeline(pipeline);
	const components = isJsonObject(sent) && Array.isArray(sent.components) ? sent.components.filter(isJsonObject) : [];
	const naming = components.flatMap((component) => {
		const name = cleanName(isJsonObject(component.config) ? component.config.connection : undefined);
		return name && typeof component.provider === 'string' ? [{ provider: component.provider, name }] : [];
	});
	if (naming.length === 0) return [];
	const [{ services }, rows] = await Promise.all([client.getServices(), client.credentials.list()]);
	return naming.flatMap(({ provider, name }) => {
		const declared = Object.hasOwn(services, provider) ? services[provider].credentials : undefined;
		if (!declared?.type) return [];
		const found = usedConnection(rows, declared.type, name);
		const shown = connectionWithType(found?.name ?? name, declared.label || declared.type);
		return [`${shown.name}${shown.after} (${found ? whoseOf(found.scope) : 'none of this name is available to you'})`];
	});
}

/**
 * The names cards use for one run, read through the real client and the
 * workspace. The team list is kept once a read of it succeeds. Every lookup
 * ends when the run is stopped, so a stopped card is not held up by them.
 */
function cardNames(client: ClientGetter, vfs: IWorkspaceFileSystem, signal: AbortSignal): Names {
	let teams: ReadonlyMap<string, string> | undefined;
	const teamNames = async (): Promise<ReadonlyMap<string, string>> => {
		if (teams) return teams;
		const real = requireClient(client);
		const org = real.getOrgId();
		if (!org) return new Map();
		return (teams = new Map((await real.account.listTeams(org)).map((team) => [team.id, team.name])));
	};
	let types: readonly CredentialTypeInfo[] | undefined;
	const typeLabel = async (type: string): Promise<string> => {
		types ??= await requireClient(client).credentials.types();
		return types.find((known) => known.type === type)?.label || type;
	};
	return {
		connection: (credentialId) =>
			capped(
				async () => {
					const record = await requireClient(client).credentials.get(text(credentialId));
					return `${record.name} (${await typeLabel(record.type)}, ${whoseOf(record.scope)})`;
				},
				text(credentialId),
				signal
			),
		connectionName: (credentialId) => capped(async () => (await requireClient(client).credentials.get(text(credentialId))).name, text(credentialId), signal),
		connectionType: (type) => capped(() => typeLabel(text(type)), text(type), signal),
		connectionsOf: (pipeline) => capped(() => connectionLines(requireClient(client), pipeline), [], signal),
		mediaIn: (pipeline) => capped<string[] | null>(() => readPipelineMedia(requireClient(client), pipeline), null, signal),
		app: (appId, folder) =>
			capped(
				async () => {
					const apps = await readApps(vfs, () => false);
					// a folder-targeted act names its folder's own app: another folder may share the id, and its name must not stand for this one
					if (typeof folder === 'string') {
						const own = apps.find((app) => normPath(app.path) === normPath(folder));
						return own?.name ? `${own.name} (${text(appId)})` : text(appId);
					}
					// a rail verb names the app by its registry id (`<developerId>.<slug>`), the manifest by its slug. The
					// exact id first: another folder may share the slug, and its name must not stand for this app's
					const slug = typeof appId === 'string' ? appSlugOf(appId) : '';
					const found = apps.find((app) => app.id === appId) ?? apps.find((app) => slug !== '' && appSlugOf(app.id) === slug);
					return found?.name ? `${found.name} (${text(appId)})` : text(appId);
				},
				text(appId),
				signal
			),
		team: (teamId) => capped(async () => (await teamNames()).get(text(teamId)) ?? text(teamId), text(teamId), signal),
		deployment: (projectId, teamId) => capped(async () => (await requireClient(client).deploy.get(text(projectId), text(teamId))).pipelineName ?? text(projectId), text(projectId), signal),
		nextRuns: (schedule) =>
			capped(
				async () => {
					const preview = await requireClient(client).deploy.preview(schedule, NEXT_RUNS);
					return (preview.next ?? []).map((seconds) => new Date(seconds * 1000).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })).join(', ');
				},
				'',
				signal
			),
		run: (target) => {
			const where = [target.address, target.source, target.projectId && `in project ${target.projectId}`, target.teamId && `on team ${target.teamId}`].filter(Boolean).join(' ');
			if (!target.token) return Promise.resolve(where || 'with no token or project');
			const token = target.token;
			return capped(async () => `${(await requireClient(client).getTaskStatus(token)).name || where} (${shortToken(token)})`, where ? `${where} (${shortToken(token)})` : shortToken(token), signal);
		},
	};
}

// =============================================================================
// THE RUN'S APPROVALS
// =============================================================================

/**
 * One run's approvals: the approve step the loop calls, and the checked
 * client the toolkits get. They share one record of what was let through, the
 * passes, so the two can never disagree.
 */
export class Approvals {
	/** The checked client view: hand it to every toolkit and the save hook, never to the model call. */
	readonly client: ClientGetter;

	/**
	 * The asked calls let through and still running, by passKey: how many
	 * such runs there are, and how many passes they hold unused. One pass is one
	 * call; there is never more than one unused pass per running run.
	 */
	private readonly passes = new Map<unknown, { running: number; left: number }>();
	/** The app folders whose code the user's answer to the boot card let run in a preview this turn, each with its stamp then; any change under one ends it (bootApproved). */
	private readonly booted = new Map<string, FolderStamp>();
	/** The boot approvals still waiting, by folder, so two calls on one app share one card. */
	private readonly booting = new Map<string, Promise<BootApproval>>();
	/** The checked view of each client object, so identity holds within a run. */
	private readonly views = new WeakMap<object, object>();
	/** How many capped acts Auto or a grant let through with no card in this run, by the cap they count against (AskRule.unasked). */
	private readonly unaskedCounts = new Map<UnaskedCap, number>();
	/** Whether each run this conversation did not start may make media, by token, as read once in this run (foreignMedia). */
	private readonly foreignReads = new Map<string, Promise<MediaRead>>();
	/** The pipeline runs (use, submit, restart) let through and still running, each with the record it may land on (approve). */
	private readonly starting = new Set<{ readonly lands: (record: RunRecord) => boolean; readonly settled: Promise<unknown> }>();
	private readonly names: Names;

	constructor(private readonly o: ApprovalsOptions) {
		this.names = cardNames(o.client, o.vfs, o.signal);
		this.client = () => {
			const real = o.client();
			return real ? (this.view(real, '') as RocketRideClient) : null;
		};
	}

	/**
	 * Lets a prepared call start, or refuses it. The loop calls it with the
	 * call's clock stopped. While a card waits, every settings change decides
	 * it again, so switching to Auto, or turning its grant on, approves it; a
	 * capped act's card that such a change takes past the cap is redrawn as a
	 * card past it instead (no Always allow, and the reason it asks).
	 *
	 * @returns The work to start: `run` itself for a free act, or `run` holding a pass for an asked one, wrapped for
	 *   what must happen as it runs: a run another call lands on is adopted for it, a start is tracked while it runs
	 *   (asStart), and a request into this conversation's run waits for such a start and may be decided again from
	 *   inside the work (afterStarts).
	 * @throws The refusal the model reads: blocked, declined, or not answered. The returned work can throw them too,
	 *   when it is decided again, and once the turn is stopped.
	 */
	async approve(act: ToolAct, run: () => Promise<string>): Promise<() => Promise<string>> {
		// step: a use or submit that lands on a live run it did not start is asked as that run's restart or send, but
		// the call is still the use or submit, which puts its pipeline on that run: so the code ask of the call (an
		// agent-written file) rides on the card, built from the call's params, and the card's media note is read from
		// the pipeline it sends. Once let through, the call's reply records the run as one this conversation acts on
		// (RunOwnership.adopt)
		const foreign = await this.foreignRun(act);
		if (foreign) {
			const code = runsCode(act.name, act.params, this.o.vfs);
			const { go } = await this.decide(foreign.act, run, { code: code ? { ...code, card: (_params, n) => code.card(act.params, n) } : undefined, sent: foreign.sent });
			return async () => {
				const release = this.o.runs?.adopt(foreign.token);
				try {
					return await go();
				} finally {
					release?.();
				}
			};
		}
		// step: a tool that runs an app's code in a preview signed in as the user needs that folder's boot approval first
		await this.bootApproved(act);
		// step: the run's mark is read once, here, and the decision takes the media rule from this reading alone, so the
		// two agree: a start that marks the run while the decision waits leaves one that did not count it, and
		// afterStarts decides that one again
		const into = requestRun(act.name, act.params);
		const counted = into !== undefined && this.o.runs?.owned(into)?.media === true;
		const { go } = await this.decide(act, run, { marked: counted });
		// step: the calls of one wave are approved in no fixed order, so a request into this conversation's run is decided
		// by what a start of the same turn puts on that run, not by which was approved first (afterStarts, asStart)
		if (into && this.o.runs?.owned(into)) return this.afterStarts(act, run, go, into, counted);
		if (!into && PIPELINE_RUNS.has(act.name)) return this.asStart(act, go);
		// step: a deploy the agent makes marks the app as its own, so no grant covers running its code later in the session
		if (act.name === DEPLOY_APP) {
			return () => {
				this.noteDeployed(act.params[0]);
				return go();
			};
		}
		// step: so does an app it scaffolds: the scaffold writes as 'scaffold', not as the agent, so no last writer shows it
		if (act.name === CREATE_APP) {
			return () => {
				if (typeof act.params[0] === 'string') markAgentPath(this.o.vfs, act.params[0]);
				return go();
			};
		}
		return go;
	}

	/**
	 * The boot approval again, right before a preview builds the app's current files (check_app's rebuild,
	 * use_app's catch-up, and before either boots a preview): a change under the folder since the
	 * approval (an agent write planned beside the call in the same step, or any write landing while it
	 * ran) asks again, and a no stops the build.
	 *
	 * @param tool - The tool that builds (check_app, use_app), whose boot rule applies.
	 * @param appId - The app's manifest id, for the card.
	 * @param folder - The app folder's workspace path (apps/<folder>).
	 * @returns How the approval was given (BootApproval): a card the user answered, the settings with no card, or
	 *   nothing to ask. An approval the settings gave holds only while they still give it (bootApproved).
	 * @throws The refusal approve() throws for the boot: declined, not answered, or no chat to ask in.
	 */
	confirmBoot(tool: string, appId: string, folder: string): Promise<BootApproval> {
		return this.bootApproved({ name: tool, params: [appId, folder] }, true);
	}

	/**
	 * approve() past the foreign send and the boot: the card, or Auto or the grant.
	 *
	 * @param o - What the act carries beside itself (DecideOptions).
	 * @returns The work to start (`go`), and how the ask was let through (`source`): `free` for a free act,
	 *   `settings` when Auto or the grant let it through or approved its card, `asked` when the user answered it.
	 */
	private async decide(act: ToolAct, run: () => Promise<string>, o: DecideOptions = {}): Promise<{ go: () => Promise<string>; source: BootApproval }> {
		const { code, inTool = false } = o;
		const rated = await this.rated(act, o);
		const rule = code ? onTopOf(rated, code) : rated;
		if (rule === FREE) return { go: run, source: 'free' };
		if (rule.tier === 'never') throw new Error(blocked(act.name, rule.why));
		// step: Auto, or a grant, lets an ask through; on a pipeline run only when this conversation started it. Auto refuses any other run; a grant asks.
		// A request into the conversation's own run that Auto did not let through is past its cap (mediaRequestRule): it asks, in Auto too
		const target = rule.target?.(act.params);
		const own = (): RunRecord | undefined => (target ? this.o.runs?.owned(target) : undefined);
		const unasked = (): { go: () => Promise<string>; source: BootApproval } | null => {
			const go = this.letThrough(rule, act, run);
			return go ? { go, source: 'settings' } : null;
		};
		const refuseForeign = async (): Promise<never> => {
			throw new Error(notOwned(act.name, await this.names.run(target ?? {})));
		};
		const now = unasked();
		if (now) return now;
		if (target && this.prefs().mode === 'auto' && !own()) return refuseForeign();

		const built = await rule.card(act.params, this.names);
		const card = target ? { ...built, detail: [built.detail, await this.startedBy(target)].filter(Boolean).join(' ') } : built;
		if (this.o.signal.aborted) throw new Error(notAnswered(card.title));
		// the settings may have changed while the names were looked up
		const later = unasked();
		if (later) return later;
		if (target && this.prefs().mode === 'auto' && !own()) return refuseForeign();
		if (!this.o.ask) throw new Error(noChat(card.title));
		// step: a build waiting on this boot card resolves what it will read first (onBootCard), so the card covers it; the
		// wait is bounded, and past it the card shows and the build resolves after the approval instead
		const bootFolder = act.name === BOOT_ACT ? act.params[1] : undefined;
		if (typeof bootFolder === 'string') {
			await capped(async () => (await beforeBootCard(this.o.vfs, bootFolder), true), true, this.o.signal, BOOT_CARD_PREPARE_MS);
			if (this.o.signal.aborted) throw new Error(notAnswered(card.title));
			// step: the settings may have changed while it prepared (a switch to Auto, or the grant turned on): no card then
			const prepared = unasked();
			if (prepared) return prepared;
		}

		// step: past its cap for the run the card says so and offers no Always allow: neither Auto nor the grant is why it asks
		const cappedCard = rule.unasked ? { ...card, detail: [card.detail, rule.unasked.past].filter(Boolean).join(' ') } : card;
		let pastCap = this.pastCap(rule);
		const told = pastCap ? cappedCard : card;
		// without settings an Always click would save nothing; on a run this conversation did not start the grant would not cover the next one
		const asking = this.o.ask(rule.grant && this.o.settings && (!target || own()) && !pastCap ? { ...told, alwaysLabel: ALWAYS_LABELS[rule.grant] } : told);
		// a switch to Auto, or the grant turned on, decides again: it approves the card, except for a run this conversation did not start, whose card waits for the user,
		// and except past the cap, where only the user's click does
		let viaSettings: RunRecord | null = null;
		let approvedBySettings = false;
		const off = this.o.settings?.subscribe(() => {
			if (approvedBySettings) return;
			if (this.pastCap(rule)) {
				// step: the cap filled while the card waited (the same change approved the cards raised before it, whose
				// listeners ran first): from now on it asks as a card past the cap does, so it is redrawn as one, once
				if (!pastCap) {
					pastCap = true;
					asking.update?.(cappedCard);
				}
				return;
			}
			if (!allowed(rule, this.prefs())) return;
			if (target) {
				const record = own();
				if (!record) return;
				viaSettings = record;
			}
			// step: a card the settings approve is let through with no click, so it counts toward the cap
			approvedBySettings = true;
			this.countUnasked(rule);
			asking.approve();
		});
		let answer: ChatAskAnswer;
		try {
			const answered = untilStopped(asking.answer, this.o.signal);
			answer = await (inTool && this.o.userTime ? this.o.userTime.during(answered) : answered);
		} finally {
			off?.();
		}

		if (answer === 'always' && rule.grant) this.o.settings?.grant(rule.grant);
		if (answer === 'deny') throw new Error(declined(card.title));
		// a click that raced Stop runs nothing
		if (answer === 'stopped' || this.o.signal.aborted) throw new Error(notAnswered(card.title));
		// the user's own click runs as asked; an approval by Auto or the grant rechecks the run first
		return { go: this.withPass(act, viaSettings && target ? this.rechecked(act.name, target, viaSettings, run) : run), source: approvedBySettings ? 'settings' : 'asked' };
	}

	/**
	 * The run an ask starts with no card, when Auto or its grant lets it through: on a pipeline run only
	 * one this conversation started, rechecked right before the call, and for a capped act (AskRule.unasked)
	 * only while this run let fewer through than its cap. Null when it needs a card (or, in Auto, is refused
	 * for a run this conversation did not start). Synchronous from the check to the count, so calls of one
	 * wave that arrive together cannot pass the cap between them.
	 */
	private letThrough(rule: AskRule, act: ToolAct, run: () => Promise<string>): (() => Promise<string>) | null {
		if (!allowed(rule, this.prefs()) || this.pastCap(rule)) return null;
		const target = rule.target?.(act.params);
		if (!target) {
			this.countUnasked(rule);
			return this.withPass(act, run);
		}
		const record = this.o.runs?.owned(target);
		if (!record) return null;
		this.countUnasked(rule);
		return this.withPass(act, this.rechecked(act.name, target, record, run));
	}

	/** Whether this run already let through as many acts with no card as the rule's cap allows (AskRule.unasked), counting every act of that cap; never for an uncapped one. */
	private pastCap(rule: AskRule): boolean {
		return rule.unasked !== undefined && (this.unaskedCounts.get(rule.unasked) ?? 0) >= rule.unasked.max;
	}

	/** Counts one capped act let through with no card (Auto, the grant, or a settings change that approved its card), against its rule's cap. */
	private countUnasked(rule: AskRule): void {
		if (rule.unasked) this.unaskedCounts.set(rule.unasked, (this.unaskedCounts.get(rule.unasked) ?? 0) + 1);
	}

	/**
	 * The boot approval of check_app, use_app and show_view (BOOT_TOOLS): their act's params start
	 * [appId, folder], and the app's code runs in a preview signed in as the user, whatever the actions.
	 * show_view opens the user's own builder, so it asks only for code the agent wrote or made
	 * (OPENS_USER_VIEW, agentMade). One approval of the BOOT_ACT holds for the folder for the rest of the
	 * turn, until anything under it is written, edited, renamed or deleted, by the agent or anyone else
	 * (changedSince: a user save over an agent edit must not bring the approval back); then the next call
	 * asks again. The stamp is taken before the card, and once the card is answered the folder is checked
	 * against it again, so a change while it waits asks again before this call returns, for the call that
	 * asked and every call that shared its card.
	 *
	 * Only a card the user answered is held so. One the settings let through (Auto, the grant, or a change of them
	 * that approved the card) is not kept: every call decides it again, so it holds only while the settings still
	 * give it, and after a switch to Ask the next call shows the card.
	 *
	 * @param inTool - Asked from inside a running tool (confirmBoot): waiting on a card holds the tool clocks.
	 * @returns How the approval was given (BootApproval); `free` for a tool that runs no app code, or the user's own code.
	 * @throws The refusal approve() throws for the boot: declined, not answered, or no chat to ask in.
	 */
	private async bootApproved(act: ToolAct, inTool = false): Promise<BootApproval> {
		if (!BOOT_TOOLS.has(act.name)) return 'free';
		const [appId, folder] = act.params;
		if (typeof folder !== 'string' || !normPath(folder)) throw new Error(`${act.name} names no app folder, so it can't ask to run the app's code.`);
		const key = normPath(folder);
		const held = this.booted.get(key);
		if (held && !changedSince(this.o.vfs, key, held)) return 'asked';
		// step: the user's own builder runs their own code as it always does; only the agent's code asks there
		if (OPENS_USER_VIEW.has(act.name) && !(await this.agentMade({ name: BOOT_ACT, params: [appId, key] }))) return 'free';
		// step: the check above may have waited; an approval that landed meanwhile still holds
		const now = this.booted.get(key);
		if (now && !changedSince(this.o.vfs, key, now)) return 'asked';
		this.booted.delete(key);
		// step: a card already waiting for the folder is shared, but it approves the folder as it was when it
		// was asked: once it is answered, each caller (the one that asked it too) checks the folder again, so
		// a change that landed while it waited asks again before the build reads it
		const waiting = this.booting.get(key);
		if (waiting) {
			await (inTool && this.o.userTime ? this.o.userTime.during(waiting) : waiting);
			return this.bootApproved(act, inTool);
		}
		const stamp = folderStamp(this.o.vfs, key);
		const done = this.decide({ name: BOOT_ACT, params: [appId, key] }, async () => '', { inTool })
			.then(({ source }) => {
				// step: only the user's answer is held for the turn; the settings' approval is decided again at every call
				if (source === 'asked') this.booted.set(key, stamp);
				return source;
			})
			.finally(() => {
				if (this.booting.get(key) === done) this.booting.delete(key);
			});
		this.booting.set(key, done);
		const source = await done;
		// step: an answered card is checked against the folder again (a change while it waited asks again); the
		// settings' approval was decided now and is kept by no one, so it is returned as given
		return source === 'asked' ? this.bootApproved(act, inTool) : source;
	}

	/** Marks an app the agent deployed (deploy_app's act names its manifest id), for the rest of the session. */
	private noteDeployed(appId: unknown): void {
		const slug = typeof appId === 'string' ? appSlugOf(appId) : '';
		if (!slug) return;
		const slugs = deployedBy.get(this.o.vfs) ?? new Set<string>();
		deployedBy.set(this.o.vfs, slugs.add(slug));
	}

	/**
	 * Whether the code a boot, a use_app click or a by-reference pipe run would run is the agent's: an
	 * app folder it changed (agentTouched), or an app it deployed this session. Every folder whose
	 * manifest has the app's slug counts too (slugTouched): a by-reference run names the app by its
	 * registry id, and a boot's preview registers the app under its id, which a folder the agent wrote
	 * can claim for the user's untouched one.
	 */
	private async agentMade(act: ToolAct): Promise<boolean> {
		const deployed = (appId: unknown): boolean => typeof appId === 'string' && (deployedBy.get(this.o.vfs)?.has(appSlugOf(appId)) ?? false);
		if (act.name === BOOT_ACT || act.name === USE_APP) {
			const [appId, folder] = act.params;
			if (deployed(appId) || typeof folder !== 'string' || agentTouched(this.o.vfs, folder)) return true;
			return this.slugTouched(appId);
		}
		const [o] = act.params;
		if (!PIPELINE_RUNS.has(act.name) || !isJsonObject(o) || !isJsonObject(o.app)) return false;
		const appId = o.app.appId;
		return deployed(appId) || this.slugTouched(appId);
	}

	/**
	 * The other app folders whose manifest id has the slug of `appId`, besides `folder` (deploy_app's act
	 * params): each would be shipped over by a deploy of `folder`. A folder or id that is not text, or apps
	 * that can't be listed, count as claimed (`['another folder']`), so the deploy asks; so does another
	 * folder whose package.json could not be read, since it may claim the slug.
	 */
	private async otherClaimants(appId: unknown, folder: unknown): Promise<string[]> {
		const slug = typeof appId === 'string' ? appSlugOf(appId) : '';
		if (!slug || typeof folder !== 'string') return ['another folder'];
		const own = normPath(folder);
		try {
			const apps = await readApps(this.o.vfs, () => false);
			return apps.filter((app) => normPath(app.path) !== own && (app.unreadable === true || (app.id !== undefined && appSlugOf(app.id) === slug))).map((app) => app.path);
		} catch (err) {
			console.log(`[agent] the apps could not be listed, so another folder may claim ${text(appId)}: ${messageOf(err)}`);
			return ['another folder'];
		}
	}

	/**
	 * Whether the agent touched any app folder whose manifest has the slug of `appId` (agentTouched); apps
	 * that can't be listed count as touched, and so does a touched folder whose package.json can't be read,
	 * since it may claim the slug.
	 */
	private async slugTouched(appId: unknown): Promise<boolean> {
		const slug = typeof appId === 'string' ? appSlugOf(appId) : '';
		try {
			const apps = await readApps(this.o.vfs, () => false);
			return apps.some((app) => (app.unreadable === true || (app.id !== undefined && appSlugOf(app.id) === slug)) && agentTouched(this.o.vfs, app.path));
		} catch (err) {
			console.log(`[agent] the apps could not be listed, so ${text(appId)} counts as the agent's: ${messageOf(err)}`);
			return true;
		}
	}

	/** rate() for the approve step (ratedAsListed), with what a pipeline that makes media adds (withMedia). */
	private async rated(act: ToolAct, o: DecideOptions = {}): Promise<Rule> {
		return this.withMedia(act, await this.ratedAsListed(act), o);
	}

	/**
	 * A call's rule once media is in it. A request into a run of this conversation's whose pipeline makes media
	 * (RunRecord.media, as approve() read it: send, chat, tool, a submit by token) is a generation: generate_media's
	 * grant and cap (mediaRequestRule), on that run alone. A run of a pipeline (use, submit, restart) that holds a
	 * media node, or whose node list could not be read, says so on the card it shows, and a submit that sends data
	 * with it counts as a generation too (startsMedia). The pipeline is the one the call sends, and so it is for the
	 * foreign restart or send a landing use or submit is rated as (`o.sent`). An app's pipe by reference sends none,
	 * so its card says nothing of it; the run it starts is marked from the pipeline its control holds (RunLedger). A
	 * submit by name sends none either and starts no run of this conversation's: it asks in Ask, and Auto refuses it.
	 */
	private async withMedia(act: ToolAct, rule: Rule, o: DecideOptions): Promise<Rule> {
		if (rule !== FREE && rule.tier === 'never') return rule;
		const into = requestRun(act.name, act.params);
		if (into) {
			const record = this.o.runs?.owned(into);
			if (record) return (o.marked ?? record.media === true) ? mediaRequestRule(act.name, 'media') : rule;
			if (rule === FREE) return rule;
			// step: a run this conversation did not start has no record to say: the pipeline sent onto it is read, else its own (foreignMedia)
			const read = o.sent !== undefined ? await this.mediaOf(o.sent) : await this.foreignMedia(into);
			return read === 'none' ? rule : mediaRequestRule(act.name, read);
		}
		const [first] = act.params;
		const pipeline = o.sent ?? (isJsonObject(first) ? first.pipeline : undefined);
		if (!PIPELINE_RUNS.has(act.name) || !isJsonObject(pipeline)) return rule;
		// step: a free run that sends nothing shows no card and is counted at none, so its nodes need no read
		const sends = act.name === 'submit' && isJsonObject(first) && first.data !== undefined;
		if (rule === FREE && !sends) return rule;
		const nodes = await this.names.mediaIn(pipeline);
		return nodes !== null && nodes.length === 0 ? rule : startsMedia(rule, nodes, sends);
	}

	/** Whether a pipeline a call sends may make media (Names.mediaIn), as MediaRead says it. */
	private async mediaOf(pipeline: unknown): Promise<MediaRead> {
		const nodes = await this.names.mediaIn(pipeline);
		return nodes === null ? 'unread' : nodes.length > 0 ? 'media' : 'none';
	}

	/**
	 * Whether a run this conversation did not start may make media: its control's own pipeline, read once per
	 * run in this turn and kept nowhere else, holds a node that may (readPipelineMedia). The server reads a run's
	 * pipeline only for a caller who may see the run (getTaskPipeline), so another person's run, another org's
	 * published pipe, a read that fails or takes too long, and a target with no token all count as making media.
	 */
	private foreignMedia(target: RunTarget): Promise<MediaRead> {
		const { token } = target;
		if (!token) return Promise.resolve('unread');
		let read = this.foreignReads.get(token);
		if (!read) {
			read = capped<MediaRead>(
				async () => {
					const client = requireClient(this.o.client);
					return (await readPipelineMedia(client, await client.getTaskPipeline(token))).length > 0 ? 'media' : 'none';
				},
				'unread',
				this.o.signal
			);
			this.foreignReads.set(token, read);
		}
		return read;
	}

	/**
	 * rate() for the approve step. A grant never covers running the code of an app the agent wrote or
	 * deployed (agentMade): booting it, clicking in it (use_app), or running its pipe by reference. A
	 * call that a matching run record made free gets its listed ask back when the run's control is gone
	 * or the workspace switched scope (RunLedger.recheck), so Ask shows the card and Auto refuses.
	 */
	private async ratedAsListed(act: ToolAct): Promise<Rule> {
		const rule = rate(act.name, act.params, true, this.o.runs, this.o.vfs);
		if (rule !== FREE && rule.tier === 'ask' && rule.grant && (act.name === BOOT_ACT || act.name === USE_APP || PIPELINE_RUNS.has(act.name)) && (await this.agentMade(act))) return agentCodeRule(rule);
		// step: a deploy of a folder whose app id another folder also claims ships this folder as that app's next version, so it asks with no grant
		if (rule !== FREE && rule.tier === 'ask' && act.name === DEPLOY_APP) {
			const others = await this.otherClaimants(act.params[0], act.params[1]);
			if (others.length > 0) {
				const own = rule.card;
				const note = `Another folder also claims this app id (${others.join(', ')}), so this replaces what that app ships as its next version.`;
				return {
					...rule,
					grant: undefined,
					card: async (params, n) => {
						const base = await own(params, n);
						return { ...base, detail: [base.detail, note].filter(Boolean).join(' ') };
					},
				};
			}
		}
		// step: publish_node promises "only you", so putting a node in front of others, turning it on there again, or sending it to review asks every time;
		// so does a pipeline deployed or published to anyone but the user
		const first = act.params[0];
		const target = act.name === 'deploy.add' ? (isJsonObject(first) ? first.deployTo : '@me') : act.name === 'deploy.deploy' ? act.params[2] : act.name === 'deploy.enable' ? act.params[1] : act.name === 'submitApp' ? '@public' : '@me';
		if (rule !== FREE && rule.tier === 'ask' && target !== '@me' && (act.name === 'deploy.add' || (await this.mayBeNode(first, act.name === 'deploy.deploy')))) return { ...rule, always: true };
		const listed = listedRule(act.name, true);
		if (rule !== FREE || listed === FREE || listed.tier !== 'ask' || !listed.target) return rule;
		return (await this.moved(listed.target(act.params))) === null ? rule : listed;
	}

	/**
	 * Whether an id on the deploy rail is a node's, or may be. Its versions in the registry say its kind (the
	 * read the server decides the publish permission by), so a node published elsewhere, or whose folder is
	 * gone, counts; a read that fails or finds no version counts too, and so does a version that names no
	 * kind: only one that says pipe or app is not a node. A node folder of that id in the workspace is a second yes.
	 * With `pipes`, a pipeline counts as well.
	 */
	private async mayBeNode(id: unknown, pipes = false): Promise<boolean> {
		if (typeof id !== 'string' || (await this.o.vfs.stat(`nodes/${moduleOf(id)}`)) === 'dir') return true;
		const newest: unknown = await capped(async () => (await requireClient(this.o.client).deploy.versions(id, { pageSize: 1 })).rows[0], undefined, this.o.signal);
		return !isJsonObject(newest) || (newest.kind !== 'app' && (pipes || newest.kind !== 'pipe'));
	}

	/**
	 * Reads the status of the run a call names again, when a record matches it.
	 *
	 * @returns Why it is no longer the run recorded; null when no record matches, or it still is.
	 */
	private async moved(target: RunTarget): Promise<string | null> {
		const { runs } = this.o;
		const record = runs?.owned(target);
		if (!runs || !record) return null;
		return (await capped(async () => ({ why: await runs.recheck(record) }), { why: 'its status took too long to read' }, this.o.signal)).why;
	}

	/**
	 * Wraps a call that Auto or its grant let through on this conversation's
	 * run so it reads the run's status again right before it calls the client,
	 * and refuses when the run is no longer the one this conversation started.
	 */
	private rechecked(name: string, target: RunTarget, record: RunRecord, run: () => Promise<string>): () => Promise<string> {
		return async () => {
			const why = this.o.runs ? await this.o.runs.recheck(record) : "nothing records which runs are this conversation's";
			if (why !== null) throw new RefusedError(noLongerOwned(name, await this.names.run(target), why));
			return run();
		};
	}

	/**
	 * A use or submit with a pipeline lands on a live run of the pipeline's project and source when one is up
	 * (the server restarts it in place with the pipeline sent when that differs from what it runs, keeping its
	 * token), and starts a run only when none is. On a run this conversation did not start, or one whose status
	 * no longer matches its record, a use is rated as that run's restart and a submit as the send of its data.
	 * The server also matches the configuration, which the task list doesn't show, so a live run of another
	 * configuration counts too. A use with `useExisting` attaches to the run as it runs, so it is not one.
	 * Only the caller's own runs count: the server lands the call only on a run whose caller is the caller, so
	 * another person's run the task list shows (an admin sees them) is passed over. A run a team or an org owns
	 * still counts, since its row doesn't say whose call it serves. The pipeline's project and source are read as
	 * the client sends it (sentPipeline), so a file wrapped twice is matched as the run it lands on, and a use's
	 * `token` is its project, as the server takes it (landingProject).
	 *
	 * @returns The act it is rated as, the run's token, and the pipeline the call sends (its card's media note is read
	 *   from it); undefined for any other call, and for a call that starts a run or lands on this conversation's.
	 * @throws When the live runs can't be read in time.
	 */
	private async foreignRun(act: ToolAct): Promise<{ act: ToolAct; token: string; sent: unknown } | undefined> {
		const [o] = act.params;
		// step: read as the client sends it, every wrapper off (sentPipeline), as the mark and landsOn read it
		const pipeline = isJsonObject(o) ? sentPipeline(o.pipeline) : undefined;
		if ((act.name !== 'submit' && act.name !== 'use') || !isJsonObject(o) || !isJsonObject(pipeline)) return undefined;
		const project = landingProject(act.name, o, pipeline);
		if (project === undefined) return undefined;
		if (act.name === 'use' && o.useExisting === true) return undefined;
		const source = o.source ?? pipeline.source;
		const tasks = await capped(() => requireClient(this.o.client).getTasks(), null, this.o.signal);
		if (!tasks) throw new Error(`Not done: the live pipeline runs couldn't be read, so it is unknown whether ${act.name} would reach a run this conversation did not start. Try again.`);
		const me = this.o.client()?.getAccountInfo()?.userId;
		const live = tasks.filter((t) => isJsonObject(t.pipeline) && t.pipeline.project_id === project && (source === undefined || t.source === source) && !anotherPersonsRun(t, me));
		for (const t of live) {
			const run = byToken(t.token);
			if (this.o.runs?.owned(run) && (await this.moved(run)) === null) continue;
			// a row with no token still asks: it names no run a reply could be adopted for
			return { act: act.name === 'use' ? { name: 'restart', params: [{ token: t.token }] } : { name: 'send', params: [t.token, o.data] }, token: run.token ?? '', sent: o.pipeline };
		}
		return undefined;
	}

	/**
	 * Who started the run, for an Ask card, after the status read Auto's run
	 * step makes: a control this conversation started that is gone, or seen
	 * from another scope, is not confirmed.
	 */
	private async startedBy(target: RunTarget): Promise<string> {
		if (!this.o.runs?.owned(target)) return 'This conversation did not start it.';
		const why = await this.moved(target);
		return why === null ? 'This conversation started it.' : `Not confirmed as this conversation's run: ${why}.`;
	}

	private prefs(): ApprovalPrefs {
		return this.o.settings?.read() ?? DEFAULT_PREFS;
	}

	/**
	 * Wraps a let-through start (use, submit, restart) so that while it runs, a request of this turn into a run of
	 * this conversation's it may land on waits for it (afterStarts). It is registered as it begins, before any
	 * await, so a request that runs after it began always sees it.
	 */
	private asStart(act: ToolAct, go: () => Promise<string>): () => Promise<string> {
		const lands = landsOn(act);
		return async () => {
			const running = go();
			const start = { lands, settled: running.catch(() => undefined) };
			this.starting.add(start);
			try {
				return await running;
			} finally {
				this.starting.delete(start);
			}
		};
	}

	/**
	 * Wraps a let-through request into a run this conversation started (send, chat, tool, a submit by token). While a
	 * start of this turn that may land on that run is running, the request waits for it. It is then decided again,
	 * from inside the call, when the record now says the run makes media and the first decision did not count it: a
	 * start that ended while that decision's card waited is caught so too. The loop approves a request only once every
	 * start of its wave began (wave/loop.ts runWave), so the order the model planned them in does not matter. A Stop
	 * during the wait ends it, and the request is not sent.
	 *
	 * @param counted - Whether the run's record was marked before the first decision, so that it took the media rule.
	 */
	private afterStarts(act: ToolAct, run: () => Promise<string>, go: () => Promise<string>, target: RunTarget, counted: boolean): () => Promise<string> {
		return async () => {
			const now = this.o.runs?.owned(target);
			const landing = now ? [...this.starting].filter((start) => start.lands(now)).map((start) => start.settled) : [];
			if (landing.length > 0) {
				// step: a Stop while it waits ends the wait, and the request is not sent
				const waited = await untilStopped(Promise.all(landing), this.o.signal);
				if (waited === 'stopped' || this.o.signal.aborted) throw new RefusedError(afterStop(act.name));
			}
			if (counted || !this.o.runs?.owned(target)?.media) return go();
			return (await this.decide(act, run, { inTool: true })).go();
		};
	}

	/**
	 * Wraps a let-through run so the checked client accepts the one call it
	 * announced. The pass is added when the run starts and dropped when it
	 * settles, used or not.
	 */
	private withPass(act: ToolAct, run: () => Promise<string>): () => Promise<string> {
		const key = passKey(act.name, callParams(act));
		return async () => {
			const held = this.passes.get(key) ?? { running: 0, left: 0 };
			held.running += 1;
			held.left += 1;
			this.passes.set(key, held);
			try {
				return await run();
			} finally {
				held.running -= 1;
				held.left = Math.min(held.left, held.running);
				if (held.running === 0 && this.passes.get(key) === held) this.passes.delete(key);
			}
		};
	}

	/** Takes one pass for a call, if a let-through run holds one. */
	private take(key: unknown): boolean {
		const held = this.passes.get(key);
		if (!held || held.left === 0) return false;
		held.left -= 1;
		return true;
	}

	/**
	 * Gives a let-through call that is still running one more use of the
	 * checked client, for the same call only: its retry once the user answered
	 * the consent question its first use was refused with. Its pass must be
	 * spent; a renew that is not used is dropped when the run settles.
	 *
	 * @param name - The method's dotted name.
	 * @param params - The call's arguments, as the client gets them.
	 * @returns True when a pass was given; false when no let-through run of this call is running or its pass is unused.
	 */
	renew(name: string, params: readonly unknown[]): boolean {
		const held = this.passes.get(passKey(name, params));
		if (!held || held.left >= held.running) return false;
		held.left += 1;
		return true;
	}

	/**
	 * The checked view of one client object. Every function is checked by its dotted
	 * name and every object gets its own view, so an unlisted sub-client is still
	 * checked. Methods run on the real object, so `this` holds, sync stays sync, and
	 * a method's own inner calls (publishApp calls this.call) are not checked again.
	 * @param prefix - '' for the client, `deploy.` for its `deploy`.
	 */
	private view(target: object, prefix: string): object {
		const known = this.views.get(target);
		if (known) return known;
		const view = new Proxy(target, {
			get: (real, prop) => {
				const value: unknown = Reflect.get(real, prop, real);
				if (typeof prop !== 'string' || value === (Object.prototype as unknown as Record<string, unknown>)[prop]) return value;
				const name = `${prefix}${prop}`;
				if (typeof value === 'function') {
					return (...params: unknown[]): unknown => {
						this.check(name, params);
						return value.apply(real, params);
					};
				}
				return typeof value === 'object' && value !== null ? this.view(value, `${name}.`) : value;
			},
		});
		this.views.set(target, view);
		return view;
	}

	/**
	 * The backstop, run on every client call a toolkit makes.
	 *
	 * @throws blocked for a never method; afterStop for an ask method once the run is stopped; unannounced for an ask method with no pass.
	 */
	private check(name: string, params: readonly unknown[]): void {
		// step: a node upload is refused by its rule, except the one a running publish_node holds a pass for
		if (isNodeUpload(name, params) && this.take(passKey(name, params))) {
			if (this.o.signal.aborted) throw new Error(afterStop(name));
			return;
		}
		const rule = rate(name, params, false, this.o.runs, this.o.vfs);
		if (rule === FREE) return;
		if (rule.tier === 'never') throw new Error(blocked(name, rule.why));
		if (this.o.signal.aborted) throw new Error(afterStop(name));
		if (!this.take(passKey(name, params))) throw new Error(unannounced(name));
	}
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The key a pass is kept under. The params are the very values the tool's run
 * passes (rocketride_client applies the same array; publish_app passes the same
 * primitives), so their JSON matches without sorting keys. publish_node and the
 * upload it makes are keyed by the package itself, the one byte array packed
 * before the user was asked, so the pass lets no other package through.
 */
function passKey(name: string, params: readonly unknown[]): unknown {
	if (name === PUBLISH_NODE) return params[3];
	const [o] = params;
	if (isNodeUpload(name, params) && isJsonObject(o)) return o.data;
	return `${name}(${JSON.stringify(params)})`;
}

/** Settles as `answer` does (a card's answer, or a wait), or with 'stopped' once the run is stopped, whichever is first. */
function untilStopped<T>(answer: Promise<T>, signal: AbortSignal): Promise<T | 'stopped'> {
	if (signal.aborted) return Promise.resolve('stopped');
	return new Promise((resolve) => {
		const stop = (): void => resolve('stopped');
		signal.addEventListener('abort', stop, { once: true });
		void answer.then((value) => {
			signal.removeEventListener('abort', stop);
			resolve(value);
		});
	});
}
