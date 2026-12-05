// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The preview session credentials an App Builder webview has taken, kept for
 * the webview's life.
 *
 * The extension host hands the preview its credentials on the app's retained
 * `:session` topic, and the builder retracts the topic once it has taken one:
 * the host never sends it again. The builder unmounts whenever the
 * developer-id gate stands in front of it (a reconnect's loading moment, an
 * organization with no id), so a credential held only in its component state
 * was lost, and the preview came back signed out when the gate opened. This
 * memory sits above that unmount: the builder seeds its state from it on
 * mount and writes every credential it takes, or drops, to it.
 *
 * Each credential is kept with the identity (user and organization) it was
 * taken under, and is handed back only under that same identity: a different
 * sign-in or organization starts with none, and the old ones are dropped.
 *
 * Pure of React, the shell and the DOM: src/test proves it
 * (takenSessions.test.ts).
 */

// =============================================================================
// TYPES
// =============================================================================

/** The two credentials a preview carries: the window's (inherited) and the preview's own sign-in. */
export interface ITakenSession {
	/** The window's credential (the host's handoff when the panel opens), or ''. */
	authToken: string;
	/** The preview's own session (host.preview.login), or ''. */
	previewToken: string;
}

/** The memory of one webview. */
export interface ITakenSessions {
	/** The credentials taken for an app under this identity (both '' when none, or taken under another). */
	of(appId: string, identity: string): ITakenSession;
	/** Records a credential just taken for an app under this identity. */
	take(appId: string, identity: string, source: 'window' | 'preview', token: string): void;
	/** Drops the preview's own session for an app (the preview signed out); the window's stays. */
	dropPreview(appId: string, identity: string): void;
}

// =============================================================================
// THE MEMORY
// =============================================================================

/** No credential: what a builder starts with when nothing was taken under its identity. */
const NONE: ITakenSession = { authToken: '', previewToken: '' };

/**
 * The identity a credential is kept under: the user and the organization.
 *
 * @param account - The realm's account (the client's, else the manager's), or nothing.
 * @returns The key; '' when the account is unknown.
 */
export function sessionIdentityOf(account: { userId?: string; organization?: { id?: string } | null } | null | undefined): string {
	if (!account?.userId) return '';
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

/**
 * A new, empty memory (one per webview: AppWebview keeps it at module scope).
 *
 * @returns The memory.
 */
export function createTakenSessions(): ITakenSessions {
	const byApp = new Map<string, { identity: string; session: ITakenSession }>();

	/** The entry for an app under this identity; one kept under another identity is dropped. */
	const entryOf = (appId: string, identity: string): ITakenSession | undefined => {
		const entry = byApp.get(appId);
		if (!entry) return undefined;
		if (entry.identity !== identity) {
			byApp.delete(appId);
			return undefined;
		}
		return entry.session;
	};

	return {
		of: (appId, identity) => ({ ...(entryOf(appId, identity) ?? NONE) }),
		take: (appId, identity, source, token) => {
			if (!token) return;
			const current = entryOf(appId, identity) ?? NONE;
			byApp.set(appId, { identity, session: source === 'preview' ? { ...current, previewToken: token } : { ...current, authToken: token } });
		},
		dropPreview: (appId, identity) => {
			const current = entryOf(appId, identity);
			if (current) byApp.set(appId, { identity, session: { ...current, previewToken: '' } });
		},
	};
}
