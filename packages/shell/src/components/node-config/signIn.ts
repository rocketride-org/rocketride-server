// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * Sign-in connections: what a sign-in asks the provider for, and the grant it brings back.
 *
 * A sign-in connection (the `google` or `microsoft` type) holds a grant, the
 * tokens the provider's sign-in returned, and allows each of its services an
 * access level by the service's own setting (`driveAccess`, `excelAccess`).
 * Signing in asks the provider, through RocketRide's OAuth broker, for the
 * scopes of every access the connection allows; the broker returns to the
 * host with the tokens, which this module turns into the connection's grant
 * and into the accesses the grant really covers. Each sign-in carries a state
 * of its own, and only the return that echoes it is taken.
 *
 * The table below mirrors the services' AccessSpecs (nodes/src/nodes/core
 * google_access.py and microsoft_access.py), keyed by each service's access
 * setting. A host that receives the broker's return out of band (VS Code's
 * deep link) hands it to {@link deliverSignInReturn}; a sign-in in progress
 * listens with {@link onSignInReturn}.
 */

// =============================================================================
// Types
// =============================================================================

/** The sign-in connection types. */
export type SignInType = 'google' | 'microsoft';

/** What a connection allows of each access setting: its levels, or every level (`'*'`). */
export type SignInAllowed = Readonly<Record<string, readonly string[] | '*'>>;

/** The broker's return, as the query parameters it put on the return URL. */
export type SignInReturn = Readonly<Record<string, string>>;

/** A finished sign-in, as the caller stores it. */
export interface ISignInResult {
	/** The grant, as JSON text: the connection's secret field `grant`. */
	grant: string;
	/** The accesses the grant covers, by access setting: the connection's allowed part. */
	allowed: Record<string, string[]>;
}

// =============================================================================
// The accesses each sign-in type offers
// =============================================================================

const GOOGLE_API = 'https://www.googleapis.com/auth';
const GMAIL_FULL = 'https://mail.google.com/';

/** Each access setting's levels and the provider scopes each level asks for. */
export const SIGN_IN_ACCESSES: Readonly<Record<SignInType, Readonly<Record<string, Readonly<Record<string, readonly string[]>>>>>> = {
	google: {
		gmailAccess: {
			readonly: [`${GOOGLE_API}/gmail.readonly`],
			modify: [`${GOOGLE_API}/gmail.modify`],
			send: [`${GOOGLE_API}/gmail.modify`, `${GOOGLE_API}/gmail.send`],
			settings: [`${GOOGLE_API}/gmail.modify`, `${GOOGLE_API}/gmail.settings.basic`],
			settings_sharing: [`${GOOGLE_API}/gmail.modify`, `${GOOGLE_API}/gmail.settings.basic`, `${GOOGLE_API}/gmail.settings.sharing`],
			full: [GMAIL_FULL],
		},
		driveAccess: { readonly: [`${GOOGLE_API}/drive.readonly`], write: [`${GOOGLE_API}/drive`] },
		sheetsAccess: { readonly: [`${GOOGLE_API}/spreadsheets.readonly`], write: [`${GOOGLE_API}/spreadsheets`] },
		docsAccess: { readonly: [`${GOOGLE_API}/documents.readonly`], write: [`${GOOGLE_API}/documents`] },
		calendarAccess: { readonly: [`${GOOGLE_API}/calendar.readonly`], write: [`${GOOGLE_API}/calendar`] },
	},
	microsoft: {
		// Graph's workbook API accepts only delegated Files.ReadWrite, reads
		// included; the excel readonly level is a node-side write gate.
		excelAccess: { readonly: ['Files.ReadWrite'], write: ['Files.ReadWrite'] },
		wordAccess: { readonly: ['Files.Read'], write: ['Files.ReadWrite'] },
		onedriveAccess: { readonly: ['Files.Read'], write: ['Files.ReadWrite', 'User.ReadBasic.All'] },
		outlookMailAccess: {
			readonly: ['Mail.Read'],
			send: ['Mail.Read', 'Mail.Send'],
			modify: ['Mail.ReadWrite', 'Mail.Send'],
		},
		outlookCalendarAccess: { readonly: ['Calendars.Read'], write: ['Calendars.ReadWrite'] },
	},
};

/**
 * Scopes asked for but never required: a personal Microsoft account cannot
 * grant directory scopes, and OneDrive's invite gate fails closed without it.
 */
const OPTIONAL_SCOPES = new Set(['User.ReadBasic.All']);

/** Microsoft names a delegated scope bare or under Graph's resource URL; both are the same scope. */
const GRAPH_RESOURCE = 'https://graph.microsoft.com/';

// =============================================================================
// What a sign-in asks for, and what a grant covers
// =============================================================================

/**
 * The levels a connection allows of each setting the type offers, `'*'` spelled out.
 *
 * @param type - The sign-in type.
 * @param allowed - What the connection allows, by access setting.
 * @returns Each offered setting it allows any level of, with those levels, in the table's order.
 */
export function allowedLevels(type: SignInType, allowed: SignInAllowed): Record<string, string[]> {
	const levels: Record<string, string[]> = {};
	for (const [setting, offered] of Object.entries(SIGN_IN_ACCESSES[type])) {
		const entry = allowed[setting];
		const names = entry === '*' ? Object.keys(offered) : (entry ?? []).filter((level) => level in offered);
		if (names.length) levels[setting] = names;
	}
	return levels;
}

/**
 * The provider scopes a sign-in asks for: every scope of every level the connection allows.
 *
 * @param type - The sign-in type.
 * @param allowed - What the connection allows, by access setting.
 * @returns The scopes, each once, in the table's order.
 */
export function requestedScopes(type: SignInType, allowed: SignInAllowed): string[] {
	const scopes: string[] = [];
	for (const [setting, levels] of Object.entries(allowedLevels(type, allowed))) {
		for (const level of levels) {
			for (const scope of SIGN_IN_ACCESSES[type][setting][level]) if (!scopes.includes(scope)) scopes.push(scope);
		}
	}
	return scopes;
}

/** A scope in the form the comparison uses: Microsoft's without Graph's resource URL and case. */
function normalScope(type: SignInType, scope: string): string {
	if (type !== 'microsoft') return scope;
	return (scope.startsWith(GRAPH_RESOURCE) ? scope.slice(GRAPH_RESOURCE.length) : scope).toLowerCase();
}

/** Whether one required scope is granted, directly or by a wider one. */
function scopeGranted(type: SignInType, required: string, granted: ReadonlySet<string>): boolean {
	const scope = normalScope(type, required);
	if (granted.has(scope)) return true;
	if (type === 'google') {
		// The full mailbox covers every Gmail scope, gmail.modify covers gmail.readonly, and a
		// writable scope covers its .readonly counterpart
		if (scope.startsWith(`${GOOGLE_API}/gmail.`) && granted.has(GMAIL_FULL)) return true;
		if (scope === `${GOOGLE_API}/gmail.readonly` && granted.has(`${GOOGLE_API}/gmail.modify`)) return true;
		return scope.endsWith('.readonly') && granted.has(scope.slice(0, -'.readonly'.length));
	}
	// X.ReadWrite covers X.Read
	return scope.endsWith('.read') && granted.has(`${scope}write`);
}

/**
 * The accesses a grant covers, of those the connection allows.
 *
 * A grant that names no scope (Microsoft's broker may leave it out) is taken
 * to cover the scopes the sign-in asked for: the node checks the real grant
 * again on each call.
 *
 * @param type - The sign-in type.
 * @param allowed - What the connection allows, by access setting.
 * @param grantedScope - The grant's `scope`: space-separated provider scopes.
 * @param requested - The scopes the sign-in asked for.
 * @returns The covered levels by access setting.
 */
export function coveredAccesses(type: SignInType, allowed: SignInAllowed, grantedScope: string | undefined, requested: readonly string[]): Record<string, string[]> {
	const levels = allowedLevels(type, allowed);
	const named = (grantedScope ?? '').split(/\s+/).filter(Boolean);
	const granted = new Set((named.length ? named : requested).map((scope) => normalScope(type, scope)));
	const covered: Record<string, string[]> = {};
	for (const [setting, names] of Object.entries(levels)) {
		const kept = names.filter((level) =>
			SIGN_IN_ACCESSES[type][setting][level].every((scope) => OPTIONAL_SCOPES.has(scope) || scopeGranted(type, scope, granted))
		);
		if (kept.length) covered[setting] = kept;
	}
	return covered;
}

// =============================================================================
// Where the broker returns
// =============================================================================

/** The hosts of RocketRide's own OAuth brokers (the server's `signin.BUILT_IN_BROKER_HOSTS`). */
const HOSTED_BROKER_HOSTS: ReadonlySet<string> = new Set(['oauth2.rocketride.ai', 'oauth.rocketride.ai']);

/**
 * The origin of the address a sign-in returns to, as the person reads it.
 *
 * @param returnUrl - The return address.
 * @returns Its origin (`http://localhost:5565`), or the address as given when it is no URL.
 */
export function returnOrigin(returnUrl: string): string {
	try {
		return new URL(returnUrl).origin;
	} catch {
		return returnUrl;
	}
}

/**
 * Whether the broker refuses to return to this address, known from the two
 * addresses alone, nothing asked of the broker: RocketRide's hosted broker
 * answers a return to a local address (`localhost`, `127.x.x.x`, `[::1]`)
 * with `invalid_redirect_url`. A broker of a developer's own may take one.
 *
 * @param brokerRoot - The broker's root.
 * @param returnUrl - Where the sign-in returns.
 * @returns True when the hosted broker would refuse it.
 */
export function brokerRefusesReturn(brokerRoot: string, returnUrl: string): boolean {
	let broker: URL;
	let back: URL;
	try {
		broker = new URL(brokerRoot);
		back = new URL(returnUrl);
	} catch {
		return false;
	}
	const host = back.hostname.toLowerCase();
	const local = host === 'localhost' || host.endsWith('.localhost') || host === '[::1]' || /^127(\.\d{1,3}){3}$/.test(host);
	return HOSTED_BROKER_HOSTS.has(broker.hostname.toLowerCase()) && local;
}

/**
 * What the control says beside the button when the broker refuses this address ({@link brokerRefusesReturn}).
 *
 * @param origin - Where the sign-in returns ({@link returnOrigin}).
 * @returns The sentence.
 */
export function localAddressNote(origin: string): string {
	return `The sign-in service does not accept a local address (${origin}): signing in from here shows invalid_redirect_url.`;
}

/**
 * What the control says when the sign-in window was closed with no return.
 *
 * @param origin - Where the sign-in returns ({@link returnOrigin}).
 * @returns The sentence.
 */
export function closedWithoutReturn(origin: string): string {
	return `The sign-in window closed without signing in. If it showed invalid_redirect_url, the sign-in service does not accept this server's address (${origin}).`;
}

/**
 * What the control says when the sign-in waited too long for its return.
 *
 * @param origin - Where the sign-in returns ({@link returnOrigin}).
 * @returns The sentence.
 */
export function waitedTooLong(origin: string): string {
	return `The sign-in took too long and was stopped. If its window showed invalid_redirect_url, the sign-in service does not accept this server's address (${origin}).`;
}

// =============================================================================
// The broker's return
// =============================================================================

/** The members of the broker's `tokens` that make the connection's grant. */
const GRANT_MEMBERS = ['access_token', 'refresh_token', 'scope', 'token_type', 'expiry_date', 'hd', 'email'] as const;

/**
 * Whether query parameters are a broker's return: tokens, a refresh token, or the broker's error.
 *
 * @param params - Query parameters.
 * @returns True for a return.
 */
export function isSignInReturn(params: SignInReturn): boolean {
	return Boolean(params.tokens || params.refresh_token || params.oauth_error);
}

/** Bytes of randomness in a sign-in state. */
const STATE_BYTES = 32;

/**
 * A new sign-in state: 32 random bytes as hex, made for one sign-in and kept only while it waits.
 *
 * The sign-in sends it to the broker as its `node_id`, which the broker echoes
 * inside its own `state`; a return that does not carry it is not this
 * sign-in's ({@link isReturnFor}). It is never logged or shown.
 *
 * @returns The state.
 */
export function signInState(): string {
	const bytes = new Uint8Array(STATE_BYTES);
	globalThis.crypto.getRandomValues(bytes);
	return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

/**
 * Whether a broker's return belongs to the waiting sign-in: its `state` is the broker's JSON echoing the sign-in state as `node_id`.
 *
 * @param params - The broker's return.
 * @param state - The waiting sign-in's state ({@link signInState}); `''` when none waits.
 * @returns True only for that sign-in's return.
 */
export function isReturnFor(params: SignInReturn, state: string): boolean {
	if (!state || !params.state) return false;
	let echoed: unknown;
	try {
		echoed = (JSON.parse(params.state) as { node_id?: unknown } | null)?.node_id;
	} catch {
		return false;
	}
	return echoed === state;
}

/**
 * The query parameters of a URL, when they are a broker's return.
 *
 * @param href - The URL.
 * @returns The parameters, or null when the URL carries no return.
 */
export function returnFromUrl(href: string): SignInReturn | null {
	let url: URL;
	try {
		url = new URL(href);
	} catch {
		return null;
	}
	const params: Record<string, string> = {};
	url.searchParams.forEach((value, key) => {
		params[key] = value;
	});
	return isSignInReturn(params) ? params : null;
}

/**
 * The connection's grant from the broker's return.
 *
 * Google's broker returns `tokens` (JSON); Microsoft's may return the refresh
 * token alone, whose first use the server refreshes. The grant names the
 * broker's refresh URL, which the server checks against the brokers it trusts.
 *
 * @param params - The broker's return.
 * @param oauth2RootUrl - The broker's root, for its refresh URL.
 * @returns The grant as JSON text.
 * @throws Error The broker returned an error, or nothing a grant is made of.
 */
export function grantFromReturn(params: SignInReturn, oauth2RootUrl: string): string {
	if (params.oauth_error) throw new Error(`The sign-in did not complete: ${params.oauth_error}`);
	const refreshUrl = `${oauth2RootUrl}/refresh`;
	if (params.tokens) {
		let tokens: Record<string, unknown>;
		try {
			tokens = JSON.parse(params.tokens) as Record<string, unknown>;
		} catch {
			throw new Error('The sign-in returned tokens that could not be read');
		}
		if (!tokens || typeof tokens !== 'object' || (!tokens.access_token && !tokens.refresh_token)) {
			throw new Error('The sign-in returned no token');
		}
		const grant: Record<string, unknown> = {};
		for (const member of GRANT_MEMBERS) if (tokens[member] !== undefined && tokens[member] !== null) grant[member] = tokens[member];
		grant.token_type = grant.token_type || 'Bearer';
		grant.oauth_server_url = typeof tokens.oauth_server_url === 'string' && tokens.oauth_server_url ? tokens.oauth_server_url : refreshUrl;
		return JSON.stringify(grant);
	}
	if (params.refresh_token) return JSON.stringify({ refresh_token: params.refresh_token, oauth_server_url: refreshUrl });
	throw new Error('The sign-in returned no token');
}

/**
 * What a finished sign-in hands its caller: the grant, and the accesses it covers of those the connection allows.
 *
 * @param params - The broker's return.
 * @param type - The sign-in type.
 * @param allowed - What the connection allows, by access setting.
 * @param oauth2RootUrl - The broker's root.
 * @param requested - The scopes the sign-in asked for.
 * @returns The result.
 * @throws Error The broker returned an error, or nothing a grant is made of.
 */
export function signInResult(params: SignInReturn, type: SignInType, allowed: SignInAllowed, oauth2RootUrl: string, requested: readonly string[]): ISignInResult {
	const grant = grantFromReturn(params, oauth2RootUrl);
	const scope = (JSON.parse(grant) as { scope?: unknown }).scope;
	return { grant, allowed: coveredAccesses(type, allowed, typeof scope === 'string' ? scope : undefined, requested) };
}

// =============================================================================
// The return channel for hosts that receive it out of band
// =============================================================================

const listeners = new Set<(params: SignInReturn) => void>();

/**
 * Listen for a broker's return a host hands over ({@link deliverSignInReturn}).
 *
 * @param listener - Called with each return.
 * @returns Stops listening.
 */
export function onSignInReturn(listener: (params: SignInReturn) => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}

/**
 * Hand a broker's return to the sign-in waiting for it (VS Code's deep link, a page's own URL).
 *
 * @param params - The broker's return: `tokens` and `state`, a `refresh_token`, or `oauth_error`.
 * @returns Whether a sign-in was waiting for it.
 */
export function deliverSignInReturn(params: SignInReturn): boolean {
	if (!isSignInReturn(params) || listeners.size === 0) return false;
	for (const listener of [...listeners]) listener(params);
	return true;
}
