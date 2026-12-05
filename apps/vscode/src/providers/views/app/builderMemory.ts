// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What an App Builder webview keeps for its builder across the developer-id
 * gate's unmount.
 *
 * The builder unmounts whenever the gate stands in front of it (a
 * reconnect's loading moment, an organization with no id): its dialogs and
 * popups must go, but some of what it holds cannot be had again:
 * - the preview's session credentials: the host hands each one on the app's
 *   retained `:session` topic and the builder retracts the topic once it has
 *   taken it, so the host never sends it again;
 * - the Console and Errors backlogs: those feeds are signals, never
 *   replayed, so rows emitted before the unmount would be gone.
 * This memory sits above the unmount, one entry per app: the builder seeds
 * from it on mount and writes to it as it goes.
 *
 * Each entry is kept with the identity (user and organization) it was made
 * under, and the identity rule is:
 * - the same identity: the entry;
 * - a DIFFERENT known identity (another sign-in, another organization): a
 *   fresh entry, the old one dropped;
 * - the account not known at the moment (''): the entry as it is, neither
 *   dropped nor re-owned (a disconnect is not a change of user);
 * - an entry made while the account was not known: adopted by the first
 *   known identity that asks (the account arriving is not a change of user).
 *
 * Pure of React, the shell and the DOM: src/test proves it
 * (builderMemory.test.ts).
 */

// =============================================================================
// TYPES
// =============================================================================

/** One app's entries, kept per identity (see the rule above). */
export interface IBuilderMemory<T> {
	/** The app's value under this identity, created empty when there is none (or it was dropped). */
	of(appId: string, identity: string): T;
	/** Replaces the app's value under this identity (the same rule decides whose it is). */
	set(appId: string, identity: string, value: T): void;
}

/** The two credentials a preview carries: the window's (inherited) and the preview's own sign-in. */
export interface ITakenSession {
	/** The window's credential (the host's handoff when the panel opens), or ''. */
	authToken: string;
	/** The preview's own session (host.preview.login), or ''. */
	previewToken: string;
}

/** The preview credentials an App Builder webview has taken. */
export interface ITakenSessions {
	/** The credentials taken for an app (both '' when none, or taken under another identity). */
	of(appId: string, identity: string): ITakenSession;
	/** Records a credential just taken for an app. */
	take(appId: string, identity: string, source: 'window' | 'preview', token: string): void;
	/** Drops the preview's own session for an app (the preview signed out); the window's stays. */
	dropPreview(appId: string, identity: string): void;
}

// =============================================================================
// IDENTITY
// =============================================================================

/**
 * The identity an entry is kept under: the user and the organization.
 *
 * @param account - The realm's account (the client's, else the manager's), or nothing.
 * @returns The key; '' when the account is not known.
 */
export function sessionIdentityOf(account: { userId?: string; organization?: { id?: string } | null } | null | undefined): string {
	if (!account?.userId) return '';
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

// =============================================================================
// THE MEMORY
// =============================================================================

/**
 * A new, empty memory (one per kind per webview: AppWebview keeps them at module scope).
 *
 * @param empty - Makes a fresh, empty value.
 * @returns The memory.
 */
export function createBuilderMemory<T>(empty: () => T): IBuilderMemory<T> {
	const byApp = new Map<string, { identity: string; value: T }>();

	/** The app's entry under the identity rule (created, adopted or replaced as it says). */
	const entryOf = (appId: string, identity: string): { identity: string; value: T } => {
		const entry = byApp.get(appId);
		// None yet, or a different KNOWN identity: a fresh entry (the old one dropped)
		if (!entry || (identity && entry.identity && entry.identity !== identity)) {
			const fresh = { identity, value: empty() };
			byApp.set(appId, fresh);
			return fresh;
		}
		// Made while the account was not known: the first known identity adopts it
		if (identity && !entry.identity) entry.identity = identity;
		return entry;
	};

	return {
		of: (appId, identity) => entryOf(appId, identity).value,
		set: (appId, identity, value) => {
			entryOf(appId, identity).value = value;
		},
	};
}

/**
 * The preview credentials an App Builder webview has taken.
 *
 * @returns The credentials' memory.
 */
export function createTakenSessions(): ITakenSessions {
	const memory = createBuilderMemory<ITakenSession>(() => ({ authToken: '', previewToken: '' }));
	return {
		of: (appId, identity) => ({ ...memory.of(appId, identity) }),
		take: (appId, identity, source, token) => {
			if (!token) return;
			const current = memory.of(appId, identity);
			memory.set(appId, identity, source === 'preview' ? { ...current, previewToken: token } : { ...current, authToken: token });
		},
		dropPreview: (appId, identity) => {
			memory.set(appId, identity, { ...memory.of(appId, identity), previewToken: '' });
		},
	};
}
