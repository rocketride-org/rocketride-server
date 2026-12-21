// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for ChatComposer (one-box layout, keys, draft, hand-back) and ChatView's composerHidden. */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { shallow, find } from '../../../util/testShallow';
import { ChatView } from '../ChatView';
import type { ChatTurnView } from '../types';
import { ChatComposer, type ChatComposerProps } from './ChatInputField';

const noop = (): undefined => undefined;
const ROW = { start: <i data-start="1" />, end: <i data-end="1" /> };
const turnIn = (phase: ChatTurnView['phase'], extra: Partial<ChatTurnView> = {}): ChatTurnView => ({ phase, returned: null, stop: noop, editQueued: noop, removeQueued: noop, asks: [], answerAsk: noop, draft: { get: () => '', set: noop }, ...extra });

/** Shallow-renders the composer with a stand-in textarea behind its ref. */
function mount(props: Partial<ChatComposerProps>) {
	const c = shallow(ChatComposer as (p: ChatComposerProps) => React.ReactElement, { onSend: noop, controlsRow: ROW, ...props });
	const el = { focused: 0, scrollHeight: 40, style: {} as Record<string, string>, focus: () => void el.focused++ };
	let tree = c.render();
	const textarea = () => find(tree, (e) => e.type === 'textarea') as React.ReactElement<Record<string, (e: unknown) => void>>;
	(textarea() as unknown as { ref: { current: unknown } }).ref.current = el;
	const draw = (next?: Partial<ChatComposerProps>) => (tree = c.render(next));
	const fire = (name: string, event: Record<string, unknown> = {}) => {
		textarea().props[name]({ preventDefault: noop, nativeEvent: {}, ...event });
		draw();
	};
	return { el, draw, fire, textarea, tree: () => tree };
}

describe('ChatComposer', () => {
	it('draws one box: input, slot, start, end, Stop, Send, then the hint', () => {
		const html = renderToStaticMarkup(<ChatComposer onSend={noop} controlsRow={ROW} turn={turnIn('running')} leadingInputSlot={<b data-slot="1" />} hint="hint text" />);
		const at = ['<textarea', 'data-slot', 'data-start', 'data-end', '>Stop<', '>Send<', 'hint text'].map((n) => html.indexOf(n));
		assert.ok(
			at.every((i, k) => i >= 0 && (k === 0 || i > at[k - 1])),
			String(at)
		);
		const idle = renderToStaticMarkup(<ChatComposer onSend={noop} controlsRow={ROW} turn={turnIn('idle')} />);
		assert.doesNotMatch(idle, /Stop/);
		assert.match(idle, /disabled="">Send</, 'nothing to send yet');
		assert.match(renderToStaticMarkup(<ChatComposer onSend={noop} controlsRow={ROW} turn={turnIn('stopping')} />), /disabled="">Stopping…</);
		// floor (Chrome 81 / Safari 13): the box, bar and groups are spaced by margins, not flex gap, inset or aspect-ratio
		for (const [, style] of html.matchAll(/<(?:div|span) style="([^"]*)"/g)) assert.doesNotMatch(style, /(^|;)(row-|column-)?gap:|inset|aspect-ratio/, style);
	});

	it('the box, not the input, shows the focus ring', () => {
		const m = mount({});
		const box = () => (find(m.tree(), (e) => e.type === 'div' && [(e.props as { children: unknown }).children].flat().includes(m.textarea())) as React.ReactElement<{ style: { borderColor: string } }>).props.style.borderColor;
		m.fire('onFocus');
		assert.equal(box(), 'var(--rr-border-focus)');
		m.fire('onBlur');
		assert.equal(box(), 'var(--rr-border-input)');
	});

	it('Enter sends the trimmed text; Shift+Enter and IME composing do not; Escape stops only a running turn', () => {
		const sent: string[] = [];
		let stops = 0;
		const m = mount({ onSend: (t) => sent.push(t), turn: turnIn('idle', { stop: () => void stops++ }) });
		m.fire('onChange', { target: { value: '  hello  ' } });
		m.fire('onKeyDown', { key: 'Enter', shiftKey: true });
		m.fire('onKeyDown', { key: 'Enter', nativeEvent: { isComposing: true } });
		assert.deepEqual(sent, []);
		m.fire('onKeyDown', { key: 'Enter' });
		assert.deepEqual(sent, ['hello']);
		assert.equal(m.textarea().props.value, '');
		m.fire('onKeyDown', { key: 'Escape' });
		m.draw({ turn: turnIn('running', { stop: () => void stops++ }) });
		m.fire('onKeyDown', { key: 'Escape', nativeEvent: { isComposing: true } });
		assert.equal(stops, 0);
		m.fire('onKeyDown', { key: 'Escape' });
		assert.equal(stops, 1);
	});

	it('a press on the bar or a group focuses the input; a press on a control, or while disabled, does not', () => {
		const m = mount({});
		const bar = {};
		const press = () => (find(m.tree(), (e) => typeof (e.props as { onMouseDown?: unknown }).onMouseDown === 'function')!.props as { onMouseDown: (e: unknown) => void }).onMouseDown;
		for (const target of [{ parentNode: { parentNode: bar } }, bar, { parentNode: bar }]) press()({ target, currentTarget: bar, preventDefault: noop });
		assert.equal(m.el.focused, 2);
		m.draw({ disabled: true });
		press()({ target: bar, currentTarget: bar, preventDefault: noop });
		assert.equal(m.el.focused, 2);
	});

	it('text handed back by Stop or Edit goes before the draft and takes the focus', () => {
		const m = mount({ turn: turnIn('idle') });
		m.fire('onChange', { target: { value: 'mine' } });
		m.draw({ turn: turnIn('idle', { returned: { id: 1, text: 'back' } }) });
		assert.equal(m.textarea().props.value, 'back\n\nmine');
		assert.equal(m.el.focused, 1);
	});

	it('shown again, it takes up the draft another box wrote and only then sizes the textarea', () => {
		const held = { text: '' };
		const m = mount({ hidden: true, turn: turnIn('idle', { draft: { get: () => held.text, set: (t) => void (held.text = t) } }) });
		m.fire('onChange', { target: { value: 'stale' } });
		assert.equal(m.el.style.height, undefined, 'a hidden textarea measures 0, so it is not sized');
		held.text = 'typed in the start box';
		m.draw({ hidden: false });
		assert.equal(m.textarea().props.value, 'typed in the start box');
		assert.equal(held.text, 'typed in the start box', 'the stale text did not overwrite the draft');
		assert.equal(m.el.style.height, '40px');
	});
});

describe('ChatView composerHidden', () => {
	it('keeps the composer mounted and tells it, only hiding its wrapper', () => {
		const wrapper = (composerHidden?: boolean) => {
			const tree = ChatView({ messages: [], isTyping: false, isConnected: true, onSend: noop, composerHidden }) as React.ReactElement;
			const div = find(tree, (e) => (e.props as { children?: React.ReactElement }).children?.type === ChatComposer) as React.ReactElement<{ style: React.CSSProperties; children: React.ReactElement<ChatComposerProps> }>;
			return [div.props.style.display, div.props.children.props.hidden];
		};
		assert.deepEqual(wrapper(true), ['none', true]);
		assert.deepEqual(wrapper(), ['contents', false]);
	});
});
