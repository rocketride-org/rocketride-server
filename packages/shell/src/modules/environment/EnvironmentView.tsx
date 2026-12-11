// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * EnvironmentView — host-agnostic environment variable management page.
 *
 * Pure component that receives all data as props and delegates server
 * mutations to async callback props. The host application is responsible
 * for fetching/saving env data via whatever transport it uses (direct
 * client calls in shell, postMessage bridge in VS Code).
 *
 * Rendering modes:
 *   - Single slot: no tab strip, renders scope cards directly
 *   - Multiple slots: TabControl strip with a tab per slot
 *     (e.g. Development / Deployment)
 *   - Per slot: OSS server → single "Server" card; SaaS → Org/Team/User cards
 *   - Disconnected slot → empty-state message
 */

import React, { useCallback, useState } from 'react';
import type { CSSProperties } from 'react';
import { TabPanel } from '../../components/tab-panel/TabPanel';
import { TabControl } from '../../components/tab-control/TabControl';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import type { ITabPanelPanel } from '../../components/tab-panel/TabPanel';
import type { ViewMenu } from '../../types/viewMenu';
import { commonStyles } from '../../themes/styles';
import { EnvScopeCard } from '../account/components/EnvironmentPanel';

// =============================================================================
// TYPES
// =============================================================================

/** Possible environment scope levels. */
export type EnvironmentScope = 'org' | 'team' | 'user';

/** Connection state and permissions for a single connection slot. */
export interface EnvironmentSlotConfig {
	/** Slot identifier (e.g. 'development', 'deployment', 'default'). */
	id: string;
	/** Display label for the tab (e.g. "Development", "Deployment"). */
	label: string;
	/** Whether this slot's server is connected. */
	isConnected: boolean;
	/** Whether the server is SaaS (true) or OSS (false). */
	isSaas: boolean;
	/** Whether the current user is an org admin on this slot. */
	isOrgAdmin: boolean;
	/** Whether the current user is a team admin on this slot. */
	isTeamAdmin: boolean;
	/** Organization ID (SaaS only). */
	orgId?: string;
	/** Team ID (SaaS only). */
	teamId?: string;
}

/** Props for the host-agnostic EnvironmentView component. */
export interface EnvironmentViewProps {
	/** Connection slots to display. Single slot = no tabs, multiple = tab panel. */
	slots: EnvironmentSlotConfig[];

	/**
	 * Loaded env dicts keyed by `slotId:scope:scopeId`.
	 * A key with `undefined` means loading; missing key means not yet requested.
	 */
	envs: Record<string, Record<string, string> | undefined>;

	/** Requests the host to load env data for a scope. */
	onLoadEnv: (slotId: string, scope: EnvironmentScope, scopeId?: string) => void;

	/** Saves env data for a scope. */
	onSaveEnv: (slotId: string, scope: EnvironmentScope, env: Record<string, string | null>, scopeId?: string) => Promise<void>;

	/** Keys that must have non-empty values before save is allowed (user scope only). */
	requiredKeys?: string[];

	/** Page-level error message. */
	error?: string | null;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * What the page's variables are for: they are stored, but no pipeline reads
 * them. A pipeline takes no `${...}` placeholder; a secret is a node's
 * connection and any other value is written in the node's setting.
 */
const PAGE_SUBTITLE = 'Key–value variables stored on the server. No pipeline reads them: a pipeline takes no ${...} placeholder. A node takes a secret from its connection (Settings › Agent Connections), and any other value is written in the node\'s setting.';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Outer container — fills the available space with a column layout. */
	container: {
		...commonStyles.columnFill,
	} as CSSProperties,

	/** Content area when below the TabControl strip (multi-slot mode). */
	content: {
		...commonStyles.tabContent,
	} as CSSProperties,

	/** Content area in single-slot mode (no tab strip). */
	contentSingle: {
		...commonStyles.tabContent,
		paddingTop: 30,
	} as CSSProperties,

	/**
	 * Fills the space below the top TabControl strip; TabPanel's
	 * 100%-height wrapper resolves against this definite flex box.
	 */
	pageBody: {
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minWidth: 0,
		minHeight: 0,
	} as CSSProperties,

	/** Empty-state message shown when a slot is not connected. */
	emptyState: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: '60px 24px',
		color: 'var(--rr-text-disabled)',
		fontSize: 13,
		textAlign: 'center',
	} as CSSProperties,

	/** Page-level error banner. */
	errorBanner: {
		padding: '8px 16px',
		margin: '0 24px 12px',
		background: 'var(--rr-color-error-bg, rgba(244, 67, 54, 0.1))',
		color: 'var(--rr-color-error)',
		borderRadius: 4,
		fontSize: 12,
	} as CSSProperties,
};

// =============================================================================
// SLOT PANEL — renders env cards for a single connection slot
// =============================================================================

/**
 * Renders the env scope cards for a single connection slot.
 *
 * - Disconnected slot → empty-state message
 * - OSS server → single "Server" card (user scope on the server)
 * - SaaS server → up to three cards (Organization, Team, User)
 *   gated by the user's permissions
 */
const SlotPanel: React.FC<{
	/** Slot configuration. */
	slot: EnvironmentSlotConfig;
	/** Whether this is the only slot (no tab panel). */
	single: boolean;
	/** Loaded env dicts keyed by `slotId:scope:scopeId`. */
	envs: Record<string, Record<string, string> | undefined>;
	/** Requests env data load. */
	onLoadEnv: (slotId: string, scope: EnvironmentScope, scopeId?: string) => void;
	/** Saves env data. */
	onSaveEnv: (slotId: string, scope: EnvironmentScope, env: Record<string, string | null>, scopeId?: string) => Promise<void>;
	/** Required keys for user scope. */
	requiredKeys?: string[];
}> = ({ slot, single, envs, onLoadEnv, onSaveEnv, requiredKeys }) => {
	/** Builds a cache key for an env dict entry. */
	const envKey = useCallback((scope: string, scopeId?: string) => `${slot.id}:${scope}:${scopeId ?? ''}`, [slot.id]);

	const contentStyle = single ? styles.contentSingle : styles.content;

	// ── Not connected — empty state ─────────────────────────────────────
	if (!slot.isConnected) {
		return (
			<div style={styles.emptyState}>
				{slot.label} server is not connected.
				<br />
				Connect in Settings to manage environment variables.
			</div>
		);
	}

	// ── OSS server — single flat card ───────────────────────────────────
	if (!slot.isSaas) {
		return (
			<div style={contentStyle}>
				<EnvScopeCard
					label="Server"
					env={envs[envKey('user')]}
					onRequestLoad={() => onLoadEnv(slot.id, 'user')}
					onSave={async (env) => {
						await onSaveEnv(slot.id, 'user', env);
					}}
					requiredKeys={requiredKeys}
				/>
			</div>
		);
	}

	// ── SaaS server — scoped cards gated by permissions ─────────────────
	return (
		<div style={contentStyle}>
			{/* Workspace scope — only visible to workspace admins */}
			{slot.isOrgAdmin && slot.orgId && (
				<EnvScopeCard
					label="Workspace"
					env={envs[envKey('org', slot.orgId)]}
					onRequestLoad={() => onLoadEnv(slot.id, 'org', slot.orgId)}
					onSave={async (env) => {
						await onSaveEnv(slot.id, 'org', env, slot.orgId);
					}}
				/>
			)}

			{/* Team scope — only visible to team admins */}
			{slot.isTeamAdmin && slot.teamId && (
				<EnvScopeCard
					label="Team"
					env={envs[envKey('team', slot.teamId)]}
					onRequestLoad={() => onLoadEnv(slot.id, 'team', slot.teamId)}
					onSave={async (env) => {
						await onSaveEnv(slot.id, 'team', env, slot.teamId);
					}}
				/>
			)}

			{/* User scope — always visible when connected to SaaS */}
			<EnvScopeCard
				label="User"
				env={envs[envKey('user')]}
				onRequestLoad={() => onLoadEnv(slot.id, 'user')}
				onSave={async (env) => {
					await onSaveEnv(slot.id, 'user', env);
				}}
				requiredKeys={requiredKeys}
			/>
		</div>
	);
};

// =============================================================================
// MAIN COMPONENT
// =============================================================================

/**
 * EnvironmentView — host-agnostic environment variable management page.
 *
 * Renders env scope cards for one or more connection slots. When there
 * is a single slot, cards render directly. When there are multiple
 * slots, a TabControl strip switches between them.
 *
 * @param props - Environment view configuration and callbacks.
 */
const EnvironmentView: React.FC<EnvironmentViewProps> = ({ slots, envs, onLoadEnv, onSaveEnv, requiredKeys, error }) => {
	// ── Tab state (only used when multiple slots) ───────────────────────
	const [activeTab, setActiveTab] = useState(slots[0]?.id ?? '');

	const isSingle = slots.length <= 1;

	// ── ViewMenu (multi-slot only; single/empty slot has no sub-views) ──
	// Only the multi-slot layout renders a TabControl strip; single-slot
	// renders cards directly with no strip.
	const viewMenu: ViewMenu | null = isSingle ? null : { entries: slots.map((s) => ({ id: s.id, label: s.label })) };

	const panels: Record<string, ITabPanelPanel> = {};
	for (const slot of slots) {
		panels[slot.id] = {
			content: <SlotPanel slot={slot} single={isSingle} envs={envs} onLoadEnv={onLoadEnv} onSaveEnv={onSaveEnv} requiredKeys={requiredKeys} />,
		};
	}

	// ── Empty guard — nothing to render if no slots provided ──────────
	if (slots.length === 0) {
		return (
			<div style={styles.container}>
				<ContentHeader title="Environment Variables" subtitle={PAGE_SUBTITLE} />
				{error && <div style={styles.errorBanner}>{error}</div>}
				<div style={{ padding: '16px 24px', color: 'var(--rr-text-secondary)', fontFamily: 'var(--rr-font-family)' }}>No connection slots available.</div>
			</div>
		);
	}

	return (
		<div style={styles.container}>
			{/* Page strip — connection-slot tabs (multi-slot only). Rendered FIRST:
			    the TabControl contract puts the strip at the very top of the
			    view, above any ContentHeader. */}
			{viewMenu && <TabControl menu={viewMenu} activeId={activeTab} onSelect={setActiveTab} />}

			{/* Page heading — what this page is and how the scopes interact. */}
			<ContentHeader title="Environment Variables" subtitle={PAGE_SUBTITLE} />

			{/* Page-level error banner */}
			{error && <div style={styles.errorBanner}>{error}</div>}

			{isSingle ? (
				// ── Single slot — no tab strip ──────────────────────────────
				<SlotPanel slot={slots[0]} single envs={envs} onLoadEnv={onLoadEnv} onSaveEnv={onSaveEnv} requiredKeys={requiredKeys} />
			) : (
				// ── Multiple slots — bodies fill the space below the strip ──
				<div style={styles.pageBody}>
					<TabPanel panels={panels} activeId={activeTab} />
				</div>
			)}
		</div>
	);
};

export default EnvironmentView;
