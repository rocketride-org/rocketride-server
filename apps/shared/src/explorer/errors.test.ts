// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer errors — each failure maps to one kind and one sentence, and
 * failureOf keeps its message and code.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { CommandException } from 'rocketride';
import { ExplorerToolError, checkValidFlag, describeError } from './errors';
import { failureOf } from './pipe/send';

/** A thrown SDK exception: an Error carrying the server's code. */
const coded = (code: string, message = `${code} happened`): Error => Object.assign(new Error(message), { code });

describe('describeError', () => {
	const cases: Array<[string, unknown, string, RegExp]> = [
		['an SDK exception without a code', new CommandException({ message: 'syntax error near MATCH' }), 'raised', /refused the call/],
		['a non-Error', 'socket closed', 'raised', /refused the call/],
		['TASK_NOT_REGISTERED', coded('TASK_NOT_REGISTERED'), 'unavailable', /not running/],
		['TASK_VERSION_MISMATCH', coded('TASK_VERSION_MISMATCH'), 'upgrade', /upgrade/],
		['a tool the node lacks', new CommandException({ message: 'No handler found for tool "read_query" on node "neo4j_1"' }), 'upgrade', /upgrade/],
		['TRANSACTION_NOT_COMMITTED', coded('TRANSACTION_NOT_COMMITTED'), 'raised', /^Nothing was saved/],
		['an invalid answer', new ExplorerToolError({ kind: 'invalid', tool: 'read_query', message: 'Write clauses are refused' }), 'invalid', /refused the query/],
		['a stale answer', new ExplorerToolError({ kind: 'stale', tool: 'read_query', message: 'superseded' }), 'stale', /newer request/],
	];
	for (const [name, thrown, kind, sentence] of cases) {
		it(`maps ${name} to ${kind}`, () => {
			const failure = describeError(thrown);
			assert.equal(failure.kind, kind);
			assert.match(failure.sentence, sentence);
			assert.equal(failure.message, thrown instanceof Error ? thrown.message : String(thrown));
		});
	}
});

describe('failureOf', () => {
	it('keeps the message and code, and adds the kind and sentence', () => {
		assert.deepEqual(failureOf(coded('TASK_STOPPED', 'The task is stopping')), {
			message: 'The task is stopping',
			code: 'TASK_STOPPED',
			kind: 'unavailable',
			sentence: 'The pipeline is not running, so the node cannot answer.',
		});
		// The SDK's own transport failures are bare Errors (DAPClient.ts, DAPBase.ts).
		assert.deepEqual(failureOf(new Error('Disconnected')), { message: 'Disconnected', kind: 'timeout', sentence: 'The server did not answer: the connection failed or the wait ran out.' });
		assert.equal(failureOf(new Error('Connection closed unexpectedly')).kind, 'timeout');
		// Any other bare Error is the call's own failure, not a lost connection.
		assert.equal(failureOf(new Error('Server info request failed')).kind, 'raised');
	});
});

describe('checkValidFlag', () => {
	it('fails valid: false with a blank error', () => {
		assert.equal(checkValidFlag({ valid: false, error: '  ' }, 'read_query')?.kind, 'invalid');
	});

	it('passes a prose answer, and calls a non-object malformed', () => {
		assert.equal(checkValidFlag({ valid: false, answer: 'No such data.' }, 'get_query'), null);
		assert.equal(checkValidFlag(null, 'read_query')?.kind, 'malformed');
		assert.equal(checkValidFlag([], 'read_query')?.kind, 'malformed');
	});
});
