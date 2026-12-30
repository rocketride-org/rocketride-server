// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TURN OUTCOME TESTS — a turn's end as the transcript chat draws it, per outcome
// =============================================================================

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ChatCard, ChatCardAction, ChatMessage } from 'shell';

import { installFakeDom } from '../../../../../packages/shell/src/util/testDom';
import { CONTINUE, NOT_CHECKED, OPEN_CONNECTIONS, UNDO, choiceAction, turnCard } from '../../modules/agent/turn';
import type { NeedsInputRequest, TurnCheck, TurnRecord } from '../../modules/agent/turn';
import { drawsChecks, plainProse, plainResult, proseWithoutChecks, turnOutcome } from './TurnOutcome';

const load = createRequire(__filename);

type Undo = Parameters<typeof turnOutcome>[0]['undo'];

/** A kept turn with the given parts. */
function turnOf(parts: Partial<TurnRecord>): TurnRecord {
	return { turnId: 't1', messageId: 7, outcome: 'done', reason: 'done', finalText: 'All set.', files: [], checks: [], usage: { waves: 1, modelRequests: 1, toolCalls: 0 }, ...parts };
}

/** The row the session shows for a turn: its stock card, with extra card parts (Undo) on top. */
function rowOf(turn: TurnRecord, extra: Partial<ChatCard> = {}, text = turn.finalText): ChatMessage {
	const card = turnCard(turn);
	return { id: turn.messageId, sender: 'bot', text, timestamp: new Date(0), card: { ...card, ...extra, lines: [...(card.lines ?? []), ...(extra.lines ?? [])], actions: [...(card.actions ?? []), ...(extra.actions ?? [])] } } as ChatMessage;
}

/** The outcome's markup, or null when it keeps the stock card. */
function draw(message: ChatMessage, turn: TurnRecord | undefined, undo?: Undo): string | null {
	const node = turnOutcome({ message, turn, undo, onAction: () => {} });
	return node === null ? null : renderToStaticMarkup(<>{node}</>);
}

const connection: NeedsInputRequest = { id: 'r1', kind: 'connection', question: 'The agent cannot ask Zendesk: no connection. Add the connection, then press Continue.', type: 'zendesk', name: 'Zendesk' };

test('files: "Edited N files" with Undo at the right: enabled, waiting, or unavailable', () => {
	const turn = turnOf({
		files: [
			{ path: 'a.pipe', change: 'modified', added: 12, removed: 3 },
			{ path: 'b.tsx', change: 'added' },
			{ path: 'old.md', change: 'deleted' },
		],
	});
	const ready = draw(rowOf(turn), turn, 'ready')!;
	assert.match(ready, />Edited 3 files</);
	assert.match(ready, /<button[^>]*>(<svg[^]*?<\/svg>)?Undo<\/button>/);
	assert.doesNotMatch(ready, /<button[^>]*disabled[^>]*>(<svg[^]*?<\/svg>)?Undo/);
	const waiting = draw(rowOf(turn), turn, 'waiting')!;
	assert.match(waiting, /title="Waiting for the agent to finish" disabled/);
	const unavailable = draw(rowOf(turn), turn, { unavailable: 'a file changed since' })!;
	assert.match(unavailable, /title="Undo is unavailable: a file changed since\.">Undo unavailable</);
	const none = draw(rowOf(turn), turn)!;
	assert.doesNotMatch(none, /Undo/, 'no Undo when the card offers none (an older turn, a reload)');
	const unlisted = draw(rowOf(turnOf({})), turnOf({}), 'ready')!;
	assert.doesNotMatch(unlisted, /Edited/, 'no files, no line');
	assert.match(unlisted, /Undo<\/button>/, 'a change that left no path to list can still be undone');
});

test('prose under drawn checks: the code\'s "Checked: …" paragraph goes, the rest stays', () => {
	const text = 'Built a new app.\n\n- Space to flap\n- Score\n\nChecked: types clean · build OK · runtime clean';
	assert.equal(proseWithoutChecks(text), 'Built a new app.\n\n- Space to flap\n- Score');
	assert.equal(proseWithoutChecks('All set. Checked: nothing odd.'), null, 'a sentence that mentions it is not the line');
	const checked = turnOf({ checks: [{ target: 'app', step: 'build', status: 'pass', summary: 'build OK' }] });
	assert.equal(drawsChecks(rowOf(checked), checked), true);
	assert.equal(drawsChecks(rowOf(turnOf({})), turnOf({})), false, 'no checks drawn: the prose keeps its line');
	const failed = turnOf({ outcome: 'failed', reason: 'error', checks: checked.checks });
	assert.equal(drawsChecks(rowOf(failed), failed), false, 'a failed turn draws only its failing checks: the prose keeps the full line');
});

test('failed: "Not finished: <error>" with a cross, then only the failing checks', () => {
	const turn = turnOf({
		outcome: 'failed',
		reason: 'error',
		error: 'The model stopped answering',
		checks: [
			{ target: 'app', step: 'build', status: 'pass', summary: 'App builds' },
			{ target: 'app', step: 'types', status: 'fail', summary: 'types: 2 errors' },
		],
	});
	const html = draw(rowOf(turn), turn)!;
	assert.match(html, /Not finished: The model stopped answering/);
	assert.match(html, /types: 2 errors/);
	assert.doesNotMatch(html, /App builds/);
});

test('an ask shows its buttons until it is answered, then folds to one line with none', () => {
	const asked = (request: NeedsInputRequest, extra: Partial<ChatCard> = {}): string => {
		const turn = turnOf({ outcome: 'needs_input', reason: 'needs_input', request });
		return draw(rowOf(turn, extra), turn)!;
	};
	const question: NeedsInputRequest = { id: 'q1', kind: 'question', question: 'Which?', choices: ['Zendesk', 'Freshdesk'] };
	assert.match(asked(question), /<button[^>]*>Zendesk<\/button><button[^>]*>Freshdesk<\/button>/);
	assert.match(asked(connection), /<button[^>]*>Continue<\/button><button[^>]*>Add connection…<\/button>/);
	const answered = asked({ ...question, answeredBy: 't2', answer: 'Zendesk' });
	assert.match(answered, /Answered: Zendesk/);
	assert.doesNotMatch(answered, /<button/);
	// a pressed choice is on its way: the session shows the card's buttons disabled before the turn records it
	assert.doesNotMatch(asked(question, { actions: [{ id: choiceAction(0), label: 'Zendesk', disabled: true }] }), /<button/);
});

test('in plain words: one sentence per ending, no check names or usage in sight, and a way on only under the last answer', () => {
	const build: TurnCheck = { target: 'x', step: 'build', status: 'pass', summary: 'build OK' };
	const untried: TurnCheck = { target: 'x.pipe', step: 'test run', status: 'not_run', summary: 'not test run' };
	const files: TurnRecord['files'] = [{ path: 'a.tsx', change: 'modified' }];
	const plain = (turn: TurnRecord, last = true, row = rowOf(turn)): string => renderToStaticMarkup(<>{turnOutcome({ message: row, turn, onAction: () => {}, plain: { say: last ? () => {} : undefined } })}</>);

	assert.equal(plainResult([build])?.text, 'The app builds without errors.', 'a check never says the app was opened');
	assert.equal(plainResult([build, { ...build, step: 'console', summary: 'console: 3 errors' }])?.good, false, 'console errors are no tick');
	const half = plain(turnOf({ checks: [build, untried], model: 'gpt-x' }));
	assert.match(half, /The app builds without errors\. The AI steps haven&#x27;t been fully tested yet\.<[^]*>Try it</);
	assert.doesNotMatch(half, /build OK|gpt-x/);

	const failed = turnOf({ outcome: 'failed', reason: 'error', files, finalText: `I could not finish: the model call failed.\n\nWhat I gathered:\n- read_file: x\n\n${NOT_CHECKED}` });
	assert.equal(plainProse(rowOf(failed), failed), '');
	assert.match(plain(failed), /The model stopped answering, so this isn&#x27;t finished\. Your changes are saved\.<[^]*>Keep going</);
	assert.doesNotMatch(plain(failed, false), /Keep going/);
	const thrown = { id: 7, sender: 'bot', text: 'No credit left.', isError: true } as ChatMessage;
	assert.match(plain(turnOf({ outcome: 'failed', reason: 'error' }), true, thrown), /Keep going/);
	assert.equal(plain(turnOf({ outcome: 'failed', reason: 'refused' }), true, thrown), '', 'a refused message needs another one');

	const stopped = turnOf({ outcome: 'stopped', reason: 'stopped', files });
	assert.equal(plainProse(rowOf(stopped, {}, 'Stopped by you.\n\nProgress before the stop:\n\n- read_file x — ok'), stopped), 'Stopped. Changes made so far are saved.');
	assert.doesNotMatch(plain(stopped), /Stopped/);

	const asks = turnOf({ outcome: 'needs_input', reason: 'needs_input', request: connection, checks: [{ ...build, step: 'validate', status: 'fail' }] });
	assert.equal(plainProse(rowOf(asks, {}, `Which one?\n\nChecked: validate: 1 error\n\n${NOT_CHECKED}`), asks), 'Which one?');
});

test('the stock card stays: no kept turn, no card, a pasted key, a model key', () => {
	const turn = turnOf({});
	assert.equal(draw(rowOf(turn), undefined), null);
	assert.equal(draw({ id: 7, sender: 'bot', text: 'hi', timestamp: new Date(0) } as ChatMessage, turn), null);
	for (const kind of ['pasted_key', 'model_key'] as const) {
		const keyed = turnOf({ outcome: 'needs_input', reason: 'needs_input', request: { id: 'p', kind, question: 'key' } });
		assert.equal(draw(rowOf(keyed), keyed), null, kind);
	}
});

test('presses go to the card handler with the row id: a connection button, Continue, a choice, Undo', async () => {
	const { document: doc, uninstall } = installFakeDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const pressed: Array<[number, ChatCardAction]> = [];
	const press = (id: number, action: ChatCardAction): void => void pressed.push([id, action]);
	const render = async (message: ChatMessage, turn: TurnRecord, undo?: Undo): Promise<() => Promise<void>> => {
		const root = createRoot(doc.body.appendChild(doc.createElement('div')) as unknown as HTMLElement);
		await React.act(async () => root.render(<>{turnOutcome({ message, turn, undo, onAction: press })}</>));
		return () => React.act(async () => root.unmount());
	};
	const button = (label: string) => doc.querySelectorAll('button').find((b) => b.textContent === label)!;

	const asked = turnOf({ outcome: 'needs_input', reason: 'needs_input', request: connection, files: [{ path: 'x.pipe', change: 'modified' }] });
	const unmount = await render(rowOf(asked), asked, 'ready');
	button('Add connection…').click();
	button('Continue').click();
	button('Undo').click();
	await unmount();
	assert.deepEqual(pressed, [
		[7, { kind: 'action', id: OPEN_CONNECTIONS }],
		[7, { kind: 'action', id: CONTINUE }],
		[7, { kind: 'action', id: UNDO }],
	]);
	uninstall();
});
