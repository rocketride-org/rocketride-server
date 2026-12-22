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
// PUBLISH CHECK HOST — what a DEPLOY screen's host gives the Publish dialog
// =============================================================================

/**
 * The host's half of the publish check, with the SDK's types alone. It sits
 * apart from the check's words (`publishCheck.ts`, which reads the shell's
 * connection context) because the App Builder's host contract carries it, and
 * the VS Code extension host reads that contract without the shell.
 */

import type { ConnectionUse, PublicationUses } from 'rocketride';

/** What a DEPLOY screen's host gives the Publish dialog to check a publish before it runs. */
export interface IPublishCheckHost {
	/**
	 * What publishing a version to an audience would answer of the connections; changes nothing.
	 *
	 * @param version - The registry version.
	 * @param target - The audience, as the publish takes it.
	 * @returns The server's answer.
	 */
	uses(version: number, target: string): Promise<PublicationUses>;
	/**
	 * Opens the node a use names, where the person can choose another connection for it.
	 * Absent: the dialog offers no "Choose another…".
	 *
	 * @param use - The use (its `node`, and its `pipe` on an app).
	 */
	openNode?(use: ConnectionUse): void;
	/**
	 * Whether the pipeline open now has the node a use names. A node it lacks
	 * is in the published version only: the dialog says so in place of
	 * "Choose another…". Absent: every node is taken to be there.
	 *
	 * @param use - The use (its `node`, and its `pipe` on an app).
	 * @returns True when the node is there.
	 */
	hasNode?(use: ConnectionUse): boolean;
}
