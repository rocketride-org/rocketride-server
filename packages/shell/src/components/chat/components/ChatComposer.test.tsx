// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** node:test suite for ChatInputField (one-box layout, keys, hand-back). */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { shallow, find } from '../../../util/testShallow';
import type { ChatTurnView } from '../types';
import { ChatInputField, type ChatInputFieldProps } from './ChatInputField';

const noop = (): undefined => undefined;
const ROW = { start: <i data-start="1" />, end: <i data-end="1" /> };
const turnIn = (phase: ChatTurnView['phase'], extra: Partial<ChatTurnView> = {}): ChatTurnView => ({ phase, returned: null, stop: noop, editQueued: noop, removeQueued: noop, asks: [], answerAsk: noop, draft: { get: () => '', set: noop }, ...extra });

/** Shallow-renders the composer with a stand-in textarea behind its ref. */
function mount(props: Partial<ChatInputFieldProps>) {
	const c = shallow(ChatInputField as (p: ChatInputFieldProps) => React.ReactElement, { onSend: noop, controlsRow: ROW, ...props });
	const el = { focused: 0, scrollHeight: 40, style: {} as Record<string, string>, focus: () => void el.focused++ };
	let tree = c.render();
	const textarea = () => find(tree, (e) => e.type === 'textarea') as React.ReactElement<Record<string, (e: unknown) => void>>;
	(textarea() as unknown as { ref: { current: unknown } }).ref.current = el;
	const draw = (next?: Partial<ChatInputFieldProps>) => (tree = c.render(next));
	const fire = (name: string, event: Record<string, unknown> = {}) => {
		textarea().props[name]({ preventDefault: noop, nativeEvent: {}, ...event });
		draw();
	};
	return { el, draw, fire, textarea, tree: () => tree };
}

describe('ChatInputField', () => {
	it('draws one box: input, slot, start, end, Stop, Send, then the hint', () => {
		const html = renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={ROW} turn={turnIn('running')} leadingInputSlot={<b data-slot="1" />} hint="hint text" />);
		const at = ['<textarea', 'data-slot', 'data-start', 'data-end', '>Stop<', '>Send<', 'hint text'].map((n) => html.indexOf(n));
		assert.ok(
			at.every((i, k) => i >= 0 && (k === 0 || i > at[k - 1])),
			String(at)
		);
		const idle = renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={ROW} turn={turnIn('idle')} />);
		assert.doesNotMatch(idle, /Stop/);
		assert.match(idle, /disabled="">Send</, 'nothing to send yet');
		assert.match(renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={ROW} turn={turnIn('stopping')} />), /disabled="">Stopping…</);
	});

	it("a tray is drawn inside the box between the input and the bar, under a top rule; without one the markup is as it was", () => {
		const without = renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={ROW} turn={turnIn('idle')} />);
		const withTray = renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={{ ...ROW, tray: <section data-tray="1">panel</section> }} turn={turnIn('idle')} />);
		const at = ['<textarea', 'data-tray', 'data-start', 'data-end', '>Send<'].map((n) => withTray.indexOf(n));
		assert.ok(
			at.every((i, k) => i >= 0 && (k === 0 || i > at[k - 1])),
			String(at)
		);
		const holder = withTray.slice(withTray.lastIndexOf('<div', withTray.indexOf('data-tray')), withTray.indexOf('data-tray'));
		assert.match(holder, /border-top:1px solid var\(--rr-border\)/, 'its rule, in a theme token');
		assert.equal(withTray.replace(/<div style="[^"]*"><section data-tray="1">panel<\/section><\/div>/, ''), without, 'the tray is the only difference');
		assert.equal(renderToStaticMarkup(<ChatInputField onSend={noop} controlsRow={{ ...ROW, tray: null }} turn={turnIn('idle')} />), without, 'an empty tray draws nothing');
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
});
