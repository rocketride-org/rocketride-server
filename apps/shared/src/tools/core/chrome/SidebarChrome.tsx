// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// TOOLS/CORE/CHROME — the generic sidebar chrome (strip + tool bodies)
// =============================================================================
//
// What remains of the old fixed-mode SidebarView after Phase 5: a strip of
// TOOL TABS and a panel stack, knowing nothing about any particular tool.
// The host supplies:
//
//   - `items`: the builtin tools, each an id + icon + render() — their
//     bodies live in tools/<tool>/ (PipelinesSidebarPanel, …).
//   - `toolTabs`: the pinned MF dev tools + the Modules catalog, exactly
//     the contract the hosts already wire.
//
// The strip is one ordered list of ALL of it, in the module list's order,
// selection falls back to `fallbackId` when the requested id has no tab,
// and selecting an MF tool tab REVEALS its open window, never creates one.
//
// A tab EXISTS without its body being mounted: an MF tool's panel is built
// on first selection (or when its frame summons the controller), and stays
// mounted from then on (TabPanel display-hides). Nothing downloads for a
// tool the user never opens.
// =============================================================================

import React, { useEffect, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Button, commonStyles, ConnectionManager, EmptyState, isStoreToolPin, PLATFORM_APP_ID, PLATFORM_APP_NAME, useAuthUser } from 'shell';
import type { AppManifestEntry } from 'shell';
import { fetchDevToolCatalog } from 'shared/tools/core/devToolCatalog';
import { isModuleUsableOnPlan } from 'shared/tools/core/moduleAccess';
import type { ModuleAccessAccount } from 'shared/tools/core/moduleAccess';
import { BxGridAlt, BxTrash } from 'shell';
import { SidebarMenu, TabControl, TabPanel } from 'shell';
import type { ViewMenu } from 'shell';
import { CodiconExtensions } from '../../../components/icons/Codicon';
import { PANEL_HOVER_BG, panelStyles } from './panelStyles';
import type { SidebarMode, ToolTab, ToolTabsSidebar } from './types';

// =============================================================================
// STYLES (chrome-only — panel vocabulary lives in panelStyles)
// =============================================================================

const S = {
	container: {
		display: 'flex',
		flexDirection: 'column',
		height: '100vh',
		fontFamily: 'var(--rr-font-family, system-ui, sans-serif)',
		fontSize: 13,
		color: 'var(--rr-text-primary)',
		overflow: 'hidden',
	} as CSSProperties,

	/** TabPanel stack wrapper: remaining column height; the top padding
	 *  separates the strip from whichever body renders beneath it. */
	panelStack: {
		flex: 1,
		minHeight: 0,
		paddingTop: 8,
		boxSizing: 'border-box' as const,
	} as CSSProperties,

	/** Tool tab glyph on the strip — a CSS MASK filled with currentColor so
	 *  it renders in the tab's own text color exactly like the icon tabs
	 *  (active/inactive shift included). */
	toolTabIcon: {
		width: 16,
		height: 16,
		display: 'block' as const,
		backgroundColor: 'currentColor',
		WebkitMaskSize: 'contain',
		maskSize: 'contain',
		WebkitMaskRepeat: 'no-repeat',
		maskRepeat: 'no-repeat',
		WebkitMaskPosition: 'center',
		maskPosition: 'center',
	} as CSSProperties,

	/** MF tool panel header — icon chip + name/version. */
	toolHeader: {
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '10px 12px 6px',
	} as CSSProperties,
	toolIcon: {
		width: 28,
		height: 28,
		flexShrink: 0,
		borderRadius: 6,
		objectFit: 'contain' as const,
	} as CSSProperties,

	/** Modules-list row (the Modules catalog) — two-line extensions-style. */
	storeRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '6px 10px',
		borderRadius: 5,
		cursor: 'pointer',
		userSelect: 'none' as const,
	} as CSSProperties,
	storeRowIcon: {
		width: 26,
		height: 26,
		flexShrink: 0,
		objectFit: 'contain' as const,
	} as CSSProperties,
	storeInstalled: {
		flexShrink: 0,
		fontSize: 10,
		fontWeight: 600,
		padding: '1px 7px',
		borderRadius: 8,
		border: '1px solid var(--rr-border)',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

// =============================================================================
// TOOL STORE PANEL — the modules list behind the strip's Modules tab
// =============================================================================

/** One catalog entry as a store row (icon resolved against the engine). */
function toStoreRow(e: AppManifestEntry, base: string): ToolTab {
	return {
		id: e.id,
		name: e.name,
		...(e.icon ? { iconUrl: e.icon.startsWith('/') && base ? `${base}${e.icon}` : e.icon } : {}),
		...(e.version ? { version: e.version } : {}),
		...(e.description ? { description: e.description } : {}),
		moduleId: e.moduleId,
		...(e.registryVersion !== undefined ? { registryVersion: e.registryVersion } : {}),
	};
}

/**
 * The dev-tool catalog, VS Code extensions-view style: one row per available
 * tool (icon, name, version, description, Installed marker). Clicking a row
 * opens the tool's details page via `onShowTool`.
 *
 * The list is THIS panel's own state: fetched here over the brokered
 * marketplace op (resolves locally in a framework root, over the bridge in
 * a webview realm — the same call either way), refreshed when the
 * connection or account moves. `undefined` = not answered yet.
 */
const ToolStorePanel: React.FC<{
	installedIds: Set<string>;
	onShowTool: (id: string) => void;
	onRefresh?: () => void;
	builtins?: { id: string; name: string; description?: string; icon?: string; enabled: boolean }[];
	onToggleBuiltin?: (id: string, enabled: boolean) => void;
}> = ({ installedIds, onShowTool, onRefresh, builtins, onToggleBuiltin }) => {
	const [hovered, setHovered] = useState<string | null>(null);
	const [available, setAvailable] = useState<ToolTab[] | undefined>(undefined);

	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		let alive = true;
		const refresh = (): void => {
			if (!cm.isConnected()) return; // stay on Loading until a connection answers
			void fetchDevToolCatalog(cm.getClient()).then(
				(entries) => {
					if (!alive) return;
					const base = (cm.getHttpUrl() || '').replace(/\/$/, '');
					setAvailable(entries.map((e) => toStoreRow(e, base)));
				},
				() => {
					/* transient — the next connect/account event refetches */
				},
			);
		};
		refresh();
		const offs = [cm.on('shell:connected', refresh), cm.on('shell:accountUpdate', refresh), cm.on('shell:statusChange', refresh)];
		return () => {
			alive = false;
			offs.forEach((off) => off());
		};
	}, []);

	return (
		<div style={panelStyles.panelColumn}>
			{/* Builtin (resident) tools: enabled/disabled, never uninstalled. */}
			{builtins && builtins.length > 0 && (
				<>
					<div style={panelStyles.sectionLabel}>Built-in</div>
					<div style={panelStyles.sectionList}>
						{builtins.map((b) => (
							<div key={b.id} style={S.storeRow}>
								{b.icon ? <img src={b.icon} alt="" style={{ ...S.storeRowIcon, ...(b.enabled ? {} : { opacity: 0.5 }) }} /> : <div style={S.storeRowIcon} />}
								<div style={{ flex: 1, minWidth: 0 }}>
									<div style={{ fontWeight: 600, ...commonStyles.textEllipsis, ...(b.enabled ? {} : { color: 'var(--rr-text-secondary)' }) }}>{b.name}</div>
									{b.description && (
										<div style={{ fontSize: 11, color: 'var(--rr-text-secondary)', ...commonStyles.textEllipsis }}>{b.description}</div>
									)}
								</div>
								{onToggleBuiltin && (
									<Button variant="secondary" small onClick={() => onToggleBuiltin(b.id, !b.enabled)}>
										{b.enabled ? 'Disable' : 'Enable'}
									</Button>
								)}
							</div>
						))}
					</div>
				</>
			)}
			<div style={{ display: 'flex', alignItems: 'baseline' }}>
				<div style={{ ...panelStyles.sectionLabel, flex: 1 }}>Modules</div>
				{onRefresh && (
					<Button
						variant="ghost"
						small
						onClick={() => {
							setAvailable(undefined);
							onRefresh?.();
						}}
						title="Re-fetch the app registry from the server and reload every loaded module (after publishing a new version)"
					>
						Refresh
					</Button>
				)}
			</div>
			<div style={panelStyles.sectionList}>
				{/* An empty list is only an ANSWER once the fetch resolved:
				    claiming no modules exist is wrong at exactly the moment the
				    panel first opens. */}
				{available === undefined && <div style={panelStyles.emptyLine}>Loading modules…</div>}
				{available !== undefined && available.length === 0 && (
					<div style={panelStyles.emptyLine}>No modules are available.</div>
				)}
				{(available ?? []).map((t) => (
					<div
						key={t.id}
						style={{ ...S.storeRow, ...(hovered === t.id ? { background: PANEL_HOVER_BG } : {}) }}
						onMouseEnter={() => setHovered(t.id)}
						onMouseLeave={() => setHovered(null)}
						onClick={() => onShowTool(t.id)}
					>
						{t.iconUrl ? <img src={t.iconUrl} alt="" style={S.storeRowIcon} /> : <div style={S.storeRowIcon} />}
						<div style={{ flex: 1, minWidth: 0 }}>
							<div style={{ display: 'flex', alignItems: 'baseline', gap: 6 }}>
								<span style={{ fontWeight: 600, ...commonStyles.textEllipsis }}>{t.name}</span>
								{t.version && <span style={{ fontSize: 10, color: 'var(--rr-text-secondary)', flexShrink: 0 }}>{t.version}</span>}
							</div>
							{t.description && (
								<div style={{ fontSize: 11, color: 'var(--rr-text-secondary)', ...commonStyles.textEllipsis }}>{t.description}</div>
							)}
						</div>
						{installedIds.has(t.id) && <span style={S.storeInstalled}>Installed</span>}
					</div>
				))}
			</div>
		</div>
	);
};

// =============================================================================
// TOOL PANEL — the built-in body behind a pinned MF tool's tab
// =============================================================================

/**
 * Default panel for an MF dev-tool tab: icon, name, version, and the Open /
 * Remove rows. Hosts replace it via `toolTabs.renderToolPanel` once they
 * mount the tool's own devToolSidebar here — exported so their mount
 * components can fall back to it for tools without a devToolSidebar.
 */
export const ToolPanel: React.FC<{ tool: ToolTab; onOpen: (id: string) => void; onRemove: (id: string) => void }> = ({ tool, onOpen, onRemove }) => {
	const navMenu: ViewMenu = {
		entries: [
			{ id: 'open', label: `Open ${tool.name}`, icon: <BxGridAlt size={16} /> },
			{ id: 'remove', label: 'Remove from modules', icon: <BxTrash size={16} /> },
		],
	};
	return (
		<div style={panelStyles.panelColumn}>
			<div style={S.toolHeader}>
				{tool.iconUrl && <img src={tool.iconUrl} alt="" style={S.toolIcon} />}
				<div style={{ minWidth: 0 }}>
					<div style={{ fontWeight: 600, ...commonStyles.textEllipsis }}>{tool.name}</div>
					{tool.version && <div style={{ fontSize: 11, color: 'var(--rr-text-secondary)' }}>{tool.version}</div>}
				</div>
			</div>
			<div style={panelStyles.navSection}>
				<SidebarMenu
					menu={navMenu}
					activeId=""
					onSelect={(id) => {
						if (id === 'open') onOpen(tool.id);
						if (id === 'remove') onRemove(tool.id);
					}}
				/>
			</div>
		</div>
	);
};

// =============================================================================
// CHROME
// =============================================================================

/** One builtin tool on the strip: a tab plus the body that renders for it. */
export interface SidebarToolItem {
	/** Tab id (also the SidebarMode value for this tool). */
	id: string;
	/** Tab tooltip. */
	label: string;
	/** Tab glyph (text label renders when absent). */
	icon?: ReactNode;
	/** The tool's sidebar body. */
	render: () => ReactNode;
}

/** Props for {@link SidebarChrome}. */
export interface ISidebarChromeProps {
	/** The builtin tools, in default strip order. */
	items: SidebarToolItem[];
	/** Host-injected nav above the strip (e.g. a Home button). */
	headerSlot?: ReactNode;
	/** Footer (connection status etc.). */
	footerSlot?: ReactNode;
	/** Force the strip visible (hosts with one item but future tabs). */
	showModeStrip?: boolean;
	/** Hide the strip — the hosting chrome (workbench rail) owns selection.
	 *  Selection handling still works; only the strip's pixels go. */
	hideModeStrip?: boolean;
	/** The selected tab id. */
	sidebarMode?: SidebarMode;
	/** Selection change (host persists). */
	onSidebarModeChange?: (mode: SidebarMode) => void;
	/** The id selection falls back to when the requested tab has no entry
	 *  (defaults to the first item). */
	fallbackId?: string;
	/** Pinned MF dev tools + the catalog (adds their tabs + the store tab). */
	toolTabs?: ToolTabsSidebar;
	/** The module list as container ids: the strip draws its tabs in this order. */
	tabOrder?: string[];
	/** Wire to make every tab draggable: a drop moves the dragged tab beside the target. */
	onMoveTab?: (dragId: string, targetId: string, after: boolean) => void;
	/**
	 * The connected account (the sign-in reply, or its mirror), for a host that
	 * mounts the chrome outside the shell's identity context (the VS Code
	 * sidebar webview); null while there is none. It decides which dev tools
	 * are locked and who may choose a plan. Omitted, the shell's signed-in
	 * identity (useAuthUser) is read.
	 */
	account?: (ModuleAccessAccount & { organization?: { developerId?: string | null; permissions?: string[] } | null }) | null;
	/**
	 * A locked dev tool's "Choose a plan", for a host whose realm has no
	 * checkout of its own (the VS Code sidebar opens its settings' billing).
	 * Omitted, the platform plan's checkout is asked for (`shell:subscribe`).
	 */
	onChoosePlan?: () => void;
}

/**
 * The generic sidebar chrome: one ordered strip of builtin-tool tabs, MF
 * dev-tool tabs, and the Modules catalog tab, over a keep-mounted panel
 * stack. Knows nothing about what any tool renders.
 */
export const SidebarChrome: React.FC<ISidebarChromeProps> = ({ items, headerSlot, footerSlot, showModeStrip = false, hideModeStrip = false, sidebarMode, onSidebarModeChange, fallbackId, toolTabs, tabOrder, onMoveTab, account: hostAccount, onChoosePlan }) => {
	const tools = toolTabs?.tools ?? [];
	const reorderable = Boolean(onMoveTab);
	const tabsVisible = !hideModeStrip && (items.length > 1 || Boolean(toolTabs) || showModeStrip);

	// The account, from the sign-in reply: the host's when it passes one (a host
	// outside the shell's identity context), else the shell's. Its plan, its apps'
	// served statuses and its developer id decide whether a dev tool is usable
	// (moduleAccess; a server that sells no plans locks nothing). Only an org
	// admin can check out a plan, by the shell's own test.
	const authUser = useAuthUser();
	const account = hostAccount !== undefined ? hostAccount : authUser;
	const isOrgAdmin = account?.organization?.permissions?.includes('org.admin') ?? false;

	// The tabs: builtin items, pinned MF tools (icon-only — a tab exists once
	// its icon is in hand) and the Modules catalog, drawn in the module list's
	// order (a host that passes no order draws them in this sequence).
	const entries = [
		...items.map((item) => ({ id: item.id, label: item.label, ...(item.icon !== undefined && item.icon !== null ? { icon: item.icon } : {}), draggable: reorderable })),
		...tools.filter((t) => t.iconUrl).map((t) => ({
			id: `tool:${t.id}`,
			label: t.name,
			icon: <span style={{ ...S.toolTabIcon, WebkitMaskImage: `url(${t.iconUrl})`, maskImage: `url(${t.iconUrl})` }} />,
			draggable: reorderable,
		})),
		...(toolTabs ? [{ id: 'toolStore', label: 'Modules', icon: <CodiconExtensions size={16} />, draggable: reorderable }] : []),
	];
	const rank = new Map((tabOrder ?? []).map((id, i) => [id, i]));
	const modeMenu: ViewMenu = {
		entries: tabOrder ? entries.filter((entry) => rank.has(entry.id)).sort((a, b) => rank.get(a.id)! - rank.get(b.id)!) : entries,
	};

	// A requested mode is honored only when its tab exists — membership in
	// the menu IS the wiredness check; anything else (including a persisted
	// mode whose tool the user has since DISABLED) falls back to the strip's
	// first tab, in the user's own tab order.
	const fallback = fallbackId ?? modeMenu.entries[0]?.id ?? items[0]?.id ?? 'toolStore';
	const mode = sidebarMode !== undefined && modeMenu.entries.some((e) => e.id === sidebarMode) ? sidebarMode : fallback;

	// ── Lazy mounting ────────────────────────────────────────────────────────
	//
	// An MF tool's body is a Module Federation download, so rendering every
	// pinned tool's panel at boot fetched every tool on every page load —
	// for tools the user may never open. A panel is built only once its tab
	// has been SELECTED, or once the tool's frame summons its controller
	// (host.mountToolSidebar — a restored tool document whose tab was never
	// picked still needs the sidebar that serves its ops).
	//
	// Mounting is one-way: once built, a panel stays (TabPanel display-hides
	// the inactive ones), so per-tool state still survives tab switches.
	// Builtin items are NOT gated — they are compiled into the host bundle,
	// so withholding them saves no download, only their effects.
	const [mountedToolIds, setMountedToolIds] = useState<ReadonlySet<string>>(() => new Set());
	useEffect(() => {
		if (!mode.startsWith('tool:')) return;
		const id = mode.slice('tool:'.length);
		setMountedToolIds((prev) => (prev.has(id) ? prev : new Set(prev).add(id)));
	}, [mode]);
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		return cm.handle('host.mountToolSidebar', (params) => {
			const { appId } = (params ?? {}) as { appId?: string };
			if (!appId) return;
			setMountedToolIds((prev) => (prev.has(appId) ? prev : new Set(prev).add(appId)));
		});
	}, []);

	return (
		<div style={S.container}>
			{/* ── Host-injected nav above the strip ─────────────────────── */}
			{headerSlot != null && <div style={panelStyles.navSection}>{headerSlot}</div>}

			{/* ── The strip ─────────────────────────────────────────────── */}
			{tabsVisible && (
				<TabControl
					menu={modeMenu}
					iconsOnly
					activeId={mode}
					onSelect={(id) => {
						// Membership in the menu is the validity check. Selecting
						// an MF tool tab brings an already-open window forward
						// (never creates one); hosts without the distinction fall
						// back to open-or-focus.
						if (!modeMenu.entries.some((e) => e.id === id)) return;
						onSidebarModeChange?.(id as SidebarMode);
						if (id.startsWith('tool:')) (toolTabs?.onFocusTool ?? toolTabs?.onOpenTool)?.(id.slice('tool:'.length));
					}}
					onReorder={onMoveTab ? (dragId, targetId, position) => onMoveTab(dragId, targetId, position === 'after') : undefined}
				/>
			)}

			{/* ── Tool bodies — built on first selection (or on a frame's
			    controller summon), then keep-mounted so per-tool state
			    survives switches (Explorer scroll, list positions, MF UIs) */}
			<div style={S.panelStack}>
				<TabPanel
					activeId={mode}
					panels={{
						...Object.fromEntries(items.map((item) => [item.id, { content: item.render() }])),
						...(toolTabs
							? {
								toolStore: { content: <ToolStorePanel installedIds={new Set(tools.map((t) => t.id))} onShowTool={toolTabs.onShowTool} {...(toolTabs.onRefreshTools ? { onRefresh: toolTabs.onRefreshTools } : {})} {...(toolTabs.builtins ? { builtins: toolTabs.builtins } : {})} {...(toolTabs.onToggleBuiltin ? { onToggleBuiltin: toolTabs.onToggleBuiltin } : {})} /> },
								...Object.fromEntries(tools.filter((t) => mountedToolIds.has(t.id) || mode === `tool:${t.id}`).map((t) => [
									`tool:${t.id}`,
									{
										// A dev tool the server does not serve the org keeps its tab and says so; its own sidebar never loads.
										// These tabs are the module list's catalog modules, installed from the Modules list, which lists
										// only dev tools, so a catalog id (not `builtin.`) is the test; the tab's categories, when its host
										// sent them, carry the freeOnEveryPlan tag. Only RocketRide's own tools need its plan, and never in
										// its own org (moduleAccess).
										content: isModuleUsableOnPlan({ id: t.id, devTool: isStoreToolPin(t.id), categories: t.categories }, account)
											? (toolTabs.renderToolPanel?.(t.id) ?? <ToolPanel tool={t} onOpen={toolTabs.onOpenTool} onRemove={toolTabs.onRemoveTool} />)
											: (
												<EmptyState
													title={`${t.name} needs a plan`}
													description={isOrgAdmin
														? 'The developer tools are included with every RocketRide plan.'
														: 'The developer tools are included with every RocketRide plan. Ask an admin of your organization to choose a plan.'}
													{...(isOrgAdmin
														? {
															action: (
																<Button variant="primary" onClick={onChoosePlan ?? (() => ConnectionManager.getInstance().emit('shell:subscribe', { app: { id: PLATFORM_APP_ID, name: PLATFORM_APP_NAME } }))}>
																	Choose a plan
																</Button>
															),
														}
														: {})}
												/>
											),
									},
								])),
							}
							: {}),
					}}
				/>
			</div>

			{/* ── Footer slot ───────────────────────────────────────────── */}
			{footerSlot}
		</div>
	);
};

export default SidebarChrome;
