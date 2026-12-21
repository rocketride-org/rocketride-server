// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// The first stop's card: it is measured off-screen and then placed. It must
// appear in its place, not glide there from the off-screen spot it was
// measured at; from one stop to the next it still glides.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';
import React from 'react';

import type { IGuidedTourProps } from './GuidedTour';

const load = createRequire(__filename);

// =============================================================================
// STAND-IN DOCUMENT
// =============================================================================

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
	contains(node: unknown): boolean {
		for (let n = node as FakeNode | null; n; n = n.parentNode) if (n === this) return true;
		return false;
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
	/** The size the tour measures its card at. */
	offsetWidth = 368;
	offsetHeight = 170;
	/** Where a stop's element sits on the page. */
	rect = { left: 0, top: 0, width: 0, height: 0 };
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
	get className(): string {
		return this.attributes.get('class') ?? '';
	}
	set className(value: string) {
		this.attributes.set('class', value);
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
	getBoundingClientRect(): { left: number; top: number; width: number; height: number; right: number; bottom: number } {
		const r = this.rect;
		return { ...r, right: r.left + r.width, bottom: r.top + r.height };
	}
	/** Only what the tour asks of its card: its enabled buttons. */
	querySelectorAll(selector: string): FakeElement[] {
		assert.equal(selector, 'button:not([disabled])');
		return elementsUnder(this).filter((e) => e.tagName === 'BUTTON' && !e.attributes.has('disabled'));
	}
	scrollIntoView(): void {}
	focus(): void {
		(this.ownerDocument as FakeDocument).activeElement = this;
	}
	blur(): void {}
}

/** The stand-in document; `targets` are the stops' elements, by selector. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	activeElement: FakeElement | null = null;
	readonly targets = new Map<string, FakeElement>();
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
	querySelectorAll(selector: string): FakeElement[] {
		const el = this.targets.get(selector);
		return el ? [el] : [];
	}
	querySelector(selector: string): FakeElement | null {
		return this.targets.get(selector) ?? null;
	}
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/** The page: the stand-in document, the tour's key listeners, and its animation frames run by hand. */
interface FakePage {
	document: FakeDocument;
	/** The window's keydown listeners, with whether each listens in the capture phase. */
	keys: { fn: (e: unknown) => void; capture: boolean }[];
	frames: Map<number, () => void>;
	uninstall: () => void;
}

/** Installs the stand-in document as `document` / `window`. */
function installFakeDom(): FakePage {
	const document = new FakeDocument();
	const keys: { fn: (e: unknown) => void; capture: boolean }[] = [];
	const frames = new Map<number, () => void>();
	let frameId = 0;
	const globals = globalThis as unknown as Record<string, unknown>;
	// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
	globals.window = {
		document,
		event: undefined,
		HTMLIFrameElement: class {},
		top: null,
		self: {},
		innerWidth: 1440,
		innerHeight: 900,
		addEventListener: (type: string, fn: (e: unknown) => void, options?: boolean | { capture?: boolean }) => {
			if (type === 'keydown') keys.push({ fn, capture: options === true || (typeof options === 'object' && options.capture === true) });
		},
		removeEventListener: (type: string, fn: (e: unknown) => void) => {
			const at = keys.findIndex((k) => k.fn === fn);
			if (type === 'keydown' && at >= 0) keys.splice(at, 1);
		},
	};
	globals.document = document;
	globals.Node = FakeNode;
	globals.HTMLElement = FakeElement;
	globals.requestAnimationFrame = (cb: () => void) => {
		frames.set(++frameId, cb);
		return frameId;
	};
	globals.cancelAnimationFrame = (id: number) => frames.delete(id);
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		document,
		keys,
		frames,
		uninstall: () => {
			for (const key of ['window', 'document', 'Node', 'HTMLElement', 'requestAnimationFrame', 'cancelAnimationFrame', 'IS_REACT_ACT_ENVIRONMENT']) delete globals[key];
		},
	};
}

// =============================================================================
// HARNESS
// =============================================================================

/** Runs the animation frames now due (the tour looks for its stop's element in one). */
async function frame(page: FakePage): Promise<void> {
	const due = [...page.frames.values()];
	page.frames.clear();
	await React.act(async () => {
		for (const cb of due) cb();
	});
}

/** Presses a key, as the tour hears it (on window, capture phase). */
async function press(page: FakePage, key: string): Promise<void> {
	const e = { key, target: page.document.body, shiftKey: false, altKey: false, ctrlKey: false, metaKey: false, stopPropagation() {}, preventDefault() {} };
	assert.ok(page.keys.length > 0 && page.keys.every((k) => k.capture), 'the tour hears keys on window in the capture phase');
	await React.act(async () => {
		for (const { fn } of [...page.keys]) fn(e);
	});
}

/** Clicks an element drawn by React (calls its onClick, as a click would). */
async function click(el: FakeElement): Promise<void> {
	const key = Object.keys(el).find((k) => k.startsWith('__reactProps'));
	assert.ok(key, 'the element was drawn by React');
	const props = (el as unknown as Record<string, { onClick?: () => void }>)[key];
	await React.act(async () => props.onClick?.());
}

/** The card that points at the stop, when one is drawn. */
const tipOf = (page: FakePage): FakeElement | undefined => elementsUnder(page.document.body).find((e) => e.className === 'rr-tour-tip');

// =============================================================================
// TESTS
// =============================================================================

describe('GuidedTour: the first stop card', () => {
	it('shows in its place at once, glides only between stops, and does not leave the page undimmed while it waits', async () => {
		const page = installFakeDom();
		try {
			// step: loaded only now, so react-dom sees the stand-in document from its first line
			const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
			const { GuidedTour } = load('./GuidedTour') as typeof import('./GuidedTour');

			const box = page.document.createElement('div');
			box.rect = { left: 40, top: 72, width: 600, height: 100 };
			const ideas = page.document.createElement('div');
			ideas.rect = { left: 40, top: 300, width: 560, height: 90 };
			page.document.targets.set('#box', box);
			page.document.targets.set('#ideas', ideas);

			const props: IGuidedTourProps = {
				stops: [
					{ id: 'box', selector: '#box', title: 'Describe your app', text: 'Say what you want.' },
					{ id: 'ideas', selector: '#ideas', title: 'Ideas', text: 'Things to build.' },
				],
				welcome: { title: 'Welcome', text: 'A look around.', action: 'Show me around' },
				onClose: () => undefined,
			};
			const container = page.document.body.appendChild(page.document.createElement('div')) as FakeElement;
			const root = createRoot(container as unknown as HTMLElement);
			await React.act(async () => {
				root.render(<GuidedTour {...props} />);
			});

			const welcomeAction = (): FakeElement => {
				const card = elementsUnder(page.document.body).find((e) => e.className === 'rr-tour-card');
				assert.ok(card, 'the welcome card is up');
				return card.querySelectorAll('button:not([disabled])')[0];
			};

			for (const round of ['first time', 'again, after Back to the welcome card']) {
				await click(welcomeAction());
				// step: the welcome card's dim is gone; until the element is found the page stays dimmed
				const blocker = elementsUnder(page.document.body).find((e) => e.style.position === 'fixed' && e.style.zIndex === '10000');
				assert.ok(blocker?.style.backgroundColor, `${round}: the page is dimmed before the spotlight is up`);

				await frame(page);
				const tip = tipOf(page);
				assert.ok(tip, `${round}: the stop's card is drawn once its element is found`);
				assert.notEqual(tip.style.left, '-9999px', `${round}: the card is placed`);
				assert.equal(tip.style.transition, 'none', `${round}: the card appears in its place, not gliding in from where it was measured`);

				if (round === 'first time') {
					// step: on to the next stop: the card glides from the first stop's place to the second's
					const firstTop = tip.style.top;
					await press(page, 'ArrowRight');
					await frame(page);
					const next = tipOf(page)!;
					assert.notEqual(next.style.top, firstTop, 'the card moved to the next stop');
					assert.match(String(next.style.transition), /left/, 'between stops the card still glides');
					await press(page, 'ArrowLeft');
				}
				// step: back to the welcome card
				await press(page, 'ArrowLeft');
			}

			await React.act(async () => root.unmount());
		} finally {
			page.uninstall();
		}
	});
});
