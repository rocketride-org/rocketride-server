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
 * A sign-in's return, handed over by the host.
 *
 * A sign-in connection signs in on the connection screen (the shell's
 * `SignInControl`), which on the web reads the broker's return from the
 * sign-in window itself. VS Code cannot receive a web redirect: its host
 * intercepts the broker's deep link and pushes the tokens down as
 * `pendingOAuthTokens`. This hook hands them to the sign-in waiting for them
 * and clears them, so they are delivered once.
 */

import { useEffect } from 'react';
import { deliverSignInReturn } from 'shell';

/** The broker's return as the VS Code host pushes it down. */
export interface IPendingSignIn {
	/** JSON string of the tokens the broker returned. */
	tokens: string;
	/** The broker's `state`. */
	state: string;
}

/**
 * Hand the host's pending sign-in return to the sign-in waiting for it, then clear it.
 *
 * @param pending - The return the host holds, if any.
 * @param clear - Clears it at the host.
 */
export function useSignInReturns(pending: IPendingSignIn | undefined, clear: (() => void) | undefined): void {
	useEffect(() => {
		if (!pending) return;
		deliverSignInReturn({ tokens: pending.tokens, state: pending.state });
		clear?.();
	}, [pending, clear]);
}
