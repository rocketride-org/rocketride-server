// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * EnvironmentView — an inert member of the frozen shell API.
 *
 * Stored environment variables have been removed: nothing reads them. The
 * component and its types stay exported with their frozen shapes so apps
 * typed against the shell contract still compile; the component renders
 * nothing and calls nothing.
 */

import type React from 'react';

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

/** Props of EnvironmentView: the frozen shape, every member ignored. */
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
// COMPONENT
// =============================================================================

/**
 * EnvironmentView renders nothing and makes no call: stored environment
 * variables have been removed and nothing reads them. It keeps its name and
 * props for apps typed against the shell contract, and ignores every prop.
 * A node takes a secret from its connection (Settings > Agent Connections).
 */
const EnvironmentView: React.FC<EnvironmentViewProps> = () => null;

export default EnvironmentView;
