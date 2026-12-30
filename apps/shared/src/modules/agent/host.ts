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
// AGENT HOST — everything the agent needs from the app that mounts it
// =============================================================================

/**
 * The agent lives in shared code and never imports its host. The host (today
 * rocket-ui) builds one AgentHost at startup and hands it over with
 * setAgentHost(); agent code reads it back with getAgentHost(). Tests set a
 * fake host built from the in-memory workspace.
 */

import type { ComponentType } from 'react';
import type { AgentWatchPlace, AppErrorRow, ConsoleRow, WatchStatus } from '../../tools/appdev/types';
import type { IWorkspaceFileSystem } from '../vfs/vfsTypes';
import { GRANTS, type Grant } from './grants';
import type { MediaChoice, MediaKind, MediaSettings, ModelChoice, Provider, ProviderId } from './model';
import type { AgentReport } from './turn';

// =============================================================================
// THE SEAM
// =============================================================================

/**
 * How a boot approval let the app's code run (Approvals.confirmBoot): `asked`, the user answered its card;
 * `settings`, the settings let it through with no card (Auto, the grant, or a change of them that approved the
 * card while it waited); `free`, nothing needed asking (the user's own code in their own builder).
 */
export type BootApproval = 'asked' | 'settings' | 'free';

/** The folder's boot approval again, right before a build reads the files: how it was given, or a rejection that stops the build. */
export type BootConfirm = () => Promise<BootApproval>;

/** A running dev session for one app: rebuilds and live console, error and build feeds. */
export interface AgentDevSession {
	readonly appId: string;
	/**
	 * The app's folder under apps/ the session builds (two folders may share a manifest id). Hosts set it;
	 * a session without one is taken as the folder asked for.
	 */
	readonly folder?: string;
	/** Whether a preview is attached, so console and errors are live. */
	readonly previewAttached: boolean;
	/**
	 * Asks for a rebuild. Resolves early when a build is already running (the
	 * rebuild only queues), so callers must watch subscribeWatch for the result.
	 *
	 * @param confirm - Called once the file changes being read in are in, right before the build reads
	 *   the files; a rejection stops the rebuild and rejects with it (check_app's boot approval again).
	 */
	rebuild(confirm?: BootConfirm): Promise<void>;
	/**
	 * Listens to the preview's console output.
	 *
	 * @returns Unsubscribe function.
	 */
	subscribeConsole(l: (row: ConsoleRow) => void): () => void;
	/**
	 * Listens to the preview's runtime errors.
	 *
	 * @returns Unsubscribe function.
	 */
	subscribeErrors(l: (row: AppErrorRow) => void): () => void;
	/**
	 * Listens to build state changes.
	 *
	 * @returns Unsubscribe function.
	 */
	subscribeWatch(l: (s: WatchStatus) => void): () => void;
}

/** A preview lent to one check. A failed lease says why; a held one must be released when the check ends. */
export type PreviewLease = { readonly ok: true; readonly session: AgentDevSession; release(): void } | { readonly ok: false; readonly why: string };

// =============================================================================
// THE APP PAGE — the agent's own copy of an app (use_app)
// =============================================================================

// Only domain types cross here: actions in, outcomes, outline lines and problems out. No Window,
// Document, Element or iframe reaches agent code.

/** An app to preview: its manifest id, its folder under apps/ and its display name. */
export interface PreviewApp {
	readonly id: string;
	readonly folder: string;
	readonly name: string;
}

/**
 * A view of the user's own work, as show_view resolved it from a path. Never the agent's copy of an app:
 * that is AppPage, use_app's.
 */
export type UserView =
	/** The user's App Builder for the app, switched to its Design stage. */
	| { readonly kind: 'app'; readonly app: PreviewApp }
	/** The user's canvas for the pipeline file at `path`, a workspace path under pipelines/ or an app's own pipelines/ (apps/daybook-ui/pipelines/ask.pipe). */
	| { readonly kind: 'pipeline'; readonly path: string };

/**
 * An element of the agent's copy of an app, as the page outline names it: `e1`, `e2`, ...
 * A ref names the same element for the rest of the turn while that element stays on the page.
 * The tool parses the model's strings into this type; nothing else makes one.
 */
export type ElementRef = `e${number}`;

/** One thing the agent does in its copy of an app. The list runs in order and stops at the first failure. */
export type PageAction =
	| { readonly kind: 'click'; readonly ref: ElementRef }
	/** Replaces the field's value, as a person selecting all and typing would. */
	| { readonly kind: 'type'; readonly ref: ElementRef; readonly text: string }
	/** A native <select>, by option value or label. A custom dropdown is clicks. */
	| { readonly kind: 'select'; readonly ref: ElementRef; readonly value: string }
	/** A key ('Enter', 'Escape', 'Tab', 'ArrowDown', 'a') to the element, or to the focused one. */
	| { readonly kind: 'press'; readonly key: string; readonly ref?: ElementRef }
	/** Waits until the text shows on the page (case and spacing ignored). */
	| { readonly kind: 'wait_for'; readonly text: string; readonly timeoutMs: number };

export type PageActionKind = PageAction['kind'];

/**
 * How one action went. `target` is the accessible name of the element acted on, as it was then.
 * The outcomes of a use are as many as its actions, in the same order: everything after the first
 * `failed` is `not_run`.
 */
export type ActionOutcome =
	/** `changed`: the page's DOM changed before it went quiet. `notes`: what else happened (a dialog the page opened and how it was answered, a link that would open a new tab, a rebuild under the action). */
	| { readonly status: 'done'; readonly target?: string; readonly changed: boolean; readonly notes: readonly string[] }
	| { readonly status: 'failed'; readonly target?: string; readonly why: string }
	| { readonly status: 'not_run' };

/** A state shown after an outline line. */
export type OutlineState = 'checked' | 'disabled' | 'selected' | 'expanded' | 'collapsed';

/**
 * One line of the page outline: a visible element, or a run of text that sits in no element that
 * can be acted on. Names, values and text are whole: the agent hides secrets before it cuts them.
 */
export interface OutlineLine {
	/** Nesting under a dialog, form, list, menu or table; 0 at the top. Other wrappers add none. */
	readonly depth: number;
	/** The ARIA role ('button', 'textbox', 'heading', 'link', 'dialog', ...), or 'text'. */
	readonly role: string;
	/** The accessible name; for 'text', the text. */
	readonly name: string;
	/** Present only on elements that can be acted on. */
	readonly ref?: ElementRef;
	/** A field's value (a password's shows as dots). */
	readonly value?: string;
	readonly states: readonly OutlineState[];
}

/** Something the page raised during a use, apart from the actions' own outcomes. */
export interface PageProblem {
	/**
	 * console: a console.error from app code (build lines and the browser's ResizeObserver notice are left out).
	 * error: an uncaught error or unhandled rejection. crash: the shell's error boundary caught a render crash.
	 * not_ready: the app had not built or loaded when the page was read, so the outline shows the shell, not the app.
	 * dialog: an alert, confirm or prompt no action raised (on load, or between uses), and how it was answered.
	 */
	readonly kind: 'console' | 'error' | 'crash' | 'not_ready' | 'dialog';
	readonly text: string;
}

/** What one use of the page did, and the page after it. */
export interface PageUse {
	readonly outcomes: readonly ActionOutcome[];
	/** The whole page after the last action ran or failed: body, popup portal and overlays. */
	readonly outline: readonly OutlineLine[];
	readonly problems: readonly PageProblem[];
}

/**
 * The agent's own copy of an app, open for one turn. The host does every page job behind it:
 * waiting for the app to show the latest edit, finding elements by ref, sending events, waiting for
 * the page to go quiet, reading the outline, collecting errors, and showing the copy to the user with
 * each target outlined first.
 */
export interface AppPage {
	/**
	 * Runs `actions` in order once the app shows the latest work, stopping at the first failure, then
	 * reads the page. An empty list just reads it. A failed action is an outcome, never a throw.
	 *
	 * @param signal - The call's own deadline. When it aborts, the action under way fails ("ran out of
	 *   time"), the rest are not run, and the page is still read, so the call ends as a result.
	 * @param confirm - Called right before the page builds the app's latest files, once the changes being
	 *   read in are in (use_app's boot approval again); a rejection rejects the use, and nothing is built or run.
	 * @throws PageGoneError once the page has closed (its turn ended) or left the app; a fresh copy needs a new openAppPage.
	 */
	use(actions: readonly PageAction[], signal: AbortSignal, confirm?: BootConfirm): Promise<PageUse>;
	/**
	 * Lends the page's preview to one check (check_app), after any use under way; no use starts until
	 * release(). The check rebuilds the app, so refs from before it may be gone.
	 *
	 * @param signal - Aborted when the user stops the run; a check still waiting for the page gives up.
	 * @returns `{ ok: false }` when the run stopped first, or the page is gone (closed, or off the app).
	 */
	lend(signal?: AbortSignal): Promise<PreviewLease>;
}

/** Thrown by AppPage.use once the page is gone: it closed, or it left the app and closed itself. */
export class PageGoneError extends Error {
	constructor(why: string) {
		super(why);
		this.name = 'PageGoneError';
	}
}

export { SaveDroppedError } from '../vfs/stagedFileSystem';

/** The open editors of a path with unsaved changes, as the agent's question about them drives them. */
export interface EditorControl {
	/**
	 * Saves each dirty editor in turn and calls `stored` as each one lands, so a
	 * later one's failure still counts as a change. Rejects when a save fails,
	 * and with SaveDroppedError when the user dropped the buffer while the save
	 * waited its turn.
	 */
	save(stored: () => void): Promise<void>;
	/** Drops the editor's buffer and shows the stored file again. */
	discard(): Promise<void>;
}

/** What the mounting app provides to the agent. */
export interface AgentHost {
	/** The workspace the agent reads and edits; its read-only `.rocketride/` holds the guides. */
	vfs: IWorkspaceFileSystem;
	/**
	 * The workspace's scope ('' for the user's own files, 'team-<id>' for a
	 * team's); a conversation runs only in the scope it started in. Hosts with
	 * one scope leave it out.
	 */
	readonly scopeKey?: string;
	/** The open editor that holds a path, for the agent's question about unsaved changes; without it a dirty file is refused. */
	editor?(path: string): EditorControl | null;
	/**
	 * Creates a new app from a template.
	 *
	 * @returns The new app's id and its bare folder name under apps/ (e.g. 'daybook-ui', not 'apps/daybook-ui').
	 */
	scaffoldApp(req: { appName: string; displayName: string; template?: 'Blank' | 'Dashboard' }): Promise<{ appId: string; folder: string }>;
	/**
	 * Lists one folder of the workspace as the store holds it, skipping nothing: inside node_modules, dist,
	 * build and .git too, which `vfs` does not list. The file tools' `.env` check of a folder move or delete
	 * uses it there. Hosts whose view lists every folder leave it out.
	 *
	 * @param dir - A workspace path.
	 * @throws When the store cannot list it.
	 */
	listStored?(dir: string): Promise<Array<{ name: string; type: 'file' | 'dir' }>>;
	/**
	 * Packs an app folder into a deployable bundle.
	 *
	 * @param folder - The app's bare folder name under apps/ (e.g. 'daybook-ui').
	 */
	packApp(folder: string): Promise<Uint8Array>;
	/**
	 * Packs one saved pipeline with its README, and the files the README and its store block name, as the
	 * Deploy card packs it. Hosts with no such packer leave it out, and a `deploy.add` with `deployTo` is refused.
	 *
	 * @param path - The `.pipe` file's workspace path.
	 * @returns The pipeline as it goes into the zip (the server refuses one that differs), and the zip.
	 * @throws When a file it names is missing, carries an uncommitted change, is a `.env` file, lies outside the pipeline's folder or is over its cap.
	 */
	packPipe?(path: string): Promise<{ pipeline: Record<string, unknown>; data: Uint8Array }>;
	/**
	 * The running dev session for an app. A plain lookup: the app listings use it to mark which apps are
	 * open, so it must never start a preview.
	 *
	 * @returns The session, or null when none is running.
	 */
	devSession(appId: string): AgentDevSession | null;
	/**
	 * A dev session with a preview attached, for one check. The user's attached preview is used when there is
	 * one (release does nothing). Otherwise the host boots a hidden preview and release() tears it down.
	 *
	 * @param app - The app to preview: its manifest id, its folder under apps/ and its display name.
	 * @param signal - Aborted when the user stops the run; a boot still under way gives up.
	 * @param confirm - The folder's boot approval again, which a hidden preview's first build asks right
	 *   before it reads the files, re-reading them (and asking again) when the folder changed meanwhile.
	 */
	leasePreview(app: PreviewApp, signal?: AbortSignal, confirm?: BootConfirm): Promise<PreviewLease>;
	/**
	 * Opens the agent's own copy of an app: always a new hidden preview, never the user's. use_app reads
	 * and acts on it. It lives until `lifetime` aborts and then closes itself, which holds for a boot still
	 * running when `lifetime` aborts too. Hosts without app previews leave it out, and use_app refuses.
	 *
	 * @param opts.lifetime - The turn's end (`runEnded` in run.ts), never the Stop-only signal: a page tied
	 *   to Stop would outlive every turn that finishes normally.
	 * @param opts.conversationId - The chat whose live view shows the copy.
	 * @param opts.confirm - The folder's boot approval again, which the copy's first build asks right before
	 *   it reads the app's files, re-reading them (and asking again) when the folder changed while it read; a
	 *   rejection builds nothing. Every later build asks it through AppPage.use.
	 * @throws When the preview could not start (the message says why) or the team changed.
	 */
	openAppPage?(app: PreviewApp, opts: { lifetime: AbortSignal; conversationId: string; confirm?: BootConfirm }): Promise<AppPage>;
	/**
	 * The chat's view of the agent's copies of apps, for the chat's UI. A run never reads it. Hosts that
	 * open no app pages leave it out, and the chat shows no live view.
	 */
	watchFor?(conversationId: string): AgentWatchPlace;
	/**
	 * Puts the user's own view beside a chat, so the user watches it while the chat explains:
	 * - a view already showing in a group other than the chat's comes to the front where it is;
	 * - otherwise it opens in the group next to the chat's, splitting the chat's group to the right when
	 *   it is the only one; a view that sits only in the chat's own group moves out to that group;
	 * - then the chat is shown in its group and that group is the active one again.
	 * An app's builder is switched to Design first; an open builder follows. It never closes anything.
	 * An app's builder opens by its FOLDER (`view.app.folder`), never by manifest id, which two folders may
	 * share. A builder this opens runs the app's code signed in as the user, so it takes in no later change
	 * of the agent's on its own, only through an approved check (check_app's catch-up); every build of it
	 * from the files, the first included, asks `confirmBuild` right before it reads them; and the call
	 * resolves once its first build settled (a bounded wait), so an edit ordered after it lands after that
	 * build. A builder the user already had open on that folder is left as it is.
	 * A split draws the chat's group again; the turn goes on (onChatClosed tells that from a close).
	 * Hosts without editors leave it out, and the run offers no show_view.
	 *
	 * @param opts.conversationId - The chat to place the view beside. When no tab shows that chat, the view
	 *   opens where any open would (the active group).
	 * @param opts.confirmBuild - The folder's boot approval again (Approvals.confirmBoot); a rejection builds
	 *   nothing. A builder this opened keeps the latest call's, for builds after the call returns.
	 * @param opts.early - The run opens an app it just created, with no call of the model's: an app already open
	 *   is only brought beside the chat, and nothing is asked or built: the builder waits for a check's approval, or
	 *   the user's own. `confirmBuild` then always rejects, so a host that ignores this still builds nothing. Rejects
	 *   where there is no room beside the chat (Builder's stage is off, as in a narrow window).
	 * @throws When another team's workspace is current, the editor area is gone or closes during the open,
	 *   or the view did not open.
	 */
	showView?(view: UserView, opts: { conversationId: string; confirmBuild: BootConfirm; early?: boolean }): Promise<void>;
	/**
	 * Calls `closed` once, when a conversation's chat is really gone: the last tab of it closed (by the
	 * user, or by deleting the conversation), or this team's editor area was torn down (a team switch,
	 * signing out). A tab drawn again by a layout change, a moved tab, or a second tab of the same
	 * conversation is not a close. The agent's session stops a running turn on it and lets the
	 * conversation go. Hosts without editors leave it out; a session there lives until the page goes.
	 *
	 * @param conversationId - The conversation (its tab is the static doc `tool:agent/<id>`).
	 * @param closed - Called at most once. Called at once when the chat is already gone.
	 * @returns Stops listening.
	 */
	onChatClosed?(conversationId: string, closed: () => void): () => void;
	/**
	 * The user's approval mode and grants, live. Without it a run asks for
	 * everything the approval list rates as asking, nothing is always allowed,
	 * and the chat shows no mode switch.
	 */
	approvals?: HostApprovals;
	/**
	 * The user's last pick of a model, which a new conversation starts from. read() returns undefined
	 * before any pick and for a garbled value; a conversation with no model of its own and no last pick
	 * starts on DEFAULT_PROVIDER at its node's default (modelAmong), or at Builder's model for it (builderStart)
	 * while the start screen's mode is on.
	 */
	lastModel?: { read(): ModelChoice | undefined; write(choice: ModelChoice): void };
	/**
	 * The person's media settings, the same in every chat and on the start screen: each kind's node and model,
	 * or the kind turned off. A turn reads them as it starts. Hosts without settings leave it out, and every kind
	 * takes mediaAmong's start.
	 */
	media?: MediaSettingsStore;
	/**
	 * Opens a workspace file in its editor, for a file link on a turn's card.
	 * Hosts without editors leave it out, and the link does nothing.
	 *
	 * @returns Whether an editor opened.
	 */
	openFile?(path: string): Promise<boolean>;

	/** Opens a running upload page (a dropper source) by its address, for a sample the agent asked for. */
	openUpload?(address: string, node: string): void;
	/**
	 * Where the agent's events go: the shell's reporter for the app, read once at the app's root, which
	 * renders inside the shell's TelemetryProvider (rocket-ui's RocketApp). A component under the sidebar
	 * gets the shell's do-nothing reporter, so no agent code calls useReport() itself. Hosts without
	 * telemetry (tests) leave it out, and nothing is reported. Each turn binds it with turnReport.
	 */
	readonly report?: AgentReport;
	/**
	 * A start screen a new conversation shows in place of its chat while the thread is empty, with its own
	 * prompt box (the composer is drawn from the first message on). `shown()` says, live, whether the host wants it now
	 * (rocket-ui: Builder mode); when it is false, or the host leaves this out, the stock welcome shows.
	 */
	startScreen?: AgentStartScreen;
}

/** What a conversation's start screen is drawn with: the conversation it starts. */
export interface AgentStartViewProps {
	/** The conversation (its tab is the static doc `tool:agent/<id>`). */
	readonly sessionId: string;
	/** True while nothing can be sent (no connection). */
	readonly disabled: boolean;
	/**
	 * The conversation's unsent text, held by the chat and shared with its composer: text typed here
	 * is still in the box when it is drawn again, and is in the composer when the composer is drawn.
	 */
	readonly draft?: { get(): string; set(text: string): void };
	/** Sends the first message of this conversation; the thread then replaces the start screen. */
	onSend(text: string): void;
	/** The conversation's model, so the start screen can connect a provider and change the model. */
	readonly model: AgentStartModel;
}

/** The person's media settings as a host keeps them (AgentHost.media). */
export interface MediaSettingsStore {
	/** The settings as they stand: the same object until one changes, so a view can read it directly. */
	read(): MediaSettings;
	/** Calls `listener` whenever read() may have changed; returns the unsubscribe. */
	subscribe(listener: () => void): () => void;
	/**
	 * Sets one kind's node and model for the person, or clears it (undefined: the kind is off, which is the
	 * default, so nothing is stored); every chat and the start screen follow, and a running turn keeps its own.
	 */
	write(kind: MediaKind, setting: MediaChoice | undefined): void;
}

/** The conversation's model, as its start screen connects and shows it. */
export interface AgentStartModel {
	/**
	 * The model a turn would ask, by the turn's rule (AgentSession.modelAmong): among `providers`, the
	 * conversation's own model or the last pick first, else the default of a provider among `ready`, else the
	 * conversation's model as it stands. The conversation's own model on a provider in `unread` is kept, as the
	 * turn keeps it. It can answer now only when its provider is among `ready`. Undefined when none would be
	 * taken and the conversation has no model.
	 *
	 * @param providers - Every provider the model menu shows.
	 * @param ready - Those whose connection can serve now.
	 * @param unread - The providers left out of `providers` because their node could not be read.
	 */
	pick(providers: readonly Provider[], ready: readonly Provider[], unread: readonly ProviderId[]): ModelChoice | undefined;
	/** Sets the conversation's model for its next turn; it is also the last pick, which a new conversation starts from. */
	set(choice: ModelChoice): void;
	/**
	 * Opens the connection screen over the conversation for a connection of the type and the name: the one the
	 * name finds for the person, or a new one of that type with that name offered; on the choices of `service`
	 * (the provider's chat node, or a media node). A new connection saved there for a chat node starts the
	 * conversation on that provider.
	 */
	openConnection(type: string, name: string, service: string): void;
}

/** A host's start screen for an empty conversation (AgentHost.startScreen). */
export interface AgentStartScreen {
	/** Whether the start screen shows now (read through useSyncExternalStore). */
	shown(): boolean;
	/** Calls `onChange` whenever `shown()` may have changed; returns the unsubscribe. */
	subscribe(onChange: () => void): () => void;
	/** The start screen itself. */
	readonly View: ComponentType<AgentStartViewProps>;
	/**
	 * The start screen's own way of giving way to the chat. Called with the conversation's element as the first
	 * message is sent, while the start screen is still drawn; what it returns is called once, before the chat's first
	 * frame shows, and says whether it moves the chat itself. When it does not, or throws, or a host leaves this out,
	 * the composer's short slide plays. The message is sent either way.
	 */
	leave?(conversation: HTMLElement): (() => boolean) | undefined;
}

// =============================================================================
// APPROVAL SETTINGS — the user's mode and grants, as the agent reads them
// =============================================================================

/**
 * Ask: an action the approval list rates as asking waits for the user's OK.
 * Auto: it runs without asking. Auto judges nothing; it just doesn't ask, and
 * an action the list never allows stays refused.
 */
export type ApprovalMode = 'ask' | 'auto';

export { GRANTS, type Grant } from './grants';

/**
 * A value for every grant, built over GRANTS: the one place such a record is assembled.
 *
 * @param value - The value of each grant.
 */
export function grantsFrom(value: (grant: Grant) => boolean): Readonly<Record<Grant, boolean>> {
	return Object.fromEntries(GRANTS.map((grant) => [grant, value(grant)])) as Record<Grant, boolean>;
}

/** The user's approval settings at one moment. */
export interface ApprovalPrefs {
	readonly mode: ApprovalMode;
	/** The kinds the user has always allowed. */
	readonly grants: Readonly<Record<Grant, boolean>>;
}

/**
 * The user's approval settings as a run sees them. It reads them and hears
 * every change; it can turn a grant on for the user's "Always allow" click,
 * and has no way to set the mode.
 */
export interface ApprovalSettings {
	/**
	 * The settings now.
	 */
	read(): ApprovalPrefs;
	/**
	 * Calls back after every change.
	 *
	 * @param listener - Called with no arguments; read() has the new settings.
	 * @returns The unsubscribe.
	 */
	subscribe(listener: () => void): () => void;
	/**
	 * Turns a grant on. Called only for the user's "Always allow" click.
	 *
	 * @param kind - The grant the card offered.
	 */
	grant(kind: Grant): void;
}

/** The chat's mode switch: the same settings, plus the one thing only the user does, setting the mode. */
export interface ApprovalControls extends ApprovalSettings {
	/**
	 * Sets the mode for every agent chat at once.
	 */
	setMode(mode: ApprovalMode): void;
}

/**
 * The user's approval settings as the host hands them over, as two separate
 * handles: a run gets `run`, which has no way to set the mode, and only UI
 * code gets `controls`.
 */
export interface HostApprovals {
	/** What a run reads, hears and grants through. */
	readonly run: ApprovalSettings;
	/** What the chat's mode switch uses. */
	readonly controls: ApprovalControls;
}

// =============================================================================
// REGISTRY
// =============================================================================

/** The installed host; null until the app calls setAgentHost(). */
let current: AgentHost | null = null;

/**
 * Installs the host. Call once at startup, before any agent runs.
 *
 * @param host - The host to install; replaces any earlier one.
 */
export function setAgentHost(host: AgentHost): void {
	current = host;
}

/**
 * The installed host, or a loud failure when startup never set one.
 */
export function getAgentHost(): AgentHost {
	if (!current) throw new Error('The agent host is not configured — rocket-ui sets it at startup.');
	return current;
}

/**
 * The installed host, or null when none is set. For UI that renders in hosts
 * that may not serve the agent; agent code uses getAgentHost().
 */
export function findAgentHost(): AgentHost | null {
	return current;
}
