// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// APP PICTURES — a small picture of each app, taken from the preview that already runs it
// =============================================================================
//
// A preview is a same-origin document, so its page can be copied, drawn as an SVG image and scaled down with
// no library and no second run of the app. A picture is taken only when a preview is up anyway: shortly after
// a build has loaded, and as the person leaves the app. Whatever cannot be copied faithfully gives no picture,
// and the one kept before stays.
//
// A picture may show the person's own data, so it is kept in their private store, never in the app's folder,
// which a team shares and a deploy packs. Under it each workspace has a folder of its own.

import { useEffect, useState } from 'react';
import { ConnectionManager, getClient } from 'shell';
import { bytesToBase64 } from 'shared/components/assets/assetsModel';
import { getWorkspace, stagingScopeKey, type WorkspaceScope } from '../workspace/vfs/workspace';
import type { WebDevSession } from './session/devSession';

/** The picture's size: a shelf card's shape (240 by 150) at twice its size. */
const PICTURE = { width: 480, height: 300, quality: 0.85 } as const;
/** How long after a build has loaded the app is drawn: its first data is in, and check_app still has its preview (1.8 s). */
const SETTLE_MS = 1200;
/** How long to wait for one of the app's animation frames; a page that is not drawn has none. */
const FRAME_WAIT_MS = 250;
/** The most files (fonts, pictures in the styles) put into one copy, and the largest of them. */
const MAX_FILES = 40;
const MAX_FILE_BYTES = 600 * 1024;
/** What the shell logs when it shows its own error page in the app's place (AppErrorBoundary, WorkspaceContext). */
const BROKEN = /App crashed:|Failed to load AppDescriptor/;

// =============================================================================
// THE STORE
// =============================================================================

const picturePath = (folder: string, scope: WorkspaceScope): string => `.previews/${stagingScopeKey(scope) || 'user'}/${folder}.jpg`;

/** The pictures read or taken since the page loaded, by path: null for an app that has none. */
const known = new Map<string, string | null>();
const listeners = new Set<() => void>();
let forgetting: (() => void) | undefined;
/** Sign-outs so far: a picture is kept only within the sign-in its preview opened in. */
let signOuts = 0;

function watchSignOut(): void {
	// a personal path names no account, so the next person to sign in on this page must not find them
	forgetting ??= ConnectionManager.getInstance().on('shell:logout', () => {
		signOuts++;
		known.clear();
	});
}

function learn(path: string, picture: string | null): void {
	watchSignOut();
	known.set(path, picture);
	for (const listener of [...listeners]) listener();
}

const asUri = (bytes: Uint8Array): string => `data:image/jpeg;base64,${bytesToBase64(bytes)}`;

async function savePicture(path: string, bytes: Uint8Array): Promise<void> {
	learn(path, asUri(bytes));
	const client = getClient();
	if (!client) return;
	const { handle } = await client.fsOpen(path, 'w');
	try {
		await client.fsWrite(handle, bytes);
	} finally {
		await client.fsClose(handle, 'w');
	}
}

/** Drops the picture of a folder's earlier app, for a new app made under the same name. */
export async function forgetPicture(folder: string, scope: WorkspaceScope): Promise<void> {
	const path = picturePath(folder, scope);
	learn(path, null);
	await getClient()
		?.fsDelete(path)
		.catch(() => undefined);
}

/** The app's picture as a data URI: undefined while it is read, null when there is none. */
export function useAppPicture(folder: string): string | null | undefined {
	const [path] = useState(() => picturePath(folder, getWorkspace().scope));
	const [picture, setPicture] = useState(() => known.get(path));
	useEffect(() => {
		let current = true;
		const read = (): void => setPicture(known.get(path));
		listeners.add(read);
		if (!known.has(path)) {
			void Promise.resolve(getClient()?.fsReadMany([path]))
				.then((files) => files?.[0], () => undefined)
				.then((file) => {
					// one taken meanwhile is newer
					if (current && !known.has(path)) learn(path, file?.ok && file.data?.byteLength ? asUri(file.data) : null);
				});
		}
		return () => {
			current = false;
			listeners.delete(read);
		};
	}, [path]);
	return picture;
}

// =============================================================================
// WHEN A PICTURE IS TAKEN
// =============================================================================

/** What {@link keepPictures} answers. */
export interface PictureKeeper {
	/** Takes a picture now, as the person leaves the app: its page is copied before this returns. */
	leave(): void;
	stop(): void;
}

/**
 * Keeps an app's picture up to date from a session's preview: after each build that loads, and on `leave`.
 * Only while the preview shows the app as its files are (WebDevSession.picturable), and never its error page.
 *
 * @param session - The session whose preview shows the app.
 * @param take - Copies the page at once and draws it later (tests pass their own).
 */
export function keepPictures(session: WebDevSession, take: (win: Window) => Promise<Uint8Array | null> = takePicture): PictureKeeper {
	const path = picturePath(session.folder, session.workspaceScope);
	let timer: ReturnType<typeof setTimeout> | undefined;
	let broken = false;
	let newest = 0;
	let stopped = false;
	watchSignOut();
	const signIn = signOuts;

	const shoot = (win: Window): void => {
		const id = ++newest;
		void take(win)
			.then((bytes) => (bytes && id === newest && signIn === signOuts ? savePicture(path, bytes) : undefined))
			.catch((err: unknown) => console.debug('[appPicture] no picture taken:', err));
	};
	const settled = async (): Promise<void> => {
		const win = session.picturable;
		if (!win || broken) return;
		// step: a canvas drawn by the graphics card can only be read in the frame that drew it
		await new Promise<void>((resolve) => {
			setTimeout(resolve, FRAME_WAIT_MS);
			win.requestAnimationFrame(() => {
				if (!stopped && !broken && session.picturable === win) shoot(win);
				resolve();
			});
		});
	};
	const offs = [
		session.subscribeWatch(({ state }) => {
			if (state !== 'building') return;
			clearTimeout(timer);
			broken = false;
		}),
		session.subscribePreview(() => {
			clearTimeout(timer);
			if (session.showsBuild) timer = setTimeout(() => void settled(), SETTLE_MS);
		}),
		// it replays its backlog: an error page from before is taken to be still up until the next build
		session.subscribeConsole((row) => {
			if (BROKEN.test(row.text)) broken = true;
		}),
	];
	return {
		leave: () => {
			clearTimeout(timer);
			const win = session.picturable;
			if (win && !broken) shoot(win);
		},
		stop: () => {
			stopped = true;
			clearTimeout(timer);
			for (const off of offs) off();
		},
	};
}

// =============================================================================
// TAKING ONE
// =============================================================================

/** The page as it was: a copy with no scripts, its styles, and the pixels of what a copy leaves out. */
interface PageCopy {
	readonly root: HTMLElement;
	readonly size: { readonly width: number; readonly height: number };
	readonly ground: string;
	readonly fontSize: string;
	/** Its style sheets in order: their text, or the address to read it from; urls in it are relative to `base`. */
	readonly sheets: ReadonlyArray<{ readonly text?: string; readonly href?: string; readonly base: string; readonly media: string }>;
	/** The files the page has loaded, which are the only ones read again. */
	readonly loaded: ReadonlySet<string>;
	readonly pixels: ReadonlyArray<{ readonly el: Element; readonly from: HTMLCanvasElement }>;
}

/**
 * The app in `win` as a small JPEG; null when it cannot be drawn faithfully or there is nothing to see yet.
 * The page is copied before the first await, so it may go away right after the call.
 */
async function takePicture(win: Window): Promise<Uint8Array | null> {
	const page = copyPage(win);
	if (!page) return null;
	const svg = await drawable(page);
	if (!svg) return null;
	const image = new Image();
	image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
	await image.decode();
	const canvas = document.createElement('canvas');
	canvas.width = PICTURE.width;
	canvas.height = PICTURE.height;
	const context = canvas.getContext('2d');
	if (!context) return null;
	context.fillStyle = page.ground;
	context.fillRect(0, 0, canvas.width, canvas.height);
	// step: fills the card from the top, where a page says what it is
	const { width, height } = page.size;
	const scale = Math.max(PICTURE.width / width, PICTURE.height / height);
	context.drawImage(image, (PICTURE.width - width * scale) / 2, 0, width * scale, height * scale);
	if (isPlain(canvas)) return null;
	const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', PICTURE.quality));
	return blob && new Uint8Array(await blob.arrayBuffer());
}

/** Copies the page; null when it has no size or a large part of it (a canvas) cannot be read. */
function copyPage(win: Window): PageCopy | null {
	const doc = win.document;
	const size = { width: win.innerWidth, height: win.innerHeight };
	if (!size.width || !size.height || !doc.body) return null;
	// step: into a document that runs nothing and loads nothing
	const root = document.implementation.createHTMLDocument('').importNode(doc.documentElement, true);
	const live = [...doc.querySelectorAll('canvas, img, video, input, textarea')];
	const copies = [...root.querySelectorAll('canvas, img, video, input, textarea')];
	const pixels: { el: Element; from: HTMLCanvasElement }[] = [];
	for (const [i, el] of live.entries()) {
		const copy = copies[i] as HTMLElement;
		if (el.matches('input, textarea')) {
			// step: what is typed shows, a password never does
			const { type, value, checked } = el as HTMLInputElement;
			if (type === 'password' || type === 'hidden') copy.removeAttribute('value');
			else if (el.tagName === 'TEXTAREA') copy.textContent = value;
			else if (type === 'checkbox' || type === 'radio') copy.toggleAttribute('checked', checked);
			else copy.setAttribute('value', value);
			continue;
		}
		for (const name of ['src', 'srcset', 'poster', 'alt', 'loading']) copy.removeAttribute(name);
		const box = el.getBoundingClientRect();
		if (!box.width || !box.height || box.bottom <= 0 || box.right <= 0 || box.top >= size.height || box.left >= size.width) continue;
		const from = pixelsOf(el as HTMLCanvasElement | HTMLImageElement | HTMLVideoElement);
		if (from) pixels.push({ el: copy, from });
		else if (el.tagName === 'CANVAS' && box.width * box.height > (size.width * size.height) / 3) return null;
		// step: a page with no scripts draws a canvas as an inline box, so its own box is written down
		const style = win.getComputedStyle(el);
		copy.style.display = style.display === 'inline' ? 'inline-block' : style.display;
		copy.style.width = style.width;
		copy.style.height = style.height;
	}
	const sheets: { text?: string; href?: string; base: string; media: string }[] = [];
	for (const sheet of [...doc.styleSheets, ...(doc.adoptedStyleSheets ?? [])]) {
		if (sheet.disabled) continue;
		// step: a sheet's own text where there is one: the browser's reading of its rules drops some that use variables
		const owner = sheet.ownerNode?.nodeName === 'STYLE' ? sheet.ownerNode.textContent?.trim() : '';
		const text = owner || (sheet.href ? undefined : [...sheet.cssRules].map((rule) => rule.cssText).join('\n'));
		sheets.push({ text, href: sheet.href ?? undefined, base: sheet.href ?? doc.baseURI, media: sheet.media.mediaText });
	}
	root.querySelectorAll('script, noscript, link, style, meta, base, iframe, source').forEach((el) => el.remove());
	const grounds = [doc.body, doc.documentElement].map((el) => win.getComputedStyle(el).backgroundColor);
	return {
		root,
		size,
		ground: grounds.find((color) => color && color !== 'transparent' && !/, 0\)$/.test(color)) ?? '#ffffff',
		fontSize: win.getComputedStyle(doc.documentElement).fontSize,
		sheets,
		loaded: new Set(win.performance.getEntriesByType('resource').map((entry) => entry.name)),
		pixels,
	};
}

/** What an element shows, on a canvas of our own; null when there is nothing or another site's rules keep it. */
function pixelsOf(el: HTMLCanvasElement | HTMLImageElement | HTMLVideoElement): HTMLCanvasElement | null {
	const width = 'naturalWidth' in el ? el.naturalWidth : 'videoWidth' in el ? el.videoWidth : el.width;
	const height = 'naturalHeight' in el ? el.naturalHeight : 'videoHeight' in el ? el.videoHeight : el.height;
	if (!width || !height) return null;
	const scale = Math.min(1, 1000 / Math.max(width, height));
	const canvas = document.createElement('canvas');
	canvas.width = Math.max(1, Math.round(width * scale));
	canvas.height = Math.max(1, Math.round(height * scale));
	try {
		canvas.getContext('2d')?.drawImage(el, 0, 0, canvas.width, canvas.height);
		return sample(canvas).some((value, i) => i % 4 === 3 && value > 0) ? canvas : null;
	} catch {
		return null;
	}
}

/** The page as one SVG file with everything it needs in it; null when one of its style sheets cannot be read. */
async function drawable({ root, size, fontSize, sheets, loaded, pixels }: PageCopy): Promise<string | null> {
	for (const { el, from } of pixels) {
		const uri = from.toDataURL();
		if (el.tagName === 'IMG') el.setAttribute('src', uri);
		else {
			(el as HTMLElement).style.backgroundImage = `url("${uri}")`;
			(el as HTMLElement).style.backgroundSize = '100% 100%';
		}
	}
	const files = new Map<string, Promise<string>>();
	const texts = await Promise.all(
		sheets.map(async ({ text, href, base, media }) => {
			const css = text ?? (href ? await readText(href) : null);
			if (css === null) return null;
			const own = await withFiles(css, base, loaded, files);
			return media ? `@media ${media} {${own}}` : own;
		})
	);
	if (texts.includes(null)) return null;

	const doc = root.ownerDocument;
	const make = (name: string): SVGElement => doc.createElementNS('http://www.w3.org/2000/svg', name) as SVGElement;
	const svg = make('svg');
	// step: `:root` in the page's styles means the SVG now, so it wears what the page's root element wore
	for (const { name, value } of [...root.attributes]) if (!name.startsWith('xmlns')) svg.setAttribute(name, value);
	svg.style.setProperty('width', `${size.width}px`, 'important');
	svg.style.setProperty('height', `${size.height}px`, 'important');
	svg.style.fontSize = fontSize;
	svg.setAttribute('width', String(size.width));
	svg.setAttribute('height', String(size.height));
	const style = doc.createElement('style');
	// step: every animation is shown at its end: an image starts them all over, where many fade in from nothing
	style.textContent = `${texts.join('\n')}\n*, *::before, *::after { animation-duration: 0s !important; animation-delay: 0s !important; animation-iteration-count: 1 !important; transition: none !important; }`;
	const room = make('foreignObject');
	room.setAttribute('width', '100%');
	room.setAttribute('height', '100%');
	root.style.height = `${size.height}px`;
	room.append(style, root);
	svg.append(room);
	return new XMLSerializer().serializeToString(svg);
}

async function readText(href: string): Promise<string | null> {
	try {
		const answer = await fetch(href);
		return answer.ok ? await answer.text() : null;
	} catch {
		return null;
	}
}

/** The style text with each file the page has loaded (its fonts, its pictures) put in place of the file's address. */
async function withFiles(css: string, base: string, loaded: ReadonlySet<string>, files: Map<string, Promise<string>>): Promise<string> {
	const link = /url\(\s*(['"]?)(?!['"]?(?:data:|#))([^'")]+)\1\s*\)/g;
	const found = new Map<string, string>();
	for (const [whole, , address] of css.matchAll(link)) {
		try {
			const url = new URL(address!, base).href;
			if (!loaded.has(url)) continue;
			if (!files.has(url) && files.size < MAX_FILES) files.set(url, readFile(url));
			found.set(whole, (await files.get(url)) ?? '');
		} catch {
			/* not an address: left as it is, and nothing is loaded for it */
		}
	}
	return css.replace(link, (whole) => (found.get(whole) ? `url("${found.get(whole)}")` : whole));
}

/** A file as a data URI; '' when it cannot be read or is too large. */
async function readFile(url: string): Promise<string> {
	try {
		const answer = await fetch(url);
		if (!answer.ok) return '';
		const blob = await answer.blob();
		if (blob.size > MAX_FILE_BYTES) return '';
		return `data:${blob.type || 'application/octet-stream'};base64,${bytesToBase64(new Uint8Array(await blob.arrayBuffer()))}`;
	} catch {
		return '';
	}
}

/** The pixels of a small copy of the canvas. */
function sample(canvas: HTMLCanvasElement): Uint8ClampedArray {
	const small = document.createElement('canvas');
	small.width = 96;
	small.height = 60;
	const context = small.getContext('2d')!;
	context.drawImage(canvas, 0, 0, small.width, small.height);
	return context.getImageData(0, 0, small.width, small.height).data;
}

/** Whether the picture is one colour all over: a page that has drawn nothing yet. */
function isPlain(canvas: HTMLCanvasElement): boolean {
	const data = sample(canvas);
	return data.every((value, i) => Math.abs(value - data[i % 4]!) < 10);
}
