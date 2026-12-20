// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for ChatView's `composerHidden`: the composer stays in the
 * markup (mounted, so its text survives) inside a wrapper that is hidden while
 * the prop is set and laid out as if absent (`display: contents`) otherwise;
 * and when it shows again it takes up the held draft (which another prompt
 * box may have written meanwhile) and sizes its textarea afresh.
 * Run via `./builder shell:test`.
 *
 * The package has no DOM library and static markup runs no effects, so the
 * show-again case renders into the smallest document react-dom/client works
 * against, as AppLayout.statusCenter.test does.
 */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { ChatView } from './ChatView';
import type { ChatTurnView } from './types';

const load = createRequire(__filename);

const PLACEHOLDER = 'Reply to the agent...';

/**
 * Renders an empty chat whose empty slot is a marker.
 *
 * @param composerHidden - The prop under test (undefined leaves it out).
 * @returns The markup.
 */
function render(composerHidden?: boolean): string {
	return renderToStaticMarkup(<ChatView messages={[]} isTyping={false} isConnected onSend={() => undefined} placeholder={PLACEHOLDER} emptySlot={<i data-start-marker="1" />} composerHidden={composerHidden} />);
}

describe('ChatView composerHidden', () => {
	it('hides the composer but keeps it in the tree', () => {
		const html = render(true);
		assert.match(html, /data-start-marker/, 'the empty slot shows');
		assert.match(html, /<div style="display:none">/);
		assert.ok(html.includes(PLACEHOLDER), 'the composer is still rendered (mounted), only hidden');
		assert.ok(html.indexOf('display:none') < html.indexOf(PLACEHOLDER), 'the composer is inside the hidden wrapper');
	});

	it('shows the composer by default, through a layout-neutral wrapper', () => {
		for (const html of [render(), render(false)]) {
			assert.doesNotMatch(html, /display:none/);
			assert.match(html, /<div style="display:contents">/);
			assert.ok(html.includes(PLACEHOLDER));
		}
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
	focus(): void {}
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

/** Installs the stand-in document as `document` / `window`; returns the document and its remover. */
function installFakeDom(): { document: FakeDocument; uninstall: () => void } {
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
	return {
		document,
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
			if (!hadResizeObserver) delete globals.ResizeObserver;
		},
	};
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/**
 * A turn view whose draft is held outside the composer, as the chat holds it
 * for every prompt box drawn over the same conversation.
 *
 * @param held - The draft's store.
 * @returns The turn view.
 */
function turnWithDraft(held: { text: string }): ChatTurnView {
	return {
		phase: 'idle',
		returned: null,
		stop: () => undefined,
		editQueued: () => undefined,
		removeQueued: () => undefined,
		asks: [],
		answerAsk: () => undefined,
		draft: {
			get: () => held.text,
			set: (text) => {
				held.text = text;
			},
		},
	};
}

describe('ChatView composerHidden: showing the composer again', () => {
	it('takes up the draft another box wrote while it was hidden, without remounting, and sizes the textarea', async () => {
		const dom = installFakeDom();
		try {
			// step: loaded only now, so react-dom sees the stand-in document from its first line
			const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
			const container = dom.document.body.appendChild(dom.document.createElement('div')) as FakeElement;
			const root = createRoot(container as unknown as HTMLElement);
			const held = { text: '' };
			const turn = turnWithDraft(held);
			const view = (composerHidden: boolean) => <ChatView messages={[]} isTyping={false} isConnected onSend={() => undefined} placeholder={PLACEHOLDER} emptySlot={<i data-start-marker="1" />} turn={turn} composerHidden={composerHidden} />;
			const textarea = (): FakeElement | undefined => elementsUnder(container).find((e) => e.tagName === 'TEXTAREA');

			await React.act(async () => {
				root.render(view(true));
			});
			const hiddenBox = textarea();
			assert.ok(hiddenBox, 'the hidden composer is mounted');
			assert.notEqual(hiddenBox.style.height, '0px', 'a hidden textarea is not sized (it would measure 0)');

			// step: another prompt box (the start screen) writes the shared draft
			held.text = 'typed in the start box';

			await React.act(async () => {
				root.render(view(false));
			});
			const shownBox = textarea();
			assert.equal(shownBox, hiddenBox, 'the same textarea: nothing remounted');
			assert.equal(shownBox?.value, 'typed in the start box', 'the composer shows the held draft');
			assert.equal(held.text, 'typed in the start box', 'the stale composer text did not overwrite the draft');
			assert.equal(shownBox?.style.height, `${SHOWN_HEIGHT}px`, 'the textarea is sized once shown');

			await React.act(async () => root.unmount());
		} finally {
			dom.uninstall();
		}
	});
});
