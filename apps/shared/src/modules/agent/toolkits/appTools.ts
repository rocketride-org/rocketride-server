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
// APP TOOLS — create an app, deploy a version, publish it
// =============================================================================

/**
 * The tools that take an app from nothing to live: `create_app` scaffolds an app through the host,
 * `deploy_app` packs and uploads it as the next version and waits for the server build (an upload
 * that fails to build serves nothing), and `publish_app` puts a built version in front of you, a team,
 * or everyone. Creating is free; `deploy_app` names its own act and `publish_app` the one client call it
 * will make (`publishApp` or `submitApp`), and the approval list decides whether the user is asked. A @public
 * binding serves only a `ready` version: submitted, then approved by an admin.
 */

import { appSlugOf, registryIdOf, type RocketRideClient } from 'rocketride';

import { buildStateOf } from '../../../tools/appdev/servingStatus';
import { COVERS, coverOf } from '../covers';
import type { AgentHost } from '../host';
import { AgentTool, AgentToolkit, type ToolStep } from '../tools';
import { messageOf, numberArg, redactText, requireClient, sleep, textArg, type ClientGetter } from './common';
import { AGENT_ORIGIN } from './filesystem';
import { findApp, readApps, type AppEntry } from './inventory';

// =============================================================================
// TYPES
// =============================================================================

/** One version on an app's rail, as the client returns it. */
type Version = Awaited<ReturnType<RocketRideClient['listDeployments']>>[number];

/** An app that has the ids deploy and publish need: its manifest id, and the registry id (`<developerId>.<slug>`) every rail verb takes. */
type IdentifiedApp = AppEntry & { id: string; registryId: string };

/** The audiences `publish_app` takes. */
type Target = 'me' | 'team' | 'public';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Same rule as `APP_NAME_RE` in `apps/shared/src/tools/appdev/views/new-app/NewAppForm.tsx`. */
const APP_NAME_RE = /^[a-z][a-zA-Z0-9_-]*$/;

/**
 * Same rule as `DISPLAY_NAME_RE` in `packages/client-typescript/src/app-scaffold/index.ts` (and the
 * Python scaffold's): 1 to 80 letters, digits, spaces and `- _ . ' ( ) & ,`. Checked here too, so the
 * refusal does not depend on which scaffold copy the bundle links, and comes before the scaffold starts.
 */
const DISPLAY_NAME_RE = /^[\p{L}\p{M}\p{Nd} _.'()&,-]{1,80}$/u;

/** The templates the scaffold offers. */
const TEMPLATES = ['Blank', 'Dashboard'] as const;

const TARGETS: readonly Target[] = ['me', 'team', 'public'];

/** How much of a failed build's log the model reads: the end, where the error is. */
const BUILD_LOG_TAIL_CHARS = 8_000;

/** The loop's time limit for a `deploy_app` call (run.ts): packing, uploading and building an app outlasts the default. */
export const DEPLOY_APP_TIMEOUT_MS = 600_000;

/** How long `deploy_app` waits for the server build, unless the host says otherwise. It ends inside DEPLOY_APP_TIMEOUT_MS, so the model hears where the build got to. */
const DEFAULT_BUILD_WAIT_MS = 540_000;

/** How often `deploy_app` asks for the build's progress, unless the host says otherwise. */
const DEFAULT_POLL_MS = 3_000;

/** RECIPE_UI.md's hues and looks: the two a new app is offered are picked here, so that apps do not all open alike. */
const HUES = ['25 red', '50 orange', '85 gold', '145 green', '195 teal', '235 blue', '270 indigo', '305 purple', '350 pink'];
const LOOKS = ['block', 'dark', 'split'];

/** Two starting looks for a new app, apart in hue and in look, picked by its folder name. */
function looksFor(folder: string): string {
	const seed = [...folder].reduce((sum, ch) => (sum * 31 + ch.charCodeAt(0)) >>> 0, 0);
	// hues four places apart in the list are at least 60 degrees apart
	const look = (n: number): string => `hue ${HUES[(seed + 4 * n) % HUES.length]}, look ${LOOKS[(seed + n) % LOOKS.length]}`;
	return `Two starting looks, in RECIPE_UI.md's terms: (a) ${look(0)}; (b) ${look(1)}. Use the one that suits this customer, or the look the request itself calls for.`;
}

/** What the model reads about create_app's `cover`, in Builder mode only: every kind, once. */
const COVER_DESCRIPTION = `The drawing the app's card shows until there is a picture of it: the kind that matches what the app is for its user. One of ${Object.keys(COVERS).join(', ')} (screen when none fits). A few have named poses, written kind:pose: ${Object.entries(COVERS)
	.filter(([, poses]) => poses.length > 0)
	.map(([kind, poses]) => `${kind} ${poses.join(' or ')}`)
	.join(', ')}; for example game:snake.`;

/** The group's instructions, joined into the system prompt when the group is mounted. */
const INSTRUCTIONS = `## Apps

- A preview the user opened themselves holds your changes until they press the button over the preview that runs them (Approve and run, or Run changes), so tell them to; one you opened with show_view takes them in when check_app rebuilds it.
- Make a new app with create_app, not by writing its files, because the scaffold sets up the manifest and the build.
- Publish only when the user asks you to, because it puts the app in front of other people. publish_app asks the user first; if they say no, don't retry, ask what they want instead.
- If deploy_app or publish_app says the organization has no developer id, tell the user an org admin must set one, because you can't.`;

/** What the model reads about `deploy_app`: when to use it, when not to, one example. */
const DEPLOY_DESCRIPTION = `Upload the app as its next version and wait for the server build, then say whether the build is OK or return its errors.

Use it:
- when the app works and the user wants it shipped, after check_app passes;
- to put a fix in front of the server build, which type-checks the app again.

Don't use it:
- to preview a change: check_app builds it, and show_view shows it to the user;
- to put the version in front of people: use publish_app once the build is OK;
- again after it reports a build failure, until you've fixed the source, because each call adds a version.

The user is asked first; if they say no, don't retry, ask what they want instead. It refuses when the app has uncommitted changes (the user commits them first) and when the organization hasn't claimed a developer id (an org admin does that).

Example: deploy_app { "app": "daybook-ui", "message": "Add the search box" } returns "Deployed v4; server build OK."`;

/** What the model reads about `publish_app`: when to use it, when not to, one example. */
const PUBLISH_DESCRIPTION = `Put a deployed version of an app in front of people. The user is asked first.

Use it:
- when the user asks for the app to be available to themselves, to a team, or to everyone;
- target "me" for the user alone, "team" with team set to a team's name, and "public" for everyone.

Don't use it:
- before deploy_app: there must be a version whose server build is OK;
- on your own initiative: publishing is the user's call;
- to retry after the user said no.

Public goes through review: a private version is submitted for review and goes public only after an admin approves it; call again once it's approved to publish it. version defaults to the newest version whose build is OK.

Example: publish_app { "app": "daybook-ui", "target": "team", "team": "Staging" } publishes the newest built version to the Staging team.`;

// =============================================================================
// ARGUMENTS
// =============================================================================

/**
 * The app a call names, with its manifest id and its registry id; `verb` names the action in errors ("deployed").
 * The registry id is the manifest's slug in the organization's developer namespace, as the App Builder
 * forms it (busHost.ts), with the developer id read from the server.
 *
 * @throws When `app` is missing, matches no app, the app has no manifest id, or the organization has no developer id.
 */
async function appArg(host: AgentHost, client: RocketRideClient, args: Record<string, unknown>, verb: string): Promise<IdentifiedApp> {
	const ref = textArg(args, 'app');
	if (!ref) throw new Error("app is required. Pass an app's folder name, id or name; list_workspace shows them.");
	const app = findApp(await readApps(host.vfs, (id) => host.devSession(id) !== null), ref);
	if (!app.id) {
		const why = app.error ? ` (${app.error})` : '';
		throw new Error(`${app.folder} has no manifest id${why}, so it can't be ${verb}. Add appManifest.id to ${app.path}/package.json, then call the tool again.`);
	}
	const registryId = registryIdOf(appSlugOf(app.id), (await client.developerStatus()).developerId);
	if (!registryId) throw new Error(`${app.id} can't be ${verb}: the organization has no developer id yet, and an org admin must set one before any app can be deployed or published.`);
	return { ...app, id: app.id, registryId };
}

function audienceWords(target: Target, team: string): string {
	if (target === 'me') return 'you';
	return target === 'team' ? `team ${team}` : 'everyone';
}

// =============================================================================
// BUILDS AND VERSIONS
// =============================================================================

/** A sorted copy, newest first (the server sends it that way; this does not rely on it). */
function newestFirst(rail: Version[]): Version[] {
	return [...rail].sort((a, b) => b.registryVersion - a.registryVersion);
}

/**
 * The version number in the server's reply to an app upload (`{ artifact: <rail entry> }`). The client
 * types the artifact as a pipeline's, which has no `registryVersion`, so it is read untyped.
 */
function uploadedVersion(reply: unknown): number | undefined {
	if (typeof reply !== 'object' || reply === null) return undefined;
	const artifact = (reply as { artifact?: unknown }).artifact;
	if (typeof artifact !== 'object' || artifact === null) return undefined;
	const version = (artifact as { registryVersion?: unknown }).registryVersion;
	return typeof version === 'number' && Number.isInteger(version) && version > 0 ? version : undefined;
}

// =============================================================================
// TOOLKIT
// =============================================================================

/** The app toolkit: create, deploy and publish each name their act for the approval list (create's is free, and marks the app as the agent's). */
export class AppToolkit extends AgentToolkit {
	readonly name = 'apps';
	readonly instructions = INSTRUCTIONS;

	/** Returns the connected client, or null. */
	private readonly client: ClientGetter;
	/** The host: the workspace, the scaffold, the packer and the dev sessions. */
	private readonly host: AgentHost;
	/** How often to ask for the build's progress. */
	private readonly pollMs: number;
	/** How long to wait for the build. */
	private readonly buildWaitMs: number;
	/** Aborted when the user stops the run; the build wait ends. */
	private readonly signal?: AbortSignal;
	/** Hides the values the run's file tools hid. */
	private readonly hide: (text: string) => string;
	/** Hears each file a scaffold wrote. */
	private readonly created?: (path: string) => void;
	/** Told just before a scaffold writes the new app's files. */
	private readonly onScaffold?: () => void;
	/** Reads a file the way read_file does, so the run counts it as read. */
	private readonly page?: (path: string) => Promise<string>;
	/** Whether the host is in Builder mode: only then does create_app take a cover. */
	private readonly builder: boolean;

	/**
	 * Builds the toolkit.
	 *
	 * @param opts - Timing: how often to read the build's progress (default 3 s) and how long to wait for it (default 540 s); the run's stop signal; what hides the values the run's file tools hid before a build log is cut; what hears each file create_app wrote; who to tell before a scaffold writes files; and whether the host is in Builder mode.
	 */
	constructor(client: ClientGetter, host: AgentHost, opts: { pollMs?: number; buildWaitMs?: number; signal?: AbortSignal; hide?: (text: string) => string; created?: (path: string) => void; onScaffold?: () => void; page?: (path: string) => Promise<string>; builder?: boolean } = {}) {
		super();
		this.client = client;
		this.host = host;
		this.pollMs = opts.pollMs ?? DEFAULT_POLL_MS;
		this.buildWaitMs = opts.buildWaitMs ?? DEFAULT_BUILD_WAIT_MS;
		this.signal = opts.signal;
		this.hide = opts.hide ?? ((text) => text);
		this.created = opts.created;
		this.onScaffold = opts.onScaffold;
		this.page = opts.page;
		this.builder = opts.builder ?? false;
	}

	/**
	 * create_app, made ready: checks the arguments and names the act. Free by the approval list, but
	 * letting the act through marks the new folder as the agent's, so no grant covers running its code
	 * (approval.ts). A display name outside the scaffold's safe set (DISPLAY_NAME_RE) is refused here, before
	 * the run starts, so a refusal leaves the turn's Undo as it was; the scaffold checks it again.
	 *
	 * @returns The step: its act (`create_app` on `[apps/<appName>-ui]`, the folder the scaffold writes) and its run.
	 * @throws When a name is wrong or the folder is taken.
	 */
	private async prepareCreate(args: Record<string, unknown>): Promise<ToolStep> {
		const appName = textArg(args, 'appName');
		if (!appName) throw new Error("appName is required. Give a short lowercase name such as 'daybook'; the app's folder is named after it.");
		if (!APP_NAME_RE.test(appName)) {
			throw new Error(`appName '${appName}' isn't valid. Start with a lowercase letter, then use only letters, digits, hyphens and underscores, for example 'daybook'.`);
		}
		const displayName = textArg(args, 'displayName');
		if (!displayName) throw new Error("displayName is required. It's the name people see, for example 'Daybook'.");
		// step: refused here, before the run tells onScaffold (which ends the turn's Undo) and before anything is written
		if (!DISPLAY_NAME_RE.test(displayName)) throw new Error(`displayName ${JSON.stringify(displayName)} isn't valid. Use 1 to 80 letters, digits, spaces and - _ . ' ( ) & , only, for example 'Daybook'.`);
		const template = textArg(args, 'template') || 'Blank';
		if (!(TEMPLATES as readonly string[]).includes(template)) throw new Error(`template must be ${TEMPLATES.join(' or ')}. Leave it out for Blank.`);

		const path = `apps/${appName}-ui`;
		if ((await this.host.vfs.stat(path)) !== null) throw new Error(`${path} already exists. Pick another appName, or edit that app instead.`);
		// step: a store may compare names without case, where a folder differing only in case is the same folder
		const alias = (await this.appFolders()).find((name) => name.toLowerCase() === `${appName}-ui`.toLowerCase());
		if (alias !== undefined) throw new Error(`apps/${alias} already exists, and ${path} differs from it only in case. Pick another appName, or edit that app instead.`);
		return { act: { name: 'create_app', params: [path] }, run: () => this.create(appName, displayName, template, this.builder ? args.cover : undefined) };
	}

	/**
	 * Records a new app's cover in its package.json (appManifest.cover). It only picks a drawing, so nothing here
	 * fails the create: a cover that is no known kind, or cannot be saved, is left out and the model is told.
	 *
	 * @returns What the result adds; empty when no cover was given or it was recorded.
	 */
	private async recordCover(folder: string, given: unknown): Promise<string> {
		if (given === undefined || given === null || given === '') return '';
		const cover = coverOf(given);
		if (!cover) return "\nNo cover was recorded: it wasn't one of the kinds. The app itself is fine.";
		const file = `apps/${folder}/package.json`;
		try {
			const raw = await this.host.vfs.read(file);
			const pkg = (typeof raw === 'string' ? JSON.parse(raw) : raw) as { appManifest?: Record<string, unknown> } | null | undefined;
			if (!pkg?.appManifest) throw new Error('package.json has no appManifest');
			await this.host.vfs.write(file, `${JSON.stringify({ ...pkg, appManifest: { ...pkg.appManifest, cover } }, null, '\t')}\n`, AGENT_ORIGIN);
			return '';
		} catch (err) {
			console.log(`[agent] the cover of apps/${folder} was not recorded: ${messageOf(err)}`);
			return '\nNo cover was recorded: package.json could not be saved with it. The app itself is fine.';
		}
	}

	/** A new app's files, looks and starter screen, so the next step can write the screen. Empty when the run gave no reader, or the screen cannot be read. */
	private async starter(folder: string): Promise<string> {
		if (!this.page) return '';
		const root = `apps/${folder}/`;
		const screen = `${root}src/App.tsx`;
		const names = this.host.vfs.listEntries().filter((entry) => entry.type === 'file' && entry.path.startsWith(root)).map((entry) => entry.path.slice(root.length));
		const shown = await this.page(screen).catch(() => null);
		if (shown === null) return '';
		return `\nFiles: ${names.join(', ')}. Pipelines go in ${root}pipelines/<name>.pipe.\n${looksFor(folder)}\nThis is its starter screen. It counts as read: replace it with write_file, no read_file needed.\n${shown}`;
	}

	/** The folder names under apps/; none when apps/ does not exist yet. */
	private async appFolders(): Promise<string[]> {
		if ((await this.host.vfs.stat('apps')) === null) return [];
		return (await this.host.vfs.list('apps')).filter((entry) => entry.type === 'dir').map((entry) => entry.name);
	}

	/**
	 * Scaffolds a new app, once its act is let through.
	 *
	 * @returns The new app's id and folder.
	 * @throws When the scaffold fails (a display name it refuses included).
	 */
	private async create(appName: string, displayName: string, template: string, cover?: unknown): Promise<string> {
		this.onScaffold?.();
		let folder = `${appName}-ui`;
		try {
			const made = await this.host.scaffoldApp({ appName, displayName, template: template as (typeof TEMPLATES)[number] });
			folder = made.folder;
			const uncovered = await this.recordCover(made.folder, cover);
			return `Created ${made.appId} in apps/${made.folder}.${uncovered}${await this.starter(made.folder)}`;
		} finally {
			// step: the scaffold writes past the file toolkit, and its folder was new, so every file in it is one
			// the run created, also when the scaffold failed after writing some of them
			for (const entry of this.host.vfs.listEntries()) {
				if (entry.type === 'file' && entry.path.startsWith(`apps/${folder}/`)) this.created?.(entry.path);
			}
		}
	}

	/**
	 * deploy_app, made ready: checks the arguments and names the act the user is asked about.
	 * Only reads; packing, uploading and the build wait are the run's.
	 *
	 * @returns The step: its act and its run.
	 * @throws When an argument is wrong or no client is connected.
	 */
	private async prepareDeploy(args: Record<string, unknown>): Promise<ToolStep> {
		const client = requireClient(this.client);
		const app = await appArg(this.host, client, args, 'deployed');
		const message = textArg(args, 'message');
		if (!message) throw new Error('message is required. Say in a few words what changed; the registry keeps it with the version.');
		return {
			// the folder is what is packed: the card names it, and another folder claiming the same id makes it ask (approval.ts)
			act: { name: 'deploy_app', params: [app.id, app.path] },
			run: () => this.deploy(client, app, message),
		};
	}

	/**
	 * deploy_app's run, once its act is let through: uploads the app as its next version and waits for the server build.
	 *
	 * @returns Whether the server build is OK, failed (with its log) or still running.
	 * @throws When the app cannot be packed or uploaded; the error passes through unchanged.
	 */
	private async deploy(client: RocketRideClient, app: IdentifiedApp, message: string): Promise<string> {
		const data = await this.host.packApp(app.folder);
		const before = newestFirst(await client.listDeployments(app.registryId))[0]?.registryVersion ?? 0;
		const reply = await client.deploy.add({ kind: 'app', data, comment: message });

		// The version is registered now; a failure from here on must not read as a failed upload.
		try {
			return await this.waitForBuild(client, app.registryId, before, uploadedVersion(reply));
		} catch (err) {
			throw new Error(`The new version of ${app.id} was uploaded, but reading its build failed: ${messageOf(err)}. Don't deploy again for this change; tell the user to check the version list in the app's Deploy view.`);
		}
	}

	/**
	 * Watches the version just uploaded until its build finishes or the wait runs out. A teammate's
	 * deploy can land beside ours, so the version is fixed once: the one the upload's reply names,
	 * else the first to appear above `before`.
	 *
	 * @param appId - The app's registry id (`<developerId>.<slug>`).
	 */
	private async waitForBuild(client: RocketRideClient, appId: string, before: number, uploaded: number | undefined): Promise<string> {
		const deadline = Date.now() + this.buildWaitMs;
		let target = uploaded;
		let version: Version | undefined;
		for (;;) {
			const rail = await client.listDeployments(appId);
			if (target === undefined)
				target = newestFirst(rail)
					.filter((v) => v.registryVersion > before)
					.at(-1)?.registryVersion;
			version = rail.find((v) => v.registryVersion === target) ?? version;
			if (version) {
				const state = buildStateOf(version);
				if (state === 'ok') return `Deployed v${version.registryVersion}; server build OK.`;
				if (state === 'failed') {
					const { log } = await client.buildLog(appId, version.registryVersion);
					// hide and redact before the cut: a cut inside a value leaves a part nothing matches
					return `Deployed v${version.registryVersion}; server build FAILED:\n${redactText(this.hide(log)).slice(-BUILD_LOG_TAIL_CHARS) || '(the build recorded no log)'}`;
				}
			}
			if (Date.now() >= deadline || this.signal?.aborted) break;
			await sleep(this.pollMs, this.signal);
		}

		const waited = this.signal?.aborted ? 'when the run was stopped' : `after ${Math.round(this.buildWaitMs / 1000)} s`;
		if (target === undefined) return `Deployed, but the new version isn't on the version list ${waited}. Tell the user to check the app's Deploy view.`;
		return `Deployed v${target}; the server build is still running (${version?.buildStatus ?? 'queued'}) ${waited}.`;
	}

	/**
	 * Gets a publish ready: checks the arguments, picks the version, and names
	 * the client call that publishes or submits it. Only reads.
	 *
	 * @returns The step: its act and run, or a run that only reports when there is nothing to do.
	 * @throws When an argument is wrong or the version cannot serve yet.
	 */
	private async preparePublish(args: Record<string, unknown>): Promise<ToolStep> {
		const target = textArg(args, 'target') as Target;
		if (!TARGETS.includes(target)) throw new Error("target must be 'me', 'team' or 'public'.");
		const team = textArg(args, 'team');
		if (target === 'team' && !team) throw new Error("team is required when target is 'team'. Pass the team's name.");
		const requested = numberArg(args, 'version', true);
		if (requested !== undefined && requested < 1) throw new Error('version must be a whole number, 1 or more. Leave it out for the newest built version.');
		const client = requireClient(this.client);
		const app = await appArg(this.host, client, args, 'published');

		const version = this.versionToPublish(app, await client.listDeployments(app.registryId), requested);
		const step = this.planFor(client, app, version, target, team);
		return typeof step === 'string' ? { run: async () => step } : step;
	}

	/**
	 * Picks the version to publish and checks it can serve.
	 *
	 * @param requested - The version the call named, if any.
	 * @returns The version: the one named, or the newest whose build is OK.
	 * @throws When the version is missing, or its build failed or is still running.
	 */
	private versionToPublish(app: IdentifiedApp, rail: Version[], requested: number | undefined): Version {
		const versions = newestFirst(rail);
		if (requested === undefined) {
			const built = versions.find((v) => buildStateOf(v) === 'ok');
			if (!built) throw new Error(`${app.id} has no version with a finished server build yet. Call deploy_app, which waits for the build, then publish.`);
			return built;
		}

		const found = versions.find((v) => v.registryVersion === requested);
		if (!found) {
			const known = versions.map((v) => `v${v.registryVersion}`).join(', ');
			throw new Error(`${app.id} has no v${requested}. Versions: ${known || 'none; call deploy_app first'}.`);
		}
		const state = buildStateOf(found);
		if (state === 'failed') throw new Error(`v${requested} of ${app.id} can't be published: its server build failed. Fix the app and call deploy_app for a new version.`);
		if (state === 'running') throw new Error(`v${requested} of ${app.id} can't be published yet: its server build is still running (${found.buildStatus}). Try again when it finishes.`);
		return found;
	}

	/**
	 * Works out what publishing a version to an audience does. Public follows the
	 * review ladder by the version's state: private is submitted for review, one
	 * already waiting is left alone, and an approved one is bound.
	 *
	 * @returns The client call to make, as act and run; or the final text, when there is nothing to do.
	 * @throws When the version's state cannot be published to everyone.
	 */
	private planFor(client: RocketRideClient, app: IdentifiedApp, version: Version, target: Target, team: string): ToolStep | string {
		const n = version.registryVersion;
		const bind = (audience: string): ToolStep => ({
			act: { name: 'publishApp', params: [app.registryId, n, audience] },
			run: async () => {
				await client.publishApp(app.registryId, n, audience);
				return `Published v${n} to ${audienceWords(target, team)}.`;
			},
		});

		if (target === 'me') return bind('@me');
		if (target === 'team') return bind(`@${team}`);

		switch (version.state) {
			case 'private':
				return {
					act: { name: 'submitApp', params: [app.registryId, n] },
					run: async () => {
						await client.submitApp(app.registryId, n);
						return `Submitted v${n} for review; it goes public after an admin approves it.`;
					},
				};
			case 'submit':
				return `v${n} is already waiting for review.`;
			case 'ready':
				return bind('@public');
			default:
				throw new Error(`v${n} of ${app.id} is '${version.state}', so it can't go public. Call deploy_app for a new version and publish that.`);
		}
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: 'create_app',
				description: ['Create a new app from a template, in apps/<appName>-ui.', '- appName is a short lowercase name that starts with a letter, such as daybook; the folder is named after it, and a name already taken is refused.', '- template is Blank (the default) or Dashboard.', "- It returns the new app's id, its file names and its starter screen, src/App.tsx, which then counts as read: write your screen over it, then run check_app on it."].join('\n'),
				parameters: {
					type: 'object',
					properties: {
						appName: { type: 'string', pattern: APP_NAME_RE.source, description: "Short name: a lowercase letter, then letters, digits, '-' or '_' (for example daybook). The folder becomes <appName>-ui" },
						displayName: { type: 'string', description: "The name people see (for example 'Daybook'): 1 to 80 letters, digits, spaces and - _ . ' ( ) & ," },
						template: { type: 'string', enum: [...TEMPLATES], description: 'Starting point (default Blank)' },
						...(this.builder ? { cover: { type: 'string', description: COVER_DESCRIPTION } } : {}),
					},
					required: ['appName', 'displayName'],
					additionalProperties: false,
				},
				prepare: (args) => this.prepareCreate(args),
				// whole, because the starter screen in it counts as read and is one read page at most
				show: (result) => result,
			}),
			new AgentTool({
				name: 'deploy_app',
				description: DEPLOY_DESCRIPTION,
				parameters: {
					type: 'object',
					properties: {
						app: { type: 'string', description: "The app's folder name, manifest id or name; list_workspace shows them" },
						message: { type: 'string', description: 'What changed, in a few words; kept with the version' },
					},
					required: ['app', 'message'],
					additionalProperties: false,
				},
				prepare: (args) => this.prepareDeploy(args),
			}),
			new AgentTool({
				name: 'publish_app',
				description: PUBLISH_DESCRIPTION,
				parameters: {
					type: 'object',
					properties: {
						app: { type: 'string', description: "The app's folder name, manifest id or name; list_workspace shows them" },
						target: { type: 'string', enum: [...TARGETS], description: "'me' for the user alone, 'team' for a team (set team), 'public' for everyone (goes through review)" },
						team: { type: 'string', description: "The team's name; required when target is 'team'" },
						version: { type: 'integer', minimum: 1, description: 'Registry version to publish (default: the newest whose server build is OK)' },
					},
					required: ['app', 'target'],
					additionalProperties: false,
				},
				prepare: (args) => this.preparePublish(args),
			}),
		];
	}
}
