// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The App Builder's Console, Errors and Events backlogs, kept above the
 * developer-id gate's unmount.
 *
 * The builder unmounts whenever the gate stands in front of it (a
 * reconnect's loading moment, an organization with no id), and those feeds
 * are signals, never replayed: rows emitted before the unmount would be
 * gone. This memory sits above the unmount, one entry per app, and the
 * builder's next mount takes the same arrays back. No credential is kept
 * here, or anywhere in the webview: the host answers those
 * (host.preview.session).
 *
 * Each entry belongs to the identity the HOST reported (host.preview.session's
 * `identity`, user and organization), never one inferred from the mirror:
 * - a mount before the host has answered takes the app's entry as it is
 *   ({@link IFeedBacklogs.current}); an app with none gets one that belongs
 *   to no one yet;
 * - the first answer claims an entry that belongs to no one yet (its rows
 *   came from this mount, after any sign-out cleared the last ones);
 * - the same identity keeps the entry; a DIFFERENT known identity gets a
 *   fresh one (the old rows dropped); an answer with no identity ('': the
 *   host signed out or not connected) changes nothing (a dropped connection
 *   is not a change of user);
 * - a sign-out (shell:logout) drops every entry ({@link IFeedBacklogs.clear}).
 *
 * Pure of React, the shell and the DOM: src/test proves it (feedBacklogs.test.ts).
 */

// =============================================================================
// TYPES
// =============================================================================

/** One app's backlogs: the rows a late or remounted pane replays. */
export interface IFeedBacklog<E, C, R> {
	/** The Events pane's rows. */
	events: E[];
	/** The Console's rows. */
	console: C[];
	/** The Errors rows. */
	errors: R[];
}

/** The backlogs of every app in this webview (see the rule above). */
export interface IFeedBacklogs<E, C, R> {
	/** The app's backlog as it stands, for a mount before the host has said who is signed in. */
	current(appId: string): IFeedBacklog<E, C, R>;
	/** The app's backlog for the host-reported identity: the same arrays when they are that identity's, else fresh ones. */
	of(appId: string, identity: string): IFeedBacklog<E, C, R>;
	/** Drops every app's backlog (a sign-out). */
	clear(): void;
}

// =============================================================================
// THE MEMORY
// =============================================================================

/**
 * A new, empty backlog memory (AppWebview keeps one at module scope).
 *
 * @returns The memory.
 */
export function createFeedBacklogs<E, C, R>(): IFeedBacklogs<E, C, R> {
	// identity null: made by a mount before any answer; it belongs to no one yet
	const byApp = new Map<string, { identity: string | null; value: IFeedBacklog<E, C, R> }>();

	/** A fresh entry for the app (any old one dropped). */
	const fresh = (appId: string, identity: string | null): IFeedBacklog<E, C, R> => {
		const value: IFeedBacklog<E, C, R> = { events: [], console: [], errors: [] };
		byApp.set(appId, { identity, value });
		return value;
	};

	return {
		current: (appId) => byApp.get(appId)?.value ?? fresh(appId, null),
		of: (appId, identity) => {
			const entry = byApp.get(appId);
			if (!entry) return fresh(appId, identity);
			// The first answer claims an entry this mount made before it
			if (entry.identity === null) {
				entry.identity = identity;
				return entry.value;
			}
			// No identity: nothing changes; the same one: its entry; another: fresh
			if (!identity || entry.identity === identity) return entry.value;
			return fresh(appId, identity);
		},
		clear: () => byApp.clear(),
	};
}
