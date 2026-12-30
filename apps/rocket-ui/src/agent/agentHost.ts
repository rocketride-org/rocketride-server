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
// AGENT HOST — what rocket-ui hands the agent at startup
// =============================================================================

/**
 * The agent lives in shared code and cannot import rocket-ui, so rocket-ui builds its AgentHost
 * here and installs it right after the workspace is created.
 */

import { appSlugOf } from 'rocketride';
import { scopedPrefs, toolDocUri, type Documents, type PrefsStore, type RocketRideClient } from 'shell';
import { modelSetting, parseModelChoice, type ModelChoice } from 'shared/modules/agent/model';
import { GRANTS, grantsFrom, type AgentDevSession, type AgentHost, type ApprovalControls, type ApprovalPrefs, type ApprovalSettings, type PreviewApp } from 'shared/modules/agent/host';
import { messageOf, sleep } from 'shared/modules/agent/toolkits/common';
import type { AgentReport } from 'shared/modules/agent/turn';
import type { AppBuilderStage, FrameOptions } from 'shared/tools/appdev';
import { STAGE_PREF_KEY } from 'shared/tools/appdev/views/builder/AppBuilderScreen';
import { openToolDocKey, openToolDocument } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { AGENT_MODEL_KEY, APPROVAL_SETTING_KEYS } from 'shared/tools/toolSettings';
import { getDocs } from '../docs';
import { appPrefsStore } from '../surfaces/devtools/devToolPins';
import { scaffoldApp } from '../surfaces/preview/session/appStore';
import { isStageOn } from '../surfaces/mode/stagePlace';
import { findAgentOpenedSession, findDevSession, holdAgentOpenedBuilder, isAgentOpenedBuilder, renewAgentOpenedBuilder, type WebDevSession } from '../surfaces/preview/session/devSession';
import { packPipe } from '../surfaces/pipelines/packBundle';
import { packAppSource } from '../surfaces/preview/session/pack';
import { openWorkspaceFile } from '../surfaces/workspace/vfs/openWorkspaceFile';
import { getWorkspace, listStoredDir, type Workspace } from '../surfaces/workspace/vfs/workspace';
import { openAppPage, RunRecorder, STOP_RUNS_LIMIT_MS } from './appPage';
import { MediaFeed } from './mediaFeed';
import { editorControl } from './editorControls';
import { bootHiddenPreview } from './hiddenPreview';
import { builderUri, showBeside } from './userView';
import { watchPlace } from './watch';

// =============================================================================
// SCAFFOLD DEFAULTS
// =============================================================================

/** The frame the New App wizard starts with (NewAppForm's initial options): full screen. */
const WIZARD_FRAME: FrameOptions = { sidebar: false, statusFooter: false, docTabs: false };

/**
 * The App Builder's UI prefs for one app, as AppBuilderProvider scopes them: the app's own partition,
 * under `appdev`. Through the realm's hub, so the write reaches the manager, which republishes it to the
 * builder's own mirror.
 */
function builderPrefs(appId: string): PrefsStore {
	return scopedPrefs(appPrefsStore(appId), 'appdev');
}

// =============================================================================
// BUILDERS THE AGENT OPENS (show_view)
// =============================================================================

/** The longest show_view waits for a builder it opened to finish its first build, in milliseconds. */
const FIRST_BUILD_LIMIT_MS = 30_000;

/** The longest a check waits for the preview of an app opened early, in milliseconds; past it the check builds a hidden one. */
const EARLY_OPEN_WAIT_MS = 10_000;

/** How often show_view looks for the session of a builder it opened, in milliseconds. */
const SESSION_POLL_MS = 100;

/**
 * Holds an app folder's builder as one the agent opened (holdAgentOpenedBuilder) from before its document
 * (`uri`, the open by folder) opens until the document closes, or the editor area goes. Call settle() once
 * the open is done: a document that did not open lets the hold go at once.
 */
function holdUntilClosed(docs: Documents, uri: string, hold: () => () => void): { settle(): void } {
	const release = hold();
	let opened = false;
	let stop = (): void => undefined;
	const check = (): void => {
		const open = docs.destroyed !== true && docs.getState().documents[uri] !== undefined;
		if (open) {
			opened = true;
			return;
		}
		if (!opened && docs.destroyed !== true) return;
		stop();
		release();
	};
	stop = docs.subscribe(check);
	return {
		settle: () => {
			check();
			// step: the open is done; a document that is not there now never opened
			if (!opened) {
				stop();
				release();
			}
		},
	};
}

/**
 * Waits, at most `limitMs`, until the builder show_view opened for an app folder has attached its preview
 * and settled its first build, so an edit the agent planned after show_view in the same step usually lands
 * after it, and the builder holds it back. The wait is only for the user's view: that build asks the
 * folder's boot approval right before it reads the files (WebDevSession.confirmFiles), however late it runs.
 */
async function firstBuild(app: PreviewApp, ws: Workspace, limitMs: number): Promise<void> {
	const deadline = Date.now() + limitMs;
	while (Date.now() < deadline) {
		const session = findAgentOpenedSession(ws.view, app.folder);
		if (session?.previewAttached) {
			await session.settled({ limitMs: Math.max(1, deadline - Date.now()) });
			return;
		}
		await new Promise((resolve) => setTimeout(resolve, SESSION_POLL_MS));
	}
}

/**
 * The user's own builder document already showing the app's folder, opened by id (the Apps list, the
 * Explorer): open, with a session of that folder the agent did not open. Showing it adopts nothing: such a
 * session holds every change the agent wrote until the user's Reload preview (holdsAgentChanges). Null
 * when there is none, and show_view opens the folder's own (by folder).
 */
function usersBuilder(docs: Documents, app: PreviewApp, ws: Workspace): string | null {
	const slug = appSlugOf(app.id);
	const uri = builderUri(slug);
	if (docs.getState().documents[uri] === undefined) return null;
	const session = findDevSession(slug, ws.view, app.folder);
	return session && !session.agentOpened && session.appId === slug ? uri : null;
}

// =============================================================================
// DEV SESSIONS
// =============================================================================

/** Narrows a dev session to what the agent may use: the user's, a hidden one, or use_app's page lent to a check. */
export function agentDevSession(session: WebDevSession): AgentDevSession {
	return {
		appId: session.appId,
		folder: session.folder,
		get previewAttached() {
			return session.previewAttached;
		},
		// step: a hidden preview adopts no change on its own, so the check's rebuild first waits for the changes
		// being read in, and asks the boot approval again (confirm) right before it reads them; the build then
		// asks once more at its read and compares the folder after it, so a later edit is never built unasked
		rebuild: (confirm) => session.catchUp({ force: true, confirm }),
		subscribeConsole: (l) => session.subscribeConsole(l),
		subscribeErrors: (l) => session.subscribeErrors(l),
		subscribeWatch: (l) => session.subscribeWatch(l),
	};
}

// =============================================================================
// APPROVALS — the user's settings behind the agent's approvals
// =============================================================================

/** Writes one setting, or resets it to its default (undefined): the workspace's updateSetting. */
type SettingWriter = (key: string, value: string | boolean | undefined) => void;

/** The writer RocketApp last pushed. A write comes back through RocketApp's next push, so the workspace is the one source. */
let writeSetting: SettingWriter | null = null;

/**
 * The agent's approval settings: anything but 'auto' reads as Ask, and anything but true as no
 * grant, so a missing or garbled value fails safe.
 */
function approvalPrefsOf(settings: Readonly<Record<string, unknown>>): ApprovalPrefs {
	return {
		mode: settings[APPROVAL_SETTING_KEYS.mode] === 'auto' ? 'auto' : 'ask',
		grants: grantsFrom((grant) => settings[APPROVAL_SETTING_KEYS[grant]] === true),
	};
}

/** Whether two settings agree on the mode and on every grant in GRANTS, so a new grant turned on is never missed as no change. */
function samePrefs(a: ApprovalPrefs, b: ApprovalPrefs): boolean {
	return a.mode === b.mode && GRANTS.every((grant) => a.grants[grant] === b.grants[grant]);
}

/** The user's approval settings for every agent chat in the page. */
class ApprovalFeed {
	private prefs: ApprovalPrefs = approvalPrefsOf({});
	private readonly listeners = new Set<() => void>();

	/** What a run gets: it reads, hears changes and grants, with no way to set the mode. */
	readonly run: ApprovalSettings = {
		read: () => this.prefs,
		subscribe: (listener) => {
			this.listeners.add(listener);
			return () => {
				this.listeners.delete(listener);
			};
		},
		grant: (kind) => writeSetting?.(APPROVAL_SETTING_KEYS[kind], true),
	};

	/** What the chat's mode switch gets. */
	readonly controls: ApprovalControls = { ...this.run, setMode: (mode) => writeSetting?.(APPROVAL_SETTING_KEYS.mode, mode) };

	/** Takes the settings as they now stand; unchanged settings tell no one, so RocketApp may push on every change. */
	push(settings: Readonly<Record<string, unknown>>): void {
		const next = approvalPrefsOf(settings);
		if (samePrefs(next, this.prefs)) return;
		this.prefs = next;
		for (const listener of [...this.listeners]) listener();
	}
}

/** The page's one feed: every host built here hands out the same one. */
const approvalFeed = new ApprovalFeed();

// =============================================================================
// THE LAST MODEL — what a new agent chat starts with
// =============================================================================

/** The last pick as the settings now stand; undefined for none (the setting's empty default) or a garbled value. */
let lastModel: ModelChoice | undefined;

/** The person's media settings, the page's one feed: every host built here hands out the same one, and a write goes through the workspace's writer. */
const mediaFeed = new MediaFeed((key, value) => writeSetting?.(key, value));

/**
 * Pushes the workspace settings into the agent's approvals, last model and media settings.
 * RocketApp calls it on every settings change.
 */
export function feedApprovalSettings(settings: Readonly<Record<string, unknown>>, write: SettingWriter): void {
	writeSetting = write;
	approvalFeed.push(settings);
	lastModel = parseModelChoice(settings[AGENT_MODEL_KEY]);
	mediaFeed.push(settings);
}

// =============================================================================
// THE HOST
// =============================================================================

/**
 * Builds the agent host over one of rocket-ui's workspaces. Call after
 * createWorkspace() settles. A run keeps the host it started with, so after a
 * team switch its reads, writes, scaffolds and deploys stay in its own team.
 *
 * @param client - The connected client; it supplies the publisher and packs deploys.
 * @param ws - The workspace the host is bound to: its view and its scope.
 * @param report - The reporter RocketApp got from useReport(). The agent's session reads it on each turn,
 *   outside React, so it comes through the host. The shell keeps one reporter per app for the page's life.
 * @returns The host to install with setAgentHost().
 */
export function createRocketAgentHost(client: RocketRideClient, ws: Workspace, report: AgentReport): AgentHost {
	// step: after a team switch, a run must not reach the new team's dev sessions, even where app ids match
	const current = (): boolean => {
		try {
			return getWorkspace().view === ws.view;
		} catch {
			return false;
		}
	};
	/** The app folders the run opened early whose preview is still starting (showView `early`). */
	const openingEarly = new Map<string, Promise<void>>();
	return {
		vfs: ws.view,
		scopeKey: ws.scopeKey,
		// step: the New App wizard's starting frame
		scaffoldApp: ({ appName, displayName, template }) =>
			scaffoldApp(
				{
					appName,
					displayName,
					frame: WIZARD_FRAME,
					template,
				},
				ws
			),
		// step: the store's own listing, inside the build trees the view does not walk, for the file tools' .env check
		listStored: (dir) => listStoredDir(ws, dir),
		packApp: (folder) => packAppSource(client, folder, ws),
		// step: the Deploy card's packer, which reads the active workspace's store: in this host's team only, before the pack and after it
		packPipe: async (path) => {
			const moved = new Error('the team changed while the pipeline was being packed');
			if (!current()) throw moved;
			const { pipeline, data } = await packPipe(client, path);
			if (!current()) throw moved;
			return { pipeline, data };
		},
		devSession: (appId) => {
			if (!current()) return null;
			const session = findDevSession(appId, ws.view);
			return session ? agentDevSession(session) : null;
		},
		// step: the user's attached preview when there is one, else a hidden one that lives only for the check
		leasePreview: async (app, signal, confirm) => {
			// step: an app still opening early is what the user watches, so the check waits for its preview and builds that one
			const opening = openingEarly.get(app.folder);
			if (opening) await Promise.race([opening, sleep(EARLY_OPEN_WAIT_MS, signal)]);
			if (!current()) return { ok: false, why: 'the team changed while the check was starting' };
			// step: by folder too: two folders may share a manifest id, and the check must build the folder it names
			const open = findDevSession(app.id, ws.view, app.folder);
			// step: not a user's builder holding the agent's changes: it builds nothing of them until the user's Reload preview
			if (open?.previewAttached && !open.holdsAgentChanges) return { ok: true, session: agentDevSession(open), release: open.borrowPreview() };
			try {
				const runs = new RunRecorder();
				// step: its first build asks the check's boot approval at its read, as the check's rebuild does after
				const hidden = await bootHiddenPreview(client, app, { signal, onDevReady: (win) => runs.watch(win), confirm });
				// the runs are stopped before the frame goes, so the preview's own connection can stop what it started
				const release = (): void => void runs.stopAll(hidden.frame.contentWindow, client, STOP_RUNS_LIMIT_MS).finally(hidden.dispose);
				return { ok: true, session: agentDevSession(hidden.session), release };
			} catch (err) {
				return { ok: false, why: messageOf(err) };
			}
		},
		// step: always the agent's own hidden copy, in this host's team only
		openAppPage: (app, opts) => (current() ? openAppPage(client, app, opts) : Promise.reject(new Error('the team changed while the preview was starting'))),
		// step: the chat's live view of those copies; UI only, a run never reads it
		watchFor: (conversationId) => watchPlace({ kind: 'chat', conversationId }),
		// step: the user's own builder or canvas beside this turn's chat, in this host's team only. A builder
		// goes to Design first through its stage pref: one opening reads it, an open one follows it live.
		// A builder opens by its FOLDER (two folders may share a manifest id). One the agent opens holds back the
		// agent's later edits and asks the folder's boot approval before any build from the files, its first
		// included (holdAgentOpenedBuilder, keyed by folder, so a split's or a re-scan's new session is held
		// too), and the call returns once its first build settled, so an edit planned after it in the same step
		// is held back too. A builder the user already had open on that folder is shown as it is: it holds the
		// agent's changes until the user's Reload preview (WebDevSession.holdsAgentChanges), so showing it adopts none.
		// An early open (the run's own, for an app it just created) is held with nothing to ask, in Auto too: the agent
		// is still writing, so it builds only what check_app builds, under that check's approval
		showView: async (view, { conversationId, confirmBuild, early }) => {
			if (!current()) throw new Error('the team changed before the view opened');
			const docs = getDocs();
			if (!docs) throw new Error('the editor area is not open');
			if (view.kind !== 'app') return showBeside(docs, view, conversationId);
			const { app } = view;
			if (early) {
				if (!isStageOn()) throw new Error('there is no room beside the chat');
				// the folder's own, or the user's by id once it is known to show this folder (two folders may share a manifest id)
				const own = builderUri(app.id, app.folder);
				const there = docs.getState().documents[own] ? own : usersBuilder(docs, app, ws);
				if (there) return showBeside(docs, view, conversationId, there);
			}
			builderPrefs(appSlugOf(app.id)).set(STAGE_PREF_KEY, 'design' satisfies AppBuilderStage);
			const users = usersBuilder(docs, app, ws);
			if (users) return showBeside(docs, view, conversationId, users);
			const uri = builderUri(app.id, app.folder);
			const open = docs.getState().documents[uri] !== undefined;
			const held = isAgentOpenedBuilder(ws.view, app.folder);
			// step: the agent's builder of the folder, open from an earlier call, asks this chat from now on
			if (open && held) renewAgentOpenedBuilder(ws.view, app.folder, confirmBuild);
			// step: a builder open with no hold (restored after a page reload or a team switch: the record is memory
			// only) is held again until its document closes, so its builds ask this chat
			const opening = open && held ? null : holdUntilClosed(docs, uri, () => holdAgentOpenedBuilder(ws.view, app.folder, early ? undefined : confirmBuild));
			try {
				await showBeside(docs, view, conversationId, uri);
			} finally {
				opening?.settle();
			}
			if (!open) {
				const building = firstBuild(app, ws, FIRST_BUILD_LIMIT_MS);
				if (early) openingEarly.set(app.folder, building);
				await building.finally(() => openingEarly.delete(app.folder));
				return;
			}
			// step: a builder waiting with nothing approved (restored, or opened early) builds now, through the approval just handed it
			const waiting = held && !isStageOn() ? null : findAgentOpenedSession(ws.view, app.folder);
			if (waiting?.awaitingApproval) void waiting.rebuild();
		},
		// step: a conversation's chat is gone when its last tab closes or this team's editor area goes. A tab a
		// layout change draws again keeps its document in Documents, so that is no close (the canvas tells the
		// same apart, canvasDocument.ts). Documents notifies on destroy() before it drops its listeners
		onChatClosed: (conversationId, closed) => {
			const docs = getDocs();
			if (!docs) {
				closed();
				return () => undefined;
			}
			const uri = `tool:agent/${conversationId}`;
			let stop = (): void => undefined;
			const check = (): void => {
				if (docs.destroyed !== true && docs.getState().documents[uri]) return;
				stop();
				closed();
			};
			stop = docs.subscribe(check);
			// the tab closed while the session loaded
			check();
			return stop;
		},
		approvals: { run: approvalFeed.run, controls: approvalFeed.controls },
		lastModel: { read: () => lastModel, write: (choice) => writeSetting?.(AGENT_MODEL_KEY, modelSetting(choice)) },
		media: mediaFeed,
		// step: while another team's workspace is current an old run finds no editor, so it opens no
		// dialog, and an answer given after a switch saves and discards nothing
		editor: (path) => {
			if (!current()) return null;
			const control = editorControl(ws.view, path);
			if (!control) return null;
			const whileCurrent = async (act: () => Promise<void>): Promise<void> => {
				if (!current()) throw new Error('the team changed while the question was open');
				await act();
			};
			return { save: (stored) => whileCurrent(() => control.save(stored)), discard: () => whileCurrent(control.discard) };
		},
		// step: a file link on a turn's card opens the file the way the Explorer does, in this host's team only
		// an app's .rrapp opens the builder of exactly its folder, which the agent may have given another app's id
		openFile: async (path) => current() && openWorkspaceFile(path, { appByFolder: true }),
		// step: the Playground bound to the running upload page, as the canvas opens a dropper's own button
		openUpload: (address, node) => {
			const docs = getDocs();
			if (current() && docs) openToolDocument(docs, toolDocUri('rocketride.playground', openToolDocKey(address, node)), 'Upload a sample', () => undefined);
		},
		report,
	};
}
