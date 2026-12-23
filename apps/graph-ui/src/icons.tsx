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
// GRAPH-UI — APP ICONS
// =============================================================================

import type { ReactElement } from 'react';

/**
 * Three linked nodes (outline), for connections and empty states. Fills the
 * slot the caller sizes, like the Bx* set.
 *
 * @returns The SVG element.
 */
export function GraphIcon(): ReactElement {
	return (
		<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" style={{ width: '100%', height: '100%', display: 'block' }} aria-hidden="true">
			<path d="M7.5 8.5l3.2 6.5M13.3 15l3.2-6.5M8.8 6.5h6.4" />
			<circle cx="6" cy="6.5" r="2.5" />
			<circle cx="18" cy="6.5" r="2.5" />
			<circle cx="12" cy="17.5" r="2.5" />
		</svg>
	);
}
