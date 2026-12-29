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
// SAFE LINK — which targets a stored document's link may open
// =============================================================================

/** The link schemes a stored document may open, as the untrusted MarkdownRenderer allows. */
export const SAFE_LINK_SCHEME = /^(?:https?|mailto):/i;

/** Spaces and control characters, which a browser drops from a URL before it reads the scheme. */
// eslint-disable-next-line no-control-regex
const URL_IGNORED = /[\u0000-\u0020]+/g;

/**
 * Whether a link target from a stored document may be opened: http(s) or mailto
 * only, never a relative path (it would name a page of ours).
 *
 * @param target - The target as the document holds it.
 * @returns True when the link may be live.
 */
export function isSafeLink(target: unknown): target is string {
	return typeof target === 'string' && SAFE_LINK_SCHEME.test(target.replace(URL_IGNORED, ''));
}
