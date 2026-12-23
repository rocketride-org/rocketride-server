// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// The App Builder screen with and without `previewOnly` (Rocket Builder's Builder mode): with it, only the
// preview panel (its toolbar and frame) is drawn, never the DESIGN | PACKAGE | DEPLOY strip, the
// Preview | Components row, the console or the console's toolbar toggle; without it, everything is drawn as
// before. The preview frame sits under the same chain of elements either way, so a mode switch keeps it.

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { applyListing, projectListing } from '../../listing';
import type { PackageJsonLike } from '../../listing';
import type { AppSummary, IAppBuilderHost, ListingPatch } from '../../types';

const load = createRequire(__filename);

// step: the shell test stub does not serve TabControl; a stand-in that draws the strip's labels and its
// trailing slot lets the Coder-mode render show the strip. Set on the stub module itself, which the
// screen's named import reads at render time.
const shellStub = load('shell') as Record<string, unknown>;
// step: the Package view's modules call style helpers at load (commonStyles.listRow(false)); the stub's
// fragments are plain objects, so here every fragment is a helper that returns an empty, spreadable style
shellStub.commonStyles = new Proxy({}, { get: () => () => ({}) });
shellStub.TabControl =({ menu, trailing }: { menu: { entries: Array<{ id: string; label: string }> }; trailing?: React.ReactNode }) =>
	React.createElement(
		'div',
		{ 'data-tabcontrol': 'true' },
		menu.entries.map((entry) => React.createElement('span', { key: entry.id }, entry.label)),
		trailing,
	);
// step: nor SidebarMenu, which the Package view draws its side tabs with; its labels stand in for it
shellStub.SidebarMenu = ({ menu }: { menu: { entries: Array<{ id: string; label: string }> } }) =>
	React.createElement('div', { 'data-sidebarmenu': 'true' }, menu.entries.map((entry) => React.createElement('span', { key: entry.id }, entry.label)));
// step: the stub's ConfirmDialog draws nothing; an open confirmation must be visible to the tests that
// check a hidden view closes it, so this one draws a marker carrying its title while it is mounted
shellStub.ConfirmDialog = ({ title }: { title: string }) => React.createElement('div', { 'data-confirm': title });
// step: nor useShellConnection, which the Store tab's revenue-share block reads; a connection that is
// never up leaves that block asking nothing
shellStub.useShellConnection = () => ({ client: undefined, isConnected: false });

// step: the screen loads only after the stand-ins above are in place; a static import would load it first
const { AppBuilderScreen } = load('./AppBuilderScreen') as typeof import('./AppBuilderScreen');

// step: an element of the stand-in document is never handed to assert.equal: when such a check fails,
// node formats both values, and a FakeElement reaches its parent, its document and React's whole tree
// through its links, which took a failing run to tens of gigabytes. Elements are compared to a boolean.
/** The app the screen shows. */
const APP: AppSummary = { id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', version: '1.2.3', status: 'local' };

/** The host's preview slot: a marker the assertions find. */
const PREVIEW = <i data-preview-marker="1" />;

/**
 * A host whose prefs hold the given stage, and which counts its pref writes.
 *
 * @param stage - The stored stage, or undefined for a builder that never chose one.
 * @returns The host and its write log.
 */
function hostWith(stage?: string): { host: IAppBuilderHost; writes: Array<[string, unknown]> } {
	const writes: Array<[string, unknown]> = [];
	const host: IAppBuilderHost = {
		capabilities: { hasNativeFiles: false, canDebug: false, hasReviewLadder: false },
		getPref: (key: string) => (key === 'stage' ? stage : undefined),
		setPref: (key: string, value: unknown) => {
			writes.push([key, value]);
		},
	} as IAppBuilderHost;
	return { host, writes };
}

/**
 * Renders the screen.
 *
 * @param previewOnly - The prop under test; undefined leaves it out, as VS Code does.
 * @param stage - The stored stage.
 * @returns The markup and the host's pref writes.
 */
function render(previewOnly: boolean | undefined, stage = 'design'): { html: string; writes: Array<[string, unknown]> } {
	const { host, writes } = hostWith(stage);
	const html = renderToStaticMarkup(<AppBuilderScreen host={host} app={APP} previewPane={PREVIEW} previewOnly={previewOnly} />);
	return { html, writes };
}

/**
 * The opening tags (attributes included) of every element that encloses the preview marker, outermost first.
 *
 * @param html - Static markup.
 * @returns The chain of enclosing opening tags.
 */
function enclosingTags(html: string): string[] {
	const at = html.indexOf('<i data-preview-marker');
	assert.ok(at >= 0, 'the preview is drawn');
	const stack: string[] = [];
	const voids = new Set(['input', 'img', 'br', 'hr', 'meta', 'link']);
	for (const match of html.slice(0, at).matchAll(/<(\/?)([a-zA-Z0-9]+)([^>]*)>/g)) {
		const [whole, closing, tag] = match;
		if (closing) stack.pop();
		else if (!voids.has(tag.toLowerCase()) && !whole.endsWith('/>')) stack.push(whole);
	}
	return stack;
}

test('without previewOnly the screen draws the strip, the Preview | Components row, the preview with its console toggle, and the console', () => {
	const { html } = render(undefined);
	assert.match(html, /data-tabcontrol/, 'the DESIGN | PACKAGE | DEPLOY strip');
	assert.match(html, />Design<\/span><span>Package<\/span><span>Deploy</, 'the strip names its three views');
	assert.ok(html.includes('acme.brandy · v1.2.3'), 'the slug and version beside the strip');
	assert.match(html, />Preview<\/button>/, 'the Preview pill');
	assert.match(html, />Components<\/button>/, 'the Components pill');
	assert.match(html, /aria-label="Console"/, 'the console toggle on the preview toolbar');
	assert.match(html, />Console<\/span>/, 'the console docked under the preview');
	assert.match(html, /data-preview-marker/, 'the preview frame');
	assert.match(html, />Fit<\/button>/, 'the preview toolbar');
});

test('previewOnly draws the preview panel alone: no strip, no slug or version, no pills, no console, no console toggle', () => {
	const { html } = render(true);
	assert.doesNotMatch(html, /data-tabcontrol/, 'no DESIGN | PACKAGE | DEPLOY strip');
	assert.ok(!html.includes('acme.brandy'), 'no slug or version');
	assert.doesNotMatch(html, />Preview<\/button>/, 'no Preview pill');
	assert.doesNotMatch(html, />Components<\/button>/, 'no Components pill');
	assert.doesNotMatch(html, />Console<\/span>/, 'no console, though the stored preview prefs leave it open');
	assert.doesNotMatch(html, /aria-label="Console"/, 'no console toggle: it would show nothing');
	assert.match(html, /data-preview-marker/, 'the preview frame');
	for (const control of ['Fit', 'Zoom']) assert.match(html, new RegExp(`>${control}</button>`), `the toolbar keeps ${control}`);
	assert.match(html, /aria-label="Preview zoom percent"/, 'the toolbar keeps the zoom slider');
	assert.match(html, /title="Preview options"/, 'the toolbar keeps the settings gear');
});

test('previewOnly shows the preview whatever stage Coder mode left selected, and writes no stage', () => {
	for (const stage of ['package', 'deploy']) {
		const { html, writes } = render(true, stage);
		assert.match(html, /data-preview-marker/, `the preview, over a stored '${stage}'`);
		assert.deepEqual(writes, [], `the stored '${stage}' is left as Coder mode set it`);
	}
});

test('the preview frame sits under the same chain of elements with and without previewOnly', () => {
	const coder = enclosingTags(render(false).html);
	const builder = enclosingTags(render(true).html);
	assert.deepEqual(builder, coder);
});

test('a host frame replaces the toolbar, keeps the preview in place and writes no preference', () => {
	const { host, writes } = hostWith('design');
	const draw = (frame?: 'fill' | 'phone') => renderToStaticMarkup(<AppBuilderScreen host={host} app={APP} previewPane={PREVIEW} previewOnly previewFrame={frame} />);
	const tagNames = (html: string) => enclosingTags(html).map((tag) => tag.replace(/[\s>].*$/, ''));
	assert.match(draw(), /title="Preview options"/);
	for (const frame of ['fill', 'phone'] as const) {
		const html = draw(frame);
		assert.doesNotMatch(html, /title="Preview options"/, `${frame}: no toolbar`);
		assert.deepEqual(tagNames(html), tagNames(draw()), `${frame}: the same elements around the preview`);
	}
	assert.deepEqual(writes, []);
});

// =============================================================================
// LIVE RENDER — a minimal document for react-dom/client
// =============================================================================

// The package has no DOM library, and static markup holds no state across renders, so the mount-lifetime
// test below renders into the smallest document react-dom/client works against: nodes that keep their
// children, attributes and style, and a window with the two names React reads. Installed only for that test.

/** A node of the stand-in document: its children, parent, and text. */
class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;

	/**
	 * @param ownerDocument - The document the node belongs to (null for the document itself).
	 * @param nodeType - 1 element, 3 text, 9 document.
	 * @param nodeName - The DOM node name.
	 */
	constructor(readonly ownerDocument: FakeDocument | null, readonly nodeType: number, readonly nodeName: string) {}

	/** @returns The first child, or null. */
	get firstChild(): FakeNode | null {
		return this.childNodes[0] ?? null;
	}

	/** @returns The last child, or null. */
	get lastChild(): FakeNode | null {
		return this.childNodes[this.childNodes.length - 1] ?? null;
	}

	/** @returns The next sibling, or null. */
	get nextSibling(): FakeNode | null {
		const siblings = this.parentNode?.childNodes ?? [];
		return siblings[siblings.indexOf(this) + 1] ?? null;
	}

	/** @returns Whether the node is in its document's tree. */
	get isConnected(): boolean {
		return this.parentNode ? this.parentNode.nodeType === 9 || this.parentNode.isConnected : false;
	}

	/** @returns The node's text: its own for a text node, its descendants' otherwise. */
	get textContent(): string {
		return this.nodeType === 3 ? (this.nodeValue ?? '') : this.childNodes.map((c) => c.textContent).join('');
	}

	/** Replaces the children with one text node holding the value (none for ''). */
	set textContent(value: string) {
		for (const child of this.childNodes) child.parentNode = null;
		this.childNodes = [];
		if (value) this.appendChild((this.ownerDocument as FakeDocument).createTextNode(value));
	}

	/**
	 * @param child - The node to append.
	 * @returns The child.
	 */
	appendChild(child: FakeNode): FakeNode {
		return this.insertBefore(child, null);
	}

	/**
	 * @param child - The node to insert.
	 * @param before - The child to insert it before, or null to append.
	 * @returns The child.
	 */
	insertBefore(child: FakeNode, before: FakeNode | null): FakeNode {
		child.parentNode?.removeChild(child);
		const at = before ? this.childNodes.indexOf(before) : -1;
		if (at < 0) this.childNodes.push(child);
		else this.childNodes.splice(at, 0, child);
		child.parentNode = this;
		return child;
	}

	/**
	 * @param child - The node to remove.
	 * @returns The child.
	 */
	removeChild(child: FakeNode): FakeNode {
		this.childNodes.splice(this.childNodes.indexOf(child), 1);
		child.parentNode = null;
		return child;
	}

	/** React delegates its events to the root; nothing here dispatches any. */
	addEventListener(): void {}

	/** See addEventListener. */
	removeEventListener(): void {}
}

/** An element of the stand-in document: attributes and an inline style on top of a node. */
class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
	value?: string;

	/**
	 * @param ownerDocument - The owning document.
	 * @param tagName - The tag (upper case for HTML, as the DOM reports it).
	 * @param namespaceURI - The element's namespace.
	 */
	constructor(ownerDocument: FakeDocument | null, tagName: string, readonly namespaceURI: string) {
		super(ownerDocument, 1, tagName);
		this.tagName = tagName;
		const style: Record<string, unknown> = {};
		this.style = Object.assign(style, {
			setProperty: (name: string, value: string) => { style[name] = value; },
			removeProperty: (name: string) => { delete style[name]; },
		});
	}

	/**
	 * @param name - The attribute name.
	 * @param value - Its value.
	 */
	setAttribute(name: string, value: unknown): void {
		this.attributes.set(name, String(value));
	}

	/**
	 * @param name - The attribute name.
	 * @returns Its value, or null.
	 */
	getAttribute(name: string): string | null {
		return this.attributes.get(name) ?? null;
	}

	/** @param name - The attribute to drop. */
	removeAttribute(name: string): void {
		this.attributes.delete(name);
	}

	/** @returns A select's options, which React walks to mark the chosen one (the Store tab's mode). */
	get options(): FakeElement[] {
		return elementsUnder(this).filter((e) => e.tagName === 'OPTION');
	}

	/** Focus has no effect in this document. */
	focus(): void {}

	/** See focus. */
	blur(): void {}
}

/** The stand-in document: the element and text factories React calls, and a body. */
class FakeDocument extends FakeNode {
	readonly body: FakeElement;
	readonly activeElement = null;

	constructor() {
		super(null, 9, '#document');
		this.body = this.appendChild(this.createElement('body')) as FakeElement;
	}

	/**
	 * @param tag - An HTML tag.
	 * @returns A new HTML element.
	 */
	createElement(tag: string): FakeElement {
		return new FakeElement(this, tag.toUpperCase(), 'http://www.w3.org/1999/xhtml');
	}

	/**
	 * @param ns - The namespace (SVG, for the toolbar's icons).
	 * @param tag - The tag.
	 * @returns A new element in that namespace.
	 */
	createElementNS(ns: string, tag: string): FakeElement {
		return new FakeElement(this, tag, ns);
	}

	/**
	 * @param text - The node's text.
	 * @returns A new text node.
	 */
	createTextNode(text: string): FakeNode {
		const node = new FakeNode(this, 3, '#text');
		node.nodeValue = text;
		return node;
	}
}

/**
 * Installs a stand-in document as the global `document` and `window`.
 *
 * @returns The document and a function that removes both globals again.
 */
function installFakeDom(): { document: FakeDocument; uninstall: () => void } {
	const document = new FakeDocument();
	const globals = globalThis as unknown as Record<string, unknown>;
	// React reads window.event for an update's priority and window.HTMLIFrameElement while it saves focus
	globals.window = { document, event: undefined, HTMLIFrameElement: class {} };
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

/**
 * Every element under a node, in document order.
 *
 * @param node - The subtree's root.
 * @returns Its descendant elements.
 */
function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

/**
 * The display of the stage view holding a node: the screen's root sits in the container, the view body
 * in that root, and each stage view in the body.
 *
 * @param container - The element the screen is rendered into.
 * @param node - A node inside a stage view.
 * @returns The display of the body's child that holds the node.
 */
function stageDisplay(container: FakeNode, node: FakeNode): unknown {
	for (let at = node.parentNode; at; at = at.parentNode) {
		if (at.parentNode?.parentNode?.parentNode === container) return (at as FakeElement).style.display;
	}
	return undefined;
}

test('a stage view, once shown, stays mounted with its unsaved draft through Builder mode and back, and so does the preview', async () => {
	const dom = installFakeDom();
	try {
		// step: loaded only now, so react-dom sees the stand-in document from its first line
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');

		// step: Coder mode left PACKAGE selected; each load of the listing is a read from disk
		let loads = 0;
		const host: IAppBuilderHost = {
			...hostWith('package').host,
			loadListing: async () => {
				loads += 1;
				return { appId: APP.id, mode: 'free', name: 'Brandy', description: '', plans: [], icon: '', readme: '', include: [] };
			},
		} as IAppBuilderHost;

		const container = dom.document.body.appendChild(dom.document.createElement('div'));
		const root = createRoot(container as unknown as HTMLElement);
		/** Renders the screen in the given mode and lets the views' loads settle. */
		const show = async (previewOnly: boolean): Promise<void> => {
			await React.act(async () => {
				root.render(<AppBuilderScreen host={host} app={APP} previewPane={PREVIEW} previewOnly={previewOnly} />);
			});
			await React.act(async () => {
				await new Promise((resolve) => setImmediate(resolve));
			});
		};
		const previewMarker = (): FakeElement | undefined => elementsUnder(container).find((e) => e.attributes.has('data-preview-marker'));
		const nameInput = (): FakeElement | undefined => elementsUnder(container).find((e) => e.tagName === 'INPUT' && (e.value === 'Brandy' || e.value === 'Unsaved name'));

		// Coder mode on PACKAGE: the listing loads once; DESIGN was never shown, so nothing of it is mounted
		await show(false);
		assert.equal(loads, 1, 'the Package view loaded the listing');
		assert.ok(previewMarker() === undefined, 'a stage never shown is not mounted');
		const name = nameInput();
		assert.ok(name, 'the Package view draws the app name field');
		assert.equal(name.value, 'Brandy');

		// step: the user types a new name and does not save: the change is the view's draft alone
		const propsKey = Object.keys(name).find((k) => k.startsWith('__reactProps$')) as string;
		const onChange = (name as unknown as Record<string, { onChange: (e: { target: { value: string } }) => void }>)[propsKey].onChange;
		await React.act(async () => onChange({ target: { value: 'Unsaved name' } }));
		assert.equal(name.value, 'Unsaved name');

		// Builder mode: the preview shows; the Package view is hidden, not dropped
		await show(true);
		const preview = previewMarker();
		assert.ok(preview, 'Builder mode shows the preview');
		assert.equal(stageDisplay(container, preview), 'flex', 'the preview is visible');
		assert.ok(name.isConnected, 'the Package view is still mounted');
		assert.equal(stageDisplay(container, name), 'none', 'the Package view is hidden');

		// Coder mode again: the same Package view, its draft intact; shown again, it re-read the file
		// (package.json may have changed while it was hidden) and kept the field the user changed
		await show(false);
		assert.equal(loads, 2, 'the Package view re-read the listing on being shown again');
		assert.ok(nameInput() === name, 'the same name field');
		assert.equal(name.value, 'Unsaved name', 'the unsaved draft survived');
		assert.equal(stageDisplay(container, name), 'flex', 'the Package view is visible again');
		assert.ok(preview.isConnected, 'the preview created in Builder mode is still mounted');
		assert.equal(stageDisplay(container, preview), 'none', 'the preview is hidden in Coder mode on PACKAGE');

		// Builder mode once more: the very same preview frame, not a new one
		await show(true);
		assert.ok(previewMarker() === preview, 'the same preview frame');
		assert.equal(stageDisplay(container, preview), 'flex');

		await React.act(async () => root.unmount());
	} finally {
		dom.uninstall();
	}
});

// =============================================================================
// RETAINED VIEWS — a view shown again reads the file; a hidden view holds no overlay
// =============================================================================

/**
 * The props React holds for a rendered element, so a test can call its handlers.
 *
 * @param el - A rendered element.
 * @returns Its current props.
 */
function propsOf(el: FakeElement): Record<string, (...args: unknown[]) => unknown> & { value?: unknown } {
	const key = Object.keys(el).find((k) => k.startsWith('__reactProps$')) as string;
	return (el as unknown as Record<string, Record<string, (...args: unknown[]) => unknown> & { value?: unknown }>)[key];
}

/** A mounted screen over a live host: its prefs, its package.json, and the writes it saw. */
interface ILiveScreen {
	/** The element the screen is rendered into. */
	container: FakeElement;
	/** The app's package.json as the host reads and writes it. */
	pkg: PackageJsonLike;
	/** Every patch the host's saveListing received, in order. */
	saves: ListingPatch[];
	/** Shows a stage the way the agent's show_view does: a write to the stage pref, no pointer involved. */
	showStage: (stage: string) => Promise<void>;
	/** Every element under the screen. */
	all: () => FakeElement[];
	/** Calls a handler of an element and lets what it starts settle. */
	fire: (el: FakeElement, handler: string, arg?: unknown) => Promise<void>;
	/** Unmounts the screen. */
	unmount: () => Promise<void>;
}

/**
 * Mounts the screen into the stand-in document over a host whose prefs are live and whose listing is a
 * package.json object the test can edit, as the workspace editor would. The caller installs the document.
 *
 * @param dom - The installed stand-in document.
 * @param prefs - The stored prefs (the stage among them).
 * @param extra - Further host members.
 * @returns The mounted screen.
 */
async function mountLive(dom: { document: FakeDocument }, prefs: Record<string, unknown>, extra: Partial<IAppBuilderHost> = {}): Promise<ILiveScreen> {
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const store: Record<string, unknown> = { ...prefs };
	const listeners = new Set<() => void>();
	const pkg: PackageJsonLike = { name: 'brandy', appManifest: { id: APP.id, name: 'Brandy', mode: 'subscription', include: ['src'], billing: { plans: [{ nickname: 'Pro', amountCents: 500, interval: 'month' }] } } };
	const saves: ListingPatch[] = [];
	const host: IAppBuilderHost = {
		capabilities: { hasNativeFiles: false, canDebug: false, hasReviewLadder: false },
		getPref: (key: string) => store[key],
		setPref: (key: string, value: unknown) => {
			store[key] = value;
		},
		subscribePrefs: (listener: () => void) => {
			listeners.add(listener);
			return () => listeners.delete(listener);
		},
		// step: every load is a fresh read of the object, as the hosts read package.json
		loadListing: async () => projectListing(JSON.parse(JSON.stringify(pkg)) as PackageJsonLike),
		// step: every save is a patch applied to what is on disk, as both hosts' writers do
		saveListing: async (patch: ListingPatch) => {
			saves.push(JSON.parse(JSON.stringify(patch)) as ListingPatch);
			applyListing(pkg, patch);
		},
		...extra,
	} as IAppBuilderHost;
	const container = dom.document.body.appendChild(dom.document.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	/** Lets the loads and saves a change started finish and render. */
	const settle = async (): Promise<void> => {
		for (let i = 0; i < 3; i += 1) {
			await React.act(async () => {
				await new Promise((resolve) => setImmediate(resolve));
			});
		}
	};
	await React.act(async () => {
		root.render(<AppBuilderScreen host={host} app={APP} previewPane={PREVIEW} />);
	});
	await settle();
	return {
		container,
		pkg,
		saves,
		showStage: async (stage) => {
			store.stage = stage;
			await React.act(async () => {
				for (const listener of listeners) listener();
			});
			await settle();
		},
		all: () => elementsUnder(container),
		fire: async (el, handler, arg) => {
			await React.act(async () => {
				await propsOf(el)[handler](arg);
			});
			await settle();
		},
		unmount: async () => {
			await React.act(async () => root.unmount());
		},
	};
}

/**
 * The button whose text is the given label.
 *
 * @param screen - The mounted screen.
 * @param label - The button's text.
 * @returns The button, or undefined when none is drawn.
 */
function buttonNamed(screen: ILiveScreen, label: string): FakeElement | undefined {
	return screen.all().find((e) => e.tagName === 'BUTTON' && e.textContent === label);
}

/**
 * The values of the Build pane's include-path fields.
 *
 * @param screen - The mounted screen.
 * @returns Each include row's value, in order.
 */
function includeValues(screen: ILiveScreen): unknown[] {
	return screen.all().filter((e) => e.tagName === 'INPUT' && e.getAttribute('placeholder') === 'apps/shared').map((e) => propsOf(e).value);
}

test('a clean Package form shown again shows what package.json holds now', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'package', packageSection: 'build' });
		assert.deepEqual(includeValues(screen), ['src'], 'the saved include list');

		// step: the user moves to Design and edits package.json in the workspace editor; no prop of the
		// screen moves for an include-only edit, so only showing the view again can pick it up
		await screen.showStage('design');
		screen.pkg.appManifest = { ...screen.pkg.appManifest, include: ['src', 'assets'] };
		await screen.showStage('package');

		assert.deepEqual(includeValues(screen), ['src', 'assets'], 'the form shows the include list on disk');
		assert.ok(buttonNamed(screen, 'Save Package') === undefined, 'and is clean: nothing to save');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}
});

test('a dirty Package form keeps its draft through a hidden spell, and its save keeps an include list changed on disk meanwhile', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'package', packageSection: 'identity' });
		const description = (): FakeElement => screen.all().find((e) => e.tagName === 'TEXTAREA') as FakeElement;
		await screen.fire(description(), 'onChange', { target: { value: 'New words' } });

		await screen.showStage('design');
		screen.pkg.appManifest = { ...screen.pkg.appManifest, include: ['src', 'assets'] };
		await screen.showStage('package');
		assert.equal(propsOf(description()).value, 'New words', 'the unsaved description survived');

		const save = buttonNamed(screen, 'Save Package');
		assert.ok(save, 'the form is dirty');
		await screen.fire(save, 'onClick');

		assert.deepEqual(screen.pkg.appManifest?.include, ['src', 'assets'], 'the include path added on disk is kept');
		assert.equal(screen.pkg.appManifest?.description, 'New words', 'the description is saved');
		assert.deepEqual(screen.saves, [{ description: 'New words' }], 'the save carried the changed field alone');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}
});

test('a dirty Store form saves its mode without writing back a plan list changed on disk while it was hidden', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'package', packageSection: 'store' });
		const mode = screen.all().find((e) => e.tagName === 'SELECT') as FakeElement;
		assert.ok(mode, 'the Store side tab draws its mode');
		await screen.fire(mode, 'onChange', { target: { value: 'paywall' } });

		await screen.showStage('deploy');
		const plans = [{ nickname: 'Pro', amountCents: 500, interval: 'month' }, { nickname: 'Team', amountCents: 2000, interval: 'month' }];
		screen.pkg.appManifest = { ...screen.pkg.appManifest, billing: { plans } };
		await screen.showStage('package');

		const save = buttonNamed(screen, 'Save Listing');
		assert.ok(save, 'the Store form is dirty');
		await screen.fire(save, 'onClick');

		assert.deepEqual((screen.pkg.appManifest?.billing as { plans: unknown }).plans, plans, 'the plan added on disk is kept');
		assert.equal(screen.pkg.appManifest?.mode, 'paywall', 'the mode is saved');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}
});

test('a Package or Store view that goes hidden with its discard confirmation open closes it, and keeps its draft', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'package', packageSection: 'identity' });
		const confirm = (): FakeElement | undefined => screen.all().find((e) => e.attributes.has('data-confirm'));
		const description = (): FakeElement => screen.all().find((e) => e.tagName === 'TEXTAREA') as FakeElement;
		await screen.fire(description(), 'onChange', { target: { value: 'New words' } });
		await screen.fire(buttonNamed(screen, 'Cancel') as FakeElement, 'onClick');
		assert.ok(confirm(), 'the discard confirmation is open');

		// step: the agent shows Design while the confirmation is open
		await screen.showStage('design');
		assert.ok(confirm() === undefined, 'the hidden Package view holds no confirmation');
		await screen.showStage('package');
		assert.equal(propsOf(description()).value, 'New words', 'the draft is kept');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}

	const storeDom = installFakeDom();
	try {
		const screen = await mountLive(storeDom, { stage: 'package', packageSection: 'store' });
		const confirm = (): FakeElement | undefined => screen.all().find((e) => e.attributes.has('data-confirm'));
		const mode = (): FakeElement => screen.all().find((e) => e.tagName === 'SELECT') as FakeElement;
		await screen.fire(mode(), 'onChange', { target: { value: 'paywall' } });
		await screen.fire(buttonNamed(screen, 'Cancel') as FakeElement, 'onClick');
		assert.ok(confirm(), "the Store tab's discard confirmation is open");

		await screen.showStage('deploy');
		assert.ok(confirm() === undefined, 'the hidden Store tab holds no confirmation');
		await screen.showStage('package');
		assert.equal(propsOf(mode()).value, 'paywall', 'the Store draft is kept');
		await screen.unmount();
	} finally {
		storeDom.uninstall();
	}
});

test('a Deploy view that goes hidden with its deploy dialog open draws no dialog, and draws it again with the comment when shown', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'deploy' }, { listVersions: async () => [], getWhereLive: async () => [], deploy: async () => {} });
		const dialog = (): FakeElement | undefined => screen.all().find((e) => e.getAttribute('role') === 'dialog');
		const deployCard = screen.all().find((e) => e.getAttribute('role') === 'button' && e.textContent.includes('snapshot the current build')) as FakeElement;
		assert.ok(deployCard, 'the Deploy card');
		await screen.fire(deployCard, 'onClick');
		assert.ok(dialog(), 'the deploy dialog is open');
		const comment = (): FakeElement => screen.all().find((e) => e.tagName === 'INPUT' && e.getAttribute('placeholder') === 'What changed? (optional comment)') as FakeElement;
		await screen.fire(comment(), 'onChange', { target: { value: 'Fixes the header' } });

		// step: the agent shows Design while the dialog is open
		await screen.showStage('design');
		assert.ok(dialog() === undefined, 'the hidden Deploy view draws no dialog to hold the keyboard');

		await screen.showStage('deploy');
		assert.ok(dialog(), 'the dialog is back');
		assert.equal(propsOf(comment()).value, 'Fixes the header', 'with its comment');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}
});

test('a Design view that goes hidden with its options menu open closes the menu', async () => {
	const dom = installFakeDom();
	try {
		const screen = await mountLive(dom, { stage: 'design' }, { debug: () => {} });
		const menu = (): FakeElement | undefined => screen.all().find((e) => e.getAttribute('data-popup') === 'open');
		const gear = screen.all().find((e) => e.tagName === 'BUTTON' && e.getAttribute('title') === 'Preview options') as FakeElement;
		assert.ok(gear, 'the options gear');
		await screen.fire(gear, 'onClick');
		assert.ok(menu(), 'the options menu is open');

		// step: the agent shows Package; the real menu is portalled, so hiding the view would not hide it
		await screen.showStage('package');
		assert.ok(menu() === undefined, 'the menu is closed');
		await screen.unmount();
	} finally {
		dom.uninstall();
	}
});
