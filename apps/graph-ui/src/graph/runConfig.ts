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
// GRAPH — RUN HOOKS (read_query on the shared statement runner)
// =============================================================================
//
// What Graph decides for the shared runner: a run is one read_query call,
// and read_query reports a refusal or a Cypher error as a value (`valid:
// false`), so `execute` throws it as an `invalid` failure; only a transport
// failure throws on its own. An invalid failure shows the node's sentence;
// any other kind shows its sentence from shared/explorer errors.
// =============================================================================

import { checkValidFlag, describeError } from 'shared/explorer';
import type { ExplorerErrorKind, IBatchHooks, IFailureNotice, IStatementRunBase } from 'shared/explorer';
import type { GraphSession, ReadQueryResult } from '../connect/types';

/** One read_query run. */
export interface IGraphRun extends IStatementRunBase {
	/** The Cypher sent. */
	cypher: string;
	/** The node's answer, once it answered. */
	reply?: ReadQueryResult;
}

/** A failed run, with its kind so the view knows a refusal from a transport failure. */
export interface IGraphFailureNotice extends IFailureNotice {
	kind: ExplorerErrorKind;
}

/**
 * The runner hooks for one session.
 *
 * @param session - The endpoint's session, or null while not connected.
 * @returns The hooks.
 */
export function graphRunHooks(session: Pick<GraphSession, 'readQuery'> | null): IBatchHooks<IGraphRun, ReadQueryResult, IGraphFailureNotice> {
	return {
		initRun: (target, index) => ({
			index,
			kind: 'read',
			verb: (target.text.trim().split(/\s+/)[0] ?? '').toUpperCase(),
			cypher: target.text,
			outcome: 'pending',
		}),
		execute: async (run) => {
			if (!session) throw new Error('Not connected to a server.');
			const reply = await session.readQuery(run.cypher);
			const failure = checkValidFlag(reply, 'read_query');
			if (failure) throw failure;
			return reply;
		},
		settle: (_run, reply) => ({ outcome: 'rows', rowCount: Array.isArray(reply.rows) ? reply.rows.length : 0, reply }),
		describeFailure: (message, error) => {
			const { kind, sentence } = describeError(error);
			return { kind, headline: kind === 'invalid' ? message : sentence, verbatim: message };
		},
	};
}
