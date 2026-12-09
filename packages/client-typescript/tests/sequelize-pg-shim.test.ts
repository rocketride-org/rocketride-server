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

import { describe, it, expect, jest } from '@jest/globals';
import type { DatabaseLike } from '../src/client/database';
import { makePgShim } from '../src/client/database/sequelize/pg-shim';

// Object-mode call shape the shim uses (DatabaseLike['query'] is overloaded,
// which jest.fn cannot infer; the shim never passes rowMode).
type DbQuery = (options: { token: string; sql: string; nodeId?: string; params?: unknown[] }) => Promise<{ rows: Record<string, unknown>[]; affected_rows: number }>;

function ctx() {
	const query = jest.fn<DbQuery>(async (_opts) => ({ rows: [{ v: 'a' }], affected_rows: 0 }));
	return { db: { query } as unknown as DatabaseLike, token: 'tok', nodeId: 'n1', _query: query };
}

/** Let the shim's callback-form promises settle: a statement runs in its turn on the connection's queue. */
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe('pg-shim Client (no transaction)', () => {
	// -------------------------------------------------------------------------
	// Core query forwarding (from task-A2-brief)
	// -------------------------------------------------------------------------

	it('forwards a plain query and maps the result', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.connect();
		const res = await client.query('SELECT v FROM t');
		expect(c._query).toHaveBeenCalledWith({ token: 'tok', sql: 'SELECT v FROM t', nodeId: 'n1' });
		expect(res.rows).toEqual([{ v: 'a' }]);
		expect(res.command).toBe('SELECT');
		await client.end();
	});

	it('forwards bind values as params', async () => {
		const c = ctx();
		const { Client } = makePgShim(c);
		const client = new Client({});
		await client.query({ text: 'INSERT INTO t (v) VALUES ($1)', values: ['x'] });
		expect(c._query).toHaveBeenCalledWith({
			token: 'tok',
			sql: 'INSERT INTO t (v) VALUES ($1)',
			nodeId: 'n1',
			params: ['x'],
		});
	});

	it('derives rowCount from affected_rows for writes', async () => {
		const c = ctx();
		(c._query as jest.MockedFunction<DbQuery>).mockResolvedValueOnce({ rows: [], affected_rows: 3 });
		const { Client } = makePgShim(c);
		const client = new Client({});
		const res = await client.query('DELETE FROM t');
		expect(res.rowCount).toBe(3);
		expect(res.command).toBe('DELETE');
	});

	it('falls back to rows.length for rowCount when affected_rows is 0', async () => {
		const c = ctx();
		(c._query as jest.MockedFunction<DbQuery>).mockResolvedValueOnce({ rows: [{ id: 1 }, { id: 2 }], affected_rows: 0 });
		const { Client } = makePgShim(c);
		const client = new Client({});
		const res = await client.query('SELECT id FROM t');
		expect(res.rowCount).toBe(2);
		expect(res.command).toBe('SELECT');
	});

	// -------------------------------------------------------------------------
	// Module-level exports (A0 spike: Sequelize reads these off dialectModule)
	// -------------------------------------------------------------------------

	it('makePgShim exports types with getTypeParser, setTypeParser, arrayParser', () => {
		const c = ctx();
		const shim = makePgShim(c);
		expect(typeof shim.types.getTypeParser).toBe('function');
		expect(typeof shim.types.setTypeParser).toBe('function');
		expect(shim.types.arrayParser).toBeDefined();
		expect(typeof shim.types.arrayParser.create).toBe('function');
		// getTypeParser returns an identity parser
		const parser = shim.types.getTypeParser(0);
		expect(parser('hello')).toBe('hello');
		// arrayParser.create returns object with parse
		const ap = shim.types.arrayParser.create('anything');
		expect(ap.parse('val')).toBe('val');
	});

	it('escapeIdentifier wraps in double-quotes and escapes internal quotes', () => {
		const c = ctx();
		const shim = makePgShim(c);
		expect(shim.escapeIdentifier('myTable')).toBe('"myTable"');
		expect(shim.escapeIdentifier('my"Table')).toBe('"my""Table"');
	});

	it('escapeLiteral wraps in single-quotes and escapes single-quotes', () => {
		const c = ctx();
		const shim = makePgShim(c);
		expect(shim.escapeLiteral("it's")).toBe("'it''s'");
		expect(shim.escapeLiteral('hello')).toBe("'hello'");
	});

	// -------------------------------------------------------------------------
	// Config-object query form: query({text, values}, cb?)
	// -------------------------------------------------------------------------

	it('query({text, values}, cb) invokes cb with result', async () => {
		const c = ctx();
		(c._query as jest.MockedFunction<DbQuery>).mockResolvedValueOnce({ rows: [], affected_rows: 5 });
		const { Client } = makePgShim(c);
		const client = new Client({});
		let cbResult: unknown;
		const returnVal = (client as any).query({ text: 'UPDATE t SET v=$1 WHERE id=$2', values: ['y', 2] }, (err: unknown, res: unknown) => {
			cbResult = res;
		});
		expect(returnVal).toBeUndefined();
		await flush();
		expect(c._query).toHaveBeenCalledWith({
			token: 'tok',
			sql: 'UPDATE t SET v=$1 WHERE id=$2',
			nodeId: 'n1',
			params: ['y', 2],
		});
		expect((cbResult as any).rowCount).toBe(5);
		expect((cbResult as any).command).toBe('UPDATE');
	});
});
