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
// CANVAS — SVG AND PNG EXPORT
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { buildSvg, exportImage, pictureOf, pngScale } from '../src/canvas/exportImage';
import type { IExportEdge, IExportNode, IExportTheme } from '../src/canvas/exportImage';
import { statusFor } from '../src/components/ExportMenu';
import { edgeShape, edgeSlots } from '../src/graph/geometry';

const THEME: IExportTheme = { paper: 'var(--rr-bg-paper)', text: 'var(--rr-text-primary)', accent: 'var(--rr-border-focus)', edge: 'var(--rr-text-secondary)' };
const COLOURS: Record<string, string> = { '--rr-bg-paper': '#1a1f24', '--rr-text-primary': '#f0f0f0', '--rr-border-focus': '#4da3ff', '--rr-text-secondary': '#a0a0a0', '--rr-chart-1': '#3366cc' };
const resolve = (css: string): string => {
	const name = /^var\((--[a-z0-9-]+)\)$/.exec(css)?.[1];
	return name === undefined ? css : COLOURS[name] ?? '';
};
const node = (id: string, x: number, y: number, extra: Partial<IExportNode> = {}): IExportNode => ({ id, x, y, radius: 28, fill: 'var(--rr-chart-1)', initial: 'P', caption: id, selected: false, ...extra });
const edge = (id: string, source: string, target: string, slots: Map<string, IExportEdge['slot']>): IExportEdge => ({ id, source, target, slot: slots.get(id)!, type: 'KNOWS', highlighted: false });
const viewBox = (svg: string): number[] => /viewBox="([^"]+)"/.exec(svg)![1].split(' ').map(Number);
const ch = (code: number): string => String.fromCharCode(code);

describe('canvas export', () => {
	it('the picture holds every drawn node, however far apart, and every relationship', () => {
		const nodes = Array.from({ length: 40 }, (_, i) => node(`n${i}`, (i % 8) * 2500 - 9000, Math.floor(i / 8) * 4000 - 10000));
		const slots = edgeSlots([{ id: 'r1', source: 'n0', target: 'n39' }, { id: 'loop', source: 'n0', target: 'n0' }]);
		const built = buildSvg(nodes, [edge('r1', 'n0', 'n39', slots), edge('loop', 'n0', 'n0', slots), edge('gone', 'n0', 'missing', slots)], THEME, resolve);
		assert.ok(built);
		for (const n of nodes) assert.match(built.svg, new RegExp(`<g data-id="${n.id}">`));
		assert.equal((built.svg.match(/<path /g) ?? []).length, 2, 'an edge with an end not drawn is left out');
		const [x, y, w, h] = viewBox(built.svg);
		assert.deepEqual([w, h], [built.width, built.height]);
		for (const n of nodes) {
			assert.ok(n.x - n.radius >= x && n.x + n.radius <= x + w, `${n.id} fits across`);
			assert.ok(n.y - n.radius >= y && n.y + n.radius + 22 <= y + h, `${n.id} and its caption fit down`);
		}
		// Every control point of each line (the self loop on the top row included) is inside.
		for (const m of built.svg.matchAll(/<path d="([^"]+)"/g)) {
			const v = m[1].match(/-?\d+(?:\.\d+)?/g)!.map(Number);
			for (let i = 0; i + 1 < v.length; i += 2) assert.ok(v[i] >= x && v[i] <= x + w && v[i + 1] >= y && v[i + 1] <= y + h);
		}
	});

	it('a relationship lists every point its line and arrow are drawn from', () => {
		const slots = edgeSlots([{ id: 'r1', source: 'a', target: 'b' }, { id: 'r2', source: 'a', target: 'b' }, { id: 'only', source: 'a', target: 'c' }, { id: 'loop', source: 'a', target: 'a' }]);
		const check = (id: string, end: { x: number; y: number }): void => {
			const shape = edgeShape({ x: 10, y: 20 }, end, slots.get(id)!, 28, 28);
			const written = `${shape.path} ${shape.arrow}`.match(/-?[0-9.]+/g)!.map(Number);
			const listed = shape.points.flatMap((p) => [p.x, p.y]);
			assert.equal(listed.length, written.length, id);
			listed.forEach((n, i) => assert.ok(Math.abs(n - written[i]) <= 0.0051, `${id} number ${i}`));
		};
		check('only', { x: 300, y: 90 });
		check('r1', { x: -200, y: 140 });
		check('loop', { x: 10, y: 20 });
	});

	it('the canvas hands the export every drawn node where it is, and every relationship', () => {
		const drawn = Array.from({ length: 5 }, (_, i) => ({ id: `n${i}`, data: { fill: 'var(--rr-chart-1)', initial: 'P', caption: `n${i}`, selected: i === 4, diameter: 40 } }));
		const circles = new Map(drawn.map((n, i) => [n.id, { x: i * 9000, y: -i * 9000, r: 20 }]));
		const slots = edgeSlots([{ id: 'r', source: 'n0', target: 'n4' }]);
		const drawnEdges = [{ ...edge('r', 'n0', 'n4', slots), ariaLabel: 'KNOWS from n0 to n4' }];
		const picture = pictureOf(drawn, circles, drawnEdges);
		assert.deepEqual(picture.nodes.map((n) => n.id), ['n0', 'n1', 'n2', 'n3', 'n4']);
		assert.deepEqual(picture.nodes[4], node('n4', 36000, -36000, { radius: 20, selected: true }));
		assert.deepEqual(picture.edges, [edge('r', 'n0', 'n4', slots)]);
	});

	it('draws the node as the canvas does, with every colour resolved', () => {
		const slots = edgeSlots([{ id: 'r', source: 'a', target: 'b' }]);
		const built = buildSvg([node('a', 0, 0, { selected: true }), node('b', 300, 0)], [{ ...edge('r', 'a', 'b', slots), highlighted: true }], THEME, resolve);
		assert.ok(built);
		assert.match(built.svg, /^<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" [\s\S]*<\/svg>$/);
		assert.doesNotMatch(built.svg, /var\(/);
		assert.doesNotMatch(built.svg, /foreignObject/);
		assert.match(built.svg, /<rect [^>]*fill="#1a1f24"/, 'a background');
		assert.match(built.svg, /fill="#3366cc" stroke="#f0f0f0"/, 'fill and border');
		assert.match(built.svg, /stroke="#4da3ff" stroke-width="3"/, 'selected ring');
		assert.match(built.svg, /stroke="#4da3ff" stroke-width="2"/, 'highlighted relationship');
		assert.match(built.svg, />KNOWS<\/text>/, 'its type label');
		assert.match(built.svg, />P<\/text>/);
	});

	it('keeps the file XML-safe and falls back to grey for a colour it cannot resolve', () => {
		const odd = `<&"x${ch(1)}y${ch(0xd800)}z${ch(0xffff)}`;
		const slots = edgeSlots([{ id: 'r', source: 'a"<', target: 'b' }]);
		const built = buildSvg([node('a"<', 0, 0, { caption: odd, fill: 'var(--unknown)' }), node('b', 200, 0, { fill: 'var(--missing-too)' })], [{ ...edge('r', 'a"<', 'b', slots), type: '<x>' }], THEME, (css) => (css === 'var(--unknown)' ? '' : css === 'var(--missing-too)' ? 'var(--missing-too)' : resolve(css)));
		assert.ok(built);
		const r = ch(0xfffd);
		assert.ok(built.svg.includes(`>&lt;&amp;&quot;x${r}y${r}z${r}</text>`));
		assert.match(built.svg, /<g data-id="a&quot;&lt;">/);
		assert.ok(built.svg.includes('>&lt;x&gt;</text>'), 'the relationship type is escaped too');
		assert.equal((built.svg.match(/fill="#808080"/g) ?? []).length, 2);
	});

	it('draws nothing without nodes, and sizes the PNG within canvas limits', () => {
		assert.equal(buildSvg([], [], THEME, resolve), null);
		assert.equal(pngScale(800, 600), 2);
		assert.equal(pngScale(12000, 9000), Math.sqrt(16_777_216 / (12000 * 9000)));
		assert.equal(pngScale(200000, 200000), 0);
	});

	it('says why there is no image', async () => {
		const built = buildSvg([node('a', 0, 0)], [], THEME, resolve)!;
		let handed = '';
		const png = new Blob(['png'], { type: 'image/png' });
		assert.deepEqual(await exportImage('svg', null, async () => png), { blob: null, reason: 'not-ready' });
		const noRaster = async (): Promise<Blob> => {
			throw new Error('an SVG is never rasterised');
		};
		assert.equal(await (await exportImage('svg', built, noRaster)).blob?.text(), built.svg, 'the SVG file is the picture');
		assert.ok((await exportImage('svg', { ...built, width: 400000, height: 400000 }, noRaster)).blob, 'too large for a PNG is still an SVG');
		assert.equal((await exportImage('png', built, async (picture) => ((handed = picture), png))).blob, png);
		assert.equal(handed, built.svg, 'the PNG is drawn from the picture, which holds every node');
		assert.deepEqual(await exportImage('png', { ...built, width: 400000, height: 400000 }, async () => png), { blob: null, reason: 'too-large' });
		assert.deepEqual(await exportImage('png', built, async () => null), { blob: null, reason: 'render-failed' });
		assert.deepEqual(await exportImage('png', built, async () => { throw new Error('tainted'); }), { blob: null, reason: 'render-failed' });
	});

	it('shows an export outcome only beside the result it saved', () => {
		const first = {};
		const outcome = { text: 'Saved 300 nodes as SVG.', result: first };
		assert.equal(statusFor(null, first), '');
		assert.equal(statusFor(outcome, first), 'Saved 300 nodes as SVG.');
		assert.equal(statusFor(outcome, {}), '');
	});
});
