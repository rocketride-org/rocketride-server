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

/**
 * Service logos for credential types. A type's logo is the shell's own
 * one-colour mark for it (serviceMarks/), else the icon of a service whose
 * `credentials.type` is that type, from the services summary the shell
 * already caches (its deduplicated `icons` table of SVG text), else none.
 *
 * Logos are drawn in one colour, the theme's ink, on purpose: Settings draws
 * every mark in one colour, like the letter tile, so an icon marked
 * preserve-colors is drawn in ink too. Only one-colour icons become logos; a
 * multi-colour, gradient or picture icon has no logo (its shape depends on its
 * brand colours), and the tile keeps its letters.
 *
 * The SVG text is never handed to the page as markup. It is read by a small
 * strict parser into a tree of allow-listed shape elements and presentation
 * attributes (comments, processing instructions, CDATA and text are dropped),
 * and that tree becomes React elements.
 */

import { ReactElement, createElement, useSyncExternalStore } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { SERVICE_MARKS } from './serviceMarks';

// =============================================================================
// THE TYPE -> LOGO LOOKUP
// =============================================================================

/** Types whose node icon is not the service's own brand mark: they show letters. */
const NO_LOGO = new Set([
	'laserdata', // a placeholder file drawing
	'openai_compatible', // OpenAI's mark, shown for any compatible endpoint
	'aparavi', // a generic database drawing
	'rime', // a microphone
	'bland', // its icon file is broken: the viewBox is far narrower than the drawing
]);

/**
 * Each credential type's logo: the shell's own mark for the type when it has
 * one, else the icon most of its services carry (the first in service-name
 * order on a tie), when `toLogo` accepts it. A type whose own icon is
 * unusable gets none rather than another service's icon, which may be a
 * different brand (a hosted variant, a related tool).
 *
 * @param services - The services summary, by service name.
 * @param icons - The icon table: icon id -> SVG text.
 * @param toLogo - Turns SVG text into a logo, or null when unusable.
 * @param marks - The shell's own marks: type id -> SVG text.
 * @returns Type id -> logo.
 */
export function logosByType<T>(services: Record<string, unknown>, icons: Record<string, string>, toLogo: (svg: string, iconId: string) => T | null, marks: Record<string, string> = SERVICE_MARKS): Record<string, T> {
	// step: the shell's own marks first, through the same builder as node icons
	const logos: Record<string, T> = {};
	for (const [type, svg] of Object.entries(marks)) {
		const logo = toLogo(svg, `mark-${type}`);
		if (logo) logos[type] = logo;
	}
	// step: count each other type's icons, in service-name order (a Map keeps first-seen order for ties)
	const counts = new Map<string, Map<string, number>>();
	for (const name of Object.keys(services).sort()) {
		const service = services[name] as { icon?: string; credentials?: { type?: string } } | null;
		const type = service?.credentials?.type;
		const iconId = service?.icon;
		if (!type || Object.prototype.hasOwnProperty.call(marks, type) || NO_LOGO.has(type) || !iconId || typeof icons[iconId] !== 'string') continue;
		const byIcon = counts.get(type) ?? new Map<string, number>();
		byIcon.set(iconId, (byIcon.get(iconId) ?? 0) + 1);
		counts.set(type, byIcon);
	}
	// step: each type's most used icon, made into a logo once however many types share it
	const made = new Map<string, T | null>();
	for (const [type, byIcon] of counts) {
		let best = '';
		for (const [iconId, count] of byIcon) if (!best || count > byIcon.get(best)!) best = iconId;
		if (!made.has(best)) made.set(best, toLogo(icons[best], best));
		const logo = made.get(best);
		if (logo) logos[type] = logo;
	}
	return logos;
}

// =============================================================================
// SVG TEXT -> TREE (a strict parser for the little XML an icon uses)
// =============================================================================

const SVG_NS = 'http://www.w3.org/2000/svg';
/** Larger icons are pictures or editor exports, never a simple mark. */
const MAX_SVG_LENGTH = 64 * 1024;

/** An element as written: its tag, namespace, local name, attributes, namespaces in scope and child elements. */
interface IRawElement {
	tag: string;
	ns: string | null;
	name: string;
	attrs: Map<string, string>;
	prefixes: Map<string, string>;
	children: IRawElement[];
}

const START_TAG = /<([A-Za-z_][\w.:-]*)/y;
const ATTRIBUTE = /\s+([A-Za-z_][\w.:-]*)\s*=\s*(?:"([^"<]*)"|'([^'<]*)')/y;
const TAG_END = /\s*(\/?)>/y;
const END_TAG = /<\/([A-Za-z_][\w.:-]*)\s*>/y;
const BAD_ENTITY = /&(?!(?:#x[0-9a-fA-F]+|#[0-9]+|amp|lt|gt|quot|apos);)/;
const ENTITY = /&(?:#x([0-9a-fA-F]+)|#([0-9]+)|(amp|lt|gt|quot|apos));/g;
const NAMED: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
/** Comments, CDATA and processing instructions: opener and closer. */
const SKIPPED: [string, string][] = [
	['<!--', '-->'],
	['<![CDATA[', ']]>'],
	['<?', '?>'],
];

/**
 * An attribute value as XML reads it: whitespace normalised, references decoded.
 *
 * @param raw - The value between its quotes.
 * @returns The value, or null for an unknown or out-of-range reference.
 */
function attributeValue(raw: string): string | null {
	if (BAD_ENTITY.test(raw)) return null;
	let ok = true;
	const value = raw.replace(/[\t\n\r]/g, ' ').replace(ENTITY, (_, hex: string, dec: string, named: string) => {
		if (named) return NAMED[named];
		const code = parseInt(hex ?? dec, hex ? 16 : 10);
		if (!(code > 0 && code <= 0x10ffff)) ok = false;
		return ok ? String.fromCodePoint(code) : '';
	});
	return ok ? value : null;
}

/**
 * Reads SVG text into its elements. Comments, processing instructions, CDATA
 * and text are skipped; a doctype with its own declarations, a stray `<`, a
 * mismatched tag or a second root makes it unreadable.
 *
 * @param text - The SVG text.
 * @returns The root element, or null when it is not well-formed.
 */
function parseSvg(text: string): IRawElement | null {
	let root: IRawElement | null = null;
	const open: IRawElement[] = [];
	let at = 0;
	while ((at = text.indexOf('<', at)) >= 0) {
		// step: the parts that carry no drawing are skipped whole
		const skip = SKIPPED.find(([opener]) => text.startsWith(opener, at));
		if (skip) {
			const end = text.indexOf(skip[1], at + skip[0].length);
			if (end < 0) return null;
			at = end + skip[1].length;
			continue;
		}
		if (text.startsWith('<!', at)) {
			// A doctype, only before the root and without declarations of its own (no entities)
			const end = text.indexOf('>', at);
			if (end < 0 || root || text.slice(at, end).includes('[')) return null;
			at = end + 1;
			continue;
		}
		// step: an end tag closes the open element of the same name
		END_TAG.lastIndex = at;
		const close = END_TAG.exec(text);
		if (close) {
			const element = open.pop();
			if (!element || close[1] !== element.tag) return null;
			at = END_TAG.lastIndex;
			continue;
		}
		// step: a start tag and its attributes
		START_TAG.lastIndex = at;
		const start = START_TAG.exec(text);
		if (!start) return null;
		const attrs = new Map<string, string>();
		let next = START_TAG.lastIndex;
		for (;;) {
			ATTRIBUTE.lastIndex = next;
			const attr = ATTRIBUTE.exec(text);
			if (!attr) break;
			const value = attributeValue(attr[2] ?? attr[3]);
			if (value === null) return null;
			attrs.set(attr[1], value);
			next = ATTRIBUTE.lastIndex;
		}
		TAG_END.lastIndex = next;
		const end = TAG_END.exec(text);
		if (!end) return null;
		at = TAG_END.lastIndex;

		// step: its namespace, from the declarations in scope
		const parent = open[open.length - 1];
		if (!parent && root) return null;
		const prefixes = new Map(parent?.prefixes);
		for (const [name, value] of attrs) {
			if (name === 'xmlns') prefixes.set('', value);
			else if (name.startsWith('xmlns:')) prefixes.set(name.slice(6), value);
		}
		const colon = start[1].indexOf(':');
		const element: IRawElement = {
			tag: start[1],
			ns: prefixes.get(colon < 0 ? '' : start[1].slice(0, colon)) ?? null,
			name: start[1].slice(colon + 1),
			attrs,
			prefixes,
			children: [],
		};
		if (parent) parent.children.push(element);
		else root = element;
		if (!end[1]) open.push(element);
	}
	return root && open.length === 0 ? root : null;
}

// =============================================================================
// TREE -> CLEAN TREE (allow-listed elements and presentation attributes)
// =============================================================================

/** A clean element: an allow-listed name and attributes already under their React names. */
interface ILogoElement {
	name: string;
	props: Record<string, string>;
	children: ILogoElement[];
}

/** The elements a logo may hold; anything else (pictures, gradients, styles, text, links, scripts) means no logo. */
const ALLOWED = new Set(['svg', 'g', 'path', 'circle', 'rect', 'ellipse', 'polygon', 'polyline', 'line', 'defs', 'clipPath']);
/** Elements that carry no drawing: dropped with everything inside them. */
const DROPPED = new Set(['metadata', 'title', 'desc']);
/** The elements that paint with their fill (black when none is set anywhere above them); a line has no area to fill. */
const SHAPES = new Set(['path', 'circle', 'rect', 'ellipse', 'polygon', 'polyline']);
const NO_PAINT = new Set(['none', 'transparent', 'currentcolor', 'inherit']);

/** Presentation properties kept from attributes and from `style`, by their React names. */
const PRESENTATION: Record<string, string> = {
	fill: 'fill',
	stroke: 'stroke',
	'fill-rule': 'fillRule',
	'clip-rule': 'clipRule',
	'clip-path': 'clipPath',
	'fill-opacity': 'fillOpacity',
	'stroke-opacity': 'strokeOpacity',
	'stroke-width': 'strokeWidth',
	'stroke-linecap': 'strokeLinecap',
	'stroke-linejoin': 'strokeLinejoin',
	'stroke-miterlimit': 'strokeMiterlimit',
	'stroke-dasharray': 'strokeDasharray',
	'stroke-dashoffset': 'strokeDashoffset',
	opacity: 'opacity',
	display: 'display',
};
/** Geometry attributes kept as written (only from attributes, never from `style`). */
const GEOMETRY = new Set(['id', 'd', 'x', 'y', 'width', 'height', 'cx', 'cy', 'r', 'rx', 'ry', 'x1', 'y1', 'x2', 'y2', 'points', 'transform', 'viewBox', 'preserveAspectRatio', 'clipPathUnits']);

const LOCAL_URL = /url\(\s*(['"]?)#([\w.-]+)\1\s*\)/gi;

/**
 * An attribute value safe to keep: no escapes or control characters, and
 * any `url(...)` a local `#id`, renamed under the icon's prefix.
 *
 * @param value - The value.
 * @param prefix - The icon's id prefix.
 * @returns The value to keep, or null to drop it.
 */
function safeValue(value: string, prefix: string): string | null {
	// eslint-disable-next-line no-control-regex
	if (/[\u0000-\u001f\\<>]/.test(value)) return null;
	const local = value.replace(LOCAL_URL, (_, _quote: string, id: string) => `url(#${prefix}${id})`);
	return /url\s*\(/i.test(local.replace(/url\(#[\w.-]+\)/g, '')) ? null : local;
}

/**
 * An element's clean copy.
 *
 * @param raw - The parsed element.
 * @param prefix - The icon's id prefix.
 * @returns The clean element, 'drop' for an element that carries no drawing, or null when it means no logo.
 */
function cleanElement(raw: IRawElement, prefix: string): ILogoElement | 'drop' | null {
	// step: editor leftovers in other namespaces, metadata, titles and descriptions go
	if (raw.ns !== SVG_NS || DROPPED.has(raw.name)) return 'drop';
	if (!ALLOWED.has(raw.name)) return null;

	// step: geometry and presentation attributes only; a style's presentation properties win over attributes
	const props: Record<string, string> = {};
	const keep = (name: string, value: string): void => {
		const safe = safeValue(value.trim(), prefix);
		if (safe === null) return;
		if (name === 'id') {
			if (/^[\w.-]+$/.test(safe)) props.id = prefix + safe;
		} else props[PRESENTATION[name] ?? name] = safe;
	};
	for (const [name, value] of raw.attrs) if (GEOMETRY.has(name) || name in PRESENTATION) keep(name, value);
	for (const declaration of (raw.attrs.get('style') ?? '').split(';')) {
		const colon = declaration.indexOf(':');
		const name = declaration.slice(0, colon).trim().toLowerCase();
		if (colon > 0 && name in PRESENTATION) keep(name, declaration.slice(colon + 1));
	}

	const children: ILogoElement[] = [];
	for (const child of raw.children) {
		const clean = cleanElement(child, prefix);
		if (clean === null) return null;
		if (clean !== 'drop') children.push(clean);
	}
	return { name: raw.name, props, children };
}

// =============================================================================
// SVG -> ONE-COLOUR LOGO
// =============================================================================

/**
 * The colours a clean tree paints with (`default` for a shape with no fill
 * anywhere above it, which paints black). Clip paths and definitions are not
 * painted, so they do not count.
 *
 * @param element - The element.
 * @param colours - Collects the colours.
 * @param filled - Whether a fill is set above it.
 */
function paintedColours(element: ILogoElement, colours: Set<string>, filled = false): void {
	if (element.name === 'defs' || element.name === 'clipPath') return;
	for (const paint of ['fill', 'stroke']) {
		const value = element.props[paint]?.toLowerCase();
		if (value && !NO_PAINT.has(value)) colours.add(value);
	}
	const hasFill = filled || 'fill' in element.props;
	if (SHAPES.has(element.name) && !hasFill) colours.add('default');
	for (const child of element.children) paintedColours(child, colours, hasFill);
}

/**
 * The tree as React elements, its one colour replaced by the theme's ink.
 *
 * @param element - The element.
 * @param colours - The colour to replace (a set of one).
 * @returns The React element.
 */
function toReact(element: ILogoElement, colours: Set<string>): ReactElement {
	const props = { ...element.props };
	for (const paint of ['fill', 'stroke']) if (props[paint] && colours.has(props[paint].toLowerCase())) props[paint] = 'currentColor';
	return createElement(element.name, props, ...element.children.map((child) => toReact(child, colours)));
}

/**
 * Reads an icon and makes it one theme colour.
 *
 * @param text - The icon's SVG text.
 * @param iconId - The icon's id in the icon table, to keep its ids apart from other logos'.
 * @returns The logo as a React element sized to fill its tile, or null when the icon is not one colour or not usable.
 */
export function oneColourLogo(text: string, iconId: string): ReactElement | null {
	if (text.length > MAX_SVG_LENGTH) return null;
	const raw = parseSvg(text);
	if (!raw || raw.ns !== SVG_NS || raw.name !== 'svg') return null;
	const root = cleanElement(raw, `rr-logo-${iconId.replace(/[^\w-]/g, '_')}-`);
	if (!root || root === 'drop') return null;

	// step: one colour at most, and not a paint server
	const colours = new Set<string>();
	paintedColours(root, colours);
	if (colours.size > 1 || Array.from(colours).some((c) => c.startsWith('url('))) return null;
	if (colours.delete('default')) root.props.fill = 'currentColor';

	// step: fill the tile, keeping the drawing's proportions (a size in user units gives the drawing's box)
	const units = (size?: string): number => (size && /^[\d.]+(px)?$/.test(size) ? parseFloat(size) : 0);
	const width = units(root.props.width);
	const height = units(root.props.height);
	if (!root.props.viewBox && width > 0 && height > 0) root.props.viewBox = `0 0 ${width} ${height}`;
	root.props.width = '100%';
	root.props.height = '100%';
	return toReact(root, colours);
}

// =============================================================================
// THE HOOK
// =============================================================================

const NO_LOGOS: Record<string, ReactElement> = {};
let memo: { services: unknown; icons: unknown; logos: Record<string, ReactElement> } = { services: null, icons: null, logos: NO_LOGOS };
let marksOnly: Record<string, ReactElement> | null = null;

/** The logos for the services the shell has now (only the shell's own marks before they load). */
function currentLogos(): Record<string, ReactElement> {
	const { services, icons } = ConnectionManager.getInstance().getCachedServices();
	if (!icons || Object.keys(services).length === 0) return (marksOnly ??= logosByType({}, {}, oneColourLogo));
	if (services !== memo.services || icons !== memo.icons) memo = { services, icons, logos: logosByType(services, icons, oneColourLogo) };
	return memo.logos;
}

const onServices = (onChange: () => void): (() => void) => ConnectionManager.getInstance().on('shell:servicesUpdated', () => onChange());

/**
 * A credential type's logo, following the services as they load.
 *
 * @param type - The type id (`anthropic`).
 * @returns Its logo, or undefined when it has none.
 */
export function useTypeLogo(type: string | undefined): ReactElement | undefined {
	const logos = useSyncExternalStore(onServices, currentLogos, () => NO_LOGOS);
	return type ? logos[type] : undefined;
}
