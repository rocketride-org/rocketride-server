// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The artifact cookie for a webview that loads tool bundles from the engine.
 *
 * A tool's bundle is loaded with a script tag, and the engine serves a bundle
 * that needs a plan only to a request carrying the artifact cookie; without
 * the cookie the request is anonymous and the engine answers 404. The cookie
 * is HttpOnly, so only the engine can set it, and only in the browser that
 * asks: the webview asks `POST /artifacts/session` with the connection's
 * credential, and the engine answers a webview origin with a cookie the
 * webview's later cross-site script requests carry. The extension host
 * cannot ask in the webview's place: a cookie set on the host's request is
 * the host's, and the webview's script tags would carry none.
 *
 * The browser shell does the same on sign-in (shell ConnectionManager
 * primeAppsCookie); there the page and the engine share an origin.
 */

/** The route that mints the artifact cookie (server: ai.modules.shell artifacts_session). */
const ARTIFACT_SESSION_PATH = '/artifacts/session';

/** How long the whole request may take (ms) before the tool is loaded without the cookie. */
export const ARTIFACT_SESSION_TIMEOUT_MS = 5000;

/** The one call this needs of `fetch`: injected so a test can stand in for it. */
export type ArtifactSessionPost = (url: string, init: { method: 'POST'; headers: Record<string, string>; credentials: 'include'; signal: AbortSignal }) => Promise<{ ok: boolean }>;

/**
 * A connection's credential, with the engine it is the credential OF.
 *
 * The two are read together by the extension host, so the credential is never
 * told apart from the engine it may be sent to.
 */
export interface IArtifactCredential {
	/** The connection's credential. */
	credential: string;
	/** The HTTP base of the engine that connection is to, no trailing slash. */
	engineHttpUrl: string;
}

/**
 * Arms the limit on the request: calls `expire` when the time is up, unless
 * the returned function was called first.
 */
export type ArtifactSessionDeadline = (expire: () => void) => () => void;

/** The limit on a real clock. */
const clockDeadline: ArtifactSessionDeadline = (expire) => {
	const timer = setTimeout(expire, ARTIFACT_SESSION_TIMEOUT_MS);
	return () => clearTimeout(timer);
};

/**
 * Asks the engine to set the artifact cookie in this webview.
 *
 * Never rejects and never waits past its limit: a tool that needs no plan
 * loads without the cookie, and one that does reports its own load failure,
 * so the caller loads the tool either way.
 *
 * The credential is sent only to the engine it belongs to. The connection can
 * move to another engine while the credential is being asked for; the answer
 * then names that other engine, and nothing is sent to the one this webview
 * was loading from.
 *
 * @param engineHttpUrl - The HTTP base of the engine the tool is loaded from, no trailing slash.
 * @param credentialOf - Answers the connection's credential and its engine, or null when there is none.
 * @param post - The request function (the webview's `fetch`).
 * @param deadline - The limit on the whole request; the clock's unless a test stands in for it.
 * @returns True when the engine accepted the credential and answered with the cookie.
 */
export async function primeArtifactCookie(engineHttpUrl: string, credentialOf: () => Promise<IArtifactCredential | null>, post: ArtifactSessionPost, deadline: ArtifactSessionDeadline = clockDeadline): Promise<boolean> {
	if (!engineHttpUrl) return false;
	const abort = new AbortController();
	let cancel: () => void = () => undefined;
	const expired = new Promise<false>((resolve) => {
		cancel = deadline(() => {
			// A request that is out is ended too, not only no longer waited for
			abort.abort();
			resolve(false);
		});
	});
	const asked = (async (): Promise<boolean> => {
		const answer = await credentialOf();
		if (!answer?.credential || abort.signal.aborted) return false;
		// The credential of another engine is never sent to this one
		if (answer.engineHttpUrl !== engineHttpUrl) return false;
		// credentials 'include': without it the browser discards a cookie set
		// by a cross-origin response
		const res = await post(`${engineHttpUrl}${ARTIFACT_SESSION_PATH}`, {
			method: 'POST',
			headers: { Authorization: `Bearer ${answer.credential}` },
			credentials: 'include',
			signal: abort.signal,
		});
		return res.ok;
	})().catch(() => false);
	try {
		return await Promise.race([asked, expired]);
	} finally {
		cancel();
	}
}
