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
// SQL — EXECUTE GATE (connections whose node refuses `execute`)
// =============================================================================
//
// The store lives in shared/explorer. SQL learns with ALLOW_EXECUTE_OFF_TEXT
// as the reason, so Run, Run all, Explain and Apply say it while the
// connection's node refuses `execute`, until the state is cleared (Try again
// on the warning, or Refresh Schema).
// =============================================================================

import { clearExecuteOff, learnExecuteOff as learn } from 'shared/explorer';
import type { SqlSession } from '../connect';
import { refreshSchema } from '../schema/schemaStore';
import { ALLOW_EXECUTE_OFF_TEXT } from './failure';

export { clearExecuteOff, executeGate, gatedControl, subscribeExecuteGate, useExecuteGate } from 'shared/explorer';
export type { ExecuteGate, GatedControl } from 'shared/explorer';

/**
 * Mark a connection as execute-off when a failure says so.
 *
 * @param key - The endpoint key.
 * @param message - The failed call's error text.
 * @returns True when the message was the node's `allow_execute` refusal.
 */
export function learnExecuteOff(key: string, message: string): boolean {
	return learn(key, message, ALLOW_EXECUTE_OFF_TEXT);
}

/**
 * The Refresh Schema action: re-read the schema and forget a learned refusal,
 * since the user may have turned `allow_execute` on in the meantime.
 *
 * @param session - The connection's session.
 * @returns A promise that settles once the fresh read has landed.
 */
export function refreshSchemaAndRecheck(session: SqlSession): Promise<void> {
	clearExecuteOff(session.endpoint.key);
	return refreshSchema(session, { fresh: true });
}
