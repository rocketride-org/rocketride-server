/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * The service description types: a credentials block's `when`, and
 * `deprecated` on a property. Each case is checked by the compiler: a member
 * the type does not declare, or declares as another type, fails to compile
 * here.
 */

import { describe, expect, it } from '@jest/globals';
import type { ServiceCredentials, ServiceProperty } from '../src/client/types/service';

describe('service description types', () => {
	it('a credentials block carries its when', () => {
		const block: ServiceCredentials = { type: 'slack', when: { apikey: [null], mode: ['connection'] } };
		const when: Record<string, Array<string | null>> | undefined = block.when;
		expect(when).toEqual({ apikey: [null], mode: ['connection'] });
	});

	it('a property carries deprecated as a boolean', () => {
		const property: ServiceProperty = { name: 'legacyMode', deprecated: true };
		const deprecated: boolean | undefined = property.deprecated;
		expect(deprecated).toBe(true);
	});
});
