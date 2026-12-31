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
import { Sequelize, DataTypes, Transaction } from 'sequelize';
import { DatabaseApi } from '../src/client/database';

/** What the fake node answers a statement, standalone or on a pipe. */
function answer(sql: string): { rows: Record<string, unknown>[]; affected_rows: number } {
	// Sequelize issues SHOW SERVER_VERSION on first connection to check pg version
	if (/^\s*SHOW\s+SERVER_VERSION\s*$/i.test(sql)) return { rows: [{ server_version: '14.0.0' }], affected_rows: 0 };
	if (/^\s*SELECT/i.test(sql)) return { rows: [{ id: 1, v: 'a' }], affected_rows: 0 };
	return { rows: [], affected_rows: 1 };
}

/**
 * A fake client: standalone tool calls on `tool`, and pipes that record the tool calls sent on them.
 *
 * @returns The client and every pipe it opened.
 */
function fakeClient() {
	const pipes: Array<{ calls: Array<{ tool: string; input: Record<string, unknown> }>; closes: number }> = [];
	const tool = jest.fn(async (o: any) => answer(o.input?.sql ?? ''));
	const pipe = jest.fn(async () => {
		// Each pipe records its tool calls and its closes
		const record = { calls: [] as Array<{ tool: string; input: Record<string, unknown> }>, closes: 0 };
		pipes.push(record);
		return {
			open: async () => undefined,
			tool: async (name: string, _nodeId: string, input: Record<string, unknown>) => {
				record.calls.push({ tool: name, input });
				return name === 'execute' ? answer(String(input.sql ?? '')) : { ok: true };
			},
			close: async () => {
				record.closes += 1;
				return {};
			},
		};
	});
	return { client: { tool, pipe } as any, tool, pipes };
}

describe('client.database.sequelize()', () => {
	it('runs findAll through standalone statements, without a pipe', async () => {
		const { client, tool, pipes } = fakeClient();
		const db = new DatabaseApi(client);
		const sq = db.sequelize({ Sequelize, token: 'tok', nodeId: 'n1' });
		const M = sq.define('M', { v: DataTypes.STRING }, { tableName: 't', timestamps: false });
		const rows = await M.findAll();
		expect(tool).toHaveBeenCalled();
		expect(pipes).toHaveLength(0);
		expect(rows[0].get('v')).toBe('a');
	});

	it('runs a transaction on one pipe: begin, the insert, commit, then the close', async () => {
		const { client, pipes } = fakeClient();
		const db = new DatabaseApi(client);
		const sq = db.sequelize({ Sequelize, token: 'tok', nodeId: 'n1' });
		const M = sq.define('M', { v: DataTypes.STRING }, { tableName: 't', timestamps: false });
		await sq.transaction(async (t: Transaction) => {
			await M.create({ v: 'x' }, { transaction: t });
		});
		expect(pipes).toHaveLength(1);
		const tools = pipes[0].calls.map((c) => c.tool);
		expect(tools[0]).toBe('begin');
		expect(tools[tools.length - 1]).toBe('commit');
		expect(pipes[0].calls.some((c) => c.tool === 'execute' && /INSERT INTO/i.test(String(c.input.sql)))).toBe(true);
		expect(pipes[0].closes).toBe(1);
		// No call carries a session id
		expect(pipes[0].calls.every((c) => !('session_id' in c.input))).toBe(true);
	});

	it('rolls the pipe back and closes it when the transaction callback throws', async () => {
		const { client, pipes } = fakeClient();
		const db = new DatabaseApi(client);
		const sq = db.sequelize({ Sequelize, token: 'tok', nodeId: 'n1' });
		await expect(
			sq.transaction(async () => {
				throw new Error('boom');
			})
		).rejects.toThrow('boom');
		expect(pipes).toHaveLength(1);
		const tools = pipes[0].calls.map((c) => c.tool);
		expect(tools[0]).toBe('begin');
		expect(tools[tools.length - 1]).toBe('rollback');
		expect(tools).not.toContain('commit');
		expect(pipes[0].closes).toBe(1);
	});

	it('does not send Sequelize multi-statement connection-setup SET batch and keeps standardConformingStrings', async () => {
		const { client, tool } = fakeClient();
		const db = new DatabaseApi(client);
		const sq = db.sequelize({
			Sequelize,
			token: 'tok',
			nodeId: 'n1',
			sequelizeOptions: { dialectOptions: { application_name: 'qa', clientMinMessages: undefined } },
		});
		const [rows] = await sq.query("SELECT 'C:\\', :x AS x", { replacements: { x: 1 } });
		expect(rows).toEqual([{ id: 1, v: 'a' }]);
		const sqls = tool.mock.calls.map((c: any[]) => String(c[0]?.input?.sql ?? ''));
		expect(sqls.some((s) => /^\s*SET\b/i.test(s))).toBe(false);
		expect(sqls.every((s) => s.replace(/;\s*$/, '').split(';').length === 1)).toBe(true);
		expect(sqls).toContain("SELECT 'C:\\', 1 AS x");
		await sq.close();
	});
});
