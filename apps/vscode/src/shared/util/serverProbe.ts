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
 * SERVER PROBE — what the settings pages learn about a server address before
 * anyone signs in to it.
 *
 * The probe has three outcomes, and the pages show a different sentence for
 * each, so they must not be confused:
 *
 * - The server ANSWERED the probe: its capabilities say whether it is a
 *   RocketRide Cloud server.
 * - The server REFUSED the probe command (an older server that has no public
 *   probe): it is reachable and it is not a RocketRide Cloud server.
 * - The server DID NOT ANSWER: the connection was refused or timed out, the
 *   server turned the socket away (it answers HTTP 403 when too many
 *   unauthenticated connections are open at once), or the request went
 *   unanswered. Nothing is known about the server, so this is reported as
 *   `unreachable` and never as "not a RocketRide Cloud server".
 *
 * Pure of VS Code, so src/test proves it (serverProbe.test.ts).
 */

import type { ServerProbeResult } from 'shared/ops/settingsOps';

// =============================================================================
// TYPES
// =============================================================================

/** The part of a response the probe reads (the SDK's DAPMessage satisfies it). */
export interface IProbeResponse {
	/** False when the server refused the command. */
	success?: boolean;
	/** The probe's answer. */
	body?: unknown;
}

/** The part of the SDK client the probe drives (RocketRideClient satisfies it). */
export interface IProbeClient<TMessage> {
	/** Opens an unauthenticated connection. */
	attach(uri: string, options: { timeout: number }): Promise<void>;
	/** Builds a request message. */
	buildRequest(command: string, options?: { arguments?: Record<string, unknown> }): TMessage;
	/** Sends a request and waits for its response. */
	request(message: TMessage, timeout?: number): Promise<IProbeResponse>;
	/** Closes the connection. */
	disconnect(): Promise<void>;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The unauthenticated server-metadata command. */
const PROBE_COMMAND = 'rrext_public_probe';

// =============================================================================
// THE PROBE
// =============================================================================

/**
 * The result for a server that did not answer.
 *
 * @returns A probe result marked unreachable.
 */
function unanswered(): ServerProbeResult {
	return { version: '', capabilities: [], unreachable: true };
}

/**
 * Reads the page's facts out of a probe answer.
 *
 * @param body - The response body.
 * @returns The version, capabilities and platform the server reported.
 */
function resultOf(body: unknown): ServerProbeResult {
	const fields: Record<string, unknown> = body !== null && typeof body === 'object' ? { ...body } : {};
	// The server reports its version as { version, hash, stamp }; an older one as a string
	const reported = fields.version;
	const inner = reported !== null && typeof reported === 'object' ? ('version' in reported ? reported.version : undefined) : reported;
	const capabilities = Array.isArray(fields.capabilities) ? fields.capabilities.filter((item): item is string => typeof item === 'string') : [];
	return {
		version: typeof inner === 'string' ? inner : '',
		capabilities,
		...(typeof fields.platform === 'string' ? { platform: fields.platform } : {}),
	};
}

/**
 * Probes a server address for its capabilities, without credentials.
 *
 * @param hostUrl - The address to probe.
 * @param makeClient - Builds the throwaway client for the address.
 * @param timeoutMs - How long the connection, and then the request, may take.
 * @returns What the server reported; `unreachable` when it did not answer.
 */
export async function probeServer<TMessage>(hostUrl: string, makeClient: (uri: string) => IProbeClient<TMessage>, timeoutMs: number): Promise<ServerProbeResult> {
	if (!hostUrl) return unanswered();
	const client = makeClient(hostUrl);
	try {
		// step: connect; a refusal, a timeout or a turned-away socket is no answer
		try {
			await client.attach(hostUrl, { timeout: timeoutMs });
		} catch {
			return unanswered();
		}
		// step: ask; a request that goes unanswered is no answer either
		let response: IProbeResponse;
		try {
			response = await client.request(client.buildRequest(PROBE_COMMAND, {}), timeoutMs);
		} catch {
			return unanswered();
		}
		// step: a server that refuses the command is reachable and has no cloud support
		if (response.success === false) return { version: '', capabilities: [] };
		return resultOf(response.body);
	} finally {
		await client.disconnect().catch(() => undefined);
	}
}
