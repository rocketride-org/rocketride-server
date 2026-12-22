// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// INBOX MODEL - the bell's words, sections, dot count
// =============================================================================
//
// Pure, so node:test drives it directly. The server
// builds the lines when read and stores nothing; what the person has seen is
// one time per workspace in the shell prefs, kept by readSeen / writeSeen
// below and nowhere else.

import type { InboxApp, InboxLine as ServerLine, InboxTeam } from 'rocketride';
import type { ShellPrefsMap, TypedPrefsStore } from '../../components/workspace/prefsStore';
import { dayOf, firstNameOf } from '../requests/requestRule';

// =============================================================================
// THE LINES
// =============================================================================

/**
 * One line of the bell: the kinds the client names, plus the ones a newer
 * server sends. `payment_failed` stands while the workspace's last payment
 * is unpaid (admins); `team_version` is a team (or the workspace) moved to a
 * newer version of an app on the person's Desktop; `team_removed` is a team
 * (or the workspace) taking an app off it.
 */
export type InboxLine =
	| ServerLine
	| { key: string; kind: 'payment_failed'; at: number }
	| { key: string; kind: 'team_version'; at: number; app: InboxApp; team: InboxTeam; version: number }
	| { key: string; kind: 'team_removed'; at: number; app: InboxApp; team: InboxTeam };

/** Every kind the bell draws; a line of any other kind is skipped. */
const KINDS = new Set<string>(['tokens', 'team_added', 'team_joined', 'asked', 'request', 'payment_failed', 'team_version', 'team_removed']);

/**
 * The lines of an inbox reply the bell knows how to draw.
 *
 * @param lines - The reply's lines, as received.
 * @returns The lines with a known kind.
 */
export function knownLines(lines: unknown): InboxLine[] {
	if (!Array.isArray(lines)) return [];
	return lines.filter((l): l is InboxLine => typeof l === 'object' && l !== null && KINDS.has((l as { kind?: unknown }).kind as string));
}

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
function isStanding(l: InboxLine): boolean {
	return (l.kind === 'tokens' && l.state === 'out') || l.kind === 'asked';
}

/**
 * Whether a line never lights the dot (running low on tokens: the plan box
 * already says so).
 *
 * @param l - The line.
 * @returns True for a quiet line.
 */
function isQuiet(l: InboxLine): boolean {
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

/** Whether a line belongs in "Waiting on you": the tokens line, a failed payment and requests to answer. */
function isWaiting(l: InboxLine): boolean {
	return l.kind === 'tokens' || l.kind === 'asked' || l.kind === 'payment_failed';
}

/**
 * The lines split into the panel's two sections.
 *
 * @param lines - The lines.
 * @returns `waiting` (the tokens line, a failed payment and requests to answer) and `earlier` (the rest), each newest first.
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
		case 'payment_failed':
			return { text: "The last payment didn't go through", sub: 'Stripe will try the card again. Check it in Billing so subscriptions keep running.' };
		case 'team_added':
			return { text: `${l.team.name} added ${l.app.name}` };
		case 'team_version':
			return { text: `${l.team.name} now has version ${l.version} of ${l.app.name}` };
		case 'team_removed':
			return { text: `${l.team.name} removed ${l.app.name}` };
		case 'asked':
			return { text: `${l.givenName?.trim() || firstNameOf(l.who)} asked for ${l.app.name}` };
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
function kindLabel(l: InboxLine): string {
	switch (l.kind) {
		case 'tokens':
		case 'payment_failed':
			return 'Billing';
		case 'team_added':
		case 'team_version':
		case 'team_removed':
			return 'From your team';
		case 'asked':
			return 'Request';
		case 'request':
			return 'Your request';
		default:
			return 'Your teams';
	}
}

/** What the meta line reads about the person's own Desktop. */
export interface DesktopFacts {
	/** The name of the group an app sits in, or null. */
	groupOf(appId: string): string | null;
	/** Whether an app is waiting on the workspace's subscription. */
	locked(appId: string): boolean;
}

/**
 * Where the line leaves the app, for the meta line.
 *
 * @param l - The line.
 * @param desk - The person's Desktop.
 * @returns E.g. "It is on your Desktop", or null.
 */
function whereNow(l: InboxLine, desk: DesktopFacts): string | null {
	switch (l.kind) {
		case 'request':
			return l.status === 'granted' ? 'It is on your Desktop' : null;
		case 'team_added': {
			if (desk.locked(l.app.id)) return 'It opens once the workspace subscribes';
			const group = desk.groupOf(l.app.id);
			return group ? `It is in ${group}` : 'It is on your Desktop';
		}
		case 'team_version':
			return 'It is on your Desktop';
		case 'team_removed':
			return 'It is gone from your Desktop';
		case 'team_joined':
			return 'Its apps are on your Desktop';
		default:
			return null;
	}
}

/**
 * The line under a row's sentence: where it comes from and where the app
 * is now. The time has its own column; a compact panel (a phone) has no
 * room for it, so there it ends the meta line.
 *
 * @param l - The line.
 * @param desk - The person's Desktop.
 * @param time - The line's time to end with, for a compact panel.
 * @returns E.g. "From your team · It is on your Desktop".
 */
export function metaLine(l: InboxLine, desk: DesktopFacts, time?: string): string {
	const parts = [kindLabel(l)];
	const where = whereNow(l, desk);
	if (where) parts.push(where);
	if (time) parts.push(time);
	return parts.join(' · ');
}

/** An hour, in seconds. */
const HOUR = 3600;

/**
 * A line's time as the panel shows it: "Just now" under an hour, "Today",
 * "Yesterday", else the day ("13 Dec"), in the viewer's zone.
 *
 * @param at - The line's time (epoch seconds).
 * @param now - Now (epoch ms); defaults to the clock.
 * @returns The words.
 */
export function relTime(at: number, now: number = Date.now()): string {
	const t = at * 1000;
	if (now - t < HOUR * 1000) return 'Just now';
	const today = new Date(now);
	const midnight = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
	if (t >= midnight) return 'Today';
	// The previous calendar midnight: a local day is 23 or 25 hours across a clock change
	if (t >= new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1).getTime()) return 'Yesterday';
	return dayOf(new Date(t).toISOString());
}
