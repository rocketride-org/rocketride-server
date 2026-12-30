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

// ONE declaration for this union — see shared/types/connection.ts.
import type { ConnectionMode } from '../types/connection';
export type RocketRideConnectionMode = ConnectionMode;

export interface CloudConnectionConfig {
	development: {
		connectionMode: RocketRideConnectionMode | string | null;
	};
	deployment: {
		connectionMode: RocketRideConnectionMode | string | null;
	};
}

/**
 * Whether the mode requires the user to provide an API key manually.
 * Cloud uses OAuth2 (no manual key), docker/service use env-derived keys,
 * local needs no auth. Only on-prem requires user-provided API key.
 */
export function connectionModeRequiresApiKey(connectionMode: RocketRideConnectionMode | string): boolean {
	return connectionMode === 'onprem';
}

/**
 * Whether the mode uses OAuth2 authentication (browser sign-in).
 */
export function connectionModeUsesOAuth(connectionMode: RocketRideConnectionMode | string): boolean {
	return connectionMode === 'cloud';
}

/**
 * Whether either connection slot is configured to use Cloud.
 * Team selection is server-profile scoped in the current VS Code architecture.
 */
export function isCloudConnectionConfigured(config: CloudConnectionConfig): boolean {
	return [config.development, config.deployment].some((group) => {
		return group.connectionMode === 'cloud';
	});
}

/** What decides whether a connection's credential is one the server refused. */
export interface ICredentialFacts {
	/** The credential the server last refused; empty when none was refused, or a connection has succeeded since. */
	refused: string;
	/** The credential the connection would present now; empty when it has none (signed out). */
	current: string;
}

/**
 * Whether the credential a connection would present now is one the server
 * refused.
 *
 * A refusal belongs to the credential that was presented: one that replaced
 * it since (a fresh sign-in, a different API key) is not refused, and neither
 * is no credential at all (a sign-out).
 *
 * @param facts - See {@link ICredentialFacts}.
 * @returns True when the current credential is the refused one.
 */
export function credentialRefused(facts: ICredentialFacts): boolean {
	return facts.refused !== '' && facts.refused === facts.current;
}

/** The fields of a connection group that say WHICH connection it is: where it goes and what it presents. */
export interface IConnectionIdentity {
	/** The connection mode. */
	connectionMode?: string | null;
	/** Direct connect: the server's address. */
	hostUrl?: string;
	/** Direct connect: the API key. */
	apiKey?: string;
	/** Cloud: whether a server other than the default is used. */
	useCustomServer?: boolean;
	/** Cloud: that other server's address. */
	cloudUrl?: string;
}

/**
 * Whether a refusal of the saved connection is about the connection the
 * Settings page is showing.
 *
 * The server refused the connection that was SAVED: its mode, its target and
 * its credential. The page shows a draft, and a draft that names another
 * mode, another server or another key is a connection nobody has tried yet:
 * the refusal says nothing about it (a Docker panel must not say the
 * container refused its key because a Direct Connect key was refused).
 *
 * @param refused - The saved connection was refused its credential.
 * @param saved - The connection as saved; undefined before the page has loaded it.
 * @param draft - The connection as the page shows it.
 * @returns True when the refusal belongs to what is shown.
 */
export function refusalDescribesDraft(refused: boolean, saved: IConnectionIdentity | undefined, draft: IConnectionIdentity): boolean {
	if (!refused || !saved) return false;
	if ((saved.connectionMode ?? '') !== (draft.connectionMode ?? '')) return false;
	// The target and the credential count only in the mode that reads them
	if (draft.connectionMode === 'onprem') return (saved.hostUrl ?? '') === (draft.hostUrl ?? '') && (saved.apiKey ?? '') === (draft.apiKey ?? '');
	if (draft.connectionMode === 'cloud') {
		const savedCustom = Boolean(saved.useCustomServer);
		if (savedCustom !== Boolean(draft.useCustomServer)) return false;
		return !savedCustom || (saved.cloudUrl ?? '') === (draft.cloudUrl ?? '');
	}
	// Local and service present the group's key when it has one, and the default key otherwise
	// (ConnectionManager.credentialToPresent): a key left in the draft by a Direct Connect edit is another
	// credential. Docker presents the container's own key whatever the group holds
	if (draft.connectionMode === 'local' || draft.connectionMode === 'service') return (saved.apiKey ?? '') === (draft.apiKey ?? '');
	return true;
}
