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
 * Doors API namespace for the RocketRide TypeScript SDK.
 *
 * The RocketRide cloud database nodes (rocketride_sql, rocketride_vector,
 * rocketride_graph) hold no connection: the server reaches each scope's
 * database for them through its doors (R7). This namespace asks the server to
 * test one door for the signed-in person, on demand: whether the scope's
 * database can be reached, has what the door needs (pgvector, Apache AGE) and,
 * for the graph door, holds the graph. It never runs at save or validate.
 */

import type { RocketRideClient } from './client.js';
import type { DoorProbeParams, DoorProbeResult } from './types/doors.js';

// =============================================================================
// DOORS API CLASS
// =============================================================================

/**
 * Typed wrapper around the `rrext_doors_probe` DAP command.
 */
export class DoorsApi {
	/** @param client - The parent RocketRideClient that owns this namespace. */
	constructor(private client: RocketRideClient) {}

	/**
	 * Tests one door for the signed-in person: the scope word is resolved as
	 * their own request (their personal database, home team, org or a team they
	 * are a member of), the target authorized, and the checks run once.
	 *
	 * @param params - The door, the scope word and, for the graph door, the graph.
	 * @returns One row per check in order (reach, then pgvector or Apache AGE, then
	 *          the graph), and `ok` when all passed; a refused scope is one failing row.
	 *          `available: false` when the server runs no doors listener.
	 */
	async probe(params: DoorProbeParams): Promise<DoorProbeResult> {
		// An omitted scope (undefined or null) is left out, so the server's default (@org) applies, as the Python
		// SDK leaves None out: the server refuses scope: null. An empty one is sent as given
		return this.client.call<DoorProbeResult>('rrext_doors_probe', {
			door: params.door,
			...(params.scope != null ? { scope: params.scope } : {}),
			...(params.graph ? { graph: params.graph } : {}),
		});
	}
}
