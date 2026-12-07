// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * SidebarWebview — the tool-registry sidebar as a shell bus realm.
 *
 * Everything this page displays rides the bus: connection/deploy/cloud-auth
 * facts off the retained mirrors (shell:status / shell:deployStatus /
 * shell:cloudAuth / shell:account), the strip's tool rows off retained
 * devtools:rows, the fronted tool document off retained devtools:activeDoc,
 * host-driven selection off the sidebar:modeSelect signal, diagnostics off
 * the pipeline:sourceDiagnostics signal, prefs over the mirror, actions
 * over host.* emitOps, and workspace FS over host.fs.*. The only remaining
 * postMessage is sidebar:command (+ the view:ready boot marker).
 *
 * Renders <SidebarChrome> over the builtin-tool registry plus the pinned
 * store tools, with a <SidebarFooter> footerSlot. Each builtin sidebar
 * mounts under its own ToolHostProvider carrying ITS scoped prefs
 * partition; store-tool panels mount remotely via DevToolSidebarMount.
 */

import React, { useState, useCallback, useMemo, useRef, useEffect } from 'react';

import 'shell/themes/rocketride-default.css';
import '../../../themes/rocketride-vscode.css';
import './sidebar.css';

import { SidebarChrome, ToolPanel } from 'shared/tools/core/chrome/SidebarChrome';
import { ToolHostProvider, builtinServesHost, getBuiltinTools, useArmedToolPeers } from 'shared/tools/core';
import { useToolStrip } from 'shared/tools/core/chrome/useToolStrip';
import { applyPinsEdit } from 'shared/tools/core/chrome/pinEdits';
import type { PinsBag } from 'shared/tools/core/chrome/pinEdits';
import type { BuiltinToolServices } from 'shared/tools/core';
import { ConnectionManager, SidebarFooter, SidebarFooterExtras, realmPrefsHub, createSidebarBusPeer, createWorkspaceFs, appPartition, applyContainerOrder, containerIdOf, readDevToolPinsOrDefault, DEV_TOOL_PINS_KEY } from 'shell';
import { registerBuiltinTools } from 'shared/tools/builtins';
import { pushSourceDiagnostics } from 'shared/tools/pipelines/diagnostics';
import type { TaskRunRef } from 'shared/tools/pipelines/sidebar/types';
import type { ConnectionInfo, SidebarMode, ToolTab } from 'shared/tools/core/chrome/types';
import { useMessaging } from '../hooks/useMessaging';
import { DevToolSidebarMount } from './DevToolSidebarMount';
import type { DevToolHostInfo } from './DevToolSidebarMount';
import type { SidebarHostToWebview, SidebarWebviewToHost } from './messages';

import { buildFooterMenuItems } from './footerMenu';
import { isAppSubscribed } from 'shared/utils/subscriptionGate';
import { PIPE_BUILDER_APP_ID } from '../../../shared/types';
import { attachBusRealm } from '../hooks/busRealm';
import { useDeveloperIdGate } from 'shared/tools/pipelines/components/DeveloperIdGate';
import { sidebarViewOf } from '../developerGateViews';

// A TOOL IS AN APP: the builtin tools register once per realm; this host's
// sidebar renders them by iterating the registry.
registerBuiltinTools();

/**
 * This host's toolbar list: the stored one, or, while the workspace has none,
 * this host's builtins (as pin ids, in registration order) with the
 * Playground after them (workspace/devToolPins). Every write starts from it,
 * so a builtin toggle or a move made before anything was arranged stores the
 * Playground the strip showed.
 *
 * @param snap - The Pipe Builder partition's prefs snapshot.
 * @returns The pins.
 */
function toolbarPins(snap: Record<string, unknown>): string[] {
	return readDevToolPinsOrDefault(snap, getBuiltinTools().filter((t) => builtinServesHost(t, 'vscode')).map((t) => t.manifest.id));
}

// SHELL BUS SPOKE: attach this realm to the extension host's router once
// per realm lifetime — request('client.*') reaches the broker, the mirror
// feed re-emits root state locally (busRealm.ts).

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, React.CSSProperties> = {
	// The developer-id gate in place of the chrome: the page, then the
	// footer (sign-in/out, org switch) pinned beneath it, as SidebarChrome
	// lays out its own column
	gated: {
		display: 'flex',
		flexDirection: 'column',
		height: '100vh',
		fontFamily: 'var(--rr-font-family, system-ui, sans-serif)',
		fontSize: 13,
		color: 'var(--rr-text-primary)',
		overflow: 'hidden',
	},
};

const SidebarViewWebview: React.FC = () => {
	// Attach this realm to the shell bus FIRST (idempotent; failure-isolated
	// inside) — mirror state and brokered client.* ops ride it.
	attachBusRealm();

	// ── Developer-id gate: while the connected account loads, or a SaaS
	// organization has no developer id, its element replaces the tools; the
	// footer stays (sidebarViewOf) ──────────────────────────────────────────
	const developerGate = useDeveloperIdGate();

	// ── Dev connection state ────────────────────────────────────────────────
	const [connection, setConnection] = useState<ConnectionInfo>({ state: 'disconnected' });
	const [developmentMode, setDevelopmentMode] = useState('local');
	const [devProgressMessage, setDevProgressMessage] = useState<string | undefined>();

	// ── Subscription state ─────────────────────────────────────────────────
	const [subscribed, setSubscribed] = useState(true);

	// ── Deploy connection state ─────────────────────────────────────────────
	const [deployConnectionState, setDeployConnectionState] = useState('disconnected');
	const [deployTargetMode, setDeployTargetMode] = useState<string | null>(null);
	const [deployProgressMessage, setDeployProgressMessage] = useState<string | undefined>();

	// Entries, tasks, and the MY APPS list live in the TOOLS now (shared
	// tools/pipelines, tools/appdev) — this webview only provides services.

	// The one toolbar list: order AND which builtins are enabled.
	const [pins, setPins] = useState<string[]>([]);

	// ── Pinned dev tools (icon tabs on the mode strip) + the catalog ───────
	const [tools, setTools] = useState<ToolTab[]>([]);
	// Persisted strip order (modes + tool tabs); seeded from the host, set
	// optimistically on drag.
	const [tabOrder, setTabOrder] = useState<string[]>([]);
	const [devToolHost, setDevToolHost] = useState<DevToolHostInfo | null>(null);
	const [sidebarMode, setSidebarMode] = useState<SidebarMode>('apps');
	// The editor's fronted tool document (host-tracked). undefined = no
	// signal received yet (mounts fall back to their own state); appId null
	// = a non-tool tab is fronted.
	const [activeToolDoc, setActiveToolDoc] = useState<{ appId: string | null; docKey: string | null } | undefined>(undefined);
	// The host-persisted mode seeds the strip ONCE: an `update` composed
	// before the persist round trip completed carries the previous value and
	// must not revert a selection the user just made.
	const sidebarModeSeededRef = useRef(false);

	// ── Engine progress log (last N lines for popup display) ───────────────
	const MAX_PROGRESS_LINES = 15;
	const [devProgressLog, setDevProgressLog] = useState<string[]>([]);
	const [deployProgressLog, setDeployProgressLog] = useState<string[]>([]);
	// The current lifecycle PHASE per half (the progressMessage banner —
	// "Downloading v3.5.0…", "Installing uv…"). A NEW phase clears the log so
	// a previous attempt's lines (install warnings, a startup traceback)
	// never linger under the fresh attempt's banner.
	const devPhaseRef = useRef<string | undefined>(undefined);
	const deployPhaseRef = useRef<string | undefined>(undefined);

	// ── Shared auth + identity ──────────────────────────────────────────────
	const [userName, setUserName] = useState<string | undefined>();
	const [userEmail, setUserEmail] = useState<string | undefined>();
	const [cloudConnected, setCloudSignedIn] = useState(false);

	// ── Messaging ───────────────────────────────────────────────────────────

	// The ONLY remaining postMessage traffic is sidebar:command (unrestricted
	// executeCommand — a deliberate host decision) and the view:ready boot
	// signal (the page-lifecycle marker the host's watcher reset keys off).
	const { sendMessage } = useMessaging<SidebarWebviewToHost, SidebarHostToWebview>({});

	// The clients below are created ONCE and capture the latest sendMessage
	// through this ref — their identities (and every peer/capability they
	// hand out) stay stable for the realm's lifetime.
	const sendRef = useRef(sendMessage);
	sendRef.current = sendMessage;

	// ── Workspace-FS capability ─────────────────────────────────────────────
	// The WorkspaceFs the shared tool code runs against — host.fs.* ops
	// (the bus correlates) + the realm-registered sidebar.fs.event push.
	const workspaceFs = useMemo(() => createWorkspaceFs(ConnectionManager.getInstance()), []);

	// ── Tool peers (bus-carried) ────────────────────────────────────────────
	// Stable sidebar-side peers per tool, riding the bus's retained/signal
	// lanes (shell busPeer): frame traffic arrives on the tool's topics, and
	// each peer holds payloads until the tool's lazy mount subscribes.
	const sidebarPeers = useMemo(() => {
		const cache = new Map<string, ReturnType<typeof createSidebarBusPeer>>();
		return (appId: string) => {
			let peer = cache.get(appId);
			if (!peer) {
				peer = createSidebarBusPeer(appId, ConnectionManager.getInstance());
				cache.set(appId, peer);
			}
			return peer;
		};
	}, []);

	// This realm's prefs hub: ONE mirrored store per partition off the
	// workspace manager. The shell partition carries the strip's own state
	// (mode, order, disabled builtins); each builtin tool gets its own
	// `app:<id>` partition, carved off the same hub in useToolStrip.
	const prefsHub = useMemo(() => realmPrefsHub(ConnectionManager.getInstance()), []);
	// The PIPE BUILDER's app partition — the same one rocket-ui reads. This
	// sidebar is that app's surface in another host, not a separate app, so
	// its toolbar arrangement is one piece of state shared between them.
	const shellPrefs = useMemo(() => prefsHub.partition(appPartition(PIPE_BUILDER_APP_ID)), [prefsHub]);
	useEffect(() => prefsHub.dispose, [prefsHub]);
	// Whether the partition's first snapshot has landed: before it the mirror
	// is EMPTY whatever the workspace file holds, so a toolbar list built from
	// it must never be stored over the workspace's own (R139, as rocket-ui's
	// strip does with the shared pinEdits)
	const [prefsLoaded, setPrefsLoaded] = useState(false);
	useEffect(() => {
		let live = true;
		setPrefsLoaded(false);
		void shellPrefs.ready.then(() => {
			if (live) setPrefsLoaded(true);
		});
		return () => {
			live = false;
		};
	}, [shellPrefs]);
	// The toolbar list as the writes see it: read when an edit applies, so an
	// edit made before the snapshot waits for it and applies to the stored list
	const pinsBag = useMemo<PinsBag>(
		() => ({
			loaded: prefsLoaded,
			ready: shellPrefs.ready,
			read: () => toolbarPins(shellPrefs.snapshot()),
			write: (next) => shellPrefs.set(DEV_TOOL_PINS_KEY, next),
		}),
		[prefsLoaded, shellPrefs]
	);
	useEffect(() => {
		// The strip prefs ride the shell partition. The mode is seeded ONCE —
		// a user selection made before the first snapshot landed must not be
		// reverted by it.
		const apply = (): void => {
			const snap = shellPrefs.snapshot();
			const mode = snap['sidebarMode'];
			if (typeof mode === 'string' && !sidebarModeSeededRef.current) {
				sidebarModeSeededRef.current = true;
				setSidebarMode(mode as SidebarMode);
			}
			// ONE list for the toolbar: order AND tool set (workspace/devToolPins).
			const list = toolbarPins(snap);
			setTabOrder(list.map(containerIdOf));
			setPins(list);
		};
		apply();
		return shellPrefs.subscribe(apply);
	}, [shellPrefs]);

	// Host-driven strip state over the bus: the fronted tool document
	// (RETAINED — replay covers a freshly booted webview; both-null is the
	// explicit "non-tool tab fronted" value) and host-driven tab selection
	// (a SIGNAL — a tool panel gained focus; always applies).
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		// Seed from the CURRENT state first — on() does not replay events, and
		// the mirror replay may have fired before these listeners attached.
		const applyAccount = (): void => setSubscribed(isAppSubscribed(cm.getAccountInfo(), PIPE_BUILDER_APP_ID));
		const applyDevToolHost = (): void => setDevToolHost(cm.isConnected() ? { engineHttpUrl: (cm.getHttpUrl() || 'http://localhost:5565').replace(/\/$/, '') } : null);
		applyAccount();
		applyDevToolHost();
		const offs = [
			// ── Connection facts, derived from the mirrors ──────────────────
			// Dev half: read the RAW status off the shell:status snapshot —
			// the realm CM's normalize collapses the transitional states
			// (connecting / downloading-engine / auth-failed) the footer
			// renders. configMode is the CONFIGURED dev mode.
			cm.subscribe('shell:status', (snap) => {
				const s = snap as { status?: { state?: string; connectionMode?: string; progressMessage?: string; progressLogLine?: string }; configMode?: string } | undefined;
				const st = s?.status;
				if (!st) return;
				const mode = s?.configMode ?? st.connectionMode;
				setConnection({ state: st.state as ConnectionInfo['state'], mode });
				if (mode) setDevelopmentMode(mode);
				setDevProgressMessage(st.progressMessage);
				// Accumulate engine log lines; clear on connect AND whenever a
				// NEW phase banner starts. Publishes are per status tick
				// (nothing coalesces), so every line arrives.
				if (st.progressMessage && st.progressMessage !== devPhaseRef.current) {
					devPhaseRef.current = st.progressMessage;
					setDevProgressLog([]);
				}
				if (st.state === 'connected') setDevProgressLog([]);
				else if (st.progressLogLine) setDevProgressLog((prev) => (prev[prev.length - 1] === st.progressLogLine ? prev : [...prev.slice(-(MAX_PROGRESS_LINES - 1)), st.progressLogLine!]));
			}),
			// Deploy half — host-only state (DeployManager), mirrored whole.
			cm.subscribe('shell:deployStatus', (snap) => {
				const s = snap as { status?: { state?: string; progressMessage?: string; progressLogLine?: string }; configMode?: string | null } | undefined;
				const st = s?.status;
				if (!st) return;
				if (st.state) setDeployConnectionState(st.state);
				setDeployTargetMode(s?.configMode ?? null);
				setDeployProgressMessage(st.progressMessage);
				if (st.progressMessage && st.progressMessage !== deployPhaseRef.current) {
					deployPhaseRef.current = st.progressMessage;
					setDeployProgressLog([]);
				}
				if (st.state === 'connected') setDeployProgressLog([]);
				else if (st.progressLogLine) setDeployProgressLog((prev) => (prev[prev.length - 1] === st.progressLogLine ? prev : [...prev.slice(-(MAX_PROGRESS_LINES - 1)), st.progressLogLine!]));
			}),
			// Staged cloud auth + identity (host-resolved fallback included).
			cm.subscribe('shell:cloudAuth', (snap) => {
				const a = snap as { connected?: boolean; userName?: string; userEmail?: string } | undefined;
				if (!a) return;
				if (a.connected !== undefined) setCloudSignedIn(a.connected);
				setUserName(a.userName || undefined);
				setUserEmail(a.userEmail || undefined);
			}),
			// Subscription gate — the shared predicate over the mirrored account.
			cm.on('shell:accountUpdate', applyAccount),
			// devToolSidebar mount facts: the MF entry URL only, derived from
			// the mirrored engine base; no token ever crosses into this realm.
			cm.on('shell:statusChange', applyDevToolHost),
			// The strip's tool rows (RETAINED — the cached seed replays into
			// any fresh webview; the slow compose replaces it in place). The
			// PICKER list does not ride this: the panel asks the server
			// itself (see the catalog effect below).
			cm.subscribe('devtools:rows', (snap) => {
				const rows = snap as { tools?: ToolTab[] } | undefined;
				if (rows?.tools) setTools(rows.tools);
			}),
			cm.subscribe('devtools:activeDoc', (snap) => {
				const d = snap as { appId: string | null; docKey: string | null } | undefined;
				if (d) setActiveToolDoc({ appId: d.appId, docKey: d.docKey });
			}),
			// Per-source diagnostics from the canvas editor's host-side cache —
			// a signal into the PIPELINES TOOL's ingress.
			cm.subscribe('pipeline:sourceDiagnostics', (payload) => {
				const d = payload as { projectId?: string; sourceId?: string; errors?: string[]; warnings?: string[] } | undefined;
				if (d?.projectId && d.sourceId) pushSourceDiagnostics({ projectId: d.projectId, sourceId: d.sourceId, errors: d.errors ?? [], warnings: d.warnings ?? [] });
			}),
			cm.subscribe('sidebar:modeSelect', (payload) => {
				const m = payload as { mode?: SidebarMode } | undefined;
				if (!m?.mode) return;
				sidebarModeSeededRef.current = true;
				setSidebarMode(m.mode);
			}),
		];
		return () => offs.forEach((off) => off());
	}, []);

	// NO realm socket: the controllers reach the engine over the SHELL BUS
	// (request('client.*') to the extension host's broker), and the realm
	// singleton's connection state is bus-mirrored (busRealm.ts). The
	// devToolHost facts carry only the MF entry URL now.

	// The PIPELINES and APPDEV controllers run inside their TOOLS (shared
	// tools/pipelines, tools/appdev) against the services provided below.

	// ── Host verbs for the tools ─────────────────────────────────────────────

	const onOpenFile = useCallback((path: string) => {
		ConnectionManager.getInstance().emitOp('host.pipeline.openFile', { fsPath: path } as never);
	}, []);

	const onSourceAction = useCallback((action: string, filePath: string, sourceId: string, projectId?: string, run?: TaskRunRef) => {
		const cm = ConnectionManager.getInstance();
		switch (action) {
			case 'run':
				cm.emitOp('host.pipeline.runFile', { fsPath: filePath, sourceId } as never);
				break;
			case 'stop':
				// The run the row names goes with the Stop: the host ends that one
				if (projectId) cm.emitOp('host.pipeline.stopSource', { projectId, sourceId, ...(run ? { run } : {}) } as never);
				break;
		}
	}, []);

	const onOpenDocs = useCallback(() => {
		sendMessage({ type: 'sidebar:command', command: 'rocketride.sidebar.documentation.open' });
	}, [sendMessage]);

	const onOpenUnknownTask = useCallback((projectId: string, sourceId: string, displayName: string, run?: TaskRunRef) => {
		ConnectionManager.getInstance().emitOp('host.pipeline.openStatus', { projectId, sourceId, displayName, ...(run ? { run } : {}) } as never);
	}, []);

	/** The tools' generic page surface, mapped onto this host's pages. Keys
	 *  this host has no page for ('desktop', 'agent:<id>') no-op. */
	const openPage = useCallback((key: string) => {
		if (key.startsWith('intro:')) {
			sendMessage({ type: 'sidebar:command', command: 'rocketride.page.intro.open', args: [key.slice('intro:'.length)] });
			return;
		}
		if (key === 'newapp') {
			sendMessage({ type: 'sidebar:command', command: 'rocketride.app.create' });
			return;
		}
		if (key.startsWith('app:')) {
			ConnectionManager.getInstance().emitOp('host.app.open', { appId: key.slice('app:'.length) } as never);
			return;
		}
	}, [sendMessage]);

	// The ONE services object the builtin tools read (ToolContext). Tools
	// own their state; this host contributes generic verbs plus the
	// workspace-FS capability its extension host serves.
	const toolServices = useMemo<BuiltinToolServices>(() => ({
		workspaceFs,
		openPage,
		openFile: onOpenFile,
		pipelineAction: onSourceAction,
		newPipeline: () => sendRef.current({ type: 'sidebar:command', command: 'rocketride.sidebar.files.createFile' }),
		openUnknownTask: onOpenUnknownTask,
		isSubscribed: subscribed,
	}), [workspaceFs, openPage, onOpenFile, onSourceAction, onOpenUnknownTask, subscribed]);


	// Shared builtin-strip glue: items (with per-tool scoped prefs), store
	// rows, and the activation/deactivation discipline. Builtins have no
	// isolated frame document in this host, so the hook's stable loopback
	// peers satisfy the contract.
	const revealTool = useCallback((toolId: string) => {
		ConnectionManager.getInstance().emitOp('host.devtools.reveal', { appId: toolId } as never);
	}, []);
	const { builtinItems, builtinStoreRows, toggleBuiltin, focusTool: onFocusTool, deactivateReplacedTab, announceBuiltinSelected } = useToolStrip({
		host: 'vscode',
		services: toolServices,
		prefsHub,
		pins,
		onPinsChange: (next: string[]) => {
			// A WHOLE list the strip built from `pins`: before the snapshot that
			// is the empty mirror's default, and storing it would replace the
			// workspace's own list, so it is refused (the strip shows the stored
			// list once it lands)
			if (!pinsBag.loaded) return;
			setPins(next);              // optimistic; the mirror confirms
			pinsBag.write(next);
		},
		revealTool,
	});

	// ── Store-tool callbacks ────────────────────────────────────────────────

	/** Tool tab → open/focus the tool's frame panel — the existing
	 *  host.openToolPanel op (the bus peer's summon rides the same one). */
	const onOpenTool = useCallback((toolId: string) => {
		ConnectionManager.getInstance().emitOp('host.openToolPanel', { appId: toolId } as never);
	}, []);

	/** Tool panel Remove row → unpin — the existing host.devtools.remove op
	 *  (the details pages ride the same one; changes broadcast back on
	 *  host.devtools.changed). */
	const onRemoveTool = useCallback((toolId: string) => {
		ConnectionManager.getInstance().emitOp('host.devtools.remove', { appId: toolId } as never);
	}, []);

	/** Dev Tools panel RESET → ext host re-fetches the app registry and
	 *  reloads every loaded tool (stale frame panels + this webview). */
	// emitOp on purpose: the RESET reboots THIS webview's own page mid-flight,
	// so a request would die with its caller.
	const onRefreshTools = useCallback(() => {
		ConnectionManager.getInstance().emitOp('host.devtools.refresh', {} as never);
	}, []);

	/** Modules-list row → the tool's details page (README + Install/Remove). */
	const onShowTool = useCallback((toolId: string) => {
		ConnectionManager.getInstance().emitOp('host.devtools.readme', { appId: toolId } as never);
	}, []);

	/** Drag-reorder → apply optimistically, persist into the one toolbar list.
	 *  Entries this chrome never declared keep their slot. */
	const onReorderTabs = useCallback((orderedIds: string[]) => {
		setTabOrder(orderedIds);
		// Applied to the list as stored: at once once loaded, else when the snapshot lands
		applyPinsEdit(pinsBag, (current) => applyContainerOrder(orderedIds, current));
	}, [pinsBag]);

	// Arm this realm's sidebar-side peers before any frame traffic arrives.
	useArmedToolPeers(useMemo(() => tools.map((t) => t.id), [tools]), sidebarPeers);
	/** Stable documents API for one tool's sidebar mount — opens/closes the
	 *  tool's per-document editor panels (e.g. one per database connection)
	 *  through the extension host. One object per tool, like the peers. */
	const documentsRef = useRef(new Map<string, { open: (docKey: string, title: string) => void; close: (docKey: string) => void }>());
	const getDocumentsApi = useCallback((appId: string) => {
		const cached = documentsRef.current.get(appId);
		if (cached) return cached;
		const api = {
			open: (docKey: string, title: string) => ConnectionManager.getInstance().emitOp('host.devtools.openDoc', { appId, docKey, title } as never),
			close: (docKey: string) => ConnectionManager.getInstance().emitOp('host.devtools.closeDoc', { appId, docKey } as never),
		};
		documentsRef.current.set(appId, api);
		return api;
	}, []);

	/** Tool tab body — the tool's devToolSidebar mounted natively, falling
	 *  back to the built-in card when the tool declares none. Tools never
	 *  activated render just the card: pinning N tools must not boot N
	 *  remotes (and their SDK connections) behind hidden tabs. */
	const renderToolPanel = useCallback((id: string): React.ReactNode => {
		const tool = tools.find((t) => t.id === id);
		if (!tool) return null;
		// The card is the fallback for a tool that declares no devToolSidebar
		// — NOT a lazy-mount placeholder: SidebarChrome decides whether this
		// panel is built at all, and only calls here once it is.
		const card = <ToolPanel tool={tool} onOpen={onOpenTool} onRemove={onRemoveTool} />;
		// Host-tracked selection for THIS tool: its fronted docKey, null when
		// another tab is fronted, undefined before any signal arrived.
		const activeDocKey = activeToolDoc === undefined ? undefined : (activeToolDoc.appId === id ? activeToolDoc.docKey : null);
		return (
			<DevToolSidebarMount
				tool={tool}
				host={devToolHost}
				peer={sidebarPeers(id)}
				documents={getDocumentsApi(id)}
				{...(activeDocKey !== undefined ? { activeDocKey } : {})}
				fallback={card}
			/>
		);
	}, [tools, devToolHost, activeToolDoc, sidebarPeers, getDocumentsApi, onOpenTool, onRemoveTool]);

	// The TRUE previous mode, mirrored from state so externally applied
	// changes (modeUpdate, stripSeed) update it silently — only a chrome
	// selection below emits the deactivation for the tab it replaces.
	const prevSidebarModeRef = useRef<SidebarMode>(sidebarMode);
	useEffect(() => { prevSidebarModeRef.current = sidebarMode; }, [sidebarMode]);

	/** Mode strip selection — local state now, host persists via message. */
	const onSidebarModeChange = useCallback(
		(mode: SidebarMode) => {
			deactivateReplacedTab(prevSidebarModeRef.current, mode);
			// Builtins mount in the strip itself — their activation (the
			// single-pane contract) rides the selection; MF pins get theirs
			// via SidebarChrome's onFocusTool.
			announceBuiltinSelected(mode);
			// A user selection counts as the seed: a snapshot resolving after
			// this click must not revert it.
			sidebarModeSeededRef.current = true;
			setSidebarMode(mode);
			shellPrefs.set('sidebarMode', mode);
		},
		[deactivateReplacedTab, announceBuiltinSelected, shellPrefs]
	);

	// ── Footer ──────────────────────────────────────────────────────────────
	// Items derive from the connection facts (footerMenu.tsx); clicks run
	// extension-host commands.
	const runCommand = useCallback((command: string, args?: unknown[]) => {
		sendMessage({ type: 'sidebar:command', command, ...(args !== undefined ? { args } : {}) });
	}, [sendMessage]);

	const footerMenuItems = useMemo(
		() =>
			buildFooterMenuItems(
				{
					connectionState: connection.state,
					developmentMode,
					devProgressMessage,
					devProgressLog,
					deployConnectionState,
					deployTargetMode,
					deployProgressMessage,
					deployProgressLog,
					cloudConnected,
					subscribed,
				},
				runCommand
			),
		[connection.state, developmentMode, devProgressMessage, devProgressLog, deployConnectionState, deployTargetMode, deployProgressMessage, deployProgressLog, cloudConnected, subscribed, runCommand]
	);

	const footerSlot = <SidebarFooter collapsed={false} userName={userName} userEmail={userEmail} onOpenDocs={onOpenDocs} menuItems={footerMenuItems} extras={<SidebarFooterExtras onOpenDocs={onOpenDocs} />} />;

	// ── Render ───────────────────────────────────────────────────────────────

	// No headerSlot: the VS Code host has no home-app destination, so it injects no
	// host-specific top nav. The "Home" button is a SaaS-shell concept owned by the
	// web host (rocket-ui), intentionally absent from shared / this extension.

	// The account loading, or no developer id (SaaS): the gate's element, with
	// the footer still there to sign out or switch organization
	if (sidebarViewOf(developerGate !== null) === 'gate-with-footer') {
		return (
			<div style={styles.gated}>
				{developerGate}
				{footerSlot}
			</div>
		);
	}

	return (
		<ToolHostProvider value={toolServices}>
			<SidebarChrome items={builtinItems} footerSlot={footerSlot} sidebarMode={sidebarMode} onSidebarModeChange={onSidebarModeChange} toolTabs={{ tools, onOpenTool, onFocusTool, onShowTool, onRemoveTool, onRefreshTools, renderToolPanel, builtins: builtinStoreRows, onToggleBuiltin: toggleBuiltin }} tabOrder={tabOrder} onReorderTabs={onReorderTabs} />
		</ToolHostProvider>
	);
};

export default SidebarViewWebview;
