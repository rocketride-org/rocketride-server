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
// PKCE — Client-side OAuth PKCE utilities
// Browser-only (uses crypto.subtle and fetch).
//
// Flow:
//   1. generatePkce()    → { verifier, challenge }
//   2. buildAuthUrl(...) → redirect browser here
//   3. Server does the exchange via cd_ credential in connectClient()
// =============================================================================

import { isEmbeddedDevShell } from './devGate';

// =============================================================================
// TYPES
// =============================================================================

/**
 * A PKCE code_verifier / code_challenge pair produced by generatePkce().
 * The verifier is the secret random value kept by the client; the challenge
 * is its SHA-256 hash (base64url-encoded) sent to the authorization server.
 */
export interface PkceChallenge {
    verifier: string;
    challenge: string;
}

// =============================================================================
// STORAGE KEYS
// =============================================================================

// SessionStorage key used to persist the PKCE verifier across the OAuth
// redirect. SessionStorage is intentionally scoped to the browser tab so
// the verifier cannot be read by other tabs or be present after the session ends.
const PKCE_VERIFIER_KEY = 'rr:pkce_verifier';

/**
 * SessionStorage key of the moment the last OAuth redirect started (ms), written with its verifier. Shell-internal:
 * the callback that completes the sign-in reads and removes it to report the round trip on the auth:complete
 * telemetry fact as `duration_ms` (ConnectionManager).
 */
export const AUTH_START_STAMP_KEY = 'rr:shell:auth_start_ts';

// =============================================================================
// PKCE GENERATION
// =============================================================================

/**
 * Encode an ArrayBuffer as a base64url string (no padding, URL-safe characters).
 *
 * Base64url differs from standard base64 in three ways:
 *   - `+` → `-`
 *   - `/` → `_`
 *   - trailing `=` padding is stripped
 *
 * This encoding is required by the PKCE spec (RFC 7636).
 *
 * @param buffer - Raw binary data to encode.
 * @returns Base64url-encoded string.
 */
function base64UrlEncode(buffer: ArrayBuffer): string {
    // Convert the ArrayBuffer into a plain byte array for character-level access.
    const bytes = new Uint8Array(buffer);

    // Build a binary string by mapping each byte to its corresponding character.
    let str = '';
    for (const b of bytes) str += String.fromCharCode(b);

    // Use btoa() for standard base64, then replace characters that are not
    // URL-safe and strip the `=` padding characters.
    return btoa(str).replace(/\+/g, '-').replace(/\//g, '_').replace(/=/g, '');
}

/**
 * Generate a PKCE code_verifier and code_challenge pair.
 * Stores the verifier in sessionStorage for retrieval after the redirect.
 *
 * The verifier is a cryptographically random 64-byte value encoded as
 * base64url (producing a ~86-character string). The challenge is the
 * SHA-256 hash of the verifier, also base64url-encoded.
 *
 * @returns A promise that resolves to a PkceChallenge with both values.
 */
export async function generatePkce(): Promise<PkceChallenge> {
    // Allocate a 64-byte typed array and fill it with cryptographically
    // secure random values using the Web Crypto API.
    const array = new Uint8Array(64);
    crypto.getRandomValues(array);

    // Encode the random bytes as a base64url string to form the verifier.
    const verifier = base64UrlEncode(array.buffer);

    // Encode the verifier string as UTF-8 bytes so it can be hashed.
    const encoded = new TextEncoder().encode(verifier);

    // Compute SHA-256 of the encoded verifier. crypto.subtle.digest returns
    // an ArrayBuffer containing the 32-byte hash.
    const digest = await crypto.subtle.digest('SHA-256', encoded);

    // Encode the raw hash bytes as base64url to form the code_challenge.
    const challenge = base64UrlEncode(digest);

    // Persist the verifier in sessionStorage so it survives the browser
    // redirect to the Zitadel authorization endpoint and back.
    sessionStorage.setItem(PKCE_VERIFIER_KEY, verifier);

    // The redirect starts now. Stamped with the verifier, so every redirect (startOAuth, or
    // CloudAuthProvider.signIn() called directly) starts its own round-trip clock, and none is
    // timed from an earlier one the visitor abandoned. An embedded dev preview leaves the stamp
    // alone: same-origin frames share sessionStorage with the host tab.
    if (!isEmbeddedDevShell()) {
        try {
            sessionStorage.setItem(AUTH_START_STAMP_KEY, String(Date.now()));
        } catch {
            /* storage full: this sign-in reports no round trip */
        }
    }

    return { verifier, challenge };
}

/**
 * Retrieve the stored PKCE verifier (set before the OAuth redirect).
 * Returns null if not found or expired.
 *
 * Called after the authorization server redirects back to the app so that
 * the verifier can be included in the token exchange request.
 *
 * @returns The verifier string, or null if it was never stored or has been cleared.
 */
export function getStoredVerifier(): string | null {
    // Read the previously stored verifier from sessionStorage.
    // Returns null if the key does not exist (e.g., the tab was closed
    // between the initial navigation and the redirect callback).
    return sessionStorage.getItem(PKCE_VERIFIER_KEY);
}

/**
 * Clear the stored PKCE verifier after use.
 *
 * Should be called immediately after the verifier has been forwarded to
 * connectClient() to prevent replay attacks and keep sessionStorage tidy.
 */
export function clearStoredVerifier(): void {
    // Remove the verifier entry from sessionStorage so it cannot be reused.
    sessionStorage.removeItem(PKCE_VERIFIER_KEY);
}

// =============================================================================
// REDIRECT-URI STASH
// =============================================================================

/** sessionStorage key for the redirect_uri the authorize request used. */
const PKCE_REDIRECT_KEY = 'rocketride_pkce_redirect';

/**
 * Persist the redirect_uri the authorize request was built with. The token
 * exchange must echo the authorize-time redirect_uri EXACTLY; it is only
 * ever the page origin or (dev relay) the registered web origin, but the
 * exchange sites cannot re-derive which — so it rides sessionStorage with
 * the verifier's lifetime and tab scoping.
 *
 * @param redirectUri - The redirect_uri passed to the authorize endpoint.
 */
export function storeRedirectUri(redirectUri: string): void {
    try {
        sessionStorage.setItem(PKCE_REDIRECT_KEY, redirectUri);
    } catch { /* storage full — exchange falls back to the page origin */ }
}

/**
 * The authorize-time redirect_uri, or null when none was stored (a stale
 * callback, or a pre-stash sign-in). Callers fall back to the page origin —
 * the only value signIn ever stored before the stash existed.
 *
 * @returns The stored redirect_uri, or null.
 */
export function getStoredRedirectUri(): string | null {
    try {
        return sessionStorage.getItem(PKCE_REDIRECT_KEY);
    } catch { return null; }
}

/** Clear the stored redirect_uri (alongside clearStoredVerifier). */
export function clearStoredRedirectUri(): void {
    try {
        sessionStorage.removeItem(PKCE_REDIRECT_KEY);
    } catch { /* already unreadable — nothing to clear */ }
}

// =============================================================================
// AUTH URL
// =============================================================================

/**
 * Build the Zitadel authorization URL for the PKCE flow.
 *
 * Constructs a query string with all required OAuth 2.0 / OIDC parameters
 * and appends it to the Zitadel /oauth/v2/authorize endpoint. Redirecting
 * the browser to this URL begins the authorization code flow.
 *
 * @param zitadelUrl    - Zitadel base URL (e.g. https://auth.rocketride.ai)
 * @param clientId      - Zitadel application client ID
 * @param redirectUri   - Where Zitadel redirects after auth (typically window.location.origin)
 * @param challenge     - PKCE code_challenge (from generatePkce)
 * @param _register     - Historical sign-up intent flag; both flows now land on
 *                        the login page (with its Register link), see below
 * @param state         - Optional OAuth state, returned verbatim on the
 *                        redirect. The dev relay uses it ('rrdev:<origin>');
 *                        otherwise it carries a cookieless signup context
 *                        when there is one (see signupState), and is omitted
 *                        when there is none. Like the rest of this URL it
 *                        stays in browser history and reaches the identity
 *                        provider's request logs.
 * @param to            - Optional: `idpId` is the id of an external identity provider to go
 *                        straight to; `createAccount` asks for the registration form.
 * @returns The fully formed authorization URL string ready for browser navigation.
 */
export function buildAuthUrl(
    zitadelUrl: string,
    clientId: string,
    redirectUri: string,
    challenge: string,
    _register = false,
    state?: string,
    to?: { idpId?: string; createAccount?: boolean },
): string {
    // Assemble the standard OAuth 2.0 authorization request parameters.
    // The scope includes openid and profile for basic identity, email and phone
    // for contact info, offline_access for refresh tokens, and the Zitadel-specific
    // audience scope so the resulting token is accepted by the RocketRide API.
    const params = new URLSearchParams({
        client_id: clientId,
        redirect_uri: redirectUri,
        response_type: 'code',
        scope: 'openid profile email phone offline_access urn:zitadel:iam:org:project:id:zitadel:aud',
        code_challenge: challenge,
        code_challenge_method: 'S256',
    });

    // Always land on Zitadel's login page (prompt=login): it forces the login UI
    // so Zitadel never silently reuses its SSO session (account switching stays
    // possible), and its built-in "Register" link covers new users. prompt=create
    // dead-ends returning users on the sign-up form with no path to log in
    // ("could not sign up at this time"), so the register flag no longer maps
    // to it. The parameter is kept so callers' intent stays visible at call sites.
    // Only a caller that asks for the registration form by name (createAccount,
    // a page that is nothing but sign-up) gets prompt=create.
    // An external identity provider's id sends the visitor straight to that
    // provider, which signs a new person up or an existing one in. No prompt
    // goes with it: a prompt would put Zitadel's own page in front of the provider.
    if (to?.idpId) params.set('scope', `${params.get('scope')} urn:zitadel:iam:org:idp:id:${to.idpId}`);
    else params.set('prompt', to?.createAccount ? 'create' : 'login');
    // The state is not written to site storage, but it is part of this URL: the
    // browser keeps it in history (callers navigate with assign() on purpose) and
    // the identity provider sees it in its request logs. Only the callback URL is
    // stripped after sign-in.
    if (state) params.set('state', state);

    // Strip any trailing slash from the base URL before appending the path
    // to avoid a double-slash in the resulting URL.
    return `${zitadelUrl.replace(/\/$/, '')}/oauth/v2/authorize?${params}`;
}
