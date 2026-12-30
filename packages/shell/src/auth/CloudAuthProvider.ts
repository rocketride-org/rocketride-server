// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// CLOUD AUTH PROVIDER — OAuth2 PKCE authentication for shell (browser)
// =============================================================================
//
// Mirrors the VSCode extension's CloudAuthProvider class pattern.
// Manages the sign-in lifecycle separately from connection:
//
//   1. Generate PKCE challenge
//   2. Full-page redirect to Zitadel authorize endpoint
//   3. Browser redirects back with ?code= parameter
//   4. handleCallback() exchanges code for token via the ConnectionManager
//   5. Token stored in localStorage (browser equivalent of SecretStorage)
//
// The stored token is picked up by ConnectionManager.connect() — auth is
// decoupled from connection, same as VSCode.
// =============================================================================

import { stashSignupProperties, takeSignupProperties, currentSignupProperties, signupState } from '../util/signupAttribution';
import type { PkceCredential, SignupProperties } from 'rocketride';
import type { IAuthProvider } from '../types/connection';
import { generatePkce, buildAuthUrl, getStoredVerifier, clearStoredVerifier, storeRedirectUri, getStoredRedirectUri, clearStoredRedirectUri } from '../util/pkce';
import { LS_TOKEN } from '../constants';
import { tokenStore, isDevHooksEnabled, isFramedShell } from '../util/devGate';
import { ConnectionManager } from '../connection/connection';

// =============================================================================
// CLASS
// =============================================================================

export class CloudAuthProvider implements IAuthProvider {
	// =========================================================================
	// SINGLETON
	// =========================================================================

	private static instance: CloudAuthProvider;

	/** Returns the singleton CloudAuthProvider instance. */
	public static getInstance(): CloudAuthProvider {
		if (!CloudAuthProvider.instance) {
			CloudAuthProvider.instance = new CloudAuthProvider();
		}
		return CloudAuthProvider.instance;
	}

	private constructor() {}

	// =========================================================================
	// CONFIGURATION
	// =========================================================================

	/** Zitadel OAuth2 authority URL. */
	private zitadelUrl = '';
	private idps: { google?: string; microsoft?: string } = {};

	/** Zitadel OAuth2 client ID. */
	private clientId = '';

	/**
	 * Registered web origin the DEV RELAY redirects through (empty = none).
	 * A top-level dev shell lives on a random localhost port that can never
	 * be a registered redirect_uri; authorize instead redirects to this
	 * origin, whose shell bounces the code back (see connection bootstrap).
	 */
	private relayOrigin = '';

	/**
	 * Initialize with Zitadel configuration.
	 * Must be called before signIn().
	 *
	 * @param config - Zitadel OAuth2 configuration; `relayOrigin` arms the
	 *                 dev relay (top-level dev shells only — see signIn).
	 */
	public initialize(config: { zitadelUrl: string; clientId: string; relayOrigin?: string; idps?: { google?: string; microsoft?: string } }): void {
		this.zitadelUrl = config.zitadelUrl;
		this.idps = config.idps ?? {};
		this.clientId = config.clientId;
		this.relayOrigin = config.relayOrigin ?? '';
	}

	/**
	 * Whether a sign-in asked to go to `idp` is really sent there.
	 *
	 * @param idp - The provider a caller named.
	 * @returns True for a known provider this shell has an id for.
	 */
	public hasIdp(idp: string | undefined): boolean {
		return (idp === 'google' || idp === 'microsoft') && !!this.idps[idp];
	}

	/**
	 * Clean up resources.
	 */
	public dispose(): void {
		// No persistent resources in browser — just clear config
		this.zitadelUrl = '';
		this.clientId = '';
	}

	// =========================================================================
	// SIGN IN (redirect to Zitadel)
	// =========================================================================

	/**
	 * Initiate OAuth2 PKCE sign-in by redirecting to Zitadel.
	 *
	 * Generates a PKCE challenge, stores the verifier in sessionStorage
	 * (survives the redirect), and navigates the browser to Zitadel's
	 * authorize endpoint.
	 *
	 * @param appId - Optional app ID to activate after sign-in completes.
	 * @param register - Retained for compatibility; no longer changes the
	 *                   destination. All flows land on Zitadel's login page,
	 *                   which offers a Register link for new users.
	 * @param signup - Optional signup analytics; retained only for registration with active consent.
	 * @param to - Optional: `idp` is an external identity provider to go straight to, ignored
	 *             when no id is configured for it, so the visitor gets the IdP's own page;
	 *             `createAccount` asks for Zitadel's registration form instead of its login page.
	 */
	public async signIn(appId?: string, register?: boolean, signup?: SignupProperties | null, to?: { idp?: 'google' | 'microsoft'; createAccount?: boolean }): Promise<void> {
		if (!this.zitadelUrl || !this.clientId) {
			throw new Error('CloudAuthProvider not initialized — call initialize() first.');
		}

		// The sign-in's initiator app rides the ConnectionManager's auth-phase
		// record (setPendingAppId → AUTHORIZING), written by the callers that
		// know it (the Shell's loginRequest handler, startOAuth). Direct
		// signIn callers passing appId get the same treatment:
		if (appId) {
			try { ConnectionManager.getInstance().setPendingAppId(appId); } catch (e) {
				console.error('[CloudAuthProvider] Failed to store pending app ID:', e);
			}
		}

		const context = stashSignupProperties(register ? signup : null);

		// Generate PKCE challenge (stores verifier in sessionStorage automatically)
		const { challenge } = await generatePkce();

		// step: pick the redirect. A TOP-LEVEL dev shell (terminal dev loop,
		// F5 external-browser preview) lives on a random localhost port that
		// can never be a registered redirect_uri — authorize goes to the
		// registered relay origin instead, with this origin in `state` so
		// that shell's bootstrap bounces the code straight back (loopback
		// targets only; framed previews keep their rrdev:auth inheritance).
		// The verifier never leaves THIS origin's sessionStorage, so the
		// bounced code is worthless anywhere else.
		const useRelay = !!this.relayOrigin && this.relayOrigin !== window.location.origin && isDevHooksEnabled() && !isFramedShell();
		const redirectUri = useRelay ? this.relayOrigin : window.location.origin;
		// The exchange must echo the authorize-time redirect_uri exactly —
		// stash it with the verifier's lifetime (both exchange sites read it).
		storeRedirectUri(redirectUri);

		// The OAuth state carries one thing. A dev relay owns it when relaying; otherwise, including an
		// unframed dev shell without the relay, it is the cookieless signup context, when there is one.
		let state = signupState(context);
		if (useRelay) state = `rrdev:${window.location.origin}`;

		// Build the authorization URL
		const url = buildAuthUrl(
			this.zitadelUrl,
			this.clientId,
			redirectUri,
			challenge,
			register,
			state,
			// Only a provider this shell has an id for; any other value gets the normal page
			{ idpId: this.hasIdp(to?.idp) ? this.idps[to?.idp as 'google' | 'microsoft'] : undefined, createAccount: to?.createAccount },
		);

		// assign() (not replace()) so the landing page stays in history — the
		// browser back button from Zitadel returns the user to where they came
		// from. Zitadel's own login page (cross-origin) still lingers one step
		// back from the app after login; we can't delete that entry from JS,
		// but bootstrap() recovers gracefully if a stale ?code is revisited.
		window.location.assign(url);
	}

	// =========================================================================
	// CALLBACK (handle OAuth redirect back)
	// =========================================================================

	/**
	 * Handle the OAuth callback after Zitadel redirects back with ?code=.
	 *
	 * Retrieves the stored PKCE verifier and returns the exchange payload
	 * that should be passed to ConnectionManager.connect().
	 *
	 * @param code - The authorization code from the URL.
	 * @returns The PKCE exchange object for client.connect(), or null if
	 *          the verifier is missing (stale/expired session).
	 */
	public handleCallback(code: string): PkceCredential | null {
		// Retrieve and clear the stored verifier (and the redirect it was
		// authorized with — the exchange must echo that exact value).
		const signup = takeSignupProperties();
		const verifier = getStoredVerifier();
		clearStoredVerifier();
		const redirectUri = getStoredRedirectUri() ?? window.location.origin;
		clearStoredRedirectUri();

		if (!verifier) {
			console.error('[CloudAuthProvider] No PKCE verifier found — callback may be stale.');
			return null;
		}

		// Strip the ?code= from the URL so refreshes don't re-exchange. Carry the
		// existing history state forward — passing {} wipes whatever the app
		// stored on this entry (e.g. the home-ui nav snapshot), so a later Back
		// would restore an entry with no state at all.
		window.history.replaceState({ ...(window.history.state ?? {}) }, '', window.location.pathname);

		return {
			code,
			verifier,
			redirectUri,
			...(signup ? { signupProperties: () => currentSignupProperties(signup) } : {}),
		};
	}

	// =========================================================================
	// TOKEN STORAGE (localStorage — browser equivalent of SecretStorage)
	// =========================================================================

	/**
	 * Store an authentication token.
	 *
	 * @param token - The token string to persist.
	 */
	public async storeToken(token: string): Promise<void> {
		try {
			tokenStore().setItem(LS_TOKEN, token);
		} catch (e) {
			console.error('[CloudAuthProvider] Failed to store token:', e);
		}
	}

	/**
	 * Retrieve the stored authentication token.
	 *
	 * @returns The token string, or null if not stored.
	 */
	public async getToken(): Promise<string | null> {
		try {
			const token = tokenStore().getItem(LS_TOKEN);
			return token || null;
		} catch {
			return null;
		}
	}

	/**
	 * Returns true if a token is stored (user has signed in before).
	 */
	public async isSignedIn(): Promise<boolean> {
		const token = await this.getToken();
		return token !== null && token.length > 0;
	}

	// =========================================================================
	// SIGN OUT
	// =========================================================================

	/**
	 * Clear stored credentials and sign out.
	 */
	public async signOut(): Promise<void> {
		try {
			tokenStore().removeItem(LS_TOKEN);
		} catch (e) {
			console.error('[CloudAuthProvider] Failed to clear token:', e);
		}
	}
}
