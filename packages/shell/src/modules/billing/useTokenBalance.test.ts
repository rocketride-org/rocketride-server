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
 * node:test suite for the org's token balance as the sign-in reply carries
 * it. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type React from 'react';
import { shallow } from '../../util/testShallow';
import type { CreditBalance } from './types';
import { useTokenBalance } from './useTokenBalance';

test("a reply whose wallet could not be read keeps the org's last balance; with none known it is 0", () => {
	type Reply = { credits: CreditBalance; orgId: string };
	const wallet = (balances: Record<string, number>): CreditBalance => ({ balances }) as unknown as CreditBalance;
	const balance = shallow<Reply>(((reply: Reply) => useTokenBalance(reply.credits, reply.orgId)) as unknown as (reply: Reply) => React.ReactElement, { credits: wallet({}), orgId: 'org-wallet' });
	const read = (reply: Partial<Reply>): number => balance.render(reply) as unknown as number;

	assert.equal(read({}), 0);
	assert.equal(read({ credits: wallet({ tokens: 13580 }) }), 13580);
	assert.equal(read({ credits: wallet({}) }), 13580);
	assert.equal(read({ orgId: 'org-other' }), 0);
});
