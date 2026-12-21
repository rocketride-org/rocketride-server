// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * WorkspaceSettings: the Workspace group's Workspaces, Teams and People.
 *
 * A built-in section source, registered once per realm by settingsBuiltins,
 * so every Settings host lists them with no code of its own: the cloud's
 * overlay and VS Code's Settings tab. Shown on a cloud account (capability
 * 'saas'); each renders the account provider with the pane named through
 * AccountPaneContext. The provider loads on first open, so loading the
 * built-ins stays light.
 */

import React, { Suspense } from 'react';
import { registerSettingsSections } from '../../components/workspace/settingsSections';
import type { SettingsSectionSource } from '../../components/workspace/settingsSections';
import { ConnectionManager } from '../../connection/connection';
import type { ISettingsRichContext, SettingsRichSection } from '../../providers/SettingsProvider';
import { isInVSCode } from '../../themes/vscode';
import { onIdentityEvents, onSignOutEvent } from '../agent-connections/AgentConnectionsSettings';
import { AccountPaneContext, type AccountPane } from './accountPane';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The group, after Account. */
const WORKSPACE_GROUP = { id: 'workspace', label: 'Workspace' };

/** The group's place in the nav: after Account (10), before Agent Connections (25). */
const WORKSPACE_ORDER = 15;

/** The Workspaces section: links and a workspace switch land on it. */
export const WORKSPACES_SECTION_ID = 'workspace:workspaces';

/** The account provider, loaded when a pane first opens. */
const AccountProvider = React.lazy(() => import('../../providers/AccountProvider'));

// =============================================================================
// SECTIONS
// =============================================================================

/**
 * The guard a workspace switch passes first: an unsaved settings draft is
 * discarded before the switch, so it never saves into the other workspace,
 * after asking where the host can ask. An editor webview cannot, so it
 * discards without asking.
 *
 * @param ctx - The page's context.
 * @returns True to go on with the switch.
 */
export function switchGuardOf(ctx?: ISettingsRichContext): () => boolean {
	return () => {
		if (!ctx?.isDirty()) return true;
		if (isInVSCode() || typeof window.confirm !== 'function' || window.confirm('You have unsaved settings changes. Discard them and switch workspace?')) {
			ctx.discardDraft();
			return true;
		}
		return false;
	};
}

/**
 * One section of the group.
 *
 * @param pane - The pane it draws.
 * @param id - Its id (fixed: links reach it by id).
 * @param title - Its nav name.
 * @returns The section.
 */
function paneSection(pane: AccountPane, id: string, title: string): SettingsRichSection {
	return {
		id,
		title,
		group: WORKSPACE_GROUP,
		order: WORKSPACE_ORDER,
		render: (ctx) => (
			<AccountPaneContext.Provider value={pane}>
				<Suspense fallback={null}>
					<AccountProvider embeddedSection="profile" confirmWorkspaceSwitch={switchGuardOf(ctx)} {...(ctx ? { onNavigateSection: ctx.navigate } : {})} />
				</Suspense>
			</AccountPaneContext.Provider>
		),
	};
}

/** The three sections, built once. */
const SECTIONS: readonly SettingsRichSection[] = [paneSection('workspaces', WORKSPACES_SECTION_ID, 'Workspaces'), paneSection('teams', 'workspace:teams', 'Teams'), paneSection('people', 'workspace:people', 'People')];

/** No section. */
const NONE: readonly SettingsRichSection[] = [];

// =============================================================================
// SOURCE
// =============================================================================

/**
 * The Workspace group's source over where the account comes from.
 *
 * @param getIdentity - The realm's sign-in reply.
 * @param onChange - Subscribes to the events after which it may differ.
 * @returns The source.
 */
function workspaceSource(getIdentity: () => unknown, onChange: (listener: () => void) => () => void): SettingsSectionSource {
	return {
		id: 'workspace',
		getSections: () => (((getIdentity() as { capabilities?: readonly string[] } | null | undefined)?.capabilities ?? []).includes('saas') ? SECTIONS : NONE),
		subscribe: onChange,
	};
}

/**
 * Registers the Workspace group in this realm. Registering again replaces
 * the earlier registration.
 *
 * @returns Unregister function.
 */
export function registerWorkspaceSettings(): () => void {
	const cm = ConnectionManager.getInstance();
	return registerSettingsSections(
		workspaceSource(
			() => cm.getAccountInfo(),
			(listener) => {
				const offIdentity = onIdentityEvents(cm, listener);
				const offSignOut = onSignOutEvent(cm, listener);
				return () => {
					offIdentity();
					offSignOut();
				};
			},
		),
	);
}
