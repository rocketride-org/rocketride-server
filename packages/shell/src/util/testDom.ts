// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// A small stand-in document for component tests that mount with react-dom/client (node has no DOM; jsdom is not a dependency). Test-only.
// It imports no react, react-dom or 'shell', so a test in any package can import it by relative path: install it, then load react-dom/client.

type Listener = (e: unknown) => void;
type Rect = { left: number; top: number; width: number; height: number };

export class FakeNode {
	childNodes: FakeNode[] = [];
	parentNode: FakeNode | null = null;
	nodeValue: string | null = null;
	readonly listeners = new Map<string, Set<Listener>>();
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
		if (value) this.appendChild((this.ownerDocument ?? (this as unknown as FakeDocument)).createTextNode(value));
	}
	appendChild<T extends FakeNode>(child: T): T {
		return this.insertBefore(child, null);
	}
	insertBefore<T extends FakeNode>(child: T, before: FakeNode | null): T {
		child.parentNode?.removeChild(child);
		const at = before ? this.childNodes.indexOf(before) : -1;
		if (at < 0) this.childNodes.push(child);
		else this.childNodes.splice(at, 0, child);
		child.parentNode = this;
		return child;
	}
	removeChild<T extends FakeNode>(child: T): T {
		this.childNodes.splice(this.childNodes.indexOf(child), 1);
		child.parentNode = null;
		// step: as in a browser, the focus leaves with the element that had it (activeElement is then the body)
		const doc = this.ownerDocument ?? (this as unknown as FakeDocument);
		if (doc.focused && child.contains(doc.focused)) doc.focused = null;
		return child;
	}
	contains(other: FakeNode | null): boolean {
		for (let n = other; n; n = n.parentNode) if (n === this) return true;
		return false;
	}
	addEventListener(type: string, fn: Listener): void {
		const set = this.listeners.get(type) ?? new Set<Listener>();
		this.listeners.set(type, set.add(fn));
	}
	removeEventListener(type: string, fn: Listener): void {
		this.listeners.get(type)?.delete(fn);
	}
	dispatchEvent(e: { type: string }): boolean {
		for (const fn of this.listeners.get(e.type) ?? []) fn(e);
		return true;
	}
}

// one simple selector: tag, #id, .class, [attr], [attr="v"] and :not([attr]), joined
function matchesOne(el: FakeElement, simple: string): boolean {
	const re = /^([a-zA-Z][\w-]*)|#([\w-]+)|\.([\w-]+)|:not\(\[([\w-]+)\]\)|\[([\w-]+)(?:="([^"]*)")?\]/g;
	let rest = simple;
	for (const m of simple.matchAll(re)) {
		rest = rest.replace(m[0], '');
		if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
		if (m[2] && el.getAttribute('id') !== m[2]) return false;
		if (m[3] && !(el.getAttribute('class') ?? '').split(' ').includes(m[3])) return false;
		if (m[4] && el.getAttribute(m[4]) !== null) return false;
		if (m[5] && (m[6] === undefined ? el.getAttribute(m[5]) === null : el.getAttribute(m[5]) !== m[6])) return false;
	}
	if (rest.trim()) throw new Error(`testDom: unsupported selector part "${rest}"`);
	return true;
}

export class FakeElement extends FakeNode {
	readonly attributes = new Map<string, string>();
	readonly style: Record<string, unknown> & { setProperty(name: string, value: string): void; removeProperty(name: string): void };
	readonly tagName: string;
	innerHTML = '';
	/** A form control's value, set by React (inputs, textareas). */
	value?: string;
	offsetWidth = 368;
	offsetHeight = 160;
	/** Its box (getBoundingClientRect); width or height 0 means it takes no space. */
	rect: Rect = { left: 100, top: 100, width: 200, height: 40 };
	constructor(
		ownerDocument: FakeDocument,
		tagName: string,
		readonly namespaceURI: string
	) {
		super(ownerDocument, 1, tagName);
		this.tagName = tagName;
		const style: Record<string, unknown> = {};
		this.style = Object.assign(style, {
			setProperty: (name: string, value: string) => void (style[name] = value),
			removeProperty: (name: string) => void delete style[name],
		});
	}
	get id(): string {
		return this.getAttribute('id') ?? '';
	}
	set id(value: string) {
		this.setAttribute('id', value);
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
	get options(): FakeElement[] {
		return elementsUnder(this).filter((e) => e.tagName === 'OPTION');
	}
	focus(): void {
		(this.ownerDocument as FakeDocument).focused = this;
	}
	blur(): void {
		const doc = this.ownerDocument as FakeDocument;
		if (doc.focused === this) doc.focused = null;
	}
	click(): void {
		propsOf(this).onClick?.({ currentTarget: this, target: this, preventDefault() {}, stopPropagation() {} });
	}
	setSelectionRange(): void {}
	scrollIntoView(): void {}
	get isConnected(): boolean {
		return (this.ownerDocument as FakeDocument).contains(this);
	}
	getClientRects(): Rect[] {
		return this.isConnected && this.rect.width > 0 && this.rect.height > 0 ? [this.rect] : [];
	}
	getBoundingClientRect(): Rect & { right: number; bottom: number } {
		return { ...this.rect, right: this.rect.left + this.rect.width, bottom: this.rect.top + this.rect.height };
	}
	matches(selector: string): boolean {
		return selector.split(',').some((part) => {
			const [outer, inner] = part.trim().split(/\s+/);
			if (inner === undefined) return matchesOne(this, outer);
			if (!matchesOne(this, inner)) return false;
			for (let n = this.parentNode; n instanceof FakeElement; n = n.parentNode) if (matchesOne(n, outer)) return true;
			return false;
		});
	}
	closest(selector: string): FakeElement | null {
		if (this.matches(selector)) return this;
		return this.parentNode instanceof FakeElement ? this.parentNode.closest(selector) : null;
	}
	querySelectorAll(selector: string): FakeElement[] {
		return elementsUnder(this).filter((e) => e.matches(selector));
	}
	querySelector(selector: string): FakeElement | null {
		return this.querySelectorAll(selector)[0] ?? null;
	}
}

export class FakeDocument extends FakeNode {
	readonly documentElement: FakeElement;
	readonly head: FakeElement;
	readonly body: FakeElement;
	readonly visibilityState = 'visible';
	focused: FakeElement | null = null;
	focusedHere = true;
	/** Page elements a selector stands for, ahead of the tree (a tour stop, a screen part). */
	readonly targets = new Map<string, FakeElement[]>();
	constructor() {
		super(null, 9, '#document');
		this.documentElement = this.appendChild(this.createElement('html'));
		this.head = this.documentElement.appendChild(this.createElement('head'));
		this.body = this.documentElement.appendChild(this.createElement('body'));
	}
	get activeElement(): FakeElement {
		return this.focused ?? this.body;
	}
	hasFocus(): boolean {
		return this.focusedHere;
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
	getElementById(id: string): FakeElement | null {
		return elementsUnder(this).find((e) => e.id === id) ?? null;
	}
	querySelectorAll(selector: string): FakeElement[] {
		return this.targets.get(selector) ?? this.documentElement.querySelectorAll(selector);
	}
	querySelector(selector: string): FakeElement | null {
		return this.querySelectorAll(selector)[0] ?? null;
	}
}

export function elementsUnder(node: FakeNode): FakeElement[] {
	return node.childNodes.flatMap((c) => (c instanceof FakeElement ? [c, ...elementsUnder(c)] : []));
}

export function propsOf(el: FakeElement): Record<string, ((...args: unknown[]) => unknown) | undefined> {
	return (el as unknown as Record<string, never>)[Object.keys(el).find((k) => k.startsWith('__reactProps$')) as string];
}

export interface FakePage {
	document: FakeDocument;
	window: FakeNode;
	/** The window's keydown listeners, each with whether it listens in the capture phase. */
	keyListeners: Map<Listener, boolean>;
	frame: () => void;
	advance: (ms: number) => void;
	/** A key press on the window, capture listeners first; says whether it was stopped and prevented. */
	press: (key: string, o?: { target?: FakeNode; shiftKey?: boolean; ctrlKey?: boolean; metaKey?: boolean; isComposing?: boolean }) => { stopped: boolean; prevented: boolean };
	uninstall: () => void;
}

/** Installs the stand-in as the globals a component and react-dom read; uninstall puts them back. */
export function installFakeDom(): FakePage {
	const document = new FakeDocument();
	const keyListeners = new Map<Listener, boolean>();
	const frames = new Map<number, () => void>();
	let nextFrame = 1;
	let now = 1000;
	const g = globalThis as unknown as Record<string, unknown>;
	const names = ['window', 'document', 'Node', 'HTMLElement', 'IS_REACT_ACT_ENVIRONMENT', 'getComputedStyle', 'requestAnimationFrame', 'cancelAnimationFrame'];
	const saved = names.map((n) => [n, Object.getOwnPropertyDescriptor(g, n)] as const);
	const realNow = performance.now;
	performance.now = () => now;
	const getComputedStyle = (el: FakeElement) => el.style;
	// A node, so other window events can be fired; keydown is kept apart to know its phase. top !== self: react-dom's DevTools hint never reads `navigator`.
	const window = Object.assign(new FakeNode(document, 0, '#window'), { document, event: undefined, HTMLIFrameElement: class {}, top: null, self: {}, innerWidth: 1280, innerHeight: 800, getComputedStyle });
	const on = window.addEventListener.bind(window);
	const off = window.removeEventListener.bind(window);
	window.addEventListener = (type: string, fn: Listener, o?: boolean | { capture?: boolean }) => void (type === 'keydown' ? keyListeners.set(fn, o === true || (typeof o === 'object' && !!o.capture)) : on(type, fn));
	window.removeEventListener = (type: string, fn: Listener) => void (type === 'keydown' ? keyListeners.delete(fn) : off(type, fn));
	Object.assign(g, { window, document, Node: FakeNode, HTMLElement: FakeElement, IS_REACT_ACT_ENVIRONMENT: true, getComputedStyle });
	g.requestAnimationFrame = (fn: () => void) => (frames.set(nextFrame, fn), nextFrame++);
	g.cancelAnimationFrame = (id: number) => frames.delete(id);
	const press: FakePage['press'] = (key, o = {}) => {
		const state = { stopped: false, prevented: false };
		const e = { key, target: o.target ?? document.body, shiftKey: !!o.shiftKey, ctrlKey: !!o.ctrlKey, metaKey: !!o.metaKey, altKey: false, isComposing: !!o.isComposing, stopPropagation: () => void (state.stopped = true), preventDefault: () => void (state.prevented = true) };
		const ordered = [...keyListeners].sort(([, a], [, b]) => Number(b) - Number(a));
		for (const [fn] of ordered) if (!state.stopped || keyListeners.get(fn)) fn(e);
		return state;
	};
	return {
		document,
		window,
		keyListeners,
		frame: () => {
			const due = [...frames.values()];
			frames.clear();
			for (const fn of due) fn();
		},
		advance: (ms) => void (now += ms),
		press,
		uninstall: () => {
			performance.now = realNow;
			for (const [n, d] of saved) {
				if (d) Object.defineProperty(g, n, d);
				else delete g[n];
			}
		},
	};
}
