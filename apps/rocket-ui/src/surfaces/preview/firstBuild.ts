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

/** What the builder says while an app's build is on its way (the first-build cover's `working`, the preview's `building`). */
export function buildingTitle(name: string): string {
	return `Building ${name}`;
}

/** What the builder says when an app's build failed; the build's reason follows it. */
export const BUILD_FAILED = 'The app did not build.';

/**
 * - held: the files wait for an approval, with nothing of the app shown (the held panel)
 * - building: no build of the app is in the preview yet, and one is on its way
 * - failed: no build of the app is in the preview, and the build failed
 */
export type PreviewCover = 'held' | 'building' | 'failed';

/**
 * What covers a builder's preview; null shows the preview. Until a build of the app has loaded into the
 * preview document, the preview shell has nothing of the app to show (it would say the app is not found),
 * so the builder says what the build is doing instead. Once a build is shown, later builds and their
 * failures are told by the bar and the console, over the app that runs. A preview given no session
 * (`signsIn`: Inherit Auth off and no sign-in of its own) shows its own sign-in before it can load any
 * build, so nothing but the held panel covers it, and a failed build is told in the bar (in Coder, which has
 * no bar, in a banner above the preview: failureShownBy).
 */
export function previewCover(o: { signsIn: boolean; awaitingApproval: boolean; showsBuild: boolean; watch: WatchStatus['state'] }): PreviewCover | null {
	if (o.awaitingApproval) return 'held';
	if (o.showsBuild || o.signsIn) return null;
	return o.watch === 'error' ? 'failed' : 'building';
}

/**
 * Where Builder's stage tells a failed build, once: the preview's own cover when no build of the app is shown
 * there and the first-build cover is not over it (previewCover `failed`, the larger place, in context); the
 * bar's banner otherwise (a build that fails while the app runs, or under the first-build cover, whose
 * failed view gives no reason). Coder draws no bar (`bar` false): there a failed first build under the preview's
 * own sign-in, which no cover hides, is told in a banner above the preview (`banner`), and a failure under the
 * running app or the held panel is left to Coder's own toolbar and the console (null). Null when nothing failed.
 */
export function failureShownBy(o: { signsIn: boolean; awaitingApproval: boolean; showsBuild: boolean; watch: WatchStatus['state']; firstBuildCover: boolean; bar: boolean }): 'preview' | 'bar' | 'banner' | null {
	if (o.watch !== 'error') return null;
	if (!o.firstBuildCover && previewCover(o) === 'failed') return 'preview';
	if (o.bar) return 'bar';
	return o.signsIn && !o.showsBuild && !o.awaitingApproval ? 'banner' : null;
}

export interface BuildStep {
	/** The chat row's id. */
	id: number;
	text: string;
}

/**
 * The last turn's steps, oldest first: file names without their folders, and a step that repeats the one before it
 * once. While no step runs, `wait` (the chat's own line for it) is the last; after the turn, the app's own start is.
 */
export function buildSteps(messages: readonly ChatMessage[], running: boolean, wait: string | null = null): BuildStep[] {
	const opening = messages.map((m) => m.sender === 'user' && !m.queued).lastIndexOf(true);
	const steps = messages.slice(opening + 1).filter((m) => m.sseType === 'step');
	const rows = steps.map((m) => ({ id: m.id, text: m.text.replace(/\S*\/(?=\S)/g, '') }));
	const once = rows.filter((row, i) => row.text !== rows[i - 1]?.text);
	if (running) return wait === null ? once : [...once, { id: -2, text: wait }];
	return [...once, { id: -1, text: 'Starting the app' }];
}
