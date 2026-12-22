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

// =============================================================================
// CONNECTION CONSENT — the screens' data access: the SDK's `client.consent`
// =============================================================================
//
// The consent dialog and the allowed list call the five `rrext_consent`
// subcommands through the realm's connected client, for the caller. Tests
// hand the screens a recording stand-in of the same shape.
// =============================================================================

import type { ConsentApi } from 'rocketride';
import { ConnectionManager } from '../../connection/connection';

/** The `client.consent` calls the screens make. */
export type IConsentApi = Pick<ConsentApi, 'answer' | 'request' | 'list' | 'revoke' | 'refuse'>;

/**
 * The realm's connected client's consent calls.
 *
 * @returns `client.consent`, or null while not connected.
 */
export function realmConsentApi(): IConsentApi | null {
	const manager = ConnectionManager.getInstance();
	const client = manager.isConnected() ? manager.getClient() : null;
	return client ? client.consent : null;
}
