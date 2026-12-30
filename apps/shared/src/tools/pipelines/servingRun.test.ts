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

import { controlIdOf, foldPublishedRuns, foldSentRunEnds, isLive, NO_SENT_RUN_ENDS, servingLabel, servingStatuses, type ISentRunEnds, type PublishedBySource } from './servingRun';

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

/** A task lifecycle body of a sent run of the project, as the server sends it. */
function lifecycle(action: string, controlId: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
	return { action, projectId: PROJECT, project_id: PROJECT, source: 'chat_1', controlId, runKind: 'dev', ...extra };
}

/** The ended sent runs after a sequence of task bodies. */
function endsAfter(...bodies: unknown[]): ISentRunEnds {
	let ends = NO_SENT_RUN_ENDS;
	for (const body of bodies) ends = foldSentRunEnds(ends, body, PROJECT) ?? ends;
	return ends;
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

	// The channel said the Play control ended
	const ended = endsAfter(lifecycle('begin', PLAY), lifecycle('end', PLAY));
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, ended).chat_1), PUBLISHED);
	// Still running by the channel: the Play run is the one drawn
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, endsAfter(lifecycle('begin', PLAY))).chat_1), PLAY);
	// A channel that has told nothing leaves it as live as its status says
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, NO_SENT_RUN_ENDS).chat_1), PLAY);
	// A snapshot that no longer lists a control it knew running says it ended, too
	const dropped = endsAfter(lifecycle('begin', PLAY), { action: 'running', tasks: [] });
	assert.equal(controlIdOf(servingStatuses({ chat_1: stalePlay }, published, dropped).chat_1), PUBLISHED);
});

test('a new Play run serves its source from its first status, before the task channel says it began', () => {
	// An earlier Play run ended; the published version is live; the person presses Run again. The new
	// control's STARTING status reaches the canvas before its begin does
	const NEXT = '=control/play-2';
	const published = foldAll(publishedUpdate());
	const afterTheFirst = endsAfter(lifecycle('begin', PLAY), lifecycle('end', PLAY));
	const starting = status({ runKind: 'dev', controlId: NEXT, state: 1 });

	// The node draws the new Play run, so its Stop names that run and never the published one
	assert.equal(controlIdOf(servingStatuses({ chat_1: starting }, published, afterTheFirst).chat_1), NEXT);
	// And goes on drawing it once the begin arrives, and after a snapshot that lists it
	assert.equal(controlIdOf(servingStatuses({ chat_1: starting }, published, endsAfter(lifecycle('begin', PLAY), lifecycle('end', PLAY), lifecycle('begin', NEXT))).chat_1), NEXT);
	const listed = endsAfter(lifecycle('begin', PLAY), lifecycle('end', PLAY), { action: 'running', tasks: [{ projectId: PROJECT, runKind: 'dev', source: 'chat_1', controlId: NEXT }] });
	assert.equal(controlIdOf(servingStatuses({ chat_1: starting }, published, listed).chat_1), NEXT);
});

test("the ended sent runs are this project's sent runs only, and a control that begins again is not ended", () => {
	assert.equal(foldSentRunEnds(NO_SENT_RUN_ENDS, lifecycle('end', PUBLISHED, { runKind: 'deploy' }), PROJECT), null);
	assert.equal(foldSentRunEnds(NO_SENT_RUN_ENDS, lifecycle('end', PLAY, { projectId: 'other', project_id: 'other' }), PROJECT), null);
	assert.equal(foldSentRunEnds(NO_SENT_RUN_ENDS, { action: 'end', projectId: PROJECT, runKind: 'dev' }, PROJECT), null);
	// A restart in place goes on under its control id
	assert.deepEqual([...endsAfter(lifecycle('begin', PLAY), lifecycle('end', PLAY), lifecycle('restart', PLAY)).ended], []);
});

test("another project's status is never drawn, so its run cannot be stopped from this canvas", () => {
	// The editor showed project A, then came to show this one without being made again: A's status is still held
	const others = status({ project_id: 'projectA', runKind: 'dev', controlId: '=control/of-a' });
	const own = status({ runKind: 'dev', controlId: PLAY });
	const ownPublished = foldAll(publishedUpdate());

	// A source of the same id: nothing of A is drawn for it
	assert.deepEqual(servingStatuses({ chat_1: others }, new Map(), NO_SENT_RUN_ENDS, PROJECT), {});
	// This project's statuses are drawn as before, beside A's left-over of another source
	assert.deepEqual(Object.keys(servingStatuses({ chat_1: own, webhook_1: others }, new Map(), NO_SENT_RUN_ENDS, PROJECT)), ['chat_1']);
	// A published run of another project is not drawn either, and this project's is
	assert.deepEqual(servingStatuses({}, new Map([['chat_1', others]]), NO_SENT_RUN_ENDS, PROJECT), {});
	assert.equal(controlIdOf(servingStatuses({ chat_1: others }, ownPublished, NO_SENT_RUN_ENDS, PROJECT).chat_1), PUBLISHED);
	// A status that names no project (an older server's) is drawn
	assert.equal(controlIdOf(servingStatuses({ chat_1: status({ project_id: undefined, controlId: PLAY }) }, new Map(), NO_SENT_RUN_ENDS, PROJECT).chat_1), PLAY);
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
