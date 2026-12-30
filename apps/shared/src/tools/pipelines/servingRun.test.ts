// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which run serves a source, for the canvas (servingRun.ts): the person's
 * Play run, or their published `@me` run while it is live and the Play run
 * is not; what the node calls it; and how a published run leaves the
 * canvas, which the task channel says and no status update does.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ITaskStatus } from 'shell';

import { controlIdOf, foldPublishedRuns, isLive, servingLabel, servingStatuses, type PublishedBySource } from './servingRun';

const PROJECT = 'docBrain';
const PLAY = '=control/play';
const PUBLISHED = '=control/published';

/** A status as the server sends it, with its run's identity. */
function status(fields: Record<string, unknown>): ITaskStatus {
	return { project_id: PROJECT, source: 'chat_1', state: 3, completed: false, completedCount: 2, ...fields } as unknown as ITaskStatus;
}

/** The status update of the person's published `@me` run. */
function publishedUpdate(extra: Record<string, unknown> = {}): unknown {
	return { event: 'apaevt_status_update', body: status({ runKind: 'deploy', rung: 'me', version: 1, controlId: PUBLISHED, ...extra }) };
}

/** Fold a sequence of events from an empty state. */
function foldAll(...events: unknown[]): PublishedBySource {
	let published: PublishedBySource = new Map();
	for (const event of events) published = foldPublishedRuns(published, event, PROJECT) ?? published;
	return published;
}

test("the person's published @me run is held by its source; a team's, another project's and a sent run's are not", () => {
	assert.deepEqual([...foldAll(publishedUpdate()).keys()], ['chat_1']);
	assert.equal(foldPublishedRuns(new Map(), publishedUpdate({ rung: 'team' }), PROJECT), null);
	assert.equal(foldPublishedRuns(new Map(), publishedUpdate({ project_id: 'other' }), PROJECT), null);
	assert.equal(foldPublishedRuns(new Map(), publishedUpdate({ runKind: 'dev' }), PROJECT), null);
	// A status that does not say which run it is belongs to no publication
	assert.equal(foldPublishedRuns(new Map(), { event: 'apaevt_status_update', body: status({}) }, PROJECT), null);
});

test('a pinned run of an older version never takes the place of the version that serves the name', () => {
	const pinned = publishedUpdate({ version: 1, pinned: true, controlId: '=control/pinned' });
	assert.equal(foldPublishedRuns(new Map(), pinned, PROJECT), null);
	// Beside the current publication's run, it changes nothing: the node goes on drawing, and stopping, that one
	const held = foldAll(publishedUpdate({ version: 2 }));
	assert.equal(foldPublishedRuns(held, pinned, PROJECT), null);
	// Its end leaves the current one held
	assert.equal(foldPublishedRuns(held, { event: 'apaevt_task', body: { action: 'end', controlId: '=control/pinned', runKind: 'deploy' } }, PROJECT), null);
});

test('a published run leaves when the task channel says it ended: no status update follows a stop', () => {
	const held = foldAll(publishedUpdate());
	const ended = foldPublishedRuns(held, { event: 'apaevt_task', body: { action: 'end', controlId: PUBLISHED, runKind: 'deploy', reason: 'user' } }, PROJECT);
	assert.equal(ended?.size, 0);
	// Another run's end changes nothing
	assert.equal(foldPublishedRuns(held, { event: 'apaevt_task', body: { action: 'end', controlId: PLAY, runKind: 'dev' } }, PROJECT), null);
});

test('a running snapshot is the whole answer: a held run it does not list is over, a listed one stays', () => {
	const held = foldAll(publishedUpdate());
	assert.equal(foldPublishedRuns(held, { event: 'apaevt_task', body: { action: 'running', tasks: [{ controlId: PUBLISHED }] } }, PROJECT), null);
	assert.equal(foldPublishedRuns(held, { event: 'apaevt_task', body: { action: 'running', tasks: [] } }, PROJECT)?.size, 0);
});

test('the canvas draws the published run only while it is live and the Play run is not', () => {
	const published = foldAll(publishedUpdate());
	const stoppedPlay = status({ runKind: 'dev', controlId: PLAY, state: 6, completed: true, completedCount: 8 });
	const livePlay = status({ runKind: 'dev', controlId: PLAY });

	// After a stop, a call by name started the published version: the node shows that run
	assert.equal(controlIdOf(servingStatuses({ chat_1: stoppedPlay }, published).chat_1), PUBLISHED);
	// A source the person never ran shows it too
	assert.equal(controlIdOf(servingStatuses({}, published).chat_1), PUBLISHED);
	// The Play run, live, is the one the node shows
	assert.equal(controlIdOf(servingStatuses({ chat_1: livePlay }, published).chat_1), PLAY);
	// A published run that is over gives the node back to the Play run's last status
	const over = foldAll(publishedUpdate({ state: 5, completed: true }));
	assert.equal(controlIdOf(servingStatuses({ chat_1: stoppedPlay }, over).chat_1), PLAY);
});

test('a Play run the task channel says ended does not hide the published run, though its status still says live', () => {
	// A sent run that shares its engine ends with a task end and no last status
	const published = foldAll(publishedUpdate());
	const stalePlay = status({ runKind: 'dev', controlId: PLAY });

	// The channel told the source, and the Play control is not among its running ones
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, new Map([['chat_1', []]])).chat_1), PUBLISHED);
	// Still running by the channel: the Play run is the one drawn
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, new Map([['chat_1', [PLAY]]])).chat_1), PLAY);
	// A source the channel has told nothing of is as live as its status says
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, new Map()).chat_1), PLAY);
});

test('the node names what is running', () => {
	assert.equal(servingLabel(status({ runKind: 'dev' })), 'Play run');
	assert.equal(servingLabel(status({ runKind: 'deploy', rung: 'me', version: 3 })), 'Published v3 · @me');
	assert.equal(servingLabel(status({ runKind: 'deploy', rung: 'me' })), 'Published · @me');
	assert.equal(servingLabel(status({})), null);
	assert.equal(servingLabel(undefined), null);
});

test('live is starting, initializing or running, and not completed', () => {
	assert.equal(isLive(status({ state: 1 })), true);
	assert.equal(isLive(status({ state: 3 })), true);
	assert.equal(isLive(status({ state: 4 })), false);
	assert.equal(isLive(status({ state: 3, completed: true })), false);
	assert.equal(isLive(undefined), false);
});
