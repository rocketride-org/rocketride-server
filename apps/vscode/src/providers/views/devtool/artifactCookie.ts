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
 * is HttpOnly, so only the engine can set it: the webview asks
 * `POST /artifacts/session` with the connection's credential, and the engine
 * answers a webview origin with a cookie the webview's later cross-site
 * script requests carry.
 *
 * The browser shell does the same on sign-in (shell ConnectionManager
 * primeAppsCookie); there the page and the engine share an origin.
 */

/** The route that mints the artifact cookie (server: ai.modules.shell artifacts_session). */
const ARTIFACT_SESSION_PATH = '/artifacts/session';

/** The one call this needs of `fetch`: injected so a test can stand in for it. */
export type ArtifactSessionPost = (url: string, init: { method: 'POST'; headers: Record<string, string>; credentials: 'include' }) => Promise<{ ok: boolean }>;

/**
 * Asks the engine to set the artifact cookie in this webview.
 *
 * Never rejects: a tool that needs no plan loads without the cookie, and one
 * that does reports its own load failure, so the caller loads the tool either
 * way.
 *
 * @param engineHttpUrl - The engine's HTTP base, no trailing slash.
 * @param credentialOf - Answers the connection's credential, or null when there is none.
 * @param post - The request function (the webview's `fetch`).
 * @returns True when the engine accepted the credential and answered with the cookie.
 */
export async function primeArtifactCookie(engineHttpUrl: string, credentialOf: () => Promise<string | null>, post: ArtifactSessionPost): Promise<boolean> {
	if (!engineHttpUrl) return false;
	try {
		const credential = await credentialOf();
		if (!credential) return false;
		// credentials 'include': without it the browser discards a cookie set
		// by a cross-origin response
		const res = await post(`${engineHttpUrl}${ARTIFACT_SESSION_PATH}`, {
			method: 'POST',
			headers: { Authorization: `Bearer ${credential}` },
			credentials: 'include',
		});
		return res.ok;
	} catch {
		return false;
	}
}
