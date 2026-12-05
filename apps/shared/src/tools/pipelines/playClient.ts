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
 * One case keeps the app's own client: an account whose organization has
 * claimed NO developer id. The server refuses an unstamped run from it
 * ("Running a pipeline requires a registered developer id"), and before
 * this rule such an account could Play (its runs lived under the app's
 * publisher). Nothing is taken from it: it keeps running that way until
 * it claims an id.
 */

// =============================================================================
// THE RULE
// =============================================================================

/**
 * The client a Play of the developer's own pipeline goes through.
 *
 * @param appClient - The app's own client (the shell stamps the app's id on its requests).
 * @param sharedClient - The shell's shared client, which carries no app id; null when there is none.
 * @param developerId - The signed-in organization's developer id; empty or null when it has claimed none.
 * @returns The shared client when the account has a developer id and the shell has a shared client; the app's client otherwise.
 */
export function playClientOf<T>(appClient: T, sharedClient: T | null | undefined, developerId: string | null | undefined): T {
	return developerId && sharedClient ? sharedClient : appClient;
}
