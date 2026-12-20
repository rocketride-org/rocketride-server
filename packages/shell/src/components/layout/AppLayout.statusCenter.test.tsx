// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for AppLayout's `statusCenter` → HostChrome bridge: the
 * centre node registers through useStatusBarContent's `center` option, it
 * alone summons the bar (no `showStatus` needed), a stable node registers
 * once (a parent re-render does not republish the chrome state), a new node
 * replaces it, and unmounting the layout clears both the bar and its centre.
 * Run via `./builder shell:test`.
 *
 * The package has no DOM library and static markup runs no layout effects
 * (the registration happens in one), so this renders into the smallest
 * document react-dom/client works against, as AppBuilderScreen.test does.
 */

/// <reference types="node" />

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { describe, it } from 'node:test';
import React, { useState } from 'react';

import { AppLayout } from './AppLayout';
import { HostChromeProvider, useHostChromeState } from './HostChromeContext';
import type { HostChromeState } from './HostChromeContext';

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
	addEventListener(): void {}
	removeEventListener(): void {}
}

/** An element of the stand-in document. */
class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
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

// =============================================================================
// HARNESS
// =============================================================================

/** Every chrome state the reader saw, newest last. */
const seen: HostChromeState[] = [];

/** Reads the resolved chrome state and draws the registered centre where a test can find it. */
const Reader: React.FC = () => {
	const state = useHostChromeState();
	seen.push(state);
	return <div data-reader="1">{state.statusBarCenter}</div>;
};

/** Handles the test drives the tree through. */
const controls: { setMounted?: (v: boolean) => void; setCenter?: (n: React.ReactNode) => void; bump?: () => void } = {};

const STABLE_CENTER = <span data-center="stable">Coder | Builder</span>;

/** A host whose app (AppLayout) can be unmounted, re-rendered, or handed a new centre node. */
const Host: React.FC<{ initialCenter: React.ReactNode; showStatus?: boolean }> = ({ initialCenter, showStatus }) => {
	const [mounted, setMounted] = useState(true);
	const [center, setCenter] = useState<React.ReactNode>(initialCenter);
	const [, setTick] = useState(0);
	controls.setMounted = setMounted;
	controls.setCenter = setCenter;
	controls.bump = () => setTick((n) => n + 1);
	return (
		<HostChromeProvider>
			<Reader />
			{mounted && (
				<AppLayout showStatus={showStatus} statusCenter={center}>
					<div data-app="1" />
				</AppLayout>
			)}
		</HostChromeProvider>
	);
};

// =============================================================================
// TESTS
// =============================================================================

describe('AppLayout statusCenter → HostChrome', () => {
	it('registers the centre node (which alone summons the bar), dedupes a stable node, replaces a new one, and clears both on unmount', async () => {
		const dom = installFakeDom();
		try {
			// step: loaded only now, so react-dom sees the stand-in document from its first line
			const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
			const container = dom.document.body.appendChild(dom.document.createElement('div')) as FakeElement;
			const root = createRoot(container as unknown as HTMLElement);
			const centerIn = (): FakeElement | undefined => elementsUnder(container).find((e) => e.attributes.has('data-center'));

			await React.act(async () => {
				root.render(<Host initialCenter={STABLE_CENTER} />);
			});
			let state = seen[seen.length - 1];
			assert.notEqual(state.statusBarCenter, null, 'the centre node is registered');
			assert.notEqual(state.statusBarContent, null, 'statusCenter alone implies the bar (no showStatus given)');
			assert.equal(centerIn()?.getAttribute('data-center'), 'stable', 'the registered node draws the app centre');

			// step: a parent re-render with the same stable node publishes no new chrome state
			const before = seen.length;
			const stateBefore = seen[seen.length - 1];
			await React.act(async () => controls.bump?.());
			assert.equal(seen[seen.length - 1], stateBefore, 'same node, same registration: the chrome state is not republished');
			assert.ok(seen.length - before <= 1, 'the reader re-renders at most with its parent');

			// step: a new centre node replaces the old one
			await React.act(async () => controls.setCenter?.(<span data-center="next">Next</span>));
			assert.equal(centerIn()?.getAttribute('data-center'), 'next');

			// step: unmounting the app clears the bar and its centre
			await React.act(async () => controls.setMounted?.(false));
			state = seen[seen.length - 1];
			assert.equal(state.statusBarCenter, null, 'the centre is cleared on unmount');
			assert.equal(state.statusBarContent, null, 'the bar is cleared on unmount');
			assert.equal(centerIn() === undefined, true);

			await React.act(async () => root.unmount());
		} finally {
			dom.uninstall();
		}
	});

	it('without statusCenter (and no showStatus/status) nothing registers', async () => {
		const dom = installFakeDom();
		try {
			const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
			const container = dom.document.body.appendChild(dom.document.createElement('div')) as FakeElement;
			const root = createRoot(container as unknown as HTMLElement);
			await React.act(async () => {
				root.render(<Host initialCenter={null} />);
			});
			const state = seen[seen.length - 1];
			assert.equal(state.statusBarCenter, null);
			assert.equal(state.statusBarContent, null);

			// step: showStatus without a centre registers the bar with no centre
			await React.act(async () => {
				root.render(<Host initialCenter={null} showStatus />);
			});
			const shown = seen[seen.length - 1];
			assert.notEqual(shown.statusBarContent, null);
			assert.equal(shown.statusBarCenter, null);
			await React.act(async () => root.unmount());
		} finally {
			dom.uninstall();
		}
	});
});
