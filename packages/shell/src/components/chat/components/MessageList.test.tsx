// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for MessageList: the default look stays as it is, and the transcript look's segments, fold and approve card. */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import type { ChatAskView, ChatMessage, ChatTurnView } from '../types';
import { ApproveCard } from './ApproveCard';
import { foldEntries, foldThinking } from './foldThinking';
import { MessageList, type MessageListProps } from './MessageList';

const noop = (): undefined => undefined;
const turnIn = (extra: Partial<ChatTurnView> = {}): ChatTurnView => ({ phase: 'running', returned: null, stop: noop, editQueued: noop, removeQueued: noop, asks: [], answerAsk: noop, ...extra });
const row = (id: number, sender: ChatMessage['sender'], text: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({ id, sender, text, timestamp: '09:00', ...extra });
const step = (id: number): ChatMessage => row(id, 'status', `Read ${id}.pipe`, { sseType: 'step' });

const ASK: ChatAskView = { id: 1, card: { title: 'Publish it' } };
const ROWS: ChatMessage[] = [row(1, 'user', 'Build me a pipe'), row(2, 'status', 'Reading', { sseType: 'thinking' }), row(3, 'bot', 'Here is the plan.', { card: { tone: 'success', title: 'Done' } }), row(4, 'user', 'again'), row(5, 'bot', 'Boom', { isError: true })];

/** Renders the list and records the row and `isLatest` of every avatar call. */
function draw(props: Partial<MessageListProps> = {}) {
	const avatars: Array<[number, boolean]> = [];
	const html = renderToStaticMarkup(<MessageList messages={ROWS} isTyping={false} variant="transcript" renderAvatar={(m, at) => void avatars.push([m.id, at.isLatest])} {...props} />);
	return { html, avatars };
}

describe('MessageList', () => {
	it('draws the default look whatever the transcript props are', () => {
		const live = { isTyping: true, turn: turnIn({ asks: [ASK] }) };
		const plain = renderToStaticMarkup(<MessageList messages={ROWS} {...live} />);
		const { html, avatars } = draw({ ...live, variant: undefined });
		assert.equal(html, plain);
		assert.equal(draw({ ...live, variant: 'bubbles' }).html, plain);
		assert.deepEqual(avatars, []);
		// the stock pieces the transcript look replaces
		for (const stock of [/role="alert"/, /background-color:var\(--rr-brand\)/, />Approve</, /rr-chat-dot/]) assert.match(plain, stock);
		assert.doesNotMatch(plain, /Allow once/);
	});

	it('draws one avatar per agent segment, the last one latest, and opens a segment for a turn with no row back yet', () => {
		assert.deepEqual(draw().avatars, [
			[2, false],
			[5, true],
		]);
		const waiting = draw({ messages: [...ROWS, row(6, 'user', 'next'), row(7, 'user', 'later', { queued: true })], isTyping: true, turn: turnIn() });
		assert.deepEqual(waiting.avatars, [
			[2, false],
			[5, false],
			[6, true],
		]);
	});

	it("folds a turn's steps into one group across an answered ask and a queued message it took mid-way", () => {
		const thread = [row(1, 'user', 'go'), step(2), row(3, 'status', 'Approved: Write x', { sseType: 'approval' }), step(4), row(5, 'user', 'also this'), step(6), row(7, 'bot', 'Done', { elapsedMs: 3000 }), step(8)];
		const shape = foldThinking(thread).map((it) => (it.kind === 'message' ? it.message.id : { rows: it.messages.map((m) => m.id), closing: it.closing?.id }));
		assert.deepEqual(shape, [1, { rows: [2, 4, 6], closing: 7 }, 3, 5, 7, { rows: [8], closing: undefined }]);
	});

	it('counts every step a row stands for', () => {
		assert.equal(foldEntries([{ ...step(1), times: 14 }, step(2)]).steps, 15);
	});

	it('lets renderCard replace the stock card in any look, and null keep it', () => {
		for (const variant of [undefined, 'transcript'] as const) {
			const replaced = draw({ variant, renderCard: (m) => (m.card ? <b data-card={m.id} /> : null) }).html;
			assert.match(replaced, /data-card="3"/);
			assert.doesNotMatch(replaced, /Turn result:/);
			assert.match(draw({ variant, renderCard: () => null }).html, /Turn result: Done/);
		}
	});

	it('shows the approve card and nothing that spins while the turn waits on the user', () => {
		const { html } = draw({ messages: [row(1, 'user', 'go'), step(2)], isTyping: true, turn: turnIn({ asks: [ASK] }) });
		assert.match(html, /Allow once/);
		assert.doesNotMatch(html, /rr-chat-dot|rr-chat-spin/);
		assert.match(draw({ messages: [row(1, 'user', 'go'), step(2)], isTyping: true, turn: turnIn() }).html, /rr-chat-spin/);
		const next = draw({ messages: [row(1, 'user', 'go'), step(2), row(3, 'bot', 'Done'), row(4, 'user', 'next')], isTyping: true, turn: turnIn() }).html;
		assert.doesNotMatch(next, /rr-chat-spin/, "an earlier turn's steps stay closed");
		assert.match(next, /rr-chat-dot/);
	});

	it('approves only from the buttons (Enter on the card does nothing, Escape denies), with no Always allow without a label', () => {
		const answers: string[] = [];
		const card = ApproveCard({ ask: ASK, onAnswer: (answer) => answers.push(answer) }) as React.ReactElement<{ onKeyDown: (e: unknown) => void }>;
		card.props.onKeyDown({ key: 'Enter', preventDefault: noop });
		assert.deepEqual(answers, []);
		card.props.onKeyDown({ key: 'Escape', preventDefault: noop });
		assert.deepEqual(answers, ['deny']);
		const buttons = (ask: ChatAskView): number => renderToStaticMarkup(<ApproveCard ask={ask} onAnswer={noop} />).split('<button').length - 1;
		assert.equal(buttons(ASK), 2);
		assert.equal(buttons({ id: 2, card: { ...ASK.card, alwaysLabel: 'Always allow publishing' } }), 3);
	});
});
