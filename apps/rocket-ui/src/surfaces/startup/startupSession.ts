// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Opening Agent sessions as tabs: at startup, and from an empty pane's
 * "New session" button.
 *
 * The startup session rule: "no session exists" opens a fresh Agent
 * conversation, whose empty view is the start screen in Builder mode
 * (BuilderStart) and the agent's welcome in Coder mode.
 *
 * - Coder, as before: only when NO tab was restored.
 * - Builder: also when tabs were restored but none of them is an Agent
 *   conversation (`tool:agent/…`). That tab opens beside them, and the
 *   restored active tab keeps the focus.
 *
 * Every restored tab comes back exactly as left in both modes.
 */

import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';

// =============================================================================
// TYPES
// =============================================================================

/** The part of the shell's Documents the rule reads and writes. */
export interface StartupDocs {
	getState(): {
		editors: Record<string, { documentUri?: string } | undefined>;
		groups: Record<string, { editorIds: string[]; activeEditorIndex: number } | undefined>;
		activeGroupId: string;
	};
	openStaticDocument(uri: string, label: string, content?: unknown, groupId?: string): void;
	setActiveEditor(groupId: string, index: number): void;
}

/** The part of the app's prefs store the rule reads: the stored mode. */
export interface StartupPrefs {
	readonly ready: Promise<void>;
	get(key: string): unknown;
}

/** A newly minted Agent session. */
export interface StartupSession {
	sessionId: string;
	title: string;
}

// =============================================================================
// THE RULE
// =============================================================================

/**
 * Opens the startup Agent session when the rule calls for one.
 *
 * The mode lives in the app's prefs, so this waits for them, with no time
 * cap: the workspace view waits for the same store before it draws, so a
 * slow load still gets the Builder rule. A failed load leaves the mode
 * unknown, and an absent key reads as Builder, so the Builder rule applies
 * only to a mode that really loaded: a Coder person never gets a stray tab.
 *
 * @param docs - The workspace's Documents, after the restore pass.
 * @param prefs - The active app's prefs store.
 * @param newSession - Mints a new Agent session.
 * @param isCancelled - True once the bootstrap that called this was torn down.
 * @returns False when the bootstrap was cancelled while waiting (nothing opened).
 */
export async function openStartupSession(docs: StartupDocs, prefs: StartupPrefs, newSession: () => StartupSession, isCancelled: () => boolean): Promise<boolean> {
	const prefsLoaded = await prefs.ready.then(
		() => true,
		() => false
	);
	if (isCancelled()) return false;

	// step: read the tabs after the wait, so the check sees what is open now
	const state = docs.getState();
	const editors = Object.values(state.editors);
	const builderMode = prefsLoaded && rocketModeOf(prefs.get(ROCKET_MODE_KEY)) === 'builder';
	const hasSession = editors.some((editor) => editor?.documentUri?.startsWith('tool:agent/'));
	if (editors.length > 0 && (!builderMode || hasSession)) return true;

	const group = state.groups[state.activeGroupId];
	const keepActive = group?.editorIds[group.activeEditorIndex];
	const session = newSession();
	docs.openStaticDocument(`tool:agent/${session.sessionId}`, session.title);

	// step: a tab opened beside restored ones does not take the focus from the one the person left
	const after = docs.getState().groups[state.activeGroupId];
	const index = keepActive && after ? after.editorIds.indexOf(keepActive) : -1;
	if (index >= 0) docs.setActiveEditor(state.activeGroupId, index);
	return true;
}

/**
 * Opens a fresh Agent session in one empty group: an empty pane's "New
 * session" button. The group is passed rather than taken from the active one,
 * because the pane's own click makes its group active only after the button's
 * click has run. A group that is no longer empty (a double click: the first
 * click already filled it) gets nothing.
 *
 * @param docs - The workspace's Documents.
 * @param groupId - The empty pane's group.
 * @param newSession - Mints a new Agent session.
 * @returns True when a session was opened.
 */
export function openSessionInGroup(docs: StartupDocs, groupId: string, newSession: () => StartupSession): boolean {
	if (docs.getState().groups[groupId]?.editorIds.length !== 0) return false;
	const session = newSession();
	docs.openStaticDocument(`tool:agent/${session.sessionId}`, session.title, undefined, groupId);
	return true;
}
