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
// SAFETY — unit tests for the per-connection safety level
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { batchSafety, confirmMessage, readSafetyLevel, useSafetyLevel } from '../src/sql/safety';
import type { SafetyLevel } from '../src/sql/safety';

/** Whether the level asks before running `sql`. */
const asks = (level: SafetyLevel, sql: string, dialect: 'postgres' | 'mysql' = 'postgres'): boolean => confirmMessage(level, sql, dialect) !== null;

describe('readSafetyLevel', () => {
	it('keeps a stored false off, reads the levels as stored, and anything else as default', () => {
		assert.equal(readSafetyLevel(false), 'off');
		assert.equal(readSafetyLevel('off'), 'off');
		assert.equal(readSafetyLevel('strict'), 'strict');
		for (const stored of [true, undefined]) assert.equal(readSafetyLevel(stored), 'default', String(stored));
	});
});

describe('confirmMessage', () => {
	it('strict confirms every write and schema change, and no read', () => {
		assert.equal(asks('strict', 'INSERT INTO t VALUES (1)'), true);
		assert.equal(asks('strict', 'CREATE TABLE t (id int)'), true);
		assert.equal(asks('strict', 'SELECT 1'), false);
	});

	it('strict confirms statements it cannot tell are reads, except session statements', () => {
		assert.equal(asks('strict', 'DO $$ BEGIN DELETE FROM orders; END $$'), true);
		for (const sql of ['SET search_path TO app', 'BEGIN', '-- note']) {
			assert.equal(asks('strict', sql), false, sql);
		}
		for (const sql of ['RESET MASTER', 'SET GLOBAL autocommit = 0', 'SET\n GLOBAL max_connections = 1', 'SET PERSIST max_connections = 1', "SET PASSWORD FOR 'app'@'%' = 'x'", 'SET DEFAULT ROLE app TO u']) {
			assert.equal(asks('strict', sql, 'mysql'), true, sql);
		}
	});

	it('default confirms pattern hits only', () => {
		assert.equal(asks('default', 'DELETE FROM t'), true);
		assert.equal(asks('default', 'INSERT INTO t VALUES (1)'), false);
	});

	it('off confirms nothing', () => {
		assert.equal(asks('off', 'DELETE FROM t'), false);
	});
});

describe('useSafetyLevel', () => {
	it('two tabs on one connection share the level', async () => {
		// The least of a document react-dom needs to render a tree that draws nothing.
		const listen = { addEventListener() {}, removeEventListener() {} };
		const doc: Record<string, unknown> = { nodeType: 9, activeElement: null, ...listen };
		doc.defaultView = { HTMLIFrameElement: class {}, document: doc };
		const container = { nodeType: 1, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml', ownerDocument: doc, ...listen };
		Object.assign(globalThis, { window: doc.defaultView, document: doc, IS_REACT_ACT_ENVIRONMENT: true });
		const { createRoot } = await import('react-dom/client');

		const tabs: Record<string, ReturnType<typeof useSafetyLevel>> = {};
		let bag: Record<string, unknown> = {};
		const root = createRoot(container as unknown as Element);
		/** One query tab: holds the level of its connection and draws nothing. */
		const Tab = ({ id, conn, prefs }: { id: string; conn: string; prefs: Parameters<typeof useSafetyLevel>[0] }): null => {
			tabs[id] = useSafetyLevel(prefs, conn);
			return null;
		};
		/** Render the three tabs with a new accessor over the prefs as they are now, as the shell does on every change. */
		const render = (): void => {
			const snapshot = bag;
			const prefs = {
				getPref: (key: string): unknown => snapshot[key],
				setPref: (key: string, value: unknown): void => {
					bag = { ...bag, [key]: value };
					render();
				},
			};
			const tab = (id: string, conn: string): React.ReactElement => React.createElement(Tab, { key: id, id, conn, prefs });
			root.render(React.createElement(React.Fragment, null, tab('a', 'c1'), tab('b', 'c1'), tab('other', 'c2')));
		};
		await React.act(async () => render());
		await React.act(async () => tabs.a.setLevel('strict'));

		assert.equal(tabs.b.level, 'strict');
		assert.notEqual(confirmMessage(tabs.b.levelRef.current, 'INSERT INTO t VALUES (1)', 'postgres'), null);
		assert.equal(tabs.other.level, 'default');

		// A setter kept from an earlier render, as a running batch keeps it, leaves the other connections alone.
		const kept = tabs.b.setLevel;
		await React.act(async () => tabs.other.setLevel('strict'));
		await React.act(async () => kept('default'));
		assert.equal(tabs.other.level, 'strict');

		// "Run and stop asking" steps down from the level in force when it is answered,
		// here the strict another tab set while the dialog was open.
		const batch = batchSafety(tabs.b);
		assert.equal(batch.level(), 'default');
		await React.act(async () => tabs.a.setLevel('strict'));
		assert.equal(batch.stopAsking(), 'default');
		assert.equal(batch.level(), 'default');
		// It holds only until the stored level changes, even back to what it was.
		await React.act(async () => tabs.b.setLevel('default'));
		await React.act(async () => tabs.a.setLevel('strict'));
		assert.equal(batch.level(), 'strict');

		// A write the prefs drop moves neither the toggle nor what the run loop asks.
		const dropped = { getPref: (): unknown => undefined, setPref: (): void => undefined };
		await React.act(async () => root.render(React.createElement(Tab, { id: 'lone', conn: 'c1', prefs: dropped })));
		const lone = batchSafety(tabs.lone);
		await React.act(async () => tabs.lone.setLevel(lone.stopAsking()));
		assert.equal(tabs.lone.levelRef.current, tabs.lone.level);
		assert.equal(lone.level(), 'off');
		await React.act(async () => root.unmount());
	});
});
