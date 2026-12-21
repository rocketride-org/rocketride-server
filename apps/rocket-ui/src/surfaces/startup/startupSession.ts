// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Opening Agent sessions as tabs: at startup, and from an empty pane's "New session" button. At startup,
 * Coder opens a fresh conversation only when no tab was restored; Builder also when none of the restored
 * tabs is an Agent conversation (`tool:agent/…`), opened beside them without taking the focus.
 */

import type { Documents } from 'shell';
import { ROCKET_MODE_KEY, rocketModeOf } from '../mode/rocketMode';

type StartupDocs = Pick<Documents, 'getState' | 'openStaticDocument' | 'setActiveEditor'>;
type NewSession = () => { sessionId: string; title: string };

/** The part of the app's prefs store the rule reads: the stored mode. */
export type StartupPrefs = { readonly ready: Promise<void>; get(key: string): unknown };

/**
 * Opens the startup session when the rule calls for one; false when cancelled while waiting. It waits for the
 * prefs with no cap (the workspace view waits for them too); a failed load is not Builder, since an absent key
 * reads as Builder, so a Coder person never gets a stray tab.
 */
export async function openStartupSession(docs: StartupDocs, prefs: StartupPrefs, newSession: NewSession, isCancelled: () => boolean): Promise<boolean> {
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
 * An empty pane's "New session": the group is passed, as the pane activates only after the button's click; a
 * group no longer empty (a double click) gets nothing. True when a session was opened.
 */
export function openSessionInGroup(docs: StartupDocs, groupId: string, newSession: NewSession): boolean {
	if (docs.getState().groups[groupId]?.editorIds.length !== 0) return false;
	const session = newSession();
	docs.openStaticDocument(`tool:agent/${session.sessionId}`, session.title, undefined, groupId);
	return true;
}
