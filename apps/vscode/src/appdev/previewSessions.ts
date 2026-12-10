// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PREVIEW SESSIONS — the App Builder preview's credentials, held by the host
// =============================================================================
//
// An App Builder preview carries two credentials: the WINDOW's (this
// extension's own session, inherited when Inherit Auth is on) and the
// PREVIEW's own sign-in (host.preview.login's separate PKCE flow). The
// webview keeps neither across a mount or an identity: it asks the host
// (host.preview.session) at each mount and on every account change, and the
// host answers for the identity it is signed in as NOW.
//
// - The window credential is never stored here: it is read from the live
//   connection at each ask (resolveAuthCredential: the credential that
//   connection presented at connect, never the stored sign-in, R495), and
//   only while the host holds a known identity, so a panel opened under one account can never hand that
//   account's credential to another, and an organization switch within one
//   user gets a working credential without reopening the panel.
// - The preview's own token cannot be minted again, so the host keeps it,
//   per app AND identity (PreviewTokens). It is answered only to the
//   identity it was minted under, never adopted by another, and dropped on
//   the preview's own sign-out (host.preview.signOut), the host's sign-out,
//   the host's account changing to another known identity, and the panel's
//   dispose.
//
// vscode-free on purpose: src/test/previewSessions.test.ts drives the rules.
// =============================================================================

import type { PreviewSessionPayload } from 'shared/ops/previewOps';

// =============================================================================
// IDENTITY
// =============================================================================

/**
 * The identity a preview credential is answered for: the user and the organization.
 *
 * @param account - The host connection's account, or nothing.
 * @returns The key; '' when no account is known (signed out, or not connected).
 */
export function sessionIdentityOf(account: { userId?: string; organization?: { id?: string } | null } | null | undefined): string {
	if (!account?.userId) return '';
	return `${account.userId}/${account.organization?.id ?? ''}`;
}

// =============================================================================
// THE PREVIEW'S OWN TOKENS
// =============================================================================

/** The preview tokens the host keeps: one per app, under the identity it was minted for. */
export class PreviewTokens {
	/** App id -> the token and the identity it was minted under. */
	private readonly byApp = new Map<string, { identity: string; token: string }>();

	/**
	 * Keeps the preview token just minted for an app.
	 *
	 * @param appId - The app.
	 * @param identity - The host's identity when it was minted ('' keeps it for no one).
	 * @param token - The token; an empty one is not kept.
	 */
	public set(appId: string, identity: string, token: string): void {
		if (!token || !identity) return;
		this.byApp.set(appId, { identity, token });
	}

	/**
	 * The app's preview token for this identity.
	 *
	 * @param appId - The app.
	 * @param identity - The host's identity now.
	 * @returns The token, or '' when there is none for exactly this identity.
	 */
	public of(appId: string, identity: string): string {
		const entry = this.byApp.get(appId);
		return entry && identity && entry.identity === identity ? entry.token : '';
	}

	/**
	 * Drops an app's token (the preview signed out, or its panel closed).
	 *
	 * @param appId - The app.
	 */
	public dropApp(appId: string): void {
		this.byApp.delete(appId);
	}

	/**
	 * The host's identity now: every token minted under another KNOWN
	 * identity is dropped (another user, or another organization). A moment
	 * with no known identity (a dropped connection) drops nothing: the
	 * tokens kept are still answered only to the identity they were minted for.
	 *
	 * @param identity - The host's identity now ('' when none is known).
	 */
	public follow(identity: string): void {
		if (!identity) return;
		for (const [appId, entry] of this.byApp) {
			if (entry.identity !== identity) this.byApp.delete(appId);
		}
	}

	/** Drops every token (the host signed out). */
	public clear(): void {
		this.byApp.clear();
	}
}

/** The host's one store, shared by the preview ops and the App Builder panels' dispose. */
export const PREVIEW_TOKENS = new PreviewTokens();

/** Where the host stood when a preview login began, and where it stands when the browser flow lands. */
export interface IPreviewLoginMoment {
	/** The host's identity ('' when not connected). */
	identity: string;
	/** How many host sign-outs there have been. */
	signOuts: number;
}

/**
 * Whether a preview login may begin: only for a known identity, since the
 * token it mints is kept for that identity alone (one minted with none would
 * be kept for no one, after a browser sign-in that looked successful).
 *
 * @param started - The host when the login is asked for.
 * @returns True when the browser flow may open.
 */
export function mayBeginPreviewLogin(started: IPreviewLoginMoment): boolean {
	return started.identity !== '';
}

/**
 * Whether the token a preview login minted is kept: the host's identity is
 * the same as when it began, and the host has not signed out meanwhile (a
 * sign-out clears every token, and a login from before it must not bring
 * one back, whatever identity reads afterwards).
 *
 * @param started - The host when the login began.
 * @param landed - The host when the browser flow landed.
 * @param token - What the flow minted ('' for nothing).
 * @returns True when the token is kept for the identity.
 */
export function keepsPreviewLogin(started: IPreviewLoginMoment, landed: IPreviewLoginMoment, token: string): boolean {
	return !!token && started.identity !== '' && landed.identity === started.identity && landed.signOuts === started.signOuts;
}

/** What {@link followHost} listens to, injected by the host. */
export interface IPreviewTokenHost {
	/** The host's identity now ('' when not connected, or signed out). */
	identity(): string;
	/** Subscribes to the connection events after which the identity may have changed; returns the unsubscribe. */
	onIdentityEvent(listener: () => void): () => void;
	/** Subscribes to the host's sign-out edge; returns the unsubscribe. */
	onSignOut(listener: () => void): () => void;
}

/**
 * Makes the preview tokens follow the host: after every connection event
 * the tokens of any other known identity are dropped ({@link PreviewTokens.follow}),
 * and the sign-out edge drops them all.
 *
 * @param tokens - The store.
 * @param host - The host's identity and events.
 * @returns Stops following.
 */
export function followHost(tokens: PreviewTokens, host: IPreviewTokenHost): () => void {
	const offs = [host.onIdentityEvent(() => tokens.follow(host.identity())), host.onSignOut(() => tokens.clear())];
	return () => {
		for (const off of offs) off();
	};
}

// =============================================================================
// THE ANSWER
// =============================================================================

/** What host.preview.session reads from the host. */
export interface IPreviewSessionSource {
	/** The host's identity now ('' when not connected, or signed out). */
	identity(): string;
	/** The window's credential: the one the live connection presented (resolveAuthCredential); rejects when there is none. */
	windowCredential(): Promise<string>;
}

/**
 * What host.preview.session answers for an app.
 *
 * The identity is read before AND after the window credential: when it
 * changed in between (a sign-out or a switch landed meanwhile), nothing is
 * answered, and the webview asks again on the account event that change
 * raises. With no known identity, nothing is answered either.
 *
 * @param source - The host's identity and window credential.
 * @param tokens - The preview tokens the host keeps.
 * @param appId - The app.
 * @returns The identity and both credentials ('' where there is none).
 */
export async function previewSessionOf(source: IPreviewSessionSource, tokens: PreviewTokens, appId: string): Promise<PreviewSessionPayload> {
	// Step 1: who the host is signed in as; no one is answered nothing
	const identity = source.identity();
	if (!identity) return { identity: '', authToken: '', previewToken: '' };

	// Step 2: the window's credential, read now (never stored)
	let authToken = '';
	try {
		authToken = await source.windowCredential();
	} catch {
		authToken = '';
	}

	// Step 3: the identity moved while the credential was read: answer nothing
	if (source.identity() !== identity) return { identity: '', authToken: '', previewToken: '' };
	return { identity, authToken, previewToken: tokens.of(appId, identity) };
}
