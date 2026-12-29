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
import { EMPTY_ENGINE_MAP, buildEngineMapView } from '../engineMap/model';
import { tasksEmptyReason } from './TasksPanel';

test('tasksEmptyReason: a refused engine map subscription says so instead of waiting for a snapshot that will not come', () => {
	// useEngineMap records the refusal and never receives a snapshot: the map stays not ready
	const map = buildEngineMapView(EMPTY_ENGINE_MAP, 1_800_000_000);
	assert.equal(tasksEmptyReason(map, 'You do not have permission to view tasks and engines (task.monitor).', 0), 'unavailable');

	// With no error the page is still waiting, as before
	assert.equal(tasksEmptyReason(map, null, 0), 'waiting');
	assert.equal(tasksEmptyReason(map, undefined, 0), 'waiting');
});
