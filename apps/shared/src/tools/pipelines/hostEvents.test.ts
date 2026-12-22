// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for which server events make an open deployment drawer
 * fetch its record again. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { changesDeploymentRecord } from './hostEvents';

const PIPE = 'acme.docBrain';
const TEAM = '=team/team-1';

/** An `apaevt_deploy` invalidation as the server sends it: the audience twice, '' for the registry's own changes. */
function changed(action: string, teamId: string, projectId = PIPE): unknown {
	return { event: 'apaevt_deploy', body: { projectId, teamId, audience: teamId, action } };
}

describe('changesDeploymentRecord', () => {
	it('is true for a version added or deleted by anyone', () => {
		for (const action of ['add', 'delete']) assert.equal(changesDeploymentRecord(changed(action, ''), PIPE, TEAM), true, action);
	});

	it('is true for every change of the open publication', () => {
		for (const action of ['deploy', 'enabled', 'disabled', 'removed', 'run', 'schedule', 'schedule_pause', 'source_config', 'errored']) {
			assert.equal(changesDeploymentRecord(changed(action, TEAM), PIPE, TEAM), true, action);
		}
	});

	it('is false for another pipe, another team and a review reply', () => {
		for (const action of ['add', 'delete']) assert.equal(changesDeploymentRecord(changed(action, '', 'acme.other'), PIPE, TEAM), false);
		assert.equal(changesDeploymentRecord(changed('deploy', '=team/team-2'), PIPE, TEAM), false);
		assert.equal(changesDeploymentRecord(changed('deploy', '@public'), PIPE, TEAM), false);
		// An add is the registry's own only without a team
		assert.equal(changesDeploymentRecord(changed('add', '=team/team-2'), PIPE, TEAM), false);
		assert.equal(changesDeploymentRecord(changed('reply', ''), PIPE, TEAM), false);
	});

	it('is false for any other event, and one with no body', () => {
		assert.equal(changesDeploymentRecord({ event: 'apaevt_task', body: { projectId: PIPE, teamId: TEAM, action: 'add' } }, PIPE, TEAM), false);
		assert.equal(changesDeploymentRecord({ event: 'apaevt_deploy' }, PIPE, TEAM), false);
		assert.equal(changesDeploymentRecord(undefined, PIPE, TEAM), false);
	});
});
