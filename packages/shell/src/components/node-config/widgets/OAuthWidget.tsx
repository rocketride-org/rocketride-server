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
 * OAuthWidget: an `oauth2` field, the grant of a sign-in connection (Google, Microsoft).
 *
 * The grant is set by signing in, never typed: the connection screen mounts
 * {@link SignInControl} for that. In the connection's form this field shows
 * whether the connection holds a grant, and Disconnect removes it.
 */

import { CSSProperties, ReactElement } from 'react';
import { Button } from '../../button/Button';
import { commonStyles } from '../../../themes/styles';

import type { SignInType } from '../signIn';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	status: {
		...commonStyles.textMuted,
		flex: 1,
	} as CSSProperties,
};

/** The provider's name, by type. */
const PROVIDER_NAME: Record<SignInType, string> = {
	google: 'Google',
	microsoft: 'Microsoft',
};

// =============================================================================
// Helpers
// =============================================================================

/**
 * The sign-in type an `oauth2` field is for, read from its title ("Google account").
 *
 * @param title - The property title.
 * @returns The type, or undefined when none is recognised.
 */
export function oauthProviderOf(title: string | undefined): SignInType | undefined {
	const lowered = (title ?? '').toLowerCase();
	if (lowered.includes('google')) return 'google';
	if (lowered.includes('microsoft')) return 'microsoft';
	return undefined;
}

// =============================================================================
// Props
// =============================================================================

/** Props for {@link OAuthWidget}. */
export interface IOAuthWidgetProps {
	/** The sign-in type the field holds a grant of. */
	provider: SignInType;
	/** Whether a grant is held (in the form, or securely by the connection). */
	authenticated: boolean;
	/** Removes the held grant. */
	onDisconnect: () => void;
	/** Disabled state. */
	disabled?: boolean;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the field's state.
 *
 * @param props - {@link IOAuthWidgetProps}.
 * @returns The control.
 */
export default function OAuthWidget({ provider, authenticated, onDisconnect, disabled }: IOAuthWidgetProps): ReactElement {
	if (authenticated) {
		return (
			<div style={styles.row}>
				<span style={styles.status}>Signed in with {PROVIDER_NAME[provider]}</span>
				{!disabled && (
					<Button variant="ghost" small onClick={onDisconnect}>
						Disconnect
					</Button>
				)}
			</div>
		);
	}
	return <span style={styles.status}>Not signed in: sign in with {PROVIDER_NAME[provider]} to add the grant.</span>;
}
