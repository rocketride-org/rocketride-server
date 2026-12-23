// =============================================================================
// FIRST BUILD — what Builder shows over an app that is still the starter page
// =============================================================================

import type { WatchStatus } from 'shared/tools/appdev';
import type { ChatMessage } from 'shell';

/** The starter page's own line (rocketride app-scaffold, App.tsx): an app that still has it has not been written yet. */
export const STARTER_MARK = 'Edit src/App.tsx and save';

/**
 * - working: the agent is on it, or its first version is starting
 * - needs-you: a card waits in the chat
 * - held: written, and waiting for the person to run it
 * - failed: written, and it does not build
 * - stopped: the agent ended its turn with the starter page still there
 * - empty: nobody asked for anything yet
 * - unread: its conversation is still loading, so nothing is said about it
 * - unloaded: its conversation could not be loaded
 */
export type FirstBuildView = 'working' | 'needs-you' | 'held' | 'failed' | 'stopped' | 'empty' | 'unread' | 'unloaded';

/** What to show over the app; null shows the app. A half-written version that builds stays covered until the turn ends. */
export function firstBuildView(o: { starter: boolean; running: boolean; asking: boolean; talked: boolean; unread?: boolean; unloaded?: boolean; unbuilt?: boolean; ran?: boolean; watch: WatchStatus['state'] }): FirstBuildView | null {
	if (o.asking) return 'needs-you';
	if (o.running) return 'working';
	if (o.starter && o.unread) return o.unloaded ? 'unloaded' : 'unread';
	if (o.starter) return o.talked ? 'stopped' : 'empty';
	// what runs is still the starter page: the agent's version waits for the person
	if (o.unbuilt && o.watch === 'ok') return 'held';
	// the person ran it: its page is loading, and the build comes next
	if (o.ran && o.watch === 'idle') return 'working';
	// idle: nothing is building, so there is nothing to wait for
	if (o.watch === 'ok' || o.watch === 'idle') return null;
	return o.watch === 'held' ? 'held' : o.watch === 'error' ? 'failed' : 'working';
}

export interface BuildStep {
	/** The chat row's id. */
	id: number;
	text: string;
}

/** The last turn's steps, oldest first: file names without their folders. After the turn, the app's own start is. */
export function buildSteps(messages: readonly ChatMessage[], running: boolean): BuildStep[] {
	const opening = messages.map((m) => m.sender === 'user' && !m.queued).lastIndexOf(true);
	const steps = messages.slice(opening + 1).filter((m) => m.sseType === 'step');
	const rows = steps.map((m) => ({ id: m.id, text: m.text.replace(/\S*\/(?=\S)/g, '') }));
	return running ? rows : [...rows, { id: -1, text: 'Starting the app' }];
}
