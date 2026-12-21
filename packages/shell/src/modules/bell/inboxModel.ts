// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// INBOX MODEL - the bell's words, sections, dot count and clicks
// =============================================================================
//
// Pure (type imports only), so node:test drives it directly. The server
// builds the lines when read and stores nothing; what the person has seen is
// one time per workspace in the shell prefs, kept by readSeen / writeSeen
// below and nowhere else.

import type { InboxLine } from 'rocketride';
import type { ShellPrefsMap, TypedPrefsStore } from '../../components/workspace/prefsStore';

// =============================================================================
// THE DOT
// =============================================================================

/**
 * Whether a line stands until its cause is gone (the workspace is out of
 * tokens, or a request is still open): it lights the dot even after it
 * was seen.
 *
 * @param l - The line.
 * @returns True for a standing line.
 */
export function isStanding(l: InboxLine): boolean {
	return (l.kind === 'tokens' && l.state === 'out') || (l.kind === 'asked' && l.status === 'open');
}

/**
 * Whether a line never lights the dot (running low on tokens: the plan box
 * already says so).
 *
 * @param l - The line.
 * @returns True for a quiet line.
 */
export function isQuiet(l: InboxLine): boolean {
	return l.kind === 'tokens' && l.state === 'low';
}

/**
 * How many lines light the dot: every standing line, plus every line newer
 * than the seen time that is not quiet.
 *
 * @param lines - The lines, or null before the first read.
 * @param seenAt - When the bell was last opened (epoch seconds), or null.
 * @returns The count; 0 hides the dot.
 */
export function newCount(lines: InboxLine[] | null, seenAt: number | null): number {
	if (!lines) return 0;
	const seen = seenAt ?? 0;
	return lines.filter((l) => isStanding(l) || (!isQuiet(l) && l.at > seen)).length;
}

/**
 * The seen time after the bell is opened: the newest line's own time, from
 * the server's clock and not the browser's, so a skewed clock can neither
 * hide a line nor light it again. The tokens line is left out (its time is
 * the time of the read), and the seen time never goes backwards.
 *
 * @param lines - The lines on screen, or null.
 * @param seenAt - The seen time before opening, or null.
 * @returns The new seen time (epoch seconds).
 */
export function seenAfterOpening(lines: InboxLine[] | null, seenAt: number | null): number {
	const times = (lines ?? []).filter((l) => l.kind !== 'tokens').map((l) => l.at);
	return Math.max(seenAt ?? 0, ...times);
}

// =============================================================================
// THE SEEN TIME
// =============================================================================

/**
 * When the bell was last opened in one workspace.
 *
 * @param p - The shell prefs store.
 * @param orgId - The workspace.
 * @returns Epoch seconds, or null when never opened there.
 */
export function readSeen(p: TypedPrefsStore<ShellPrefsMap>, orgId: string): number | null {
	const at = p.get('bellSeenAt')?.[orgId];
	return typeof at === 'number' ? at : null;
}

/**
 * Records when the bell was opened in one workspace, keeping every other
 * workspace's time. Built from the store's current copy, so two writes in
 * one tick both land.
 *
 * @param p - The shell prefs store.
 * @param orgId - The workspace.
 * @param at - Epoch seconds.
 */
export function writeSeen(p: TypedPrefsStore<ShellPrefsMap>, orgId: string, at: number): void {
	p.set('bellSeenAt', { ...(p.get('bellSeenAt') ?? {}), [orgId]: at });
}

// =============================================================================
// THE WORDS
// =============================================================================

/**
 * The bell button's accessible name.
 *
 * @param n - How many lines light the dot.
 * @returns "Notifications", or "Notifications, 2 new".
 */
export function bellLabel(n: number): string {
	return n > 0 ? `Notifications, ${n} new` : 'Notifications';
}

/** Whether a line belongs in "Waiting on you": the tokens line and requests to answer. */
function isWaiting(l: InboxLine): boolean {
	return l.kind === 'tokens' || l.kind === 'asked';
}

/**
 * The lines split into the panel's two sections.
 *
 * @param lines - The lines.
 * @returns `waiting` (the tokens line and requests to answer) and `earlier` (the rest), each newest first.
 */
export function sections(lines: InboxLine[]): { waiting: InboxLine[]; earlier: InboxLine[] } {
	const newest = [...lines].sort((a, b) => b.at - a.at);
	return {
		waiting: newest.filter(isWaiting),
		earlier: newest.filter((l) => !isWaiting(l)),
	};
}

/**
 * A line's sentence, and the sentence under it when it has one.
 *
 * @param l - The line.
 * @returns The text and the optional sub-line.
 */
export function lineText(l: InboxLine): { text: string; sub?: string } {
	switch (l.kind) {
		case 'tokens': {
			const sub = l.paid ? 'Buy tokens in Settings, Billing.' : 'Buy tokens or choose a plan in Settings, Billing.';
			return { text: l.state === 'out' ? `${l.workspace} is out of tokens` : `${l.workspace} is running low on tokens`, sub };
		}
		case 'team_added':
			return { text: `${l.team.name} added ${l.app.name}` };
		case 'asked':
			return { text: `${l.who} asked for ${l.app.name}` };
		case 'request':
			return { text: l.status === 'granted' ? `You have ${l.app.name} now` : `Your request for ${l.app.name} was declined` };
		default:
			return { text: `You were added to ${l.team.name}` };
	}
}

/**
 * The small label naming where a line comes from.
 *
 * @param l - The line.
 * @returns The label.
 */
export function kindLabel(l: InboxLine): string {
	switch (l.kind) {
		case 'tokens':
			return 'Billing';
		case 'team_added':
			return l.team.whole ? 'From your workspace' : 'From your team';
		case 'asked':
			return 'Request';
		case 'request':
			return 'Your request';
		default:
			return 'Your teams';
	}
}

/** Month names for {@link dayOf}. */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * A day as "20 Dec" (not toLocaleDateString: newer ICU writes "Sept").
 * Twin of `dayOf` in modules/requests/requestRule.ts.
 *
 * @param iso - An ISO timestamp.
 * @returns The day and month.
 */
export function dayOf(iso: string): string {
	const d = new Date(iso);
	return `${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

/**
 * The line under a row's sentence: where it comes from and, except for the
 * tokens line (which stands now), the day.
 *
 * @param l - The line.
 * @returns E.g. "From your team · 20 Dec", or "Billing".
 */
export function metaLine(l: InboxLine): string {
	if (l.kind === 'tokens') return kindLabel(l);
	return `${kindLabel(l)} · ${dayOf(new Date(l.at * 1000).toISOString())}`;
}

// =============================================================================
// THE CLICK
// =============================================================================

/** What a row click does: open Settings on Billing or on Requests, or just close the panel. */
export type BellClick = 'billing' | 'requests' | 'close';

/**
 * What clicking a line does. A request to answer opens Settings > Requests;
 * the bell itself has no Approve or Decline.
 *
 * @param l - The line.
 * @returns The action.
 */
export function clickAction(l: InboxLine): BellClick {
	if (l.kind === 'tokens') return 'billing';
	if (l.kind === 'asked') return 'requests';
	return 'close';
}
