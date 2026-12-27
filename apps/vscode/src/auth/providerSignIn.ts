// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A provider sign-in (Google, Microsoft) started from a webview: the pipeline
 * editor's node sign-in and the Settings tab's connection sign-in alike.
 *
 * The provider's consent screen does not render in a webview, so the sign-in
 * runs in the system browser. RocketRide's OAuth broker accepts only
 * `https://*.rocketride.ai` return addresses, so it returns to the cloud
 * server's bounce page ({@link providerSignInReturnUrl}), which forwards the
 * tokens to this window's deep link; CloudAuthProvider hands them to the
 * waiter armed here.
 */

import * as vscode from 'vscode';
import { CloudAuthProvider } from './CloudAuthProvider';
import { ConfigManager } from '../config';
import { getLogger } from '../shared/util/output';

/**
 * Where the broker returns a sign-in: the effective cloud server's bounce
 * page (a setting, never a bake: a custom server hosts its own), naming this
 * window's URI scheme for the deep link.
 *
 * @returns The return address.
 */
export function providerSignInReturnUrl(): string {
	return `${ConfigManager.getInstance().getEffectiveCloudUrl()}/auth/vscode/google?scheme=${vscode.env.uriScheme}`;
}

/**
 * Opens a sign-in's broker URL in the system browser and arms a one-shot
 * waiter for its deep-link return. The URL comes from a webview, so only a
 * parseable https address that carries a sign-in state is opened. The waiter
 * is keyed by that state (the URL's `node_id`, which the broker echoes inside
 * its `state`), so only the return of this sign-in reaches it; it is removed
 * again when the browser does not open. Neither the URL nor the state is
 * logged.
 *
 * @param url - The broker URL the webview built.
 * @param deliver - Hands the returned tokens and state to the page waiting for them.
 */
export async function startProviderSignIn(url: string, deliver: (tokens: string, state: string) => void): Promise<void> {
	if (!url) return;
	const logger = getLogger();
	let parsedUrl: URL;
	try {
		parsedUrl = new URL(url);
	} catch {
		logger.error('[providerSignIn] Blocked unparseable OAuth URL');
		return;
	}
	if (parsedUrl.protocol !== 'https:') {
		logger.error(`[providerSignIn] Blocked OAuth URL scheme: ${parsedUrl.protocol}`);
		vscode.window.showErrorMessage(`Sign-in blocked: the OAuth broker URL must use https (got "${parsedUrl.protocol}//"). Rebuild the extension without a non-https REACT_APP_OAUTH_ROOT_URL override.`);
		return;
	}
	const key = parsedUrl.searchParams.get('node_id');
	if (!key) {
		logger.error('[providerSignIn] Blocked OAuth URL that carries no sign-in state');
		return;
	}
	const unregister = CloudAuthProvider.getInstance().setPendingGoogleOAuth(key, deliver);
	// Pass the raw string: Uri.parse re-encodes the query and un-escapes
	// %3B/%3A, and Zitadel's Go parser rejects raw semicolons in queries
	// (microsoft/vscode#85930). openExternal accepts a string at runtime.
	try {
		const opened = await vscode.env.openExternal(url as unknown as vscode.Uri);
		if (!opened) throw new Error('the system browser refused to open');
	} catch (error) {
		// A dead waiter would swallow a later unrelated deep link
		unregister();
		// The error's text may quote the URL, which carries the sign-in state: only its kind is logged
		logger.error(`[providerSignIn] Failed to open the OAuth URL (${error instanceof Error ? error.name : typeof error})`);
		vscode.window.showErrorMessage('Could not open the browser for sign-in. Check your default browser and try again.');
	}
}
