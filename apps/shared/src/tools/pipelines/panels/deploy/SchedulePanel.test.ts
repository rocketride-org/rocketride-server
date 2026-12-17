// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for what the schedule editor's save does with a dispatched
 * source's question and values: their problems stop a save that keeps or
 * stores them, never a clear of the stored schedule, and a clear does not
 * store values the form refused over the stored dispatch. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { parameterValues } from 'shared/components/parameter-form';
import type { IFormParameter } from 'shared/components/parameter-form';

import { dispatchSaveOf } from './SchedulePanel';

/** A dispatched pipeline that requires a recipient. */
const PARAMETERS: IFormParameter[] = [{ name: 'notifyEmail', type: 'string', title: 'Deliver to', required: true }];

describe('dispatchSaveOf', () => {
	it('lets a clear of the stored schedule through while a required value is empty, and stores no dispatch over the stored one', () => {
		const staged = parameterValues(PARAMETERS, { notifyEmail: '' });

		assert.equal(staged.problem, 'Deliver to is required.');
		assert.deepEqual(dispatchSaveOf(true, true, 'Brief me', staged), { problem: null });
	});

	it('stops a save that keeps a schedule while a required value is empty', () => {
		const staged = parameterValues(PARAMETERS, { notifyEmail: '' });

		assert.equal(dispatchSaveOf(true, false, 'Brief me', staged).problem, 'Deliver to is required.');
	});

	it('stores a valid dispatch whether the schedule is kept or cleared', () => {
		const staged = parameterValues(PARAMETERS, { notifyEmail: 'me@example.com' });
		const dispatch = { payload: 'Brief me', params: { notifyEmail: 'me@example.com' } };

		assert.deepEqual(dispatchSaveOf(true, false, 'Brief me', staged), { problem: null, dispatch });
		assert.deepEqual(dispatchSaveOf(true, true, 'Brief me', staged), { problem: null, dispatch });
	});

	it('has nothing to store for a source that is not dispatched', () => {
		const staged = parameterValues(PARAMETERS, { notifyEmail: '' });

		assert.deepEqual(dispatchSaveOf(false, false, '', staged), { problem: null });
	});
});
