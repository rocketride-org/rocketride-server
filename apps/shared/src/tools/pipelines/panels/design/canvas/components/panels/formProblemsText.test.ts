// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for what the node panel says when its form refuses a save:
 * field problems are counted (each field shows its own), and a key the node's
 * schema does not declare, which no field shows, is named with what to do
 * about it. Run via `./builder shared:test`.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { IConfigProblem } from 'shell';
import { formProblemsText } from './formProblemsText';

/** A problem on a field the form shows. */
const field = (path: string): IConfigProblem => ({ path, message: `${path} is required` });

/** A stored key the node's schema does not declare (the resolver's wording). */
const unknown = (path: string): IConfigProblem => ({ path, message: `unknown config key "${path}"`, unknownKey: true });

test('field problems and undeclared keys together say both', () => {
	assert.equal(formProblemsText([field('host'), unknown('legacy')]), 'One field needs attention. This node does not declare the setting "legacy" stored in the pipeline file: remove it from the file.');
});
