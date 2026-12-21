// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The Coder / Builder switch in the status bar's centre: a radiogroup of two radios whose aria-checked
// follows the mode; a click on a segment, or an arrow key on the group, switches the mode through
// useRocketMode (mocked here: a tiny in-memory store); and a switch re-renders only the switch, never
// unmounting what sits beside it (counted with a mount counter) or its own segments.

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { test } from 'node:test';
import React, { useEffect, useSyncExternalStore } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { RocketMode, RocketModeState } from './rocketMode';

const load = createRequire(__filename);

// =============================================================================
// THE MOCKED MODE HOOK
// =============================================================================

// step: useRocketMode reads the app's prefs through the shell's workspace; the switch only needs the
// hook's answer, so the module is replaced in the require cache before ModeSlider loads it
let mode: RocketMode = 'coder';
const setModeCalls: RocketMode[] = [];
const listeners = new Set<() => void>();
const modeStore = {
	subscribe: (fn: () => void) => {
		listeners.add(fn);
		return () => listeners.delete(fn);
	},
	read: () => mode,
};
/** The mocked setter: records the call and publishes the mode. */
function setMode(next: RocketMode): void {
	setModeCalls.push(next);
	mode = next;
	for (const fn of [...listeners]) fn();
}

const rocketModePath = load.resolve('./rocketMode');
const fakeModule = new (load('node:module') as typeof import('node:module'))(rocketModePath);
fakeModule.filename = rocketModePath;
fakeModule.loaded = true;
fakeModule.exports = {
	ROCKET_MODE_KEY: 'rocketMode',
	rocketModeOf: (raw: unknown): RocketMode => (raw === 'coder' ? 'coder' : 'builder'),
	useRocketMode: (): RocketModeState => {
		const current = useSyncExternalStore(modeStore.subscribe, modeStore.read, modeStore.read);
		return { mode: current, ready: true, setMode };
	},
};
(load.cache as Record<string, unknown>)[rocketModePath] = fakeModule;

const { ModeSlider } = load('./ModeSlider') as typeof import('./ModeSlider');

/** Resets the mocked mode. */
function reset(to: RocketMode): void {
	mode = to;
	setModeCalls.length = 0;
}

// =============================================================================
// ROLES
// =============================================================================

test('the switch is a radiogroup of two radios, and aria-checked follows the mode', () => {
	for (const current of ['coder', 'builder'] as const) {
		reset(current);
		const html = renderToStaticMarkup(<ModeSlider />);
		assert.match(html, /^<div role="radiogroup" aria-label="Mode"/);
		const radios = [...html.matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((m) => m[0]);
		assert.equal(radios.length, 2);
		const coder = radios.find((r) => r.includes('data-mode="coder"')) ?? '';
		const builder = radios.find((r) => r.includes('data-mode="builder"')) ?? '';
		assert.match(coder, new RegExp(`aria-checked="${current === 'coder'}"`));
		assert.match(builder, new RegExp(`aria-checked="${current === 'builder'}"`));
		// roving tab stop: only the checked radio is in the tab order
		assert.match(current === 'coder' ? coder : builder, /tabindex="0"/);
		assert.match(current === 'coder' ? builder : coder, /tabindex="-1"/);
		// forced colors: only the checked radio has a (transparent) border, which they paint
		assert.match(current === 'coder' ? coder : builder, /border:1px solid transparent/);
		assert.doesNotMatch(current === 'coder' ? builder : coder, /border:1px/);
		// contrast: the checked radio is the theme's link colour as a fill, labelled in the bar's paper (the
		// button pair is white on cyan in RocketRide Dark); the per-theme ratios are measured below
		assert.match(current === 'coder' ? coder : builder, /background:var\(--rr-text-link\);color:var\(--rr-bg-paper\)/);
		assert.doesNotMatch(html, /--rr-brand/);
		// no flex gap (Safari 13): margins space the segments and the icon
		assert.doesNotMatch(html, /gap:/);
	}
});

test('on a window narrower than 520px the switch shows its icons only: the labels are clipped, not removed, and each segment keeps its title', () => {
	reset('coder');
	const html = renderToStaticMarkup(<ModeSlider />);
	const room = 'max(0px, calc((100vw - 519.8px) * 1000))';
	for (const label of ['Coder', 'Builder']) assert.ok(html.includes(`<span style="overflow:hidden;max-width:${room}">${label}</span>`), `${label} is clipped by width`);
	assert.equal(html.split(`margin-right:min(5px, ${room})`).length - 1, 2, 'each icon\u2019s margin goes with its label');
	assert.doesNotMatch(html, /display:none/);
	assert.equal((html.match(/<button[^>]*title="/g) ?? []).length, 2);
});

// =============================================================================
// CONTRAST, IN EVERY THEME
// =============================================================================

// step: the switch's colours are tokens; this resolves them against each runtime theme (the JSON the
// shell fetches) and measures WCAG contrast, compositing any rgba over what sits behind it

/** The runtime themes, from the shell's public folder: every one there, so a theme added later is measured too. */
const THEMES_DIR = path.resolve(__dirname, '../../../../../packages/shell/public/themes');
const THEME_IDS = readdirSync(THEMES_DIR)
	.filter((f) => f.endsWith('.json'))
	.map((f) => f.slice(0, -'.json'.length));

type Rgb = [number, number, number];

/** A theme colour as RGB plus alpha (#rgb, #rrggbb, rgb(), rgba()). */
function parseColour(value: string): { rgb: Rgb; alpha: number } {
	const v = value.trim();
	const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(v)?.[1];
	if (hex) {
		const full = hex.length === 3 ? hex.replace(/./g, (c) => c + c) : hex;
		return { rgb: [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as Rgb, alpha: 1 };
	}
	const parts = /^rgba?\(([^)]*)\)$/i.exec(v)?.[1].split(',').map(Number);
	assert.ok(parts && parts.length >= 3, `unreadable colour ${value}`);
	return { rgb: [parts[0], parts[1], parts[2]], alpha: parts.length > 3 ? parts[3] : 1 };
}

/** A colour composited over an opaque backdrop. */
function over(value: string, backdrop: Rgb): Rgb {
	const { rgb, alpha } = parseColour(value);
	return rgb.map((c, i) => c * alpha + backdrop[i] * (1 - alpha)) as Rgb;
}

/** WCAG 2 contrast ratio of two opaque colours. */
function contrast(a: Rgb, b: Rgb): number {
	const lum = (c: Rgb) => {
		const [r, g, bl] = c.map((x) => {
			const s = x / 255;
			return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
		});
		return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
	};
	const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
	return (hi + 0.05) / (lo + 0.05);
}

/** The token a rendered `prop:var(--rr-…)` declaration names, or 'transparent'. */
function tokenOf(tag: string, prop: string): string {
	const m = new RegExp(`(?:^|[;"])${prop}:(var\\((--rr-[a-z0-9-]+)\\)|transparent)`).exec(tag);
	assert.ok(m, `${prop} not found in ${tag}`);
	return m[2] ?? 'transparent';
}

test('in every theme, both labels read at 4.5:1 and the checked segment stands 3:1 off the track', () => {
	assert.ok(THEME_IDS.length >= 6, 'the shell themes were found');
	const failures: string[] = [];
	for (const current of ['coder', 'builder'] as const) {
		reset(current);
		const html = renderToStaticMarkup(<ModeSlider />);
		const groupTag = /^<div[^>]*>/.exec(html)?.[0] ?? '';
		const radios = [...html.matchAll(/<button[^>]*role="radio"[^>]*>/g)].map((m) => m[0]);
		const checked = radios.find((r) => r.includes('aria-checked="true"')) ?? '';
		const unchecked = radios.find((r) => r.includes('aria-checked="false"')) ?? '';
		const track = tokenOf(groupTag, 'background');
		const fill = tokenOf(checked, 'background');
		const onText = tokenOf(checked, 'color');
		const offText = tokenOf(unchecked, 'color');
		assert.equal(tokenOf(unchecked, 'background'), 'transparent');
		for (const id of THEME_IDS) {
			const theme = JSON.parse(readFileSync(path.join(THEMES_DIR, `${id}.json`), 'utf8')) as Record<string, string>;
			const read = (token: string): string => {
				assert.ok(theme[token], `${id} has no ${token}`);
				return theme[token];
			};
			// the status bar paints the paper (its backgroundColor in the shell's StatusBar); the track sits on it,
			// the checked fill on the track
			const paper = over(read('--rr-bg-paper'), [255, 255, 255]);
			const trackRgb = over(read(track), paper);
			const fillRgb = over(read(fill), trackRgb);
			const on = contrast(over(read(onText), fillRgb), fillRgb);
			const off = contrast(over(read(offText), trackRgb), trackRgb);
			const edge = contrast(fillRgb, trackRgb);
			if (on < 4.5) failures.push(`${current} ${id}: checked label ${on.toFixed(2)}:1`);
			if (off < 4.5) failures.push(`${current} ${id}: unchecked label ${off.toFixed(2)}:1`);
			if (edge < 3) failures.push(`${current} ${id}: checked segment against the track ${edge.toFixed(2)}:1`);
		}
	}
	assert.deepEqual(failures, []);
});

// =============================================================================
// LIVE: CLICKS, KEYS, MOUNTS
// =============================================================================

// step: static markup holds no state across renders, so these tests render into the smallest document
// react-dom/client works against (as AppBuilderScreen.test does), and call React's props for the events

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
	focused = 0;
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
	/** Only the `[data-mode="…"]` selector the switch's key handler uses. */
	querySelector(selector: string): FakeElement | null {
		const want = /^\[data-mode="([a-z]+)"\]$/.exec(selector)?.[1];
		return elementsUnder(this).find((e) => e.getAttribute('data-mode') === want) ?? null;
	}
	focus(): void {
		this.focused++;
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

/** Installs the stand-in document as `document` / `window`; returns the document and its remover. */
function installFakeDom(): { document: FakeDocument; uninstall: () => void } {
	const document = new FakeDocument();
	const globals = globalThis as unknown as Record<string, unknown>;
	// top !== self: react-dom's DevTools hint then never reads `navigator` (absent before Node 21)
	globals.window = { document, event: undefined, HTMLIFrameElement: class {}, top: null, self: {} };
	globals.document = document;
	globals.IS_REACT_ACT_ENVIRONMENT = true;
	return {
		document,
		uninstall: () => {
			delete globals.window;
			delete globals.document;
			delete globals.IS_REACT_ACT_ENVIRONMENT;
		},
	};
}

/** Every element under a node, in document order. */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/** The props React holds for a rendered element, so a test can call its handlers. */
function propsOf(el: FakeElement): Record<string, (...args: unknown[]) => unknown> {
	const key = Object.keys(el).find((k) => k.startsWith('__reactProps$')) as string;
	return (el as unknown as Record<string, Record<string, (...args: unknown[]) => unknown>>)[key];
}

/** Mounts and unmounts of the sibling beside the switch. */
const sibling = { mounts: 0, unmounts: 0, renders: 0 };

/** Stands in for what shares the status bar / app with the switch (the pending text, the documents). */
const Sibling: React.FC = () => {
	sibling.renders++;
	useEffect(() => {
		sibling.mounts++;
		return () => {
			sibling.unmounts++;
		};
	}, []);
	return <span data-sibling="1">2 pending</span>;
};

/** One stable element, as RocketApp's MODE_SWITCH: its parent never re-renders on a mode change. */
const SIBLING = <Sibling />;
const SWITCH = <ModeSlider />;

test('a click, then the arrow keys, switch the mode through the hook; nothing beside the switch, nor its segments, remounts', async () => {
	reset('coder');
	sibling.mounts = sibling.unmounts = sibling.renders = 0;
	const dom = installFakeDom();
	try {
		// step: loaded only now, so react-dom sees the stand-in document from its first line
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const container = dom.document.body.appendChild(dom.document.createElement('div')) as FakeElement;
		const root = createRoot(container as unknown as HTMLElement);
		await React.act(async () => {
			root.render(
				<div>
					{SIBLING}
					{SWITCH}
				</div>
			);
		});

		const all = (): FakeElement[] => elementsUnder(container);
		const radio = (m: RocketMode): FakeElement => all().find((e) => e.getAttribute('data-mode') === m) as FakeElement;
		const group = (): FakeElement => all().find((e) => e.getAttribute('role') === 'radiogroup') as FakeElement;
		const coderEl = radio('coder');
		const builderEl = radio('builder');
		const groupEl = group();
		const siblingEl = all().find((e) => e.attributes.has('data-sibling'));
		assert.equal(coderEl.getAttribute('aria-checked'), 'true');
		assert.equal(builderEl.getAttribute('aria-checked'), 'false');
		assert.equal(sibling.mounts, 1);

		// step: a click on Builder chooses Builder
		await React.act(async () => {
			propsOf(builderEl).onClick({});
		});
		assert.deepEqual(setModeCalls, ['builder']);
		assert.equal(radio('builder').getAttribute('aria-checked'), 'true');
		assert.equal(radio('coder').getAttribute('aria-checked'), 'false');

		// step: an arrow key on the group flips to the other mode and moves focus onto it
		let prevented = 0;
		const key = (k: string) => ({ key: k, preventDefault: () => prevented++, currentTarget: group() });
		await React.act(async () => {
			propsOf(group()).onKeyDown(key('ArrowLeft'));
		});
		assert.deepEqual(setModeCalls, ['builder', 'coder']);
		assert.equal(radio('coder').getAttribute('aria-checked'), 'true');
		assert.equal(radio('coder').focused, 1, 'focus follows the checked radio');
		for (const k of ['ArrowRight', 'ArrowUp', 'ArrowDown']) {
			await React.act(async () => {
				propsOf(group()).onKeyDown(key(k));
			});
		}
		assert.deepEqual(setModeCalls, ['builder', 'coder', 'builder', 'coder', 'builder']);
		assert.equal(prevented, 4);

		// step: any other key does nothing
		await React.act(async () => {
			propsOf(group()).onKeyDown(key('Enter'));
			propsOf(group()).onKeyDown(key('a'));
		});
		assert.equal(setModeCalls.length, 5);
		assert.equal(prevented, 4);

		// step: an arrow with Alt, Ctrl or Meta held is left to the browser and the shell's shortcuts
		for (const modifier of ['altKey', 'ctrlKey', 'metaKey']) {
			await React.act(async () => {
				propsOf(group()).onKeyDown({ ...key('ArrowLeft'), [modifier]: true });
			});
		}
		assert.equal(setModeCalls.length, 5);
		assert.equal(prevented, 4);

		// step: five switches later, nothing remounted: the sibling, the group and both segments are the same
		assert.equal(sibling.mounts, 1, 'the sibling mounted once');
		assert.equal(sibling.unmounts, 0, 'the sibling never unmounted');
		assert.equal(sibling.renders, 1, 'the sibling did not even re-render: only the switch did');
		assert.equal(group() === groupEl, true, 'the group element is the same node');
		assert.equal(radio('coder') === coderEl, true, 'the Coder segment is the same node');
		assert.equal(radio('builder') === builderEl, true, 'the Builder segment is the same node');
		assert.equal(all().find((e) => e.attributes.has('data-sibling')) === siblingEl, true);

		await React.act(async () => root.unmount());
		assert.equal(sibling.unmounts, 1);
	} finally {
		dom.uninstall();
	}
});
