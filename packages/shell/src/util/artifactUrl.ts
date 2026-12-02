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

/** The page origin, when there is one (tests and SSR have none). */
export function pageOrigin(): string | undefined {
	const origin = typeof window !== 'undefined' ? window.location?.origin : undefined;
	return origin && origin !== 'null' ? origin : undefined;
}

/**
 * Tells whether a URL is an artifact path on THIS origin: path-only under
 * one of the artifact prefixes, or absolute on the page origin under one.
 *
 * The path is judged as the browser will fetch it: dot segments resolved (also
 * written `%2e`, or with a backslash for the slash), so `/apps/../x` is `/x`
 * and is not admitted. A raw prefix test admitted it.
 *
 * @param url - The (already resolved) URL.
 * @returns True when the artifact rule admits it.
 */
export function isArtifactUrl(url: string): boolean {
	// Step 1: the path, from a path-only URL or an absolute one on the page origin
	let path: string;
	if (url.startsWith('/') && !url.startsWith('//') && !url.startsWith('/\\')) {
		path = url;
	} else {
		const origin = pageOrigin();
		if (!origin || !url.startsWith(`${origin}/`)) return false;
		path = url.slice(origin.length);
	}
	// Step 2: the path as fetched, then the prefix
	let fetched: string;
	try {
		fetched = new URL(path, 'http://artifact.invalid').pathname;
	} catch {
		return false;
	}
	return ARTIFACT_PATH_PREFIXES.some((prefix) => fetched.startsWith(prefix));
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
