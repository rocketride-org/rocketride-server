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

/**
 * useTokenBalance: the org's token balance as the sign-in reply carries it.
 * An org's balance, once on record, stays on record, so a later reply
 * without it is one whose wallet could not be read (the server still answers
 * the sign-in): the last balance the org's replies carried stands.
 */

import { useEffect } from 'react';
import { TOKEN_RESOURCE } from '../account/components/billingReads';
import type { CreditBalance } from './types';

/** The last token balance a reply carried for each org. */
const lastTokens = new Map<string, number>();

/**
 * The org's token balance: the net balance of the token resource.
 *
 * @param credits - The sign-in reply's credits, when it carries them.
 * @param orgId - The org the reply is for.
 * @returns The balance; the last one known, or 0, when the reply carries none; below 0 when the org owes tokens.
 */
export function useTokenBalance(credits: CreditBalance | null | undefined, orgId: string): number {
	const tokens = credits?.balances?.[TOKEN_RESOURCE];
	useEffect(() => {
		if (typeof tokens === 'number') lastTokens.set(orgId, tokens);
	}, [tokens, orgId]);
	return typeof tokens === 'number' ? tokens : (lastTokens.get(orgId) ?? 0);
}
