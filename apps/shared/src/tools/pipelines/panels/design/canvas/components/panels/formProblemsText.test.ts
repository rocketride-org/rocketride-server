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

test('field problems are counted, as before', () => {
	assert.equal(formProblemsText([field('host')]), 'One field needs attention.');
	assert.equal(formProblemsText([field('host'), field('port')]), '2 fields need attention.');
});

test('an undeclared key is named, with what to do, since no field shows it', () => {
	assert.equal(formProblemsText([unknown('cloud.region')]), 'This node does not declare the setting "cloud.region" stored in the pipeline file: remove it from the file.');
	assert.equal(formProblemsText([unknown('a'), unknown('b')]), 'This node does not declare the settings "a", "b" stored in the pipeline file: remove them from the file.');
});

test('field problems and undeclared keys together say both', () => {
	assert.equal(formProblemsText([field('host'), unknown('legacy')]), 'One field needs attention. This node does not declare the setting "legacy" stored in the pipeline file: remove it from the file.');
});

test('no problems says nothing', () => {
	assert.equal(formProblemsText([]), '');
});
