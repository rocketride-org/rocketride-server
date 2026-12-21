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
// DESKTOP HOST: what rocket-ui hands the shared Desktop
// =============================================================================
//
// The Desktop is the shell's one shared component; a host only supplies where
// its plan box hangs and where "Search the Catalog" goes. rocket-ui has no
// account button in a header, so the plan box hangs from the Desktop's own
// pane: its right edge, inside the pane's side padding, at the pane's top.
// =============================================================================

/** The parts of a DOMRect the anchor reads. */
export interface IRailRect {
	/** The pane's right edge, from the window's left. */
	right: number;
	/** The pane's top, from the window's top. */
	top: number;
	/** The pane's width: 0 while it is hidden (a background tab). */
	width: number;
}

/** Where the plan box hangs: from the window's right edge, and from its top, in px. */
export interface IRailAnchor {
	right: number;
	top: number;
}

/**
 * The plan box's anchor for a Desktop shown in a pane.
 *
 * @param rect - The Desktop pane's bounding box.
 * @param clientWidth - The window's width without its scrollbar.
 * @param pad - The pane's side padding, so the box lines up with the tiles.
 * @returns The anchor, or undefined while the pane has no width (the box then sits in the Desktop's own column).
 */
export function railAnchorOf(rect: IRailRect, clientWidth: number, pad: number): IRailAnchor | undefined {
	if (!(rect.width > 0)) return undefined;
	return { right: clientWidth - rect.right + pad, top: rect.top };
}

/** The Catalog's home: an engine served from elsewhere (a local or self-hosted one) has no Catalog of its own. */
export const CATALOG_ORIGIN = 'https://cloud.rocketride.ai';

/**
 * The origin whose /catalog is the Catalog: the engine's own when it is
 * served from rocketride.ai (the cloud or one of its stages), else
 * {@link CATALOG_ORIGIN}.
 *
 * @param origin - The engine's origin, for example window.location.origin.
 * @returns The origin to open the Catalog on.
 */
export function catalogOrigin(origin: string): string {
	try {
		const url = new URL(origin);
		const host = url.hostname;
		if (url.protocol === 'https:' && (host === 'rocketride.ai' || host.endsWith('.rocketride.ai'))) return url.origin;
	} catch {
		// an opaque origin (an embedded webview): the cloud
	}
	return CATALOG_ORIGIN;
}

/**
 * The Catalog's address with a search already typed.
 *
 * @param text - What the user typed in Find; trimmed.
 * @param origin - The engine's origin, for example window.location.origin.
 * @returns The Catalog page, searching for the text.
 */
export function catalogSearchUrl(text: string, origin: string): string {
	const url = new URL('/catalog', catalogOrigin(origin));
	const q = text.trim();
	if (q) url.searchParams.set('q', q);
	return url.toString();
}
