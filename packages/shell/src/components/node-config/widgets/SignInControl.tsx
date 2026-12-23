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
 * SignInControl: "Sign in with Google" or "Sign in with Microsoft" for a sign-in connection.
 *
 * The connection screen mounts it for a `google` or `microsoft` connection
 * being added or edited. A click starts the provider's sign-in through
 * RocketRide's OAuth broker, asking for the scopes of every access the
 * connection allows; the broker's return becomes the connection's grant, and
 * the control hands the caller `{ grant, allowed }` ({@link ISignInResult}):
 * the grant for the connection's secret field `grant`, and the accesses the
 * grant really covers for the connection's allowed part. Signing in again
 * replaces both.
 *
 * Where the return arrives: on the web the sign-in runs in a window of its
 * own, which comes back to this app's address, and the control reads the
 * return from it, so the screen and its unsaved changes stay as they were. A
 * host that opens the system browser (VS Code) receives the return on its
 * deep link and hands it over with `deliverSignInReturn`.
 *
 * Each sign-in makes a state of its own (`signInState`), sends it to the
 * broker, and takes only the return that echoes it, on either path: a return
 * a crafted link or another sign-in brings is never this connection's grant.
 * The state lives only while the sign-in waits, at most {@link WAIT_MS}.
 *
 * A sign-in that does not come back says so in words: the window closed with
 * no return, or the wait ran out, with the one cause the screen cannot see (a
 * broker refusing this server's address, which it shows as
 * `invalid_redirect_url` in its window). When that refusal is known before the
 * click (the hosted broker and a local address, `brokerRefusesReturn`), a line
 * beside the button says so; the button stays: a broker of one's own may take
 * the address.
 */

import { CSSProperties, ReactElement, useCallback, useEffect, useRef, useState } from 'react';

import { Button } from '../../button/Button';
import { commonStyles } from '../../../themes/styles';
import { useOAuthEnv } from '../OAuthEnvContext';
import { brokerRefusesReturn, closedWithoutReturn, isReturnFor, localAddressNote, onSignInReturn, requestedScopes, returnFromUrl, returnOrigin, signInResult, signInState, waitedTooLong } from '../signIn';
import type { ISignInResult, SignInAllowed, SignInReturn, SignInType } from '../signIn';

// =============================================================================
// Constants
// =============================================================================

/** What the button says, by type. */
const SIGN_IN_LABEL: Record<SignInType, string> = {
	google: 'Sign in with Google',
	microsoft: 'Sign in with Microsoft',
};

/** The provider's name, by type. */
const PROVIDER_NAME: Record<SignInType, string> = {
	google: 'Google',
	microsoft: 'Microsoft',
};

/** How often, in milliseconds, the sign-in window is looked at for the return. */
const POLL_MS = 500;

/** How long, in milliseconds, a sign-in waits for its return before it ends and its state is dropped. */
const WAIT_MS = 10 * 60 * 1000;

/** What the control says when the sign-in window comes back with a return that is not this sign-in's. */
const NOT_THIS_SIGN_IN = 'The sign-in that came back is not the one this screen started. Sign in again.';

/** The sign-in window's name and size. */
const WINDOW_NAME = 'rocketride-sign-in';
const WINDOW_FEATURES = 'width=520,height=680';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	row: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' } as CSSProperties,
	status: { ...commonStyles.textMuted, flex: 1 } as CSSProperties,
	error: { color: 'var(--rr-color-error)', fontSize: 12, marginTop: 4 } as CSSProperties,
	note: { ...commonStyles.textMuted, fontSize: 12, marginTop: 4 } as CSSProperties,
	mark: { display: 'inline-block', width: 14, height: 14, marginRight: 6, verticalAlign: '-2px' } as CSSProperties,
};

// =============================================================================
// Props
// =============================================================================

/** Props for {@link SignInControl}. */
export interface ISignInControlProps {
	/** The connection's type: which provider to sign in to. */
	type: SignInType;
	/** What the connection allows, by access setting: the sign-in asks for exactly these accesses. */
	allowed: SignInAllowed;
	/** Whether the connection already holds a grant. */
	signedIn: boolean;
	/** Called with the grant and the accesses it covers when a sign-in completes. */
	onSignedIn: (result: ISignInResult) => void;
	/** Disabled state (a connection the caller may only view). */
	disabled?: boolean;
}

// =============================================================================
// Helpers
// =============================================================================

/** The provider's mark for the button (inline, no external asset). */
function ProviderMark({ type }: { type: SignInType }): ReactElement {
	if (type === 'microsoft') {
		return (
			<svg style={styles.mark} viewBox="0 0 21 21" aria-hidden="true">
				<rect x="1" y="1" width="9" height="9" fill="#F25022" />
				<rect x="11" y="1" width="9" height="9" fill="#7FBA00" />
				<rect x="1" y="11" width="9" height="9" fill="#00A4EF" />
				<rect x="11" y="11" width="9" height="9" fill="#FFB900" />
			</svg>
		);
	}
	return (
		<svg style={styles.mark} viewBox="0 0 24 24" aria-hidden="true">
			<path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.4h6.5c-.3 1.5-1.1 2.8-2.4 3.6v3h3.9c2.3-2.1 3.5-5.2 3.5-8.7z" />
			<path fill="#34A853" d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3c-1.1.7-2.5 1.2-4.1 1.2-3.1 0-5.8-2.1-6.7-5H1.3v3.1C3.3 21.3 7.3 24 12 24z" />
			<path fill="#FBBC05" d="M5.3 14.3c-.2-.7-.4-1.5-.4-2.3s.1-1.6.4-2.3V6.6H1.3C.5 8.2 0 10 0 12s.5 3.8 1.3 5.4l4-3.1z" />
			<path fill="#EA4335" d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4C17.9 1.2 15.2 0 12 0 7.3 0 3.3 2.7 1.3 6.6l4 3.1c.9-2.9 3.6-4.9 6.7-4.9z" />
		</svg>
	);
}

/**
 * The broker URL a sign-in starts at.
 *
 * @param root - The broker's root.
 * @param type - The sign-in type.
 * @param scopes - The provider scopes to ask for.
 * @param returnUrl - Where the broker returns.
 * @param state - The sign-in's state ({@link signInState}).
 * @returns The URL.
 */
export function signInUrl(root: string, type: SignInType, scopes: readonly string[], returnUrl: string, state: string): string {
	const url = new URL(`${root}/${type}`);
	// The broker's own parameters: a connection's sign-in carries no node config. Its node_id is the sign-in's
	// state, which the broker echoes inside the state of its return
	url.searchParams.set('service', '{}');
	url.searchParams.set('node_id', state);
	url.searchParams.set('type', 'user');
	url.searchParams.set('baseURL', returnUrl);
	url.searchParams.set('scope', scopes.join(' '));
	return url.toString();
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the sign-in button, or the signed-in state with "Sign in again".
 *
 * @param props - {@link ISignInControlProps}.
 * @returns The control.
 */
export default function SignInControl({ type, allowed, signedIn, onSignedIn, disabled }: ISignInControlProps): ReactElement {
	const { oauth2RootUrl, oauthReturnUrl, onOpenExternal } = useOAuthEnv();
	const [waiting, setWaiting] = useState(false);
	const [error, setError] = useState<string | null>(null);

	// The sign-in in progress: its state, the scopes it asked for, its window, its poll, its deadline, and its
	// listener for a host's delivery
	const pending = useRef<{
		state: string;
		scopes: readonly string[];
		popup: Window | null;
		timer: ReturnType<typeof setInterval> | null;
		deadline: ReturnType<typeof setTimeout>;
		stop: () => void;
	} | null>(null);

	const finish = useCallback(() => {
		const current = pending.current;
		pending.current = null;
		if (current) {
			if (current.timer) clearInterval(current.timer);
			clearTimeout(current.deadline);
			current.stop();
			try {
				current.popup?.close();
			} catch {
				// A window the browser has already closed
			}
		}
		setWaiting(false);
	}, []);

	// Nothing of a sign-in outlives the control
	useEffect(() => finish, [finish]);

	// Where the sign-in returns: this app's own address; a host with a deep link names its own
	const base = typeof window !== 'undefined' ? window.location.origin + window.location.pathname : '';
	const returnUrl = (oauthReturnUrl || base).replace('/auth/vscode/google', `/auth/vscode/${type}`);
	const origin = returnOrigin(returnUrl);

	// What the connection allows now: an access taken away while the sign-in waits is not handed back
	const allowedNow = useRef(allowed);
	allowedNow.current = allowed;

	const receive = useCallback(
		(params: SignInReturn) => {
			// A return that does not echo this sign-in's state is not its own: dropped, and the sign-in waits on
			if (!pending.current || !isReturnFor(params, pending.current.state)) return;
			const { scopes } = pending.current;
			finish();
			try {
				onSignedIn(signInResult(params, type, allowedNow.current, oauth2RootUrl, scopes));
				setError(null);
			} catch (failure) {
				setError(failure instanceof Error ? failure.message : String(failure));
			}
		},
		[finish, oauth2RootUrl, onSignedIn, type]
	);

	const signIn = useCallback(() => {
		if (!oauth2RootUrl || pending.current) return;
		const scopes = requestedScopes(type, allowed);
		if (scopes.length === 0) {
			setError('Allow at least one access before signing in: the sign-in asks for exactly what the connection allows.');
			return;
		}
		setError(null);
		const state = signInState();
		const target = signInUrl(oauth2RootUrl, type, scopes, returnUrl, state);

		// The wait, and the state with it, ends when no return has come in time
		const expire = () => {
			finish();
			setError(waitedTooLong(origin));
		};

		const stop = onSignInReturn(receive);
		if (onOpenExternal) {
			// The system browser: the host hands the return over (deliverSignInReturn)
			pending.current = { state, scopes, popup: null, timer: null, deadline: setTimeout(expire, WAIT_MS), stop };
			setWaiting(true);
			onOpenExternal(target);
			return;
		}
		const popup = window.open(target, WINDOW_NAME, WINDOW_FEATURES);
		if (!popup) {
			stop();
			setError('The sign-in window was blocked: allow pop-ups for this site and try again.');
			return;
		}
		const timer = setInterval(() => {
			// Closed with no return: by the person, or after the broker refused the sign-in in its window
			if (popup.closed) {
				finish();
				setError(closedWithoutReturn(origin));
				return;
			}
			let href = '';
			try {
				// Another origin's page (the provider's) cannot be read: only this app's own address can
				href = popup.location.href;
			} catch {
				return;
			}
			const params = returnFromUrl(href);
			if (!params) return;
			if (isReturnFor(params, state)) {
				receive(params);
			} else {
				// The window came back to this app with a return that is not this sign-in's: nothing is taken
				finish();
				setError(NOT_THIS_SIGN_IN);
			}
		}, POLL_MS);
		pending.current = { state, scopes, popup, timer, deadline: setTimeout(expire, WAIT_MS), stop };
		setWaiting(true);
	}, [allowed, finish, oauth2RootUrl, onOpenExternal, origin, receive, returnUrl, type]);

	const unavailable = !oauth2RootUrl;
	// Known before the click, from the two addresses alone: the hosted broker takes no local address
	const refused = !unavailable && brokerRefusesReturn(oauth2RootUrl, returnUrl);
	return (
		<div>
			<div style={styles.row}>
				{signedIn && !waiting && (
					<span style={styles.status}>
						<ProviderMark type={type} />
						Signed in
					</span>
				)}
				{waiting && <span style={styles.status}>Waiting for {PROVIDER_NAME[type]}…</span>}
				{waiting ? (
					<Button variant="ghost" small onClick={finish}>
						Cancel
					</Button>
				) : (
					<Button variant={signedIn ? 'ghost' : 'secondary'} small={signedIn} onClick={signIn} disabled={disabled || unavailable} title={unavailable ? 'Sign-in is not available in this host' : undefined}>
						{!signedIn && <ProviderMark type={type} />}
						{signedIn ? 'Sign in again' : SIGN_IN_LABEL[type]}
					</Button>
				)}
			</div>
			{refused && !waiting && !error && <div style={styles.note}>{localAddressNote(origin)}</div>}
			{error && (
				<div role="alert" style={styles.error}>
					{error}
				</div>
			)}
		</div>
	);
}
