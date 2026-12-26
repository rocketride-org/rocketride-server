// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TURN CONTROLLER TESTS — one turn at a time, queued sends, Stop
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import type { Item } from 'rocketride';
import type { ChatStatusSink, ChatTurn, TextResult } from '../types';
import { TurnController, type ChatRequest } from './turnController';

/** One request the controller made: what it was handed, and how the test settles it. */
interface Call {
	text: string;
	onStatus: ChatStatusSink;
	turn: ChatTurn;
	answer: (text: string) => void;
	fail: (message: string) => void;
}

/** A controller over a request the test settles by hand; `calls` holds every request made, in order. */
function scripted(o: { stopGraceMs?: number } = {}): { chat: TurnController; calls: Call[] } {
	const calls: Call[] = [];
	const request: ChatRequest = (text, onStatus, turn) =>
		new Promise<TextResult[]>((resolve, reject) => {
			calls.push({ text, onStatus, turn, answer: (t) => resolve([{ text: t, key: '' }]), fail: (m) => reject(new Error(m)) });
		});
	return { chat: new TurnController({ ...o, request: () => request }), calls };
}

/** Lets settled promises run their handlers. */
const tick = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/** The thread as [sender, text, queued], which is what these tests read. */
function thread(chat: TurnController): Array<[string, string, boolean]> {
	return chat.snapshot().messages.map((m) => [m.sender, m.text, m.queued === true]);
}

test('a send during a turn queues, and runs as its own turn once the first settles, even after a failure', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	chat.send('b');
	assert.equal(calls.length, 1, 'the second send started no request');
	assert.deepEqual(thread(chat), [
		['user', 'a', false],
		['user', 'b', true],
	]);
	calls[0].fail('model down');
	await tick();
	assert.equal(calls.length, 2);
	assert.equal(calls[1].text, 'b');
	assert.equal(chat.snapshot().phase, 'running');
});

test('the running turn takes queued messages, and they start no turn of their own', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	chat.send('b');
	assert.deepEqual(calls[0].turn.takeQueued(), ['b']);
	assert.deepEqual(calls[0].turn.takeQueued(), [], 'a message is taken once');
	calls[0].answer('done');
	await tick();
	assert.equal(calls.length, 1, 'b did not start a turn of its own');
	assert.equal(chat.snapshot().phase, 'idle');
});

test('Stop aborts the turn, hands queued text back, and drops what the turn does after it', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	calls[0].onStatus('thinking', '- edit_file x.ts — ok');
	chat.send('b');
	chat.stop();
	const { turn } = calls[0];
	assert.equal(turn.signal.aborted, true);
	assert.equal(chat.snapshot().returned?.text, 'b', 'the queued message goes back to the composer');
	assert.deepEqual(turn.takeQueued(), [], 'a stopping turn takes nothing');
	calls[0].answer('ignored');
	await tick();
	assert.ok(chat.snapshot().messages.at(-1)?.text.startsWith('Stopped by you'), "the agent's prompt rule reads this opening");
	assert.ok(!chat.snapshot().messages.some((m) => m.text === 'ignored'), 'an answer after Stop is dropped');
	calls[0].onStatus('thinking', 'late');
	assert.ok(!chat.snapshot().messages.some((m) => m.text === 'late'), 'a settled turn writes nothing');
	assert.equal(calls.length, 1, 'b did not run');
});

test("Stop's progress text quotes thinking rows but never step labels", async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	calls[0].onStatus('step', 'Read pipelines/x.pipe');
	calls[0].onStatus('thinking', '- edit_file x.ts — ok');
	chat.stop();
	calls[0].answer('ignored');
	await tick();
	const closing = chat.snapshot().messages.at(-1)?.text ?? '';
	assert.ok(closing.includes('- edit_file x.ts — ok'), 'the thinking row is quoted');
	assert.ok(!closing.includes('Read pipelines/x.pipe'), 'the step label is not');
});

test('a send while stopping runs next, but a stop while stopping (as teardown calls) hands it back and starts nothing', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	chat.stop();
	chat.send('b');
	calls[0].answer('ignored');
	await tick();
	assert.equal(calls[1]?.text, 'b', 'a send while stopping runs as the next turn');
	chat.stop();
	chat.send('c');
	chat.stop();
	const atClose = chat.snapshot();
	calls[1].answer('ignored');
	await tick();
	assert.equal(calls.length, 2, 'c started no turn');
	assert.equal(chat.snapshot().phase, 'idle');
	assert.equal(atClose.returned?.text, 'c', 'the queued message goes back to the composer');
	assert.ok(!atClose.messages.some((m) => m.queued), 'no row is left queued for a close to save');
});

test('a request that ignores Stop is closed after the grace, and nothing it does later lands', async () => {
	const { chat, calls } = scripted({ stopGraceMs: 0 });
	chat.send('a');
	chat.stop();
	await new Promise((resolve) => setTimeout(resolve, 5));
	assert.equal(chat.snapshot().phase, 'idle');
	const count = chat.snapshot().messages.length;
	calls[0].onStatus('thinking', 'late');
	calls[0].answer('late answer');
	await tick();
	assert.equal(chat.snapshot().messages.length, count);
	chat.send('next');
	assert.equal(calls.length, 2, 'the chat is free for the next turn');
});

test('a card open at Stop answers stopped, a click after it does nothing, and a settled turn shows no card', async () => {
	const { chat, calls } = scripted();
	chat.send('delete it');
	const [call] = calls;
	const card = call.turn.ask({ title: 'Delete apps/x' });
	const id = chat.snapshot().asks[0].id;
	chat.stop();
	assert.equal(await card.answer, 'stopped');
	chat.answerAsk(id, 'approve');
	assert.equal(chat.snapshot().asks.length, 0, 'a click after Stop does nothing');
	call.answer('ignored');
	await tick();
	assert.equal(await call.turn.ask({ title: 'late' }).answer, 'stopped');
	assert.equal(chat.snapshot().asks.length, 0);
});

test("a waiting card's update replaces it in place: the view draws the new card under the same id, a click and approve() answer it as updated, and an update after it ended does nothing", async () => {
	const { chat, calls } = scripted();
	chat.send('make two pictures');
	const [call] = calls;
	const first = call.turn.ask({ title: 'Generate an image of a fox', detail: 'A fox.', alwaysLabel: 'Always allow generating images' });
	const second = call.turn.ask({ title: 'Generate an image of an owl', detail: 'An owl.', alwaysLabel: 'Always allow generating images' });
	const [firstId, secondId] = chat.snapshot().asks.map((a) => a.id);
	let published = 0;
	chat.subscribe(() => published++);

	const capped = { title: 'Generate an image of a red fox', detail: 'A fox. Asked each time from now on.' };
	first.update?.(capped);
	assert.deepEqual(
		chat.snapshot().asks.map((a) => [a.id, a.card]),
		[
			[firstId, capped],
			[secondId, { title: 'Generate an image of an owl', detail: 'An owl.', alwaysLabel: 'Always allow generating images' }],
		],
		'the first card is the new one, under its id and in its place; the second is untouched'
	);
	assert.equal(published, 1, 'the update redraws once');

	chat.answerAsk(firstId, 'approve');
	assert.equal(await first.answer, 'approve', 'a click on the updated card answers it');
	second.update?.({ title: 'Generate an image of a snowy owl' });
	second.approve();
	assert.equal(await second.answer, 'approve', "the request's approve() answers the updated card");
	const rows = chat.snapshot().messages.filter((m) => m.sseType === 'approval').map((m) => m.text);
	assert.deepEqual(rows, ['Approved: Generate an image of a red fox', 'Approved: Generate an image of a snowy owl'], 'each answered row names the card as updated');

	const before = chat.snapshot();
	first.update?.({ title: 'late' });
	assert.equal(chat.snapshot(), before, 'an update after the card ended does nothing');
	call.answer('done');
	await tick();
	const late = call.turn.ask({ title: 'after the turn' });
	late.update?.({ title: 'still nothing' });
	assert.equal(chat.snapshot().asks.length, 0, 'a settled turn shows no card, and its update shows none');
	assert.equal(await late.answer, 'stopped');
});

/** A generated image, as a stored file: what a result row a turn shows while it works carries. */
const IMAGE: Item[] = [{ type: 'image', value: { mimeType: 'image/png', path: '.tmp/fox.png' } }];

/** That image's result, as a request shows it. */
const SHOWN: TextResult = { text: 'Generated: .tmp/fox.png', key: 'media', items: IMAGE };

test('a result the turn shows while it works lands at once, in order and with its items, and a Stop keeps it above the stop row', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	calls[0].onStatus('thinking', 'generating');
	chat.send('b');
	calls[0].turn.showResult(SHOWN);
	calls[0].onStatus('thinking', 'next step');
	assert.deepEqual(
		thread(chat),
		[
			['user', 'a', false],
			['status', 'generating', false],
			['bot', SHOWN.text, false],
			['status', 'next step', false],
			['user', 'b', true],
		],
		'at once, after the rows so far and before the queued row'
	);
	const row = chat.snapshot().messages[2];
	assert.deepEqual({ resultKey: row.resultKey, items: row.items }, { resultKey: 'media', items: IMAGE }, 'the row a returned result would be');
	chat.stop();
	calls[0].answer('ignored');
	await tick();
	const rows = chat.snapshot().messages;
	assert.deepEqual(
		rows.map((m) => [m.sender, m.resultKey ?? '']),
		[
			['user', ''],
			['status', ''],
			['bot', 'media'],
			['status', ''],
			['bot', ''],
		],
		'the shown row stays, above the stop row'
	);
	assert.ok(rows.at(-1)?.text.startsWith('Stopped by you'));
});

test('a result shown before a Stop stays when the request outlasts the grace, and a closed turn shows nothing more', async () => {
	const { chat, calls } = scripted({ stopGraceMs: 0 });
	chat.send('a');
	calls[0].turn.showResult(SHOWN);
	chat.stop();
	await new Promise((resolve) => setTimeout(resolve, 5));
	assert.equal(chat.snapshot().phase, 'idle', 'the grace closed the turn without the request');
	assert.deepEqual(
		chat.snapshot().messages.map((m) => m.items ?? null),
		[null, IMAGE, null],
		'the opening row, the shown row, the stop row'
	);
	calls[0].turn.showResult({ text: 'late', key: 'media', items: IMAGE });
	assert.ok(!chat.snapshot().messages.some((m) => m.text === 'late'), 'a settled turn shows nothing');
});

test('a result shown while the turn works is not written again when the turn answers: the returned rows follow it', async () => {
	const { chat, calls } = scripted();
	chat.send('a');
	calls[0].turn.showResult(SHOWN);
	calls[0].answer('Here it is.');
	await tick();
	assert.deepEqual(thread(chat), [
		['user', 'a', false],
		['bot', SHOWN.text, false],
		['bot', 'Here it is.', false],
	]);
	assert.equal(chat.snapshot().messages.filter((m) => m.items).length, 1, 'the item shows once');
});

test('the snapshot carries when the running turn began, and drops it once idle', async () => {
	const { chat, calls } = scripted();
	assert.equal(chat.snapshot().startedAt, undefined);
	const before = Date.now();
	chat.send('a');
	const started = chat.snapshot().startedAt;
	assert.ok(started !== undefined && started >= before && started <= Date.now());
	calls[0].answer('done');
	await tick();
	assert.equal(chat.snapshot().startedAt, undefined);
});
