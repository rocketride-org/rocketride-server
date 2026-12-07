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
 * Types of the doors' on-demand Test (`rrext_doors_probe`, R7 B17).
 */

/** The door a probe tests: the database, vector or graph door of the RocketRide cloud database nodes. */
export type DoorKind = 'database' | 'vector' | 'graph';

/** What a probe asks: the door, the scope word as the node's settings hold it, and (the graph door) the graph. */
export interface DoorProbeParams {
	/** The door to test. */
	door: DoorKind;
	/** The scope word (`@org`, `@team`, `@me`, `@<team name>`, or empty for the caller's own); omitted, the server's default, `@org`. */
	scope?: string;
	/** The graph whose existence the graph door checks; absent, none is checked. */
	graph?: string;
}

/** One check of a probe, in order: the reach, then pgvector or Apache AGE, then the graph. */
export interface DoorProbeRow {
	/** The scope word the check ran for. */
	scope?: string;
	/** Whether it passed. */
	ok: boolean;
	/** What it found, in words a person reads; never a DSN, host, address, port, role or database name. */
	message: string;
}

/**
 * The result of a probe: the shape of a credential's test (`CredentialTestResult`),
 * so the same view shows either.
 */
export interface DoorProbeResult {
	/** Whether every check passed (no verdict when `available` is false). */
	ok: boolean;
	/** False only when the server runs no doors listener; absent counts as available. */
	available?: boolean;
	/** A one-line summary in words a person reads. */
	message?: string;
	/** One per check, in order. */
	results?: DoorProbeRow[];
}
