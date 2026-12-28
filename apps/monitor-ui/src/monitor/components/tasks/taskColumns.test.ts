// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TASKS PANEL TESTS — what the page says when it has no rows
// =============================================================================
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/components/TasksPanel.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { taskColumns } from './taskColumns';

/**
 * What a column header needs, in pixels, by measurement in a browser: its
 * menu handle, sort arrow and padding, then each letter of its upper-case
 * title. A column narrower than this cuts its own title ("SOU...").
 *
 * @param title - The column's title.
 * @returns The least width that shows the whole header.
 */
function headerNeeds(title: string): number {
	return 70 + 8 * title.length;
}

for (const inAgent of [false, true]) {
	test(`taskColumns(${inAgent ? 'inside an agent' : 'all tasks'}): every column declares a width that shows its whole header`, () => {
		for (const column of taskColumns(inAgent, () => {})) {
			const title = String(column.title);
			// A column with neither is one the grid may squeeze to any width it likes
			const declared = column.width ?? column.minWidth;
			assert.equal(typeof declared, 'number', `${title} declares neither a width nor a minimum width`);
			assert.ok(Number(declared) >= headerNeeds(title), `${title} is ${declared} wide; its header needs ${headerNeeds(title)}`);
		}
	});
}
