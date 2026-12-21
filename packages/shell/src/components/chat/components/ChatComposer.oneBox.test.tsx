// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the composer's two layouts. Without a `controlsRow` the
 * composer renders exactly as it always has (every chat but the agent's uses
 * that path), pinned here as literal markup. With one it is a single bordered
 * box: the input on top, the host's controls, Stop and Send along its bottom
 * edge. Run via `./builder shell:test`.
 *
 * The package has no DOM library and static markup runs no effects, so the
 * focus, keyboard and show-again cases render into the smallest document
 * react-dom/client works against, as ChatView.composerHidden.test does.
 */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';
import React, { type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { ChatView } from '../ChatView';
import type { ChatTurnView } from '../types';
import { ChatComposer, ChatInputField } from './ChatInputField';

const load = createRequire(__filename);
const noop = (): undefined => undefined;

/**
 * A turn view in a given phase.
 *
 * @param phase - The turn's phase.
 * @param stop - Called by Stop and by Escape.
 * @returns The turn view.
 */
function turnIn(phase: ChatTurnView['phase'], stop: () => void = noop): ChatTurnView {
	return { phase, returned: null, stop, editQueued: noop, removeQueued: noop, asks: [], answerAsk: noop, draft: { get: () => '', set: noop } };
}

// =============================================================================
// WITHOUT A CONTROLS ROW: AS BEFORE
// =============================================================================

/**
 * The markup each composer without a controls row rendered before the one-box
 * layout, word for word: the playground's prompt bar, Aparavi's chat and the
 * component gallery all draw this path, so none of them may change.
 */
const BEFORE: Record<string, string> = {
	'field-default':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask anything…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div>',
	'field-disabled':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border);opacity:0.6;transition:border-color 0.15s" disabled="" placeholder="Connecting…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div>',
	'field-playground-attach':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><b data-slot="1"></b><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask X a question…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:pointer;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button)">Send</button></div><div style="max-width:720px;margin:6px auto 0;font-size:11px;color:var(--rr-text-caption);text-align:center">hint text</div></div>',
	'composer-running':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask anything…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:pointer;border:1px solid transparent;white-space:nowrap;background:transparent;border-color:var(--rr-brand);color:var(--rr-brand)">Stop</button><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div>',
	'composer-stopping':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask anything…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:transparent;border-color:var(--rr-brand);color:var(--rr-brand);opacity:0.5;pointer-events:none" disabled="">Stopping…</button><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div>',
	'composer-hidden':
		'<div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask anything…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div>',
	'view-aparavi':
		'<div style="display:flex;flex-direction:column;width:100%;height:100%;min-height:0;background-color:var(--rr-bg-default);font-family:var(--rr-font-family-widget);font-size:var(--rr-font-size-widget)"><div style="flex:1;display:flex;align-items:center;justify-content:center;padding:16px 20px;min-height:0"><div style="display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:48px 24px;border:1px dashed var(--rr-border-hover);border-radius:10px;background:var(--rr-bg-surface-alt)"><div style="font-size:15px;font-weight:700;color:var(--rr-text-primary)">No messages yet</div><div style="font-size:13px;color:var(--rr-text-secondary);margin:6px 0 16px;max-width:380px">Start the conversation below.</div></div></div><div style="display:contents"><div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border-input);opacity:1;transition:border-color 0.15s" placeholder="Ask about your Aparavi data..."></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div></div></div>',
	'view-hidden':
		'<div style="display:flex;flex-direction:column;width:100%;height:100%;min-height:0;background-color:var(--rr-bg-default);font-family:var(--rr-font-family-widget);font-size:var(--rr-font-size-widget)"><div style="flex:1;display:flex;align-items:center;justify-content:center;padding:16px 20px;min-height:0"><div style="display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:48px 24px;border:1px dashed var(--rr-border-hover);border-radius:10px;background:var(--rr-bg-surface-alt)"><div style="font-size:15px;font-weight:700;color:var(--rr-text-primary)">No messages yet</div><div style="font-size:13px;color:var(--rr-text-secondary);margin:6px 0 16px;max-width:380px">Start the conversation below.</div></div></div><div style="display:none"><div style="flex-shrink:0;border-top:1px solid var(--rr-border);padding:12px 16px;background-color:var(--rr-bg-paper)"><div style="display:flex;align-items:flex-end;gap:10px;max-width:720px;margin:0 auto"><textarea rows="1" style="width:100%;padding:7px 10px;font-size:13px;border:1px solid var(--rr-border-input);border-radius:5px;background:var(--rr-bg-input);color:var(--rr-text-primary);outline:none;box-sizing:border-box;font-family:inherit;resize:none;min-height:36px;max-height:120px;overflow-y:auto;line-height:1.5;border-color:var(--rr-border);opacity:0.6;transition:border-color 0.15s" disabled="" placeholder="Connecting…"></textarea><button type="button" style="display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 16px;font-family:inherit;font-size:13px;font-weight:600;border-radius:7px;cursor:default;border:1px solid transparent;white-space:nowrap;background:var(--rr-bg-button);border-color:var(--rr-bg-button);color:var(--rr-fg-button);opacity:0.5;pointer-events:none" disabled="">Send</button></div></div></div></div>',
};

/** The same cases, rendered now. */
const NOW: Record<string, () => ReactNode> = {
	'field-default': () => <ChatInputField onSend={noop} />,
	'field-disabled': () => <ChatInputField onSend={noop} disabled placeholder="P" />,
	'field-playground-attach': () => <ChatInputField onSend={noop} autoFocus placeholder="Ask X a question…" leadingInputSlot={<b data-slot="1" />} allowEmpty hint="hint text" />,
	'composer-running': () => <ChatComposer onSend={noop} turn={turnIn('running')} />,
	'composer-stopping': () => <ChatComposer onSend={noop} turn={turnIn('stopping')} />,
	'composer-hidden': () => <ChatComposer onSend={noop} hidden />,
	'view-aparavi': () => <ChatView messages={[]} isTyping={false} isConnected onSend={noop} placeholder="Ask about your Aparavi data..." />,
	'view-hidden': () => <ChatView messages={[]} isTyping={false} isConnected={false} onSend={noop} composerHidden />,
};

describe('ChatComposer without a controls row', () => {
	for (const [name, before] of Object.entries(BEFORE)) {
		it(`renders ${name} exactly as before`, () => {
			assert.equal(renderToStaticMarkup(<>{NOW[name]()}</>), before);
		});
	}
});

// =============================================================================
// WITH A CONTROLS ROW: ONE BOX
// =============================================================================

const START = <i data-start="1" />;
const END = <i data-end="1" />;

/**
 * Renders a composer with a controls row.
 *
 * @param props - Props beyond onSend and controlsRow.
 * @param controlsRow - The host's controls (both markers by default).
 * @returns The markup.
 */
function boxed(props: Partial<React.ComponentProps<typeof ChatComposer>> = {}, controlsRow: { start?: ReactNode; end?: ReactNode } = { start: START, end: END }): string {
	return renderToStaticMarkup(<ChatComposer onSend={noop} controlsRow={controlsRow} {...props} />);
}

/** The position of each needle in the markup, asserting it is there. */
function at(html: string, ...needles: string[]): number[] {
	return needles.map((n) => {
		const i = html.indexOf(n);
		assert.ok(i >= 0, `${n} is in the markup`);
		return i;
	});
}

/** The inline style of the element whose opening tag starts at `index`. */
function styleAt(html: string, index: number): string {
	const tag = html.slice(index, html.indexOf('>', index));
	return /style="([^"]*)"/.exec(tag)?.[1] ?? '';
}

/** The opening tag of the box: the element that holds the textarea. */
function boxTag(html: string): number {
	const textarea = html.indexOf('<textarea');
	return html.lastIndexOf('<div', textarea);
}

describe('ChatComposer with a controls row', () => {
	it('draws one box: the input first, then the start controls, the end controls, Stop and Send', () => {
		const html = boxed({ turn: turnIn('running') });
		assert.equal(html.match(/<textarea/g)?.length, 1, 'one textarea');
		const [textarea, start, end, stop, send] = at(html, '<textarea', 'data-start', 'data-end', '>Stop</button>', '>Send</button>');
		assert.ok(textarea < start && start < end && end < stop && stop < send, 'input, start, end, Stop, Send in that order');
		const box = boxTag(html);
		assert.ok(html.slice(box).startsWith('<div style="'), 'the textarea sits directly in the box');
		const style = styleAt(html, box);
		assert.match(style, /max-width:720px/, 'the box is the chat column wide');
		assert.match(style, /margin:0 auto/, 'and centred');
		assert.match(style, /border-width:1px;border-style:solid/, 'the box carries the border');
		assert.match(style, /border-color:var\(--rr-border-input\)/);
	});

	it('the input inside the box has no border or width cap of its own', () => {
		const html = boxed();
		const style = styleAt(html, html.indexOf('<textarea'));
		assert.match(style, /border:0/);
		assert.doesNotMatch(style, /border-color|66\.667%/);
		assert.match(style, /max-height:120px/, 'it grows to the same height as before');
		assert.doesNotMatch(html, /66\.667%/);
	});

	it('shows no Stop while idle, and a disabled Stopping… while stopping', () => {
		assert.doesNotMatch(boxed({ turn: turnIn('idle') }), />Stop/);
		const html = boxed({ turn: turnIn('stopping') });
		const [stopping] = at(html, 'Stopping…</button>');
		const tag = html.slice(html.lastIndexOf('<button', stopping), stopping);
		assert.match(tag, /disabled=""/);
	});

	it('Stop and Send are the small buttons, so they fit the bar', () => {
		const html = boxed({ turn: turnIn('running') });
		for (const label of ['>Stop</button>', '>Send</button>']) {
			const end = html.indexOf(label);
			assert.match(styleAt(html, html.lastIndexOf('<button', end)), /height:26px/, `${label} is small`);
		}
	});

	it('a start-only or end-only row still puts Send last', () => {
		for (const row of [{ start: START }, { end: END }, {}]) {
			const html = boxed({}, row);
			const [textarea, send] = at(html, '<textarea', '>Send</button>');
			assert.ok(textarea < send);
			if (row.start) assert.ok(html.indexOf('data-start') > textarea && html.indexOf('data-start') < send);
			if ('end' in row) assert.ok(html.indexOf('data-end') > textarea && html.indexOf('data-end') < send);
		}
	});

	it('keeps the leading slot (at the bar’s start) and the hint (under the box)', () => {
		const html = boxed({ leadingInputSlot: <b data-slot="1" />, hint: 'hint text' });
		const [textarea, slot, start, send, hint] = at(html, '<textarea', 'data-slot', 'data-start', '>Send</button>', 'hint text');
		assert.ok(textarea < slot && slot < start && start < send && send < hint);
	});

	it('disabled: the input and Send are off and read Connecting…, the host controls still render', () => {
		const html = boxed({ disabled: true, placeholder: 'P' });
		assert.match(html, /<textarea[^>]*disabled=""[^>]*placeholder="Connecting…"/);
		assert.match(html, /disabled="">Send<\/button>/);
		assert.match(styleAt(html, boxTag(html)), /border-color:var\(--rr-border\)(;|$)/);
		assert.match(styleAt(html, html.indexOf('<textarea')), /opacity:0\.6/);
		at(html, 'data-start', 'data-end');
	});

	it('the bar wraps in a narrow container, spaced by margins (no flex gap, inset or aspect-ratio)', () => {
		const html = boxed({ turn: turnIn('running'), leadingInputSlot: <b data-slot="1" />, hint: 'h' });
		// the box, the bar and its groups: every div of the composer but the outer container and the hint
		const divs = [...html.matchAll(/<div style="([^"]*)"/g)].map((m) => m[1]);
		const ours = divs.slice(1, -1);
		assert.ok(ours.length >= 4, 'box, bar, start group, end group');
		for (const style of ours) {
			assert.doesNotMatch(style, /(^|;)(row-|column-)?gap:|inset|aspect-ratio/, style);
			for (const colour of style.match(/#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(/gi) ?? []) assert.fail(`colour ${colour} is not an --rr-* token: ${style}`);
		}
		assert.ok(ours.filter((s) => /flex-wrap:wrap/.test(s)).length >= 3, 'the bar and both groups wrap');
		assert.ok(
			ours.some((s) => /margin-left:auto/.test(s)),
			'the end group keeps to the right edge, wrapped or not'
		);
		const spans = [...html.matchAll(/<span style="([^"]*)"/g)].map((m) => m[1]);
		for (const style of spans) assert.doesNotMatch(style, /gap:|inset|aspect-ratio/, style);
	});
});

// =============================================================================
// STAND-IN DOCUMENT
// =============================================================================

/** The height a displayed textarea measures in the stand-in document. */
const SHOWN_HEIGHT = 40;

/** A node of the stand-in document. */
class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;
	constructor(
		readonly ownerDocument: FakeDocument | null,
		readonly nodeType: number,
		readonly nodeName: string
	) {}
	get firstChild(): FakeNode | null {
		return this.childNodes[0] ?? null;
	}
	get lastChild(): FakeNode | null {
		return this.childNodes[this.childNodes.length - 1] ?? null;
	}
	get nextSibling(): FakeNode | null {
		const siblings = this.parentNode?.childNodes ?? [];
		return siblings[siblings.indexOf(this) + 1] ?? null;
	}
	get textContent(): string {
		return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((c) => c.textContent).join('');
	}
	set textContent(value: string) {
		for (const child of this.childNodes) child.parentNode = null;
		this.childNodes = [];
		if (value) this.appendChild((this.ownerDocument as FakeDocument).createTextNode(value));
	}
	appendChild(child: FakeNode): FakeNode {
		return this.insertBefore(child, null);
	}
	insertBefore(child: FakeNode, before: FakeNode | null): FakeNode {
		child.parentNode?.removeChild(child);
		const at = before ? this.childNodes.indexOf(before) : -1;
		if (at < 0) this.childNodes.push(child);
		else this.childNodes.splice(at, 0, child);
		child.parentNode = this;
		return child;
	}
	removeChild(child: FakeNode): FakeNode {
		this.childNodes.splice(this.childNodes.indexOf(child), 1);
		child.parentNode = null;
		return child;
	}
	addEventListener(): void {}
	removeEventListener(): void {}
}

/** An element of the stand-in document. */
class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
	value = '';
	defaultValue = '';
	scrollTop = 0;
	/** How often the element was focused. */
	focusCount = 0;
	constructor(
		ownerDocument: FakeDocument | null,
		tagName: string,
		readonly namespaceURI: string
	) {
		super(ownerDocument, 1, tagName);
		this.tagName = tagName;
		const style: Record<string, unknown> = {};
		this.style = Object.assign(style, {
			setProperty: (name: string, value: string) => {
				style[name] = value;
			},
			removeProperty: (name: string) => {
				delete style[name];
			},
		});
	}
	/** 0 under a `display: none` ancestor, as in a browser; a fixed height otherwise. */
	get scrollHeight(): number {
		if (this.style.display === 'none') return 0;
		for (let node = this.parentNode; node; node = node.parentNode) {
			if (node instanceof FakeElement && node.style.display === 'none') return 0;
		}
		return SHOWN_HEIGHT;
	}
	get clientHeight(): number {
		return 0;
	}
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}
	getAttribute(name: string): string | null {
		return this.attributes.get(name) ?? null;
	}
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}
	scrollIntoView(): void {}
	focus(): void {
		this.focusCount += 1;
	}
	blur(): void {}
}

/** The stand-in document. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	readonly activeElement = null;
	constructor() {
		super(null, 9, '#document');
		this.body = this.appendChild(this.createElement('body')) as FakeElement;
	}
	createElement(tag: string): FakeElement {
		return new FakeElement(this, tag.toUpperCase(), 'http://www.w3.org/1999/xhtml');
	}
	createElementNS(ns: string, tag: string): FakeElement {
		return new FakeElement(this, tag, ns);
	}
	createTextNode(text: string): FakeNode {
		const node = new FakeNode(this, 3, '#text');
		node.nodeValue = text;
		return node;
	}
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/** A mounted tree in the stand-in document. */
interface Mounted {
	render: (node: ReactNode) => Promise<void>;
	/** Every element under the root, in document order. */
	elements: () => FakeElement[];
	/** The composer's textarea. */
	textarea: () => FakeElement;
	/** Calls a React handler of an element, inside act. */
	fire: (el: FakeElement, handler: string, event?: Record<string, unknown>) => Promise<void>;
	unmount: () => Promise<void>;
}

/**
 * Installs the stand-in document as `document` / `window` and mounts a root in it.
 *
 * @param body - The test, given the mounted root.
 */
async function withDom(body: (m: Mounted) => Promise<void>): Promise<void> {
	const document = new FakeDocument();
	const globals = globalThis as unknown as Record<string, unknown>;
	const hadResizeObserver = 'ResizeObserver' in globals;
	// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
	globals.window = { document, event: undefined, HTMLIFrameElement: class {}, top: null, self: {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	// The message list pins its scroll on resize.
	if (!hadResizeObserver)
		globals.ResizeObserver = class {
			observe(): void {}
			disconnect(): void {}
		};
	try {
		// step: loaded only now, so react-dom sees the stand-in document from its first line
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const container = document.body.appendChild(document.createElement('div')) as FakeElement;
		const root = createRoot(container as unknown as HTMLElement);
		const elements = () => elementsUnder(container);
		const mounted: Mounted = {
			render: async (node) => {
				await React.act(async () => root.render(node));
			},
			elements,
			textarea: () => {
				const found = elements().filter((e) => e.tagName === 'TEXTAREA');
				assert.equal(found.length, 1, 'one textarea');
				return found[0];
			},
			fire: async (el, handler, event = {}) => {
				const record = el as unknown as Record<string, Record<string, (e: unknown) => void>>;
				const key = Object.keys(record).find((k) => k.startsWith('__reactProps$')) as string;
				const fn = record[key][handler];
				assert.equal(typeof fn, 'function', `${el.tagName} has ${handler}`);
				await React.act(async () => fn({ target: el, currentTarget: el, preventDefault: noop, nativeEvent: {}, ...event }));
			},
			unmount: async () => {
				await React.act(async () => root.unmount());
			},
		};
		await body(mounted);
	} finally {
		delete globals.window;
		delete globals.document;
		delete globals.IS_REACT_ACT_ENVIRONMENT;
		if (!hadResizeObserver) delete globals.ResizeObserver;
	}
}

const ROW = { start: START, end: END };

describe('ChatComposer focus ring', () => {
	it('with a controls row the box takes the focus colour while the input has the focus', async () => {
		await withDom(async (m) => {
			await m.render(<ChatComposer onSend={noop} controlsRow={ROW} />);
			const box = m.textarea().parentNode as FakeElement;
			assert.equal(box.style.borderColor, 'var(--rr-border-input)');
			await m.fire(m.textarea(), 'onFocus');
			assert.equal(box.style.borderColor, 'var(--rr-border-focus)');
			assert.equal(m.textarea().style.borderColor, undefined, 'the input draws no ring of its own');
			await m.fire(m.textarea(), 'onBlur');
			assert.equal(box.style.borderColor, 'var(--rr-border-input)');
			await m.render(<ChatComposer onSend={noop} controlsRow={ROW} disabled />);
			assert.equal(box.style.borderColor, 'var(--rr-border)');
			await m.unmount();
		});
	});

	it('without one the input itself takes the focus colour, as before', async () => {
		await withDom(async (m) => {
			await m.render(<ChatComposer onSend={noop} />);
			await m.fire(m.textarea(), 'onFocus');
			assert.equal(m.textarea().style.borderColor, 'var(--rr-border-focus)');
			await m.fire(m.textarea(), 'onBlur');
			assert.equal(m.textarea().style.borderColor, 'var(--rr-border-input)');
			await m.unmount();
		});
	});
});

describe('ChatComposer keyboard', () => {
	for (const row of [undefined, ROW]) {
		const label = row ? 'with a controls row' : 'without a controls row';

		it(`${label}: Enter sends the trimmed text and clears the box; Shift+Enter and composing do not`, async () => {
			await withDom(async (m) => {
				const sent: string[] = [];
				await m.render(<ChatComposer onSend={(t) => sent.push(t)} controlsRow={row} />);
				await m.fire(m.textarea(), 'onChange', { target: { value: '  hello  ' } });
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Enter', shiftKey: true, nativeEvent: {} });
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Enter', shiftKey: false, nativeEvent: { isComposing: true } });
				assert.deepEqual(sent, []);
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Enter', shiftKey: false, nativeEvent: {} });
				assert.deepEqual(sent, ['hello']);
				assert.equal(m.textarea().value, '');
				await m.unmount();
			});
		});

		it(`${label}: Escape stops a running turn once, and does nothing idle or composing`, async () => {
			await withDom(async (m) => {
				let stops = 0;
				const stop = () => void (stops += 1);
				await m.render(<ChatComposer onSend={noop} controlsRow={row} turn={turnIn('idle', stop)} />);
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Escape', nativeEvent: {} });
				assert.equal(stops, 0);
				await m.render(<ChatComposer onSend={noop} controlsRow={row} turn={turnIn('running', stop)} />);
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Escape', nativeEvent: { isComposing: true } });
				assert.equal(stops, 0);
				await m.fire(m.textarea(), 'onKeyDown', { key: 'Escape', nativeEvent: {} });
				assert.equal(stops, 1);
				await m.unmount();
			});
		});
	}
});

describe('ChatComposer with a controls row inside ChatView', () => {
	it('showing it again takes up the held draft without remounting and sizes the textarea', async () => {
		await withDom(async (m) => {
			const held = { text: '' };
			const turn: ChatTurnView = { ...turnIn('idle'), draft: { get: () => held.text, set: (t) => void (held.text = t) } };
			const view = (composerHidden: boolean) => <ChatView messages={[]} isTyping={false} isConnected onSend={noop} emptySlot={<i data-start-marker="1" />} controlsRow={ROW} turn={turn} composerHidden={composerHidden} />;
			await m.render(view(true));
			const hiddenBox = m.textarea();
			assert.notEqual(hiddenBox.style.height, '0px', 'a hidden textarea is not sized');
			held.text = 'typed in the start box';
			await m.render(view(false));
			assert.equal(m.textarea(), hiddenBox, 'the same textarea: nothing remounted');
			assert.equal(hiddenBox.value, 'typed in the start box');
			assert.equal(held.text, 'typed in the start box');
			assert.equal(hiddenBox.style.height, `${SHOWN_HEIGHT}px`);
			await m.unmount();
		});
	});

	it('text handed back by Stop or Edit lands in the box and focuses it', async () => {
		await withDom(async (m) => {
			const view = (returned: ChatTurnView['returned']) => <ChatComposer onSend={noop} controlsRow={ROW} turn={{ ...turnIn('idle'), returned }} />;
			await m.render(view(null));
			await m.fire(m.textarea(), 'onChange', { target: { value: 'mine' } });
			await m.render(view({ id: 1, text: 'back' }));
			assert.equal(m.textarea().value, 'back\n\nmine');
			assert.equal(m.textarea().focusCount, 1);
			await m.unmount();
		});
	});

	it('its textarea is the last one in the chat, where the start screen hands the focus', async () => {
		await withDom(async (m) => {
			await m.render(<ChatView messages={[]} isTyping={false} isConnected onSend={noop} controlsRow={{ start: <input data-start="1" />, end: <input data-end="1" /> }} />);
			const textareas = m.elements().filter((e) => e.tagName === 'TEXTAREA');
			assert.equal(textareas.length, 1);
			const all = m.elements();
			const last = all.filter((e) => e.tagName === 'TEXTAREA' || e.tagName === 'INPUT').pop();
			assert.equal(last?.tagName, 'INPUT', 'the controls come after the input in the DOM');
			assert.equal(m.textarea(), textareas[textareas.length - 1]);
			await m.unmount();
		});
	});

	it('a press on the bar’s empty space puts the cursor in the input; a press on a control does not', async () => {
		await withDom(async (m) => {
			await m.render(<ChatComposer onSend={noop} controlsRow={ROW} />);
			const box = m.textarea().parentNode as FakeElement;
			const bar = box.childNodes[1] as FakeElement;
			const control = m.elements().find((e) => e.tagName === 'I') as FakeElement;
			await m.fire(bar, 'onMouseDown', { target: control });
			assert.equal(m.textarea().focusCount, 0, 'a control keeps its own press');
			await m.fire(bar, 'onMouseDown');
			assert.equal(m.textarea().focusCount, 1, 'the bar itself');
			await m.fire(bar, 'onMouseDown', { target: bar.childNodes[1] });
			assert.equal(m.textarea().focusCount, 2, 'a group’s empty space');
			await m.render(<ChatComposer onSend={noop} controlsRow={ROW} disabled />);
			await m.fire(bar, 'onMouseDown');
			assert.equal(m.textarea().focusCount, 2, 'not while disabled');
			await m.unmount();
		});
	});
});
