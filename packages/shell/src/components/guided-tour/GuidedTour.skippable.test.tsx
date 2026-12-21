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

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { describe, it, mock } from 'node:test';
import React from 'react';

import type { IGuidedTourCard, IGuidedTourProps, IGuidedTourStop } from './GuidedTour';

const load = createRequire(__filename);

// =============================================================================
// STAND-IN DOCUMENT
// =============================================================================

// step: the smallest document react-dom/client draws the tour into, plus what
// the tour itself reads: one element per stop with a box, the frame clock it
// follows that element with, focus, and the window's key listeners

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
		// step: as a browser's, the focus leaves with the element that had it
		const doc = this.ownerDocument ?? (this as unknown as FakeDocument);
		if (doc.activeElement && child.contains(doc.activeElement)) doc.activeElement = null;
		return child;
	}
	contains(other: FakeNode | null): boolean {
		for (let n = other; n; n = n.parentNode) if (n === this) return true;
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
	// The tour measures its card before it places it
	offsetWidth = 368;
	offsetHeight = 160;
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
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}
	getAttribute(name: string): string | null {
		return this.attributes.get(name) ?? null;
	}
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}
	/** Only what the tour asks its card for: its enabled buttons. */
	querySelectorAll(selector: string): FakeElement[] {
		assert.equal(selector, 'button:not([disabled])');
		return elementsUnder(this).filter((e) => e.tagName === 'BUTTON' && !e.attributes.has('disabled'));
	}
	focus(): void {
		(this.ownerDocument as FakeDocument).activeElement = this;
	}
	blur(): void {}
	scrollIntoView(): void {}
	/** In the document, as the tour checks before it gives the focus back. */
	get isConnected(): boolean {
		return (this.ownerDocument as FakeDocument).contains(this);
	}
	getBoundingClientRect(): { left: number; top: number; right: number; bottom: number; width: number; height: number } {
		return { left: 100, top: 100, right: 300, bottom: 140, width: 200, height: 40 };
	}
}

/** The stand-in document. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	activeElement: FakeElement | null = null;
	/** The page's elements the tour's stops point at, by selector. */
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

type KeyListener = (e: unknown) => void;

/** The stand-in page: its document, the window's key listeners, and the frame and wall clocks. */
interface IFakePage {
	document: FakeDocument;
	/** Each keydown listener on the window, with whether it listens in the capture phase. */
	keyListeners: Map<KeyListener, boolean>;
	frames: Map<number, () => void>;
	/** Moves performance.now() on. */
	advance: (ms: number) => void;
	uninstall: () => void;
}

/** Installs the stand-in document as `document` / `window`, with a frame clock the test advances. */
function installFakeDom(): IFakePage {
	const document = new FakeDocument();
	const keyListeners = new Map<KeyListener, boolean>();
	const frames = new Map<number, () => void>();
	let nextFrame = 1;
	// step: the clock the tour times a missing element by, moved on by the test
	let now = 1000;
	mock.method(performance, 'now', () => now);
	const globals = globalThis as unknown as Record<string, unknown>;
	const saved = { Node: globals.Node, HTMLElement: globals.HTMLElement };
	// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
	globals.window = {
		document,
		event: undefined,
		HTMLIFrameElement: class {},
		top: null,
		self: {},
		innerWidth: 1280,
		innerHeight: 800,
		addEventListener: (type: string, fn: KeyListener, options?: boolean | { capture?: boolean }) => type === 'keydown' && keyListeners.set(fn, options === true || (typeof options === 'object' && options.capture === true)),
		removeEventListener: (type: string, fn: KeyListener) => type === 'keydown' && keyListeners.delete(fn),
	};
	globals.document = document;
	globals.Node = FakeNode;
	globals.HTMLElement = FakeElement;
	globals.requestAnimationFrame = (fn: () => void) => {
		frames.set(nextFrame, fn);
		return nextFrame++;
	};
	globals.cancelAnimationFrame = (id: number) => frames.delete(id);
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		document,
		keyListeners,
		frames,
		advance: (ms) => {
			now += ms;
		},
		uninstall: () => {
			mock.restoreAll();
			delete globals.window;
			delete globals.document;
			delete globals.requestAnimationFrame;
			delete globals.cancelAnimationFrame;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
			globals.Node = saved.Node;
			globals.HTMLElement = saved.HTMLElement;
		},
	};
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

// =============================================================================
// HARNESS
// =============================================================================

const STOPS: readonly IGuidedTourStop[] = [
	{ id: 'one', selector: '[data-one]', title: 'First thing', text: 'About the first thing.' },
	{ id: 'two', selector: '[data-two]', title: 'Second thing', text: 'About the second thing.' },
];
const WELCOME: IGuidedTourCard = { title: 'Welcome', text: 'A quick look around.', action: 'Show me around', dismiss: 'Skip the tour' };
const FINISH: IGuidedTourCard = { title: 'All set', text: 'Off you go.', action: 'Get started' };

/** A mounted tour and the handles a test drives it with. */
interface ITour {
	/** The labels of the buttons on screen, in order. */
	buttons(): string[];
	/** Clicks the button with this label. */
	click(label: string): Promise<void>;
	/**
	 * Presses a key at the focused element, as the window's listeners would see it.
	 *
	 * @returns Whether the tour kept it from the page (stopPropagation) and from the browser (preventDefault).
	 */
	press(key: string, mods?: { shiftKey?: boolean; ctrlKey?: boolean; target?: FakeElement }): Promise<{ stopped: boolean; prevented: boolean }>;
	/** The label of the focused button, or the focused element's tag. */
	focused(): string;
	/** Runs the frames the tour asked for, so a stop finds its element. */
	frame(): Promise<void>;
	/** Every `onClose` call, in order. */
	closes: boolean[];
	unmount(): Promise<void>;
}

/**
 * Mounts a tour over a page that has every stop's element.
 *
 * @param page - The stand-in page.
 * @param props - Props beyond the stops, cards and onClose.
 * @returns The handles.
 */
async function mountTour(page: IFakePage, props: Partial<IGuidedTourProps> = {}): Promise<ITour> {
	// step: loaded only now, so react-dom sees the stand-in document from its first line
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const { GuidedTour } = load('./GuidedTour') as typeof import('./GuidedTour');
	for (const stop of STOPS) page.document.targets.set(stop.selector, page.document.body.appendChild(page.document.createElement('div')) as FakeElement);
	const container = page.document.body.appendChild(page.document.createElement('div')) as FakeElement;
	const root = createRoot(container as unknown as HTMLElement);
	const closes: boolean[] = [];
	await React.act(async () => {
		root.render(<GuidedTour stops={STOPS} welcome={WELCOME} finish={FINISH} onClose={(completed) => closes.push(completed)} {...props} />);
	});
	const buttonEls = (): FakeElement[] => elementsUnder(page.document.body).filter((e) => e.tagName === 'BUTTON');
	return {
		closes,
		buttons: () => buttonEls().map((b) => b.textContent),
		click: async (label) => {
			const button = buttonEls().find((b) => b.textContent === label);
			assert.ok(button, `a "${label}" button is on screen`);
			// step: the stand-in document dispatches no events, so the click goes straight to React's handler
			const propsKey = Object.keys(button).find((k) => k.startsWith('__reactProps'));
			assert.ok(propsKey);
			const handlers = (button as unknown as Record<string, { onClick?: () => void }>)[propsKey];
			await React.act(async () => handlers.onClick?.());
		},
		press: async (key, mods = {}) => {
			const target = mods.target ?? page.document.activeElement ?? page.document.body;
			const seen = { stopped: false, prevented: false };
			const e = {
				key,
				target,
				shiftKey: !!mods.shiftKey,
				ctrlKey: !!mods.ctrlKey,
				metaKey: false,
				stopPropagation: () => void (seen.stopped = true),
				preventDefault: () => void (seen.prevented = true),
			};
			await React.act(async () => {
				for (const fn of [...page.keyListeners.keys()]) fn(e);
			});
			return seen;
		},
		focused: () => {
			const el = page.document.activeElement;
			return !el ? 'nothing' : el.tagName === 'BUTTON' ? el.textContent : el.tagName;
		},
		frame: async () => {
			await React.act(async () => {
				const due = [...page.frames.entries()];
				page.frames.clear();
				for (const [, fn] of due) fn();
			});
		},
		unmount: () => React.act(async () => root.unmount()),
	};
}

/**
 * Runs a test against a fresh stand-in page.
 *
 * @param body - The test.
 * @returns A test function.
 */
function onPage(body: (page: IFakePage) => Promise<void>): () => Promise<void> {
	return async () => {
		const page = installFakeDom();
		try {
			await body(page);
		} finally {
			page.uninstall();
		}
	};
}

// =============================================================================
// TESTS
// =============================================================================

describe('GuidedTour: skippable', () => {
	it(
		'by default (as the desktop tour has it) the welcome card offers its dismiss link, and it skips',
		onPage(async (page) => {
			const tour = await mountTour(page);
			assert.deepEqual(tour.buttons(), ['Show me around', 'Skip the tour']);
			await tour.click('Skip the tour');
			assert.deepEqual(tour.closes, [false]);
			await tour.unmount();
		})
	);

	it(
		'by default each stop has Skip tour, and Escape skips',
		onPage(async (page) => {
			const tour = await mountTour(page);
			await tour.click('Show me around');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Skip tour', 'Next']);
			await tour.click('Skip tour');
			assert.deepEqual(tour.closes, [false]);
			await tour.press('Escape');
			assert.deepEqual(tour.closes, [false, false], 'Escape skips too');
			await tour.unmount();
		})
	);

	it(
		'by default Escape on the welcome card skips',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: true });
			await tour.press('Escape');
			assert.deepEqual(tour.closes, [false]);
			await tour.unmount();
		})
	);

	it(
		'a tour that cannot be skipped has no dismiss link on its welcome card, and Escape there does nothing',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			assert.deepEqual(tour.buttons(), ['Show me around']);
			await tour.press('Escape');
			assert.deepEqual(tour.closes, []);
			assert.deepEqual(tour.buttons(), ['Show me around'], 'the welcome card is still up');
			await tour.unmount();
		})
	);

	it(
		'a tour that cannot be skipped has no Skip tour on its stops, ignores Escape, and keeps Back, Next and Finish',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			await tour.click('Show me around');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Next']);
			await tour.press('Escape');
			await tour.frame();
			assert.deepEqual(tour.closes, []);
			assert.deepEqual(tour.buttons(), ['Next'], 'the first stop is still up');

			await tour.click('Next');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Back', 'Finish']);
			await tour.click('Back');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Next']);
			await tour.click('Next');
			await tour.frame();
			await tour.click('Finish');
			assert.deepEqual(tour.buttons(), ['Get started'], 'the finish card has its one button');
			await tour.press('Escape');
			assert.deepEqual(tour.closes, [], 'Escape on the finish card does nothing either');

			// step: the tour ends only through its last button, as completed
			await tour.click('Get started');
			assert.deepEqual(tour.closes, [true]);
			await tour.unmount();
		})
	);
});

// =============================================================================
// OLDER BROWSERS
// =============================================================================

/** True when the element is a button or inside one: the shared Button's own styles are not the tour's. */
function inButton(el: FakeNode): boolean {
	for (let n: FakeNode | null = el; n; n = n.parentNode) if (n instanceof FakeElement && n.tagName === 'BUTTON') return true;
	return false;
}

/**
 * What the tour draws that Chrome 81, Safari 13 or Firefox 76 would drop:
 * `inset` (Chrome 87, Safari 14.1), color-mix (Chrome 111, Safari 16.2,
 * Firefox 113) and gap on a flex box (Chrome 84, Safari 14.1).
 *
 * @param page - The stand-in page.
 * @returns One line per problem, naming the element by its class or tag.
 */
function floorProblems(page: IFakePage): string[] {
	const problems: string[] = [];
	for (const el of elementsUnder(page.document.body)) {
		if (inButton(el)) continue;
		const s = el.style;
		const name = el.getAttribute('class') ?? el.tagName;
		if (s.inset !== undefined) problems.push(`${name}: inset`);
		for (const [key, value] of Object.entries(s)) if (typeof value === 'string' && value.includes('color-mix')) problems.push(`${name}: ${key} uses color-mix`);
		if (String(s.display).includes('flex') && (s.gap || s.rowGap || s.columnGap)) problems.push(`${name}: gap on a flex box`);
	}
	return problems;
}

/**
 * Whether something at the tour's base layer covers the whole viewport by its four offsets.
 *
 * @param page - The stand-in page.
 * @returns True when the click blocker (or the dim) spans the page.
 */
function coversPage(page: IFakePage): boolean {
	return elementsUnder(page.document.body).some((e) => e.style.position === 'fixed' && e.style.zIndex === '10000' && ['top', 'right', 'bottom', 'left'].every((k) => e.style[k] !== undefined && parseFloat(String(e.style[k])) === 0));
}

describe('GuidedTour: older browsers (Chrome 81, Safari 13, Firefox 76)', () => {
	it(
		'covers the whole page and dims it on every card and stop, with nothing those browsers drop',
		onPage(async (page) => {
			const tour = await mountTour(page, {
				welcome: { ...WELCOME, icon: <span>R</span>, chips: ['One', 'Two'] },
				stops: STOPS.map((s) => ({ ...s, icon: <span>i</span> })),
			});
			assert.ok(coversPage(page), 'welcome: the dim covers the page');
			assert.deepEqual(floorProblems(page), [], 'welcome');

			await tour.click('Show me around');
			assert.ok(coversPage(page), 'before the first stop is found: the blocker covers the page');
			await tour.frame();
			assert.ok(coversPage(page), 'first stop: clicks on the page are blocked');
			const spot = elementsUnder(page.document.body).find((e) => e.getAttribute('class') === 'rr-tour-spot');
			assert.ok(spot && String(spot.style.boxShadow).includes('9999px'), 'the spotlight carries the dim');
			assert.deepEqual(floorProblems(page), [], 'first stop');

			await tour.click('Next');
			await tour.frame();
			assert.deepEqual(floorProblems(page), [], 'second stop (a done dot)');

			await tour.click('Finish');
			assert.ok(coversPage(page), 'finish: the dim covers the page');
			assert.deepEqual(floorProblems(page), [], 'finish');
			await tour.unmount();
		})
	);
});

// =============================================================================
// SCREEN READERS
// =============================================================================

describe('GuidedTour: what a screen reader hears', () => {
	const all = (page: IFakePage): FakeElement[] => elementsUnder(page.document.body);
	const status = (page: IFakePage): FakeElement[] => all(page).filter((e) => e.getAttribute('role') === 'status');
	const byIds = (page: IFakePage, ids: string | null): string =>
		(ids ?? '')
			.split(' ')
			.map((id) => all(page).find((e) => e.getAttribute('id') === id)?.textContent ?? '')
			.join(' ');
	const dialog = (page: IFakePage): FakeElement | undefined => all(page).find((e) => e.getAttribute('role') === 'dialog');

	it(
		'each stop is read as it comes up, from one status line the card keeps from stop to stop',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			await tour.click('Show me around');
			await tour.frame();
			const [line] = status(page);
			assert.ok(line, 'the card has a status line');
			assert.equal(status(page).length, 1);
			assert.equal(line.getAttribute('aria-live'), 'polite');
			assert.equal(line.textContent, 'Step 1 of 2. First thing. About the first thing.');
			assert.equal(all(page).filter((e) => e.getAttribute('aria-live')).length, 1, 'the visible text is not a second live region');

			await tour.click('Next');
			assert.equal(line.textContent, '', 'it empties as the tour moves');
			await tour.frame();
			assert.equal(status(page)[0], line, 'the same element, so the change is read');
			assert.equal(line.textContent, 'Step 2 of 2. Second thing. About the second thing.');
			assert.equal(page.document.activeElement?.textContent, 'Finish', 'focus is still on the main button');

			await tour.click('Back');
			await tour.frame();
			assert.equal(line.textContent, 'Step 1 of 2. First thing. About the first thing.', 'a stop gone back to is read again');
			await tour.unmount();
		})
	);

	it(
		'each card is described by its text',
		onPage(async (page) => {
			const tour = await mountTour(page);
			assert.equal(byIds(page, dialog(page)?.getAttribute('aria-describedby') ?? null), 'A quick look around.');
			await tour.click('Show me around');
			await tour.frame();
			assert.equal(byIds(page, dialog(page)?.getAttribute('aria-describedby') ?? null), 'Step 1 of 2 About the first thing.');
			await tour.unmount();
		})
	);
});

// =============================================================================
// CONTRAST
// =============================================================================

// step: the stop card paints --rr-bg-paper; its unfilled buttons and its step line show their text
// straight on that, so each text token is measured against it in every runtime theme

/** The runtime themes: every one in the shell's public folder, so a theme added later is measured too. */
const THEMES_DIR = path.resolve(__dirname, '../../../public/themes');

type Rgb = [number, number, number];

/**
 * A theme colour (#rgb, #rrggbb, rgb(), rgba()) composited over an opaque backdrop.
 *
 * @param value - The colour.
 * @param backdrop - What it is drawn over.
 * @returns The opaque result.
 */
function over(value: string, backdrop: Rgb): Rgb {
	const v = value.trim();
	const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(v)?.[1];
	if (hex) {
		const full = hex.length === 3 ? hex.replace(/./g, (c) => c + c) : hex;
		return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as Rgb;
	}
	const parts = /^rgba?\(([^)]*)\)$/i.exec(v)?.[1].split(',').map(Number);
	assert.ok(parts && parts.length >= 3, `unreadable colour ${value}`);
	const alpha = parts.length > 3 ? parts[3] : 1;
	return [0, 1, 2].map((i) => parts[i] * alpha + backdrop[i] * (1 - alpha)) as Rgb;
}

/**
 * WCAG 2 contrast ratio of two opaque colours.
 *
 * @param a - One colour.
 * @param b - The other.
 * @returns The ratio, 1 to 21.
 */
function contrast(a: Rgb, b: Rgb): number {
	const lum = (c: Rgb): number => {
		const [r, g, bl] = c.map((x) => {
			const s = x / 255;
			return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
	};
	const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
}

describe('GuidedTour: contrast', () => {
	it(
		'in every theme, the Back button and the step line of a stop read at 4.5:1 on the card',
		onPage(async (page) => {
			const tour = await mountTour(page);
			await tour.click('Show me around');
			await tour.frame();
			await tour.click('Next');
			await tour.frame();
			const all = elementsUnder(page.document.body);
			const back = all.find((e) => e.tagName === 'BUTTON' && e.textContent === 'Back');
			const step = all.find((e) => e.textContent === 'Step 2 of 2' && e.tagName === 'DIV');
			assert.ok(back && step, 'the Back button and the step line are on screen');
			const measured: Array<[string, string]> = [
				['Back', String(back.style.color)],
				['Step line', String(step.style.color)],
			];
			const themes = readdirSync(THEMES_DIR).filter((f) => f.endsWith('.json'));
			assert.ok(themes.length >= 6, 'the shell themes were found');
			const failures: string[] = [];
			for (const file of themes) {
				const theme = JSON.parse(readFileSync(path.join(THEMES_DIR, file), 'utf8')) as Record<string, string>;
				const read = (token: string): string => {
					assert.ok(theme[token], `${file} has no ${token}`);
					return theme[token];
				};
				const card = over(read('--rr-bg-paper'), over(read('--rr-bg-default'), [255, 255, 255]));
				for (const [label, color] of measured) {
					const token = /^var\((--rr-[a-z0-9-]+)\)$/.exec(color)?.[1];
					assert.ok(token, `${label} is coloured by a theme token (${color})`);
					const ratio = contrast(over(read(token), card), card);
					if (ratio < 4.5) failures.push(`${file}: ${label} ${ratio.toFixed(2)}:1`);
				}
			}
			assert.deepEqual(failures, []);
			await tour.unmount();
		})
	);
});

// =============================================================================
// MODAL: KEYS, FOCUS, AND A STOP WHOSE ELEMENT GOES AWAY
// =============================================================================

describe('GuidedTour: modal', () => {
	it(
		'hears keys on the window in the capture phase, before anything on the page',
		onPage(async (page) => {
			const tour = await mountTour(page);
			assert.ok(page.keyListeners.size > 0, 'the tour listens for keys');
			assert.ok([...page.keyListeners.values()].every(Boolean), 'every key listener is a capture-phase one');
			await tour.unmount();
			assert.equal(page.keyListeners.size, 0, 'and none is left once it is gone');
		})
	);

	it(
		'keeps keys aimed at the page from it, lets a shortcut reach the browser, and leaves its own buttons their keys',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			const typed = await tour.press('a', { target: page.document.body });
			assert.deepEqual(typed, { stopped: true, prevented: true }, 'typing at the page does nothing');
			const enter = await tour.press('Enter', { target: page.document.body });
			assert.deepEqual(enter, { stopped: true, prevented: true }, 'Enter never reaches a prompt box under the dim');
			const shortcut = await tour.press('r', { ctrlKey: true, target: page.document.body });
			assert.deepEqual(shortcut, { stopped: true, prevented: false }, 'a shortcut is kept from the page, not from the browser');
			const own = await tour.press('Enter');
			assert.deepEqual(own, { stopped: false, prevented: false }, "Enter on the tour's own button is the button's");
			const escape = await tour.press('Escape');
			assert.deepEqual(escape, { stopped: true, prevented: true }, 'a tour that cannot be skipped keeps Escape from the page too');
			assert.deepEqual(tour.closes, []);
			await tour.unmount();
		})
	);

	it(
		"puts the focus on each card's main button as it comes up",
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			assert.equal(tour.focused(), 'Show me around', 'the welcome card');
			await tour.click('Show me around');
			await tour.frame();
			assert.equal(tour.focused(), 'Next', 'a stop');
			await tour.click('Next');
			await tour.frame();
			assert.equal(tour.focused(), 'Finish', 'the last stop');
			await tour.click('Finish');
			assert.equal(tour.focused(), 'Get started', 'the finish card');
			await tour.unmount();
		})
	);

	it(
		'keeps Tab inside the card, round in both directions',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			await tour.click('Show me around');
			await tour.frame();
			await tour.click('Next');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Back', 'Finish']);
			assert.equal(tour.focused(), 'Finish');
			const key = await tour.press('Tab');
			assert.equal(tour.focused(), 'Back', 'Tab from the last button goes round to the first');
			assert.deepEqual(key, { stopped: true, prevented: true });
			await tour.press('Tab');
			assert.equal(tour.focused(), 'Finish');
			await tour.press('Tab', { shiftKey: true });
			assert.equal(tour.focused(), 'Back', 'Shift+Tab goes back');
			await tour.press('Tab', { shiftKey: true });
			assert.equal(tour.focused(), 'Finish', 'and round from the first to the last');

			// step: from outside the card (the focus was moved off it), Tab comes back in at its first button
			page.document.body.focus();
			await tour.press('Tab');
			assert.equal(tour.focused(), 'Back');
			await tour.unmount();
		})
	);

	it(
		'gives the focus back where it was when it closes, unless the host moved it on',
		onPage(async (page) => {
			const before = page.document.body.appendChild(page.document.createElement('button')) as FakeElement;
			before.focus();
			const tour = await mountTour(page);
			assert.equal(tour.focused(), 'Show me around', 'the tour took the focus');
			await tour.unmount();
			assert.ok(page.document.activeElement === before, 'back on the element that had it');

			const again = await mountTour(page);
			const elsewhere = page.document.body.appendChild(page.document.createElement('textarea')) as FakeElement;
			elsewhere.focus();
			await again.unmount();
			assert.ok(page.document.activeElement === elsewhere, 'a host that moved the focus on keeps its choice');
		})
	);

	it(
		'passes over a stop whose element goes away while it is shown, once it has been gone a while',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			await tour.click('Show me around');
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Next'], 'on the first stop');
			// step: it stays shown a good while, so the wait counts from when the element was last there, not from the stop's start
			page.advance(1000);
			await tour.frame();

			// step: the element goes away; a moment later it is still waited for
			page.document.targets.delete(STOPS[0].selector);
			page.advance(300);
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Next'], 'not yet: it may come back');
			page.advance(400);
			await tour.frame();
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Back', 'Finish'], 'gone: the tour is on the next stop');
			assert.deepEqual(tour.closes, []);
			await tour.unmount();
		})
	);

	it(
		'keeps a stop whose element comes back in time',
		onPage(async (page) => {
			const tour = await mountTour(page, { skippable: false });
			await tour.click('Show me around');
			await tour.frame();
			const el = page.document.targets.get(STOPS[0].selector) as FakeElement;
			page.document.targets.delete(STOPS[0].selector);
			page.advance(400);
			await tour.frame();
			page.document.targets.set(STOPS[0].selector, el);
			await tour.frame();
			page.advance(400);
			await tour.frame();
			assert.deepEqual(tour.buttons(), ['Next'], 'still on the first stop');
			await tour.unmount();
		})
	);
});
