// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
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
 * Which client a developer's own Play goes through.
 *
 * A pipeline's run is named `developerId.projectId.sourceId`. The server
 * takes the developer id from the caller's account, unless the request
 * comes from an app (the shell stamps the app's id on an app's client):
 * then the run is named under the app's PUBLISHER, which is what an app
 * running its own pipeline wants (the Playground, an explorer).
 *
 * The Builder is an app too, but it runs the DEVELOPER's pipeline, so its
 * Play must not be named under `rocketride.*`. It therefore goes through
 * the shell's shared client, which carries no app id, exactly as the VS
 * Code extension's Play does.
 *
 * An organization that has claimed NO developer id has no name to run
 * under, so it cannot Play: it registers first, on
 * the developer-id gate RocketRide opens with. A Play there starts nothing
 * and fails with one plain sentence (`DEVELOPER_REQUIRED_MESSAGE`), the
 * same sentence the server's refusal becomes when the host could not tell
 * beforehand. There is one behaviour for every account, and the agent's
 * `use()` has the same one.
 *
 * A Play asks for an ISOLATED run: every host adds the engine argument
 * `--isolated` to the `args` its start call sends (`withIsolation`). An
 * isolated run gets an engine of the developer's own, on which the sent
 * `threads` and `args` apply. Only the builder's Play sends it: an app
 * running its own pipeline, a restart, or the agent's tools do not.
 */

import { DEVELOPER_REQUIRED_MESSAGE, isDeveloperRequiredRefusal, lacksDeveloperId } from './developerRequired';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The engine argument a Play sends in `args` to ask the server for an isolated run. */
export const ISOLATED_ARG = '--isolated';

// =============================================================================
// TYPES
// =============================================================================

/** What a Play needs to know to start. */
export interface IPlayRequest<T, R> {
	/** The app's own client (the shell stamps the app's id on its requests). */
	appClient: T;
	/** The shell's shared client, which carries no app id; null when there is none. */
	sharedClient: T | null | undefined;
	/** The signed-in organization's developer id: '' when it has none, undefined or null when the host cannot tell. */
	developerId: string | null | undefined;
	/** Starts the run on the client it is given (the host's `use()` call). */
	start: (client: T) => Promise<R>;
}

// =============================================================================
// THE RULE
// =============================================================================

/**
 * The client a Play of the developer's own pipeline goes through.
 *
 * @param appClient - The app's own client (the shell stamps the app's id on its requests).
 * @param sharedClient - The shell's shared client, which carries no app id; null when there is none.
 * @returns The shared client; the app's client only where the shell has no shared one.
 */
export function playClientOf<T>(appClient: T, sharedClient: T | null | undefined): T {
	return sharedClient ?? appClient;
}

/**
 * The `args` a Play sends: the given ones, in their order, with
 * `--isolated` after them unless one of them already is it.
 *
 * @param args - The task arguments the host would send; none when undefined.
 * @returns A new array; the input is never changed.
 */
export function withIsolation(args?: readonly string[]): string[] {
	const sent = [...(args ?? [])];
	if (!sent.includes(ISOLATED_ARG)) sent.push(ISOLATED_ARG);
	return sent;
}

/**
 * Play the developer's own pipeline.
 *
 * - An organization the host KNOWS has no developer id: nothing is asked
 *   of the server, nothing starts, and the Play fails with
 *   `DEVELOPER_REQUIRED_MESSAGE`.
 * - Otherwise the run starts through the shared client. If the server
 *   refuses it for want of a developer id (the host could not tell, or the
 *   account changed), it fails with the same sentence.
 * - Any other failure is the caller's to show: it is thrown as it came.
 *
 * @param request - See {@link IPlayRequest}.
 * @returns What `start` resolved to.
 * @throws An Error with `DEVELOPER_REQUIRED_MESSAGE` when the organization has no developer id; any other failure as it came.
 */
export async function play<T, R>(request: IPlayRequest<T, R>): Promise<R> {
	// Step 1: no id, no run: nothing started
	if (lacksDeveloperId(request.developerId)) throw new Error(DEVELOPER_REQUIRED_MESSAGE);

	// Step 2: the developer's own run, through the client that stamps no app id
	try {
		return await request.start(playClientOf(request.appClient, request.sharedClient));
	} catch (err) {
		// Step 3: the server's own "no developer id" is the same sentence
		if (isDeveloperRequiredRefusal(err)) throw new Error(DEVELOPER_REQUIRED_MESSAGE);
		throw err;
	}
}
