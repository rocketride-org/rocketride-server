import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import type { ChatMessage } from 'shell';
import { buildSteps, firstBuildView, STARTER_MARK } from './firstBuild';

test('the starter page still has the line the cover looks for', () => {
	assert.ok(readFileSync('../../packages/client-typescript/src/app-scaffold/index.ts', 'utf8').includes(STARTER_MARK));
});

test('the app shows once its first version is written, built and the turn is over', () => {
	const at = { starter: false, running: false, asking: false, talked: true, watch: 'ok' } as const;
	assert.equal(firstBuildView(at), null);
	assert.equal(firstBuildView({ ...at, running: true }), 'working');
	assert.equal(firstBuildView({ ...at, running: true, asking: true }), 'needs-you');
	assert.equal(firstBuildView({ ...at, watch: 'building' }), 'working');
	assert.equal(firstBuildView({ ...at, watch: 'idle' }), null, 'it never waits for a build that is not running');
	assert.equal(firstBuildView({ ...at, watch: 'idle', ran: true }), 'working', 'run by the person: covered until it is up');
	assert.equal(firstBuildView({ ...at, watch: 'held' }), 'held');
	assert.equal(firstBuildView({ ...at, unbuilt: true }), 'held', 'written, but the starter page is what runs');
	assert.equal(firstBuildView({ ...at, starter: true }), 'stopped');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false, unread: true }), 'unread', 'a refresh does not call a conversation that is loading empty');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false, unread: true, unloaded: true }), 'unloaded');
	assert.equal(firstBuildView({ ...at, starter: true, talked: false }), 'empty');
});

test("the steps are the last turn's, without folders", () => {
	const row = (id: number, sender: string, text: string, sseType?: string) => ({ id, sender, text, sseType }) as ChatMessage;
	const rows = [row(1, 'user', 'a'), row(2, 'status', 'Reading old.ts', 'step'), row(3, 'user', 'b'), row(4, 'status', 'hm', 'thinking'), row(5, 'status', 'Creating app war', 'step'), row(6, 'status', 'Writing apps/war-ui/src/Game.tsx and 2 more', 'step')];
	assert.deepEqual(
		buildSteps(rows, false).map((s) => s.text),
		['Creating app war', 'Writing Game.tsx and 2 more', 'Starting the app']
	);
});
