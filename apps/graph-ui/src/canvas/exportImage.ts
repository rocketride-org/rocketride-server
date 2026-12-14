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
// CANVAS — IMAGE EXPORT (an SVG written from the drawn graph, PNG from that SVG)
// =============================================================================
//
// The SVG is written from what the canvas holds (each drawn node's centre,
// radius, colour, initial and caption, and each relationship's slot), with
// the same geometry the edge layer draws from (graph/geometry.ts). It covers
// every drawn node, not just the part in view. Colours are CSS variables, so
// each goes through a resolver; one that still cannot be resolved is grey.
// The picture is self-contained: a background, the system font stack, and no
// foreignObject (Safari taints the canvas for it). PNG draws that SVG into a
// canvas at up to twice its size. Imports nothing from React Flow or the
// shell, so the menu loads it statically and node tests run it.
// =============================================================================

import { edgeShape } from '../graph/geometry';
import type { IEdgeShape, IEdgeSlot } from '../graph/geometry';

/** One drawn node. Colours may be CSS variables. */
export interface IExportNode {
	id: string;
	/** Centre, in canvas units. */
	x: number;
	y: number;
	radius: number;
	fill: string;
	initial: string;
	caption: string;
	selected: boolean;
}

/** One drawn relationship. */
export interface IExportEdge {
	id: string;
	source: string;
	target: string;
	slot: IEdgeSlot;
	type: string;
	highlighted: boolean;
}

/** The canvas tokens (CSS values). */
export interface IExportTheme {
	/** Background, caption halo and the initial's disc. */
	paper: string;
	/** Text and node outlines. */
	text: string;
	/** Selected ring and highlighted relationships. */
	accent: string;
	/** Ordinary relationship lines. */
	edge: string;
}

/** What the canvas hands out for an export. */
export interface ICanvasPicture {
	nodes: IExportNode[];
	edges: IExportEdge[];
	/** The canvas container, whose theme the colours resolve in. */
	element: HTMLElement;
}

/** Where the canvas puts its picture function. */
export type PictureSource = { current: (() => ICanvasPicture | null) | null };

/** The part of a drawn React Flow node an export reads. */
export interface IPictureNode {
	id: string;
	data: { fill: string; initial: string; caption: string; selected: boolean };
}

/**
 * What an export draws: every drawn node at its circle (not only the part in
 * view), and every drawn relationship.
 *
 * @param drawnNodes - The nodes React Flow holds.
 * @param circles - Each node's circle as drawn now, a drag included.
 * @param edges - The relationships the edge layer draws.
 * @returns The nodes and relationships, in drawn order.
 */
export function pictureOf(drawnNodes: readonly IPictureNode[], circles: ReadonlyMap<string, { x: number; y: number; r: number }>, edges: readonly IExportEdge[]): Pick<ICanvasPicture, 'nodes' | 'edges'> {
	const nodes: IExportNode[] = [];
	for (const n of drawnNodes) {
		const at = circles.get(n.id);
		if (at) nodes.push({ id: n.id, x: at.x, y: at.y, radius: at.r, fill: n.data.fill, initial: n.data.initial, caption: n.data.caption, selected: n.data.selected });
	}
	return { nodes, edges: edges.map(({ id, source, target, slot, type, highlighted }) => ({ id, source, target, slot, type, highlighted })) };
}

/** A built SVG and its size in pixels. */
export interface IBuiltSvg {
	svg: string;
	width: number;
	height: number;
}

const FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
const FALLBACK_COLOUR = '#808080';
/** A caption is cut here, about the 150 px the canvas shows. */
const CAPTION_CHARS = 24;
const CAPTION_CHAR_WIDTH = 6.4;
/** Room under a circle for its caption (5 px gap and one line). */
const CAPTION_BELOW = 22;
const LABEL_CHAR_WIDTH = 5.6;
const LABEL_HALF_HEIGHT = 7;
/** Safari's canvas limits, the smallest of the browsers. */
const MAX_CANVAS_SIDE = 16384;
const MAX_CANVAS_AREA = 16_777_216;
const REPLACEMENT = String.fromCharCode(0xfffd);

const fmt = (n: number): string => {
	const rounded = Math.round(n * 100) / 100;
	return String(Object.is(rounded, -0) ? 0 : rounded);
};

/**
 * Text for XML content or an attribute. A character XML 1.0 cannot hold (a
 * control character, U+FFFE/U+FFFF, half a surrogate pair) becomes U+FFFD, so
 * one odd property value cannot make the file unreadable.
 *
 * @param text - Any text.
 * @returns The text, escaped.
 */
function escapeXml(text: string): string {
	let out = '';
	for (let i = 0; i < text.length; i++) {
		const code = text.charCodeAt(i);
		if (code >= 0xd800 && code <= 0xdbff) {
			const next = text.charCodeAt(i + 1);
			if (next >= 0xdc00 && next <= 0xdfff) {
				out += text[i] + text[i + 1];
				i += 1;
			} else out += REPLACEMENT;
			continue;
		}
		if ((code < 0x20 && code !== 0x09 && code !== 0x0a && code !== 0x0d) || (code >= 0xdc00 && code <= 0xdfff) || code === 0xfffe || code === 0xffff) {
			out += REPLACEMENT;
			continue;
		}
		const c = text[i];
		out += c === '&' ? '&amp;' : c === '<' ? '&lt;' : c === '>' ? '&gt;' : c === '"' ? '&quot;' : c === "'" ? '&#39;' : c;
	}
	return out;
}

const cut = (caption: string): string => {
	const chars = [...caption];
	return chars.length > CAPTION_CHARS ? `${chars.slice(0, CAPTION_CHARS).join('')}…` : caption;
};

/** A growing rectangle. */
class Extent {
	minX = Infinity;
	minY = Infinity;
	maxX = -Infinity;
	maxY = -Infinity;

	add(x: number, y: number): void {
		this.minX = Math.min(this.minX, x);
		this.maxX = Math.max(this.maxX, x);
		this.minY = Math.min(this.minY, y);
		this.maxY = Math.max(this.maxY, y);
	}

	/** Every control point of a relationship's line and arrow (a curve stays in their hull), and its turned label box. */
	addEdge(shape: IEdgeShape, type: string): void {
		const numbers = `${shape.path} ${shape.arrow}`.match(/-?\d*\.?\d+(?:e[+-]?\d+)?/gi) ?? [];
		for (let i = 0; i + 1 < numbers.length; i += 2) this.add(Number(numbers[i]), Number(numbers[i + 1]));
		const half = (type.length * LABEL_CHAR_WIDTH) / 2 + 6;
		const angle = (shape.labelAngle * Math.PI) / 180;
		const rx = half * Math.abs(Math.cos(angle)) + LABEL_HALF_HEIGHT * Math.abs(Math.sin(angle));
		const ry = half * Math.abs(Math.sin(angle)) + LABEL_HALF_HEIGHT * Math.abs(Math.cos(angle));
		this.add(shape.label.x - rx, shape.label.y - ry);
		this.add(shape.label.x + rx, shape.label.y + ry);
	}
}

/**
 * Write the drawn graph as a standalone SVG.
 *
 * @param nodes - The drawn nodes.
 * @param edges - The drawn relationships; one with an end not drawn is left out.
 * @param theme - The canvas tokens.
 * @param resolve - Turns a CSS colour (a `var(--x)` included) into a plain one; '' when it cannot.
 * @param padding - Margin around the drawing.
 * @returns The SVG and its size, or null when nothing is drawn.
 */
export function buildSvg(nodes: readonly IExportNode[], edges: readonly IExportEdge[], theme: IExportTheme, resolve: (css: string) => string, padding = 24): IBuiltSvg | null {
	if (nodes.length === 0) return null;
	const paint = (css: string): string => {
		const value = resolve(css).trim();
		return value === '' || value.includes('var(') ? FALLBACK_COLOUR : value;
	};
	const byId = new Map(nodes.map((n) => [n.id, n]));
	const extent = new Extent();
	for (const n of nodes) {
		const half = Math.max(n.radius + 3, Math.min(150, cut(n.caption).length * CAPTION_CHAR_WIDTH) / 2);
		extent.add(n.x - half, n.y - n.radius - 3);
		extent.add(n.x + half, n.y + n.radius + CAPTION_BELOW);
	}
	const shapes: Array<[IExportEdge, IEdgeShape]> = [];
	for (const e of edges) {
		const a = byId.get(e.source);
		const b = byId.get(e.target);
		if (!a || !b) continue;
		const shape = edgeShape(a, b, e.slot, a.radius, b.radius);
		extent.addEdge(shape, e.type);
		shapes.push([e, shape]);
	}
	const x = Math.floor(extent.minX - padding);
	const y = Math.floor(extent.minY - padding);
	const width = Math.ceil(extent.maxX + padding) - x;
	const height = Math.ceil(extent.maxY + padding) - y;

	const text = paint(theme.text);
	const paper = paint(theme.paper);
	const accent = paint(theme.accent);
	const halo = `stroke="${paper}" stroke-width="3" stroke-linejoin="round" paint-order="stroke"`;
	const parts = [
		`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="${x} ${y} ${width} ${height}" font-family="${escapeXml(FONT)}">`,
		`<rect x="${x}" y="${y}" width="${width}" height="${height}" fill="${paper}"/>`,
	];
	for (const [e, shape] of shapes) {
		const stroke = e.highlighted ? accent : paint(theme.edge);
		const lx = fmt(shape.label.x);
		const ly = fmt(shape.label.y);
		parts.push(
			`<path d="${shape.path}" fill="none" stroke="${stroke}" stroke-width="${e.highlighted ? 2 : 1.4}"/>`,
			`<polygon points="${shape.arrow}" fill="${stroke}"/>`,
			`<text x="${lx}" y="${ly}" transform="rotate(${fmt(shape.labelAngle)} ${lx} ${ly})" text-anchor="middle" dominant-baseline="central" font-size="10" fill="${text}" ${halo}>${escapeXml(e.type)}</text>`
		);
	}
	for (const n of nodes) {
		const cx = fmt(n.x);
		const cy = fmt(n.y);
		parts.push(`<g data-id="${escapeXml(n.id)}">`);
		if (n.selected) parts.push(`<circle cx="${cx}" cy="${cy}" r="${fmt(n.radius + 1.5)}" fill="none" stroke="${accent}" stroke-width="3"/>`);
		parts.push(
			`<circle cx="${cx}" cy="${cy}" r="${fmt(n.radius - 0.5)}" fill="${paint(n.fill)}" stroke="${text}" stroke-width="1"/>`,
			`<circle cx="${cx}" cy="${cy}" r="${fmt(Math.round(n.radius) / 2)}" fill="${paper}"/>`,
			`<text x="${cx}" y="${cy}" text-anchor="middle" dominant-baseline="central" font-size="${Math.round(n.radius / 2)}" font-weight="700" fill="${text}">${escapeXml(n.initial)}</text>`,
			`<text x="${cx}" y="${fmt(n.y + n.radius + 5)}" text-anchor="middle" dominant-baseline="hanging" font-size="11.5" fill="${text}" ${halo}>${escapeXml(cut(n.caption))}</text>`,
			'</g>'
		);
	}
	parts.push('</svg>');
	return { svg: parts.join(''), width, height };
}

/**
 * The PNG scale: twice the SVG's size, or less to stay within a browser canvas.
 *
 * @param width - The SVG's width.
 * @param height - The SVG's height.
 * @returns The scale, or 0 when it would be under a quarter (too large to be of use).
 */
export function pngScale(width: number, height: number): number {
	if (!(width > 0) || !(height > 0)) return 0;
	const scale = Math.min(2, MAX_CANVAS_SIDE / width, MAX_CANVAS_SIDE / height, Math.sqrt(MAX_CANVAS_AREA / (width * height)));
	return scale < 0.25 ? 0 : scale;
}

/** Why there is no image. */
export type ExportFailure = 'too-large' | 'not-ready' | 'render-failed';

/** An image, or why there is none. */
export type ExportResult = { blob: Blob } | { blob: null; reason: ExportFailure };

/** Draws an SVG into a bitmap at a scale; null when the browser could not. */
export type Rasteriser = (svg: string, width: number, height: number, scale: number) => Promise<Blob | null>;

/**
 * The image for a format.
 *
 * @param format - SVG or PNG.
 * @param built - From {@link buildSvg}; null when nothing is drawn.
 * @param draw - The rasteriser for PNG ({@link rasterise} in the browser).
 * @returns The image, or why there is none.
 */
export async function exportImage(format: 'svg' | 'png', built: IBuiltSvg | null, draw: Rasteriser): Promise<ExportResult> {
	if (!built) return { blob: null, reason: 'not-ready' };
	if (format === 'svg') return { blob: new Blob([built.svg], { type: 'image/svg+xml' }) };
	const scale = pngScale(built.width, built.height);
	if (scale === 0) return { blob: null, reason: 'too-large' };
	const blob = await draw(built.svg, built.width, built.height, scale).catch(() => null);
	return blob ? { blob } : { blob: null, reason: 'render-failed' };
}

/**
 * A resolver from a CSS colour to the plain colour an element inside
 * `element` shows for it now (a hidden probe takes the colour, a 1 x 1 canvas
 * reads it back as `#rrggbb` or `rgba()`). Browser only.
 *
 * @param element - The canvas container (themes are scoped).
 * @returns The resolver; '' for a colour the browser does not accept.
 */
export function cssResolver(element: Element): (css: string) => string {
	const page = element.ownerDocument;
	const pixel = page.createElement('canvas');
	pixel.width = 1;
	pixel.height = 1;
	const context = pixel.getContext('2d', { willReadFrequently: true });
	const cache = new Map<string, string>();
	const hex = (n: number): string => n.toString(16).padStart(2, '0');
	return (css) => {
		const known = cache.get(css);
		if (known !== undefined) return known;
		const probe = page.createElement('span');
		probe.style.display = 'none';
		probe.style.color = css;
		let out = '';
		if (probe.style.color !== '') {
			element.appendChild(probe);
			out = getComputedStyle(probe).color;
			probe.remove();
			// A colour the 2D context refuses leaves the sentinel: then the computed text is kept.
			const sentinel = '#010203';
			let taken = false;
			if (context) {
				context.fillStyle = sentinel;
				context.fillStyle = out;
				taken = context.fillStyle !== sentinel || out === 'rgb(1, 2, 3)';
			}
			if (context && taken) {
				context.clearRect(0, 0, 1, 1);
				context.fillRect(0, 0, 1, 1);
				const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
				out = a === 255 ? `#${hex(r)}${hex(g)}${hex(b)}` : `rgba(${r},${g},${b},${fmt(a / 255)})`;
			}
		}
		cache.set(css, out);
		return out;
	};
}

/**
 * Draw an SVG into a canvas and read it back as a PNG. Browser only.
 *
 * @param svg - The SVG text.
 * @param width - Its width.
 * @param height - Its height.
 * @param scale - Canvas pixels per SVG pixel.
 * @returns The PNG, or null when the browser could not make it.
 */
export function rasterise(svg: string, width: number, height: number, scale: number): Promise<Blob | null> {
	return new Promise((resolve) => {
		const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml;charset=utf-8' }));
		const finish = (blob: Blob | null): void => {
			URL.revokeObjectURL(url);
			resolve(blob);
		};
		const image = new Image();
		image.onload = () => {
			try {
				const canvas = document.createElement('canvas');
				canvas.width = Math.max(1, Math.round(width * scale));
				canvas.height = Math.max(1, Math.round(height * scale));
				const context = canvas.getContext('2d');
				if (!context) return finish(null);
				context.scale(scale, scale);
				context.drawImage(image, 0, 0, width, height);
				canvas.toBlob(finish, 'image/png');
			} catch {
				// A tainted canvas refuses toBlob.
				finish(null);
			}
		};
		image.onerror = () => finish(null);
		image.src = url;
	});
}

/**
 * Download a blob through a transient anchor, releasing its URL at once (as
 * the shell grid's export does). Browser only.
 *
 * @param blob - The file.
 * @param fileName - Its name.
 */
export function downloadBlob(blob: Blob, fileName: string): void {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement('a');
	anchor.href = url;
	anchor.download = fileName;
	document.body.appendChild(anchor);
	anchor.click();
	document.body.removeChild(anchor);
	URL.revokeObjectURL(url);
}
