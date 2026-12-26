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
// TOOLS — the header of the builtin introduction pages: the page's own art, a title, and one line
// =============================================================================
//
// Host-safe: plain strings, importable by the VS Code extension host. The art is inline SVG: the pages
// render in a sandboxed srcdoc iframe and a webview, with no fetches.
// =============================================================================

import type { IntroMode } from './introCatalog';
import { INTRO_SCENES } from './introArt';

/** The header every introduction page opens with. */
export function introHeader(page: IntroMode, title: string, lede: string): string {
	return `<header class="hero">
  <div class="art">${INTRO_SCENES[page]}</div>
  <div class="inner">
    <h1>${title}</h1>
    <p class="lede">${lede}</p>
  </div>
</header>`;
}
