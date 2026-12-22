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
 * A logo is the icon as a CSS mask filled with the theme's ink, as the
 * sidebar draws tool icons: an SVG used as an image runs no script and loads
 * nothing, so the text needs no cleaning. The mask keeps only the drawing's
 * shape, so only one-colour icons become logos; a multi-colour, gradient or
 * picture icon has none (its shape depends on its brand colours), and the
 * tile keeps its letters.
 */

import { useSyncExternalStore } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { parseSvg } from '../../components/ThemedSvgImage';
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
	's3', // a generic object store drawing, for any S3-compatible store
	'microsoft_users', // one Microsoft app's icon (OneDrive, Outlook), not the account's
	'google', // one Google app's icon (Calendar, Gmail, Drive), not the account's
	'google_cloud', // one Google Cloud product's icon (Calendar, Firestore, Storage), not the project's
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
export function logosByType(services: Record<string, unknown>, icons: Record<string, string>, toLogo: (svg: string) => string | null, marks: Record<string, string> = SERVICE_MARKS): Record<string, string> {
	// step: the shell's own marks first, through the same check as node icons
	const logos: Record<string, string> = {};
	for (const [type, svg] of Object.entries(marks)) {
		const logo = toLogo(svg);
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
	const made = new Map<string, string | null>();
	for (const [type, byIcon] of counts) {
		let best = '';
		for (const [iconId, count] of byIcon) if (!best || count > byIcon.get(best)!) best = iconId;
		if (!made.has(best)) made.set(best, toLogo(icons[best]));
		const logo = made.get(best);
		if (logo) logos[type] = logo;
	}
	return logos;
}

// =============================================================================
// SVG -> ONE-COLOUR MASK
// =============================================================================

const SVG_NS = 'http://www.w3.org/2000/svg';
/** Larger icons are pictures or editor exports, never a simple mark. */
const MAX_SVG_LENGTH = 64 * 1024;
/** The elements a logo may hold; anything else (pictures, gradients, styles, text, links) means no logo. */
const ALLOWED = new Set(['svg', 'g', 'path', 'circle', 'rect', 'ellipse', 'polygon', 'polyline', 'line', 'defs', 'clipPath']);
/** Elements that carry no drawing: skipped with everything inside them. */
const SKIPPED = new Set(['metadata', 'title', 'desc']);
/** The elements that paint with their fill (black when none is set anywhere above them); a line has no area to fill. */
const SHAPES = new Set(['path', 'circle', 'rect', 'ellipse', 'polygon', 'polyline']);
const NO_PAINT = new Set(['none', 'transparent', 'currentcolor', 'inherit']);

/**
 * An element's own fill and stroke; a `style` declaration wins over the attribute.
 *
 * @param element - The element.
 * @returns Paint name -> value, for the paints it sets.
 */
function paintsOf(element: Element): Record<string, string> {
	const paints: Record<string, string> = {};
	for (const name of ['fill', 'stroke']) {
		const value = element.getAttribute(name);
		if (value !== null) paints[name] = value.trim();
	}
	for (const declaration of (element.getAttribute('style') ?? '').split(';')) {
		const colon = declaration.indexOf(':');
		const name = declaration.slice(0, colon).trim().toLowerCase();
		if (colon > 0 && (name === 'fill' || name === 'stroke')) paints[name] = declaration.slice(colon + 1).trim();
	}
	return paints;
}

/**
 * Collects the colours an element and its children paint with (`default`
 * for a shape with no fill anywhere above it, which paints black). Clip paths
 * and definitions are not painted, so their colours do not count. Editor
 * leftovers in other namespaces, metadata, titles and descriptions are skipped.
 *
 * @param element - The element.
 * @param colours - Collects the colours.
 * @param filled - Whether a fill is set above it.
 * @param painted - Whether it is drawn (not inside a clip path or definitions).
 * @returns False when it holds an element a logo may not.
 */
function readColours(element: Element, colours: Set<string>, filled: boolean, painted: boolean): boolean {
	const name = element.localName;
	if (element.namespaceURI !== SVG_NS || SKIPPED.has(name)) return true;
	if (!ALLOWED.has(name)) return false;
	const paints = paintsOf(element);
	const drawn = painted && name !== 'defs' && name !== 'clipPath';
	if (drawn) {
		for (const value of Object.values(paints)) if (value && !NO_PAINT.has(value.toLowerCase())) colours.add(value.toLowerCase());
		if (SHAPES.has(name) && !filled && !('fill' in paints)) colours.add('default');
	}
	const hasFill = filled || 'fill' in paints;
	return Array.from(element.children).every((child) => readColours(child, colours, hasFill, drawn));
}

/**
 * An icon as a one-colour mask.
 *
 * @param text - The icon's SVG text.
 * @returns A CSS `url(...)` for a mask image, or null when the icon is not one colour or not usable.
 */
function oneColourMask(text: string): string | null {
	if (text.length > MAX_SVG_LENGTH) return null;
	const root = parseSvg(text);
	// An SVG drawn as an image needs its namespace
	if (!root || root.namespaceURI !== SVG_NS) return null;
	const colours = new Set<string>();
	if (!readColours(root, colours, false, true) || colours.size > 1 || Array.from(colours).some((c) => c.startsWith('url('))) return null;
	return `url("data:image/svg+xml,${encodeURIComponent(text)}")`;
}

// =============================================================================
// THE HOOK
// =============================================================================

const NO_LOGOS: Record<string, string> = {};
let memo: { services: unknown; icons: unknown; logos: Record<string, string> } = { services: null, icons: null, logos: NO_LOGOS };
let marksOnly: Record<string, string> | null = null;

/** The logos for the services the shell has now (only the shell's own marks before they load). */
function currentLogos(): Record<string, string> {
	const { services, icons } = ConnectionManager.getInstance().getCachedServices();
	if (!icons || Object.keys(services).length === 0) return (marksOnly ??= logosByType({}, {}, oneColourMask));
	if (services !== memo.services || icons !== memo.icons) memo = { services, icons, logos: logosByType(services, icons, oneColourMask) };
	return memo.logos;
}

const onServices = (onChange: () => void): (() => void) => ConnectionManager.getInstance().on('shell:servicesUpdated', () => onChange());

/**
 * A credential type's logo, following the services as they load.
 *
 * @param type - The type id (`anthropic`).
 * @returns Its logo as a CSS mask image, or undefined when it has none.
 */
export function useTypeLogo(type: string | undefined): string | undefined {
	const logos = useSyncExternalStore(onServices, currentLogos, () => NO_LOGOS);
	return type ? logos[type] : undefined;
}
