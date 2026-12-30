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
// ROCKET APP — top-level component mounted by the shell
// =============================================================================
//
// Initialises the Documents singleton with a content adapter for pipeline
// files, renders DocTabs per editor group, and routes document content to
// the appropriate view component (PipelineProvider, tool documents, pages).
// =============================================================================

import React, { useCallback, useEffect, useMemo, useState, useRef } from 'react';
import type { CSSProperties } from 'react';
import type { ShellAppProps } from 'shell';
import { commonStyles , parseToolDocUri } from 'shell';
import { useShellConnection, useAuthUser, useWorkspace, useReport, DocTabs, DocSplitLayout, AppLayout, ConfirmDialog, Button, containerIdOf } from 'shell';
import { LiveAgentMascot } from 'shared/tools/agent/LiveAgentMascot';
import type { SidebarViewContainer } from 'shell';
import { CodiconFiles, CodiconSourceControl, CodiconCircuitBoard, CodiconTypeHierarchy } from 'shared/components/icons/Codicon';
import { AppsIcon } from 'shared/components/icons/AppsIcon';
import { createDocs, destroyDocs, getDocs } from './docs';
import { createWorkspace, dismissScopeSwitchLoss, documentsBinding, getWorkspace, peekScopeSwitchLoss, resolveWorkspaceScope } from './surfaces/workspace/vfs/workspace';
import type { ScopeSwitchLoss } from './surfaces/workspace/vfs/workspace';
import { ScopeLossNotice } from './surfaces/workspace/ScopeLossNotice';
import { ModeSwitchBlockedError } from 'shared/modules/vfs/commitPolicy';
import { createDocumentsVfs } from './surfaces/workspace/projectVfs';
import PipelineProvider from './surfaces/pipelines/PipelineProvider';
import SidebarProvider from './surfaces/sidebar/SidebarProvider';
import WorkspaceExplorerProvider from './surfaces/workspace/WorkspaceExplorerProvider';
import ScmProvider from './surfaces/workspace/ScmProvider';
import FileProvider from './surfaces/workspace/FileProvider';
import DiffProvider from './surfaces/workspace/DiffProvider';
import { ToolHostProvider } from 'shared/tools/core';
import type { BuiltinToolServices } from 'shared/tools/core';
import { appdevFrames } from './surfaces/preview/session/appdevFrames';
import { PreviewPlace } from './surfaces/preview/AppBuilderProvider';
import HtmlPageProvider from './surfaces/pages/HtmlPageProvider';
import { BuilderTour } from './surfaces/tour/BuilderTour';
import { useDeveloperIdGate } from 'shared/tools/pipelines/components/DeveloperIdGate';
import { rocketAppViewOf } from './rocketAppView';
import DevToolReadmeProvider from './surfaces/pages/DevToolReadmeProvider';
import DevToolMount from './surfaces/devtools/DevToolMount';
import { ToolGlyph } from './surfaces/devtools/ToolGlyph';
import { useDevToolPins } from './surfaces/devtools/devToolPins';
import { railModules, SOURCE_CONTROL_MODULE, SOURCE_CONTROL_OFFERED_KEY } from './surfaces/devtools/moduleRail';
import { CodiconExtensions } from 'shared/components/icons/Codicon';
import { AgentSession } from 'shared/modules/agent/agent';
import { setAgentHost } from 'shared/modules/agent/host';
import { SaveDroppedError } from 'shared/modules/vfs/stagedFileSystem';
import { createRocketAgentHost, feedApprovalSettings } from './agent/agentHost';
import { saveDocumentEditor } from './agent/editorControls';
import { saveUntitledCanvas } from './surfaces/pipelines/canvasDocument';
import { registerRocketHostOps } from './ops/hostOps';
import { registerRocketFsOps } from './ops/fsOps';
import { registerRocketAppDevOps } from './ops/appdevOps';
import { ModeSlider } from './surfaces/mode/ModeSlider';
import { useBuilderLayout, useRocketMode } from './surfaces/mode/rocketMode';
import { builderStartScreen } from './surfaces/start/BuilderStart';
import { appPrefsStore } from './surfaces/devtools/devToolPins';
import { openSessionInGroup, openStartupSession } from './surfaces/startup/startupSession';
import { BuilderStage, NothingOpen, liftedStyle, useBuilderStage } from './surfaces/mode/builderStage';
import { isAppDocument } from './surfaces/mode/stagePlace';

// This app IS the cloud host: its `host.*` implementations register once at
// module scope on the root realm's bus (idempotent across remounts).
registerRocketHostOps();
registerRocketFsOps();
registerRocketAppDevOps();

/** The status bar's centred Coder / Builder switch: one stable element, so the host-chrome slot registers it once. */
const MODE_SWITCH = <ModeSlider />;

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	container: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		overflow: 'hidden',
	} as CSSProperties,
	// Builder's stage: the split layout keeps its box and its editors but is not shown (builderStage.tsx)
	containerStage: { position: 'relative', isolation: 'isolate', visibility: 'hidden' } as CSSProperties,
	groupPane: {
		...commonStyles.columnFill,
		minWidth: 0,
		overflow: 'hidden',
	} as CSSProperties,
	content: {
		flex: 1,
		display: 'flex',
		minHeight: 0,
		// minWidth 0 kills flex's min-width:auto so this row always fits the
		// available width instead of the widest descendant (a Chart.js canvas
		// carries an explicit pixel width, which otherwise ratchets the whole
		// editor pane wider than the viewport).
		minWidth: 0,
		overflow: 'hidden',
	} as CSSProperties,
	// the status bar's app slot: the buttons keep their width; the notice and the error give way (statusPendingText)
	statusPending: {
		display: 'flex',
		alignItems: 'center',
		flex: 1,
		minWidth: 0,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,
	// a 0 width that grows: it takes only what is left, so it never widens the bar's left column or moves the switch
	statusPendingText: {
		width: 0,
		flexGrow: 1,
		minWidth: 0,
		overflow: 'hidden',
		textOverflow: 'ellipsis',
		whiteSpace: 'nowrap',
	} as CSSProperties,
	// Commit all / Discard all: never shrink; a grid, since flexbox gap needs Chrome 84 / Safari 14.1
	statusPendingActions: {
		display: 'grid',
		gridAutoFlow: 'column',
		columnGap: 10,
		flexShrink: 0,
		marginLeft: 10,
	} as CSSProperties,
	statusPendingError: { color: 'var(--rr-color-error)', marginLeft: 10 } as CSSProperties,
	statusError: {
		color: 'var(--rr-color-error)',
	} as CSSProperties,
	welcome: {
		display: 'flex',
		flex: 1,
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-text-secondary)',
		fontFamily: 'var(--rr-font-family)',
		fontSize: 14,
		flexDirection: 'column',
		gap: 12,
	} as CSSProperties,
};

/**
 * The sidebar declaration while the developer-id gate stands: empty, and ONE
 * element for the module's life. AppLayout publishes a sidebar by identity,
 * so a fresh fragment each render would republish it every render.
 */
const GATE_SIDEBAR = <></>;

// =============================================================================
// MAIN COMPONENT
// =============================================================================

/**
 * Top-level RocketRide app component mounted by the shell.
 *
 * Initialises the Documents singleton with a content adapter that reads/writes
 * pipeline files via the RocketRide client's project store.  Both this
 * component and SidebarProvider share the same Documents singleton.
 *
 * @param _props - Shell-injected props (isConnected, identity).
 */
const RocketApp: React.FC<ShellAppProps> = (_props) => {
	const { client } = useShellConnection();
	const authUser = useAuthUser();
	const { loaded, appState, updateAppState, flushWorkspaceNow, activeAppId, settings, updateSetting } = useWorkspace();
	// The agent's reporter: real here, inside the shell's TelemetryProvider, and stable for the page's life
	const report = useReport();
	// The developer-id gate (SaaS): while the organization has no developer
	// id, its page is all this app shows (hooks before every early return)
	const developerGate = useDeveloperIdGate();
	const [ready, setReady] = useState(false);
	// Bootstrap failure (createWorkspace / Documents init) — renders in place
	// of the "Initialising..." placeholder instead of hanging it forever.
	const [bootError, setBootError] = useState<string | null>(null);

	// --- Workspace scope (dev team → shared tree) -----------------------------

	// The storage scope: the account's development team (shared source tree)
	// when it validly names a team of the active org, else the user's own
	// store. The KEY is a bootstrap-effect dependency: a dev-team (or org)
	// change tears the whole document down — createWorkspace parks the
	// outgoing scope's unsaved buffers as staged layers and rebuilds against
	// the new tree, and Documents/sidebar remount on the fresh view.
	const workspaceScope = useMemo(() => resolveWorkspaceScope(authUser), [authUser]);
	const workspaceScopeKey = workspaceScope.kind === 'team' ? `team-${workspaceScope.teamId}` : 'user';

	// --- Workspace mode (autoCommit setting → CommitPolicy) -------------------

	// The autoCommit setting value; a ref carries the latest into the
	// bootstrap effect without retriggering it on every settings change.
	const settingAutoCommit = settings['rocketride.pipeBuilder.autoCommit'] !== false;
	const autoCommitRef = useRef(settingAutoCommit);
	useEffect(() => {
		autoCommitRef.current = settingAutoCommit;
	}, [settingAutoCommit]);
	// True while the auto-commit switch is held up by pending staged
	// changes — drives the commit / discard / stay prompt below.
	const [modeSwitchBlocked, setModeSwitchBlocked] = useState(false);
	const [modeSwitchError, setModeSwitchError] = useState<string | null>(null);
	// The workspace's ACTUAL commit mode, read off the policy after every
	// change it rules on. Not the setting: "Stay in manual" leaves the setting
	// at auto while the workspace stays manual. Source Control shows while true.
	const [manualCommit, setManualCommit] = useState(false);
	// What the last scope switch could not keep of the unsaved buffers, shown until dismissed (F62)
	const [scopeLoss, setScopeLoss] = useState<ScopeSwitchLoss | null>(null);

	/**
	 * Resolves the blocked auto-commit switch: commit or discard everything
	 * pending, then enter auto mode. Conflicts (base changed since staging)
	 * block with nothing written and surface in the dialog.
	 */
	const resolveModeSwitch = useCallback(async (action: 'commit' | 'discard') => {
		const { policy } = getWorkspace();
		try {
			if (action === 'commit') {
				const result = await policy.commitAll();
				if (result.conflicts.length > 0) {
					setModeSwitchError(`${result.conflicts.length} file(s) changed on the server since they were staged — nothing was committed. Resolve them from the pending changes list first.`);
					return;
				}
			} else {
				await policy.discardAll();
			}
			policy.setMode(true);
			setModeSwitchBlocked(false);
			setModeSwitchError(null);
		} catch (err) {
			setModeSwitchError((err as Error).message);
		}
		setManualCommit(policy.getMode() === 'manual');
	}, []);

	// --- Pending-state surface (manual mode) -----------------------------------

	// Live count of staged-but-uncommitted changes; drives the status line.
	const [pendingCount, setPendingCount] = useState(0);
	const [pendingError, setPendingError] = useState<string | null>(null);
	// True while the status line's "Discard all" awaits its confirmation.
	const [discardConfirm, setDiscardConfirm] = useState(false);
	useEffect(() => {
		if (!ready) return;
		const view = getWorkspace().view;
		const update = () => setPendingCount(view.changedPaths().size);
		update();
		return view.subscribe(update);
	}, [ready]);

	/** Status line's "Commit all": one commit of everything pending. */
	const commitAllPending = useCallback(async () => {
		try {
			const result = await getWorkspace().policy.commitAll();
			setPendingError(result.conflicts.length > 0
				? `${result.conflicts.length} file(s) changed on the server since they were staged — nothing was committed.`
				: null);
		} catch (err) {
			setPendingError((err as Error).message);
		}
	}, []);

	/** Confirmed "Discard all": drops every staged layer, base untouched. */
	const discardAllPending = useCallback(async () => {
		setDiscardConfirm(false);
		try {
			await getWorkspace().policy.discardAll();
			setPendingError(null);
		} catch (err) {
			setPendingError((err as Error).message);
		}
	}, []);

	// The status-bar app slot: once something is pending, what that state means and the two ways out (the
	// mode switch is the bar's centre, MODE_SWITCH). The notice and the error carry their whole text in a title.
	const pendingNotice = `${pendingCount} uncommitted change${pendingCount === 1 ? '' : 's'} — saved to your workspace, not yet committed to the server.`;
	const statusNode = useMemo(() => (
		<div style={styles.statusPending}>
			{ready && pendingCount > 0 && (
				<>
					<span style={styles.statusPendingText} title={pendingNotice}>
						{pendingNotice}
					</span>
					<span style={styles.statusPendingActions}>
						<Button variant="ghost" small onClick={() => { void commitAllPending(); }}>Commit all</Button>
						<Button variant="ghost" small onClick={() => setDiscardConfirm(true)}>Discard all</Button>
					</span>
					{pendingError && <span style={{ ...styles.statusPendingText, ...styles.statusPendingError }} title={pendingError}>{pendingError}</span>}
				</>
			)}
		</div>
	), [ready, pendingCount, pendingNotice, pendingError, commitAllPending]);

	// --- Initialise workspace + Documents on mount ----------------------------

	useEffect(() => {
		// Wait until workspace is loaded from disk — loaded is only set true
		// after the disk read completes, never during pre-auth seeding.
		if (!client || !loaded) return;

		// The composition root runs FIRST: the staged workspace view (with
		// its persisted layers rehydrated and the real commit mode applied)
		// must exist before any consumer — Documents, sidebar, builders —
		// performs its first read. An unmount mid-build only flags
		// cancellation; the workspace itself lives for the document.
		let cancelled = false;
		setBootError(null);
		void (async () => {
		try {
		const ws = await createWorkspace({ hostAppId: activeAppId, autoCommit: autoCommitRef.current, scope: workspaceScope });
		if (cancelled) return;
		// step: what the switches lost and the person has not dismissed, merged (F62). It stays pending
		// in the workspace module until the notice is dismissed, so a remount or the developer-id gate
		// in front of the workspace never loses it
		setScopeLoss(peekScopeSwitchLoss());
		// step: hand the agent this workspace's view, guides, scaffold, packer and dev sessions
		// (plus Builder mode's start screen, drawn by an empty conversation)
		setAgentHost({ ...createRocketAgentHost(client, ws, report), startScreen: builderStartScreen(activeAppId) });
		// step: the check of restored chats below reads the session store, so name it now
		AgentSession.configure(activeAppId);
		// step: restored pending changes refuse auto mode — prompt the user
		if (ws.pendingBlocksAuto) setModeSwitchBlocked(true);
		setManualCommit(ws.policy.getMode() === 'manual');

		const vfs = createDocumentsVfs(client);

		// Create the instance — both App and Sidebar will use it
		const docs = createDocs(vfs, documentsBinding(workspaceScope, { appState, updateAppState, flushNow: flushWorkspaceNow }));

		// step: RESTORE-TIME DISCARD POLICY — a pure ALLOWLIST of this host's
		// LIVE document vocabulary; any restored tab outside it is discarded.
		// Deliberately knows NOTHING about what used to exist: retiring a URI
		// form is complete the moment it leaves this list. A discarded tab is
		// strictly better than a permanent "No content" pane, and this pass is
		// what lets persisted-state compat retire on a schedule.
		// step: a restored Agent tab whose chat belongs to another workspace is discarded too. A failed
		// check discards none: opening such a chat is refused anyway
		const AGENT_TAB = 'tool:agent/';
		const restoredChats = Object.values(docs.getState().editors).flatMap((editor) => (editor?.documentUri?.startsWith(AGENT_TAB) ? [editor.documentUri.slice(AGENT_TAB.length)] : []));
		const foreignChats = await AgentSession.foreignSessions(restoredChats).catch((err) => {
			console.log('[RocketApp] could not check which workspace the open chats belong to', err);
			return [] as string[];
		});
		if (cancelled) return;
		{
			const LIVE_PREFIXES = ['tool:', 'toolreadme:', 'file:', 'diff:', 'intro:', 'html:', 'pipeline:'];
			const state = docs.getState();
			for (const editor of Object.values(state.editors)) {
				const uri = editor?.documentUri;
				if (!uri) continue;
				if (uri.startsWith(AGENT_TAB) && foreignChats.includes(uri.slice(AGENT_TAB.length))) {
					docs.discardDocument(uri);
					continue;
				}
				// Live bare forms: plain VFS paths (the pipeline editor's
				// content documents — path-shaped, no scheme).
				const live = /^[a-z][a-zA-Z]*:/.test(uri)
					? LIVE_PREFIXES.some((p) => uri.startsWith(p))
					: uri.includes('/') || uri.includes('.');
				if (!live) docs.discardDocument(uri);
			}
		}

		// step: STARTUP SESSION — "no session exists" opens a fresh Agent conversation (the start screen in
		// Builder mode); see openStartupSession for the rule in each mode
		if (!(await openStartupSession(docs, appPrefsStore(activeAppId), () => AgentSession.newSession(), () => cancelled))) return;

		setReady(true);
		} catch (err) {
			console.log('[RocketApp] bootstrap failed:', err);
			if (!cancelled) setBootError(err instanceof Error ? err.message : String(err));
		}
		})();

		return () => {
			cancelled = true;
			destroyDocs();
			setReady(false);
		};
		// workspaceScopeKey (not the scope object) keys the rebuild: the
		// bootstrap must re-run only when the scope MATERIALLY changes.
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [client, loaded, activeAppId, workspaceScopeKey, report]);

	// --- Setting changes flow to the policy (the single mode owner) -----------

	useEffect(() => {
		if (!ready) return;
		const { policy } = getWorkspace();
		try {
			policy.setMode(settingAutoCommit);
			setModeSwitchBlocked(false);
		} catch (err) {
			// step: pending changes block manual -> auto; the prompt decides
			if (err instanceof ModeSwitchBlockedError) setModeSwitchBlocked(true);
			else throw err;
		} finally {
			// step: whatever the policy ruled is the workspace's mode, a refused switch included
			setManualCommit(policy.getMode() === 'manual');
		}
	}, [settingAutoCommit, ready]);

	// --- Setting changes flow to the agent's approvals ------------------------

	useEffect(() => feedApprovalSettings(settings, updateSetting), [settings, updateSetting]);

	// --- Sign-out -------------------------------------------------------------
	// Logout is handled entirely by the shell, in-place: handleLogout switches the
	// active app back to home and calls cm.logout(), which clears the token and
	// disconnects — and disconnect() detaches the persist:true client (desired
	// state → "detached", reconnect timer cleared) so it can NOT silently
	// reconnect. We deliberately do NOT hard-reload here: a window.location
	// navigation would abort the shell's clean transition to the logged-out home
	// and re-enter the auth bootstrap, bouncing the user to the Zitadel login.

	// Sidebar node memoized once: SidebarProvider takes no props and reads all
	// its state from the shared singletons, so the slot registration is stable.
	const sidebar = useMemo(() => <SidebarProvider />, []);

	// Explorer and Source Control bring their OWN panel content (the raw
	// workspace tree and the pending-changes list); memoized once so a badge
	// update never remounts them (an element identity change would drop tree
	// expansion and scroll state).
	const explorerNode = useMemo(() => <WorkspaceExplorerProvider />, []);
	const scmNode = useMemo(() => <ScmProvider />, []);

	// The workbench rail containers: one per module the module list names, in
	// its order (shell workspace/devToolPins), and nothing else decides either.
	// The Agent carries isDefault: it is the startup module wherever it sits.
	// The mode containers are deliberately WITHOUT content: they share the
	// one SidebarProvider node above, which mirrors the rail's selection
	// through useSidebarActiveView(), so there is exactly one data owner
	// behind the rail (one task monitor, one store scan). Icons are VS Code's
	// own (codicons) wherever an exact analogue exists; Agent gets its own
	// animated robot glyph — VS Code has no agent concept to borrow from.
	// Pinned dev tools ride the SAME rail: one container per catalog module
	// the manifest can load (sharing the SidebarProvider node, which mounts
	// the tool's devToolSidebar behind its id); one it cannot load this
	// session waits in the list and draws nothing.
	const { pinnedTools, list: moduleList, save: saveModules, offer: offerModuleOnce } = useDevToolPins();
	// Builder mode changes the SIDEBAR only: it declares the Agent and
	// Pipelines containers, whatever Coder mode's module list holds (either
	// removed from it included). The document area is the same in both modes, so
	// switching closes nothing and remounts nothing, and it writes nothing:
	// the stored list, its order and the stored selection are untouched, so
	// Coder mode returns with every module in place.
	const { mode, ready: modeReady } = useRocketMode();
	const builder = mode === 'builder';
	// Builder mode only: the mascot's blush is pink. Coder mode and other hosts keep the ink blush.
	useEffect(() => {
		if (!builder) return;
		const tint = document.createElement('style');
		tint.textContent = '.rr-mascot{--rr-mascot-blush:#f29bb4;--rr-mascot-blush-core:.85;--rr-mascot-blush-mid:.55}';
		document.head.appendChild(tint);
		return () => { tint.remove(); };
	}, [builder]);
	// No views declared draws the shell's one-column sidebar, which SidebarProvider then fills itself;
	// its foot shows the org's plan, with the announcements behind it
	const stageLayout = useBuilderLayout();
	// Coder mode saves the list as read once the workspace file has loaded
	// (the mode shares its partition, so it is ready then): an empty or absent
	// list becomes the default, a stored one gains Files or Modules if it
	// lacks them.
	useEffect(() => {
		if (modeReady && !builder) saveModules();
	}, [modeReady, builder, saveModules]);
	// Source Control joins the list at the end the first time manual-commit
	// mode shows it (once: a removal afterwards sticks)
	useEffect(() => {
		if (modeReady && !builder && manualCommit) offerModuleOnce(SOURCE_CONTROL_MODULE, SOURCE_CONTROL_OFFERED_KEY);
	}, [modeReady, builder, manualCommit, offerModuleOnce]);
	const sidebarViews = useMemo<SidebarViewContainer[]>(() => {
		// The Agent's icon is the live mascot: it follows the agent-status store itself, so the rail never
		// redraws it to change state. zoom 1.35 draws the planet ~27px (the ring tips spill into the button's
		// padding) inside the same 20px slot as its neighbours, so the layout does not change. The first glyph
		// mounted announces the agent's state; the title is the tour's selector
		const agentView: SidebarViewContainer = { id: 'agent', title: 'Agent', icon: <LiveAgentMascot size={20} zoom={1.35} />, isDefault: true };
		const containers = new Map<string, SidebarViewContainer>([
			['explorer', { id: 'explorer', title: 'Explorer', icon: <CodiconFiles size={20} />, content: explorerNode }],
			['scm', { id: 'scm', title: 'Source Control', icon: <CodiconSourceControl size={20} />, content: scmNode, ...(pendingCount > 0 ? { badge: pendingCount } : {}) }],
			['agent', agentView],
			['apps', { id: 'apps', title: 'Apps', icon: <AppsIcon size={20} /> }],
			['nodes', { id: 'nodes', title: 'Nodes', icon: <CodiconCircuitBoard size={20} /> }],
			['pipelines', { id: 'pipelines', title: 'Pipelines', icon: <CodiconTypeHierarchy size={20} /> }],
			['toolStore', { id: 'toolStore', title: 'Modules', icon: <CodiconExtensions size={20} /> }],
			...pinnedTools.map((t): [string, SidebarViewContainer] => [`tool:${t.id}`, { id: `tool:${t.id}`, title: t.name, icon: <ToolGlyph iconUrl={t.iconUrl} size={20} /> }]),
		]);
		// The listed modules a setting does not hide, in the list's order (Builder
		// mode: the Agent and Pipelines); an entry with no container here
		// (another host's) draws nothing
		return railModules(moduleList, { manualCommit, builder })
			.map((pinId) => containers.get(containerIdOf(pinId)))
			.filter((view): view is SidebarViewContainer => view !== undefined);
	}, [explorerNode, scmNode, pendingCount, pinnedTools, builder, moduleList, manualCommit]);

	// The layout declaration: VS Code-style chrome (activity rail + panel) +
	// status bar. The sidebar only mounts once Documents is ready —
	// SidebarProvider shares the singleton with the editor surface. Below the
	// compact breakpoint the shell renders the classic drawer regardless of
	// mode, where SidebarProvider falls back to its own tab strip.
	// The account loading, or no developer id (SaaS): the gate's element and
	// the status bar, nothing else (the guided tour stays closed: it lives in
	// the workspace branch). The empty sidebar declaration keeps the shell's
	// sidebar frame, whose footer is the account menu: a member who cannot
	// register still signs out or switches organization from there
	// The mode is part of being ready: the rail is drawn once, as the stored mode names it
	const appView = rocketAppViewOf(developerGate !== null, ready && modeReady);
	if (appView === 'gate') return <AppLayout sidebar={GATE_SIDEBAR} showStatus>{developerGate}</AppLayout>;
	if (appView === 'initialising') {
		return (
			<AppLayout showStatus>
				<div style={styles.welcome}>
					{bootError ? <span style={styles.statusError}>Workspace failed to initialise: {bootError}</span> : 'Initialising...'}
				</div>
			</AppLayout>
		);
	}
	return (
		<AppLayout sidebar={sidebar} sidebarMode="vscode" {...(stageLayout ? { sidebarFoot: 'plan' as const } : { sidebarViews })} showStatus status={statusNode} statusCenter={MODE_SWITCH}>
			<RocketAppReady docs={getDocs()!} />
			{/* First visit: the guided tour of this app (nothing once it has been seen) */}
			<BuilderTour />
			<ScopeLossNotice
				loss={scopeLoss}
				onDismiss={(shown) => {
					// step: only what the notice showed is done with; a loss reported meanwhile shows next
					dismissScopeSwitchLoss(shown);
					setScopeLoss(peekScopeSwitchLoss());
				}}
			/>
			{discardConfirm && (
				<ConfirmDialog
					title="Discard all pending changes"
					message={`Discard ${pendingCount} uncommitted change(s)? Your workspace returns to the last committed state; this cannot be undone.`}
					confirmLabel="Discard all"
					destructive
					onConfirm={() => { void discardAllPending(); }}
					onCancel={() => setDiscardConfirm(false)}
				/>
			)}
			{modeSwitchBlocked && (
				<ConfirmDialog
					title="Uncommitted changes"
					message={modeSwitchError ?? `Auto-commit is on, but ${getWorkspace().view.changedPaths().size} change(s) are still pending from manual mode. Commit them to the server (or discard them) to enter auto-commit, or stay in manual mode.`}
					confirmLabel="Commit all"
					secondaryLabel="Discard all"
					cancelLabel="Stay in manual"
					onConfirm={() => { void resolveModeSwitch('commit'); }}
					onSecondary={() => { void resolveModeSwitch('discard'); }}
					onCancel={() => { setModeSwitchBlocked(false); setModeSwitchError(null); }}
				/>
			)}
		</AppLayout>
	);
};

/**
 * Inner component that renders once Documents is ready.
 * Separated so useStore() hook is called unconditionally.
 */
const RocketAppReady: React.FC<{ docs: import('shell').Documents }> = ({ docs }) => {
	const state = docs.useStore();
	// Builder hides the Explorer, so its empty pane points at a new Agent session instead
	const builderMode = useRocketMode().mode === 'builder';
	const stageOn = useBuilderLayout();
	const editorsRoot = useRef<HTMLDivElement>(null);
	const stage = useBuilderStage(docs, state, stageOn, editorsRoot);
	// the slot each app was last shown over on the stage: where it stays, undrawn, once it leaves (parkedStyle)
	const shownAt = useRef<Record<string, Parameters<typeof liftedStyle>[0]>>({});

	/** Opens a fresh Agent conversation in an empty pane's group: in Builder mode its empty view is the start screen. */
	const openNewSession = useCallback((groupId: string) => openSessionInGroup(docs, groupId, () => AgentSession.newSession()), [docs]);

	// --- Ctrl+S handler -------------------------------------------------------

	useEffect(() => {
		/**
		 * Listens for the shell's tab:save custom event and saves the active
		 * document. Reads state at call time, so there is no stale state to
		 * close over.
		 */
		const handler = () => {
			const s = docs.getState();
			const group = s.groups[s.activeGroupId];
			const editorId = group?.editorIds[group.activeEditorIndex];
			const uri = editorId ? s.editors[editorId]?.documentUri : undefined;
			if (!uri) return;
			// step: an untitled pipeline has no file yet: its canvas opens Save As
			if (saveUntitledCanvas(uri)) return;
			// step: the active document's editor saves itself, at the version it loaded, and shows its
			// own failure. Anything else is Documents' own save
			const saving = saveDocumentEditor(getWorkspace().view, uri) ?? docs.saveActiveDocument();
			// step: a save the user dropped while it waited its turn is their own doing, not a failure
			saving.catch((err: unknown) => {
				if (!(err instanceof SaveDroppedError)) console.log(`[RocketApp] Saving ${uri} failed:`, err);
			});
		};
		window.addEventListener('tab:save', handler);
		return () => window.removeEventListener('tab:save', handler);
	}, []);

	// --- Split keyboard shortcuts ---------------------------------------------

	useEffect(() => {
		// The stage shows no splits, so it makes none
		if (stageOn) return;
		/**
		 * Handles split keyboard shortcuts:
		 *   Ctrl+\        — split right with current document
		 *   Ctrl+Shift+\  — split down with current document
		 */
		const handler = (e: KeyboardEvent) => {
			if ((e.ctrlKey || e.metaKey) && e.key === '\\') {
				e.preventDefault();
				const s = docs.getState();
				const orientation = e.shiftKey ? 'vertical' : 'horizontal';
				docs.splitGroupWithDocument(s.activeGroupId, orientation);
			}
		};
		window.addEventListener('keydown', handler);
		return () => window.removeEventListener('keydown', handler);
	}, [stageOn]);

	// --- Derived state --------------------------------------------------------

	/** Whether there are multiple groups (controls close-group button visibility). */
	const canCloseGroups = state.rootNode.type === 'split';

	// --- Render editor groups layout ------------------------------------------

	return (
		<div ref={editorsRoot} data-rr-tour="editors" data-rr-stage-host={stageOn ? '' : undefined} style={stageOn ? { ...styles.container, ...styles.containerStage } : styles.container}>
			{stageOn && <BuilderStage stage={stage} onNewSession={() => openNewSession(state.activeGroupId)} />}
			<DocSplitLayout
				docs={docs}
				renderPane={(groupId: string) => {
					const group = state.groups[groupId];
					if (!group) return null;

					return (
						<div style={styles.groupPane} onClick={stageOn ? undefined : () => docs.setActiveGroup(groupId)}>
							{/* Tab bar for this group */}
							<DocTabs docs={docs} groupId={groupId} isActive={state.activeGroupId === groupId} canClose={canCloseGroups} onSplit={(gid, dir) => docs.splitGroupWithDocument(gid, dir)} onCloseGroup={(gid) => { void docs.requestCloseGroup(gid); }} />

							{/* Editor content — keep all editors mounted, toggle visibility.
							    This preserves per-view state (chat history, dropper rows,
							    trace events) across tab switches.  Each editor unmounts only
							    when its tab is closed. */}
							<div style={styles.content}>
								{group.editorIds.length === 0 ? (
									builderMode ? (
										<NothingOpen onNewSession={() => openNewSession(groupId)} />
									) : (
										<div style={styles.welcome}>
											<div style={{ fontSize: 16, fontWeight: 600 }}>RocketRide</div>
											<div>Open a project from the Explorer or create a new one to get started.</div>
										</div>
									)
								) : (
									group.editorIds.map((editorId, idx) => {
										const editor = state.editors[editorId];
										if (!editor) return null;
										const isActive = idx === group.activeEditorIndex;
										const lifted = stage.lift[editorId];
										if (lifted && stageOn && isAppDocument(editor.documentUri)) shownAt.current[editorId] = lifted;
										// An app that left the stage keeps the box it was shown in, so its preview can stop drawing
										// (AppBuilderProvider). One never shown there is hidden as in Coder: with no box nothing can stop it
										const parked = stageOn && !lifted && isAppDocument(editor.documentUri) ? shownAt.current[editorId] : undefined;
										// On the stage a press or the keyboard makes its editor the active one, as a press on its tab does in Coder
										const activate = lifted && !(isActive && state.activeGroupId === groupId) ? () => docs.setActiveEditor(groupId, idx) : undefined;
										return (
											<div
												key={editorId}
												data-rr-editor={editorId}
												onMouseDownCapture={activate}
												onFocusCapture={activate}
												style={lifted ? liftedStyle(lifted, editorId === stage.pick.beside?.id) : parked ? parkedStyle(parked) : {
													display: isActive ? 'flex' : 'none',
													flex: 1,
													minHeight: 0,
													// Flex item in the content row: without minWidth 0
													// its min-width:auto = the widest descendant (the
													// status chart's canvas), so the pane refuses to
													// shrink to the available width and the right side
													// clips off-screen.
													minWidth: 0,
													flexDirection: 'column',
													// Off the stage a canvas would still show the parts of it that set their own visibility. An app is
													// left to AppBuilderProvider, which knows when its preview must keep running (a build, check_app)
													...(stageOn && !isAppDocument(editor.documentUri) ? { contentVisibility: 'hidden' } : {}),
												}}
											>
												<PreviewPlace.Provider value={parked ? 'parked' : stageOn && !lifted ? 'hidden' : 'shown'}>
													<GroupEditorPane uri={editor.documentUri} editorId={editorId} onStage={stageOn} />
												</PreviewPlace.Provider>
											</div>
										);
									})
								)}
							</div>
						</div>
					);
				}}
			/>
		</div>
	);
};

// =============================================================================
// GROUP EDITOR PANE — subscribes to a single document
// =============================================================================

/**
 * The style of an app that left Builder's stage: the box it was last shown in, not drawn and under the stage.
 * `display: none` would take its box away, and a frame with no box keeps running its animation frames at full
 * speed; with its box kept, AppBuilderProvider can stop them (content-visibility). Same size as when shown, so
 * the app sees no resize when it leaves or comes back.
 */
function parkedStyle(rect: Parameters<typeof liftedStyle>[0]): CSSProperties {
	return { ...liftedStyle(rect, false), visibility: 'hidden', zIndex: -1 };
}

/**
 * When an editor may keep its last drawing: only while Builder's stage shows it, whose slots are measured on every
 * frame of a drag or a sidebar move, and only with the same props. Off the stage this is always false, so Coder
 * draws its editors as it would with no memo. One component in both modes, so a mode switch remounts no editor.
 */
function sameOnStage<P extends { onStage: boolean }>(prev: P, next: P): boolean {
	const keys = Object.keys(next) as (keyof P)[];
	return next.onStage && keys.length === Object.keys(prev).length && keys.every((key) => Object.is(prev[key], next[key]));
}

/**
 * Renders the editor content for a single document URI.  Uses useDocument()
 * to subscribe only to changes in THIS document, not the entire state.
 * This prevents ReactFlow re-renders when unrelated documents change.
 *
 * @param props.uri      - The document URI to render.
 * @param props.editorId - The editor instance ID for per-view state tracking.
 * @param props.onStage  - Whether Builder's stage is on (sameOnStage).
 */
const GroupEditorPane = React.memo<{ uri: string; editorId: string; onStage: boolean }>(({ uri, editorId, onStage }) => {
	const d = getDocs();
	const state = d!.useStore();
	const doc = state.documents[uri];

	// Freeze the initial view state at mount time — it's initial state, not
	// live state.  Live changes are persisted via onViewStateChange and will
	// be picked up on the next mount (e.g. after F5).
	const initialViewStateRef = useRef(state.editors[editorId]?.viewState);

	/**
	 * Updates document content when the pipeline editor reports a change.
	 */
	const handleContentChanged = useCallback((changedUri: string, payload: any) => {
		getDocs()?.updateContent(changedUri, payload);
	}, []);

	/**
	 * Persists view state (active tab, viewport) back to the editor instance.
	 */
	const handleViewStateChange = useCallback(
		(viewState: Record<string, unknown>) => {
			getDocs()?.updateEditorViewState(editorId, viewState);
		},
		[editorId]
	);

	if (!doc) return null;

	return <RocketEditorContent onStage={onStage} uri={doc.uri} content={doc.content} dirty={doc.dirty} isNew={doc.isNew} {...(initialViewStateRef.current ? { initialViewState: initialViewStateRef.current } : {})} onContentChanged={handleContentChanged} onViewStateChange={handleViewStateChange} />;
}, sameOnStage);
GroupEditorPane.displayName = 'GroupEditorPane';

// =============================================================================
// TOOL DOCUMENTS — frame mounts get the host services the tools read
// =============================================================================

/** The DOCUMENT surface's host services (module-stable; no hooks needed):
 *  generic page opening plus this host's appdev frame bodies. The sidebar
 *  realm provides its own richer services object. */
const frameToolServices: BuiltinToolServices = {
	openPage: (key: string, title?: string) => getDocs()?.openStaticDocument(key, title ?? key),
	appdevFrames,
};

/**
 * Renders one tool document (`tool:<appId>` or `tool:<appId>/<docKey>`),
 * with the ToolContext the builtin frames consume.
 *
 * @param appId - The tool's id (builtin or store).
 * @param docKey - The per-document key, when the URI carries one.
 * @returns The mounted frame.
 */
function renderToolDocument(appId: string, docKey?: string): React.ReactElement {
	return (
		<ToolHostProvider value={frameToolServices}>
			<DevToolMount appId={appId} slot="frame" {...(docKey !== undefined ? { docKey } : {})} />
		</ToolHostProvider>
	);
}

// =============================================================================
// EDITOR CONTENT ROUTER
// =============================================================================

/**
 * Routes document content to the appropriate view component based on the
 * file URI pattern.
 *
 * @param props.uri                - The document URI / file path.
 * @param props.content            - The raw document content (JSON string for pipelines).
 * @param props.dirty              - Whether the document has unsaved changes.
 * @param props.isNew              - Whether the document has never been saved.
 * @param props.initialViewState   - Per-editor saved view state (tab, viewport).
 * @param props.onContentChanged   - Called when the editor modifies the content.
 * @param props.onViewStateChange  - Called when view state changes (tab, viewport).
 * @param props.onStage            - Whether Builder's stage is on (sameOnStage).
 */
const RocketEditorContent = React.memo<{
	uri: string;
	content: unknown;
	dirty: boolean;
	isNew: boolean;
	initialViewState?: Record<string, unknown>;
	onContentChanged: (uri: string, payload: any) => void;
	onViewStateChange?: (viewState: Record<string, unknown>) => void;
	onStage: boolean;
}>(({ uri, content, dirty, isNew, initialViewState, onContentChanged, onViewStateChange }) => {
	// Stable per-uri content handler. An inline arrow here would hand
	// PipelineProvider (and ultimately <ReactFlow>) a new onContentChanged every
	// render, churning every derived node/edge handler and looping StoreUpdater
	// ("Maximum update depth exceeded").
	const handleProjectContentChanged = useCallback((updatedPipeline: any) => onContentChanged(uri, updatedPipeline), [onContentChanged, uri]);

	// Static document routes — not backed by VFS.
	// Static HTML content pages — the framework's generic loader. 'intro:'
	// is the builtin tools' catalog-resolved page key; 'html:' carries its
	// own content.
	if (uri.startsWith('intro:') || uri.startsWith('html:')) return <HtmlPageProvider uri={uri} content={content} />;
	// A pinned dev tool's main surface (descriptor.devToolFrame). The URI is
	// `tool:<appId>` for the tool's single frame, or `tool:<appId>/<docKey>`
	// for a per-document frame (e.g. one tab per database connection — the
	// tool opened it through DevToolProps.documents).
	{
		const tool = parseToolDocUri(uri);
		if (tool) return renderToolDocument(tool.appId, tool.docKey || undefined);
	}
	// A dev tool's details page (README + Install/Remove).
	if (uri.startsWith('toolreadme:')) return <DevToolReadmeProvider appId={uri.slice('toolreadme:'.length)} />;
	// Workspace Explorer's read-only text viewer for files with no designer.
	if (uri.startsWith('file:')) return <FileProvider path={uri.slice('file:'.length)} />;
	// Source Control's unified diff of one pending change.
	if (uri.startsWith('diff:')) return <DiffProvider path={uri.slice('diff:'.length)} />;

	// Content is the pipeline object directly — no parsing needed
	const pipeline = content as any;

	if (!pipeline) {
		return (
			<div style={styles.welcome}>
				<div>No content: {uri}</div>
			</div>
		);
	}

	// pipeline: URIs are read-only views for running tasks with no local .pipe file
	const isReadonly = uri.startsWith('pipeline:');

	// Route pipeline files to PipelineProvider
	return <PipelineProvider uri={uri} pipeline={pipeline} isDirty={dirty} isNew={isNew} isReadonly={isReadonly} {...(initialViewState ? { initialViewState } : {})} onContentChanged={handleProjectContentChanged} {...(onViewStateChange ? { onViewStateChange } : {})} />;
}, sameOnStage);
RocketEditorContent.displayName = 'RocketEditorContent';

export default RocketApp;
