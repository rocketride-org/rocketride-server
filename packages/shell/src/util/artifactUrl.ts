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

// =============================================================================
// ARTIFACT URLS — what our own artifact store serves, and a README's images
// =============================================================================
//
// The renderer admits same-origin artifact paths beside http(s) links and
// data:image sources, and a published document (a store listing's README)
// loads its images ONLY from there or inline. One pure module, so the
// MarkdownRenderer and the catalog's palette-drawn README (AppDetailPanel,
// through the barrel's readmeImageAllowed) apply the same rule.
// =============================================================================

/**
 * The same-origin paths the renderer admits beyond http(s) and data:image —
 * the server's versioned artifact routes, where a store README's icon and
 * images live (`/apps/<id>/v<N>/...`, `/pipelines/<id>/v<N>/...`). The
 * entitlement cookie the shell primes rides those fetches.
 */
const ARTIFACT_PATH_PREFIXES = ['/apps/', '/pipelines/'];

/**
 * The origin a URL's path is parsed onto: fixed and never fetched, so "stays
 * on it" means "names no host of its own".
 */
const ARTIFACT_STAND_IN_ORIGIN = 'http://artifact.invalid';

/** The page origin, when there is one (tests and SSR have none). */
export function pageOrigin(): string | undefined {
	const origin = typeof window !== 'undefined' ? window.location?.origin : undefined;
	return origin && origin !== 'null' ? origin : undefined;
}

/**
 * Tells whether a URL is an artifact path on THIS origin: path-only under
 * one of the artifact prefixes, or absolute on the page origin under one.
 *
 * The URL is judged as the browser will fetch it, by parsing it, never by its
 * raw text: its ORIGIN must be the page's (a path-only URL resolves onto the
 * page), and its path, dot segments resolved, must sit under an artifact
 * prefix. So `/apps/../x` (the path `/x`) and `/<tab>/tracker.example/apps/x`
 * (the parser drops the tab and reads a host) are refused: a raw prefix test
 * admitted both.
 *
 * @param url - The (already resolved) URL.
 * @returns True when the artifact rule admits it.
 */
export function isArtifactUrl(url: string): boolean {
	// Step 1: an absolute URL on the page's own origin is judged by what follows it. Compared as
	// text, so a page whose origin the parser calls opaque (a VS Code webview's own scheme) works
	const page = pageOrigin();
	const rest = page && url.startsWith(`${page}/`) ? url.slice(page.length) : url;
	// Step 2: the rest is relative only. One that parses as a URL on its own names its own
	// scheme and host (the stand-in's too, written out in any case) and is refused
	try {
		new URL(rest);
		return false;
	} catch {
		// relative: judged below
	}
	// Step 3: parse the rest as the browser does, onto a fixed stand-in origin: anything that
	// names another host (however its slashes, tabs or backslashes are written), or another
	// scheme, leaves that origin and is refused
	let parsed: URL;
	try {
		parsed = new URL(rest, `${ARTIFACT_STAND_IN_ORIGIN}/`);
	} catch {
		return false;
	}
	if (parsed.origin !== ARTIFACT_STAND_IN_ORIGIN) return false;
	// Step 4: the path as fetched, dot segments resolved, then the prefix
	return ARTIFACT_PATH_PREFIXES.some((prefix) => parsed.pathname.startsWith(prefix));
}

/**
 * Whether a published document's image may load: only from our own artifact
 * store (a same-origin `/apps/…` or `/pipelines/…` path, the document's own
 * relative images once resolved against its base) or inlined as a
 * `data:image`. A remote image would tell its host who opened the document,
 * so it shows as its alt text instead.
 *
 * @param src - The image's source, as resolved.
 * @returns True when the image may load.
 */
export function readmeImageAllowed(src: string | undefined): boolean {
	if (!src) return false;
	return src.startsWith('data:image/') || isArtifactUrl(src);
}
