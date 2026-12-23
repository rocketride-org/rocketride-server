// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Map tab over a fake store: what it asks for and when, what it says of
 * the sample, how a mark and a row open a document, and every way a map can
 * not arrive.
 */

import { beforeEach, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { getAnnouncement } from 'shared/explorer/a11y/announce';
import type { MapPoint } from '../src/connect';
import { groupsOf, layoutOf, nearestTo } from '../src/components/mapLayout';
import { elementsUnder, propsOf } from '../../../packages/shell/src/util/testDom';
import type { FakeElement } from '../../../packages/shell/src/util/testDom';
import { DOCS, act, buttons, callsOf, click, connect, elements, hold, key, mountEach, press, reason, role, rows, show, text, world } from './mount';
import type { ToolCall } from './mount';

const POINTS: MapPoint[] = [
	{ object_id: 'id-a', chunk_id: 0, parent: '/files/a.txt', x: -1, y: 0 },
	{ object_id: 'id-a', chunk_id: 1, parent: '/files/a.txt', x: 1, y: 0.5 },
	{ object_id: 'id-b', chunk_id: 7, parent: null, x: 0, y: -0.5 },
];
const WHOLE = { points: POINTS, total: 1234, sampled: 3, skipped: 0, explained: 0.416 };
const MISSING = (tool: string): never => { throw new Error(`No handler found for tool "${tool}" on node "rrvector_1"`); };

/** Answers `sample` and `project`, as the node does unless a test says otherwise. */
let sample: (call: ToolCall) => unknown;
let project: (call: ToolCall) => unknown;

mountEach();
beforeEach(() => {
	sample = ({ input }) => ({ success: true, chunks: POINTS.map(({ object_id, chunk_id, parent }) => ({ object_id, chunk_id, parent })), total: 1234, seed: input.seed });
	project = ({ input }) => ({ success: true, ...WHOLE, points: [...POINTS], seed: input.seed });
	world.paths = ['/files/a.txt', '/files/b.txt'];
	world.answer = (call) => {
		if (call.tool === 'sample') return sample(call);
		if (call.tool === 'project') return project(call);
		return { success: true, chunks: [{ content: 'text', chunkId: 0 }], total: 1, offset: 0, has_more: false, truncated: false };
	};
});

const openMap = async (conn = DOCS): Promise<void> => {
	await show(conn);
	await press('Map');
};
const picture = (): FakeElement | undefined => elements().find((e) => e.tagName === 'svg' && e.getAttribute('role') === 'img');
const alerts = (): string[] => role('alert').map((e) => e.textContent);
const asked = (): unknown[] => callsOf('project').map((c) => c.input);
/** Where a point is on screen; the picture is laid over 500 by 250 pixels from (100, 20). */
const spotOf = (nth: number): { clientX: number; clientY: number } => {
	const { width, places } = layoutOf(POINTS);
	return { clientX: 100 + places[nth]!.x * 500 / width, clientY: 20 + places[nth]!.y * 500 / width };
};
/** Sends a pointer event to the picture. */
const point = (handler: 'onPointerMove' | 'onClick' | 'onPointerLeave', at: { clientX: number; clientY: number } = { clientX: 0, clientY: 0 }): Promise<void> => {
	const svg = picture()!;
	const { width, height } = layoutOf(POINTS);
	svg.rect = { left: 100, top: 20, width: 500, height: 500 * height / width };
	return act(() => (propsOf(svg) as Record<string, (e: unknown) => void>)[handler]!({ currentTarget: svg, ...at }));
};

describe('reading a map', () => {
	it('asks nothing until the tab opens, then for one sample and one projection of it', async () => {
		await show(DOCS);
		assert.deepEqual([callsOf('sample'), callsOf('project')], [[], []]);
		await press('Map');
		const input = { limit: 500, seed: 0 };
		assert.deepEqual(callsOf('sample').map((c) => c.input), [input]);
		assert.deepEqual(callsOf('project'), [{ address: 'acme.kb', nodeId: 'rrvector_1', tool: 'project', input }]);
		await press('Overview');
		await press('Map');
		assert.equal(callsOf('project').length, 1);
		assert.equal(getAnnouncement().text, 'Map of 3 sampled chunks.');
	});

	it('says it is a sample and a projection, with the figures of the reply', async () => {
		project = () => ({ success: true, ...WHOLE, sampled: 500, seed: 0 });
		await openMap();
		assert.match(text(), /A sample of 500 of 1,234 chunks \(sample 1\), not the whole collection\./);
		assert.match(text(), /projection of the vectors onto two axes, which show 42% of how they vary/);
		assert.match(text(), /not the distances a search uses/);
		assert.doesNotMatch(text(), /no usable vector|sampled fewer/);
	});

	it('says what the server left out', async () => {
		project = () => ({ success: true, ...WHOLE, sampled: 4, skipped: 1, seed: 0 });
		await openMap();
		assert.match(text(), /A sample of 4 of 1,234 chunks/);
		assert.match(text(), /1 of them has no usable vector and is not drawn\./);
		assert.match(text(), /The server sampled fewer than the 500 asked for/);
	});

	it('does not say fewer were sampled when the store holds no more', async () => {
		project = () => ({ success: true, ...WHOLE, total: 3, seed: 0 });
		await openMap();
		assert.match(text(), /A sample of 3 of 3 chunks \(sample 1\)\./);
		assert.doesNotMatch(text(), /sampled fewer/);
	});

	it('Refresh draws the same sample again, and New sample the next one', async () => {
		await openMap();
		await press('Refresh');
		await press('New sample');
		await press('Refresh');
		assert.deepEqual(asked(), [0, 0, 1, 1].map((seed) => ({ limit: 500, seed })));
		assert.match(text(), /\(sample 2\)/);
	});

	it('takes another size, up to what a server samples at most', async () => {
		await openMap();
		assert.equal(buttons('500')[0]!.getAttribute('aria-pressed'), 'true');
		await press('5,000');
		assert.deepEqual(asked().at(-1), { limit: 5000, seed: 0 });
		assert.equal(buttons('5,000')[0]!.getAttribute('aria-pressed'), 'true');
	});

	it('takes one exact path from the rail', async () => {
		await openMap();
		await press('/files');
		await press('a.txt');
		assert.deepEqual(asked().at(-1), { parent: '/files/a.txt', limit: 500, seed: 0 });
		assert.match(text(), /A sample of 3 of 1,234 chunks stored under exactly "\/files\/a\.txt"/);
		await press('All documents');
		assert.deepEqual(asked().at(-1), { limit: 500, seed: 0 });
	});

	it('keeps the controls and drops the picture while another size is read', async () => {
		await openMap();
		const held = hold('project');
		await press('1,000');
		assert.equal(picture(), undefined);
		assert.match(text(), /Loading…/);
		assert.equal(buttons('1,000').length, 1);
		assert.equal(reason(buttons('New sample')[0]!), 'Loading…');
		await act(() => held[0]!.land({ success: true, ...WHOLE, seed: 0 }));
		assert.ok(picture());
		await press('/files');
		await press('b.txt');
		assert.equal(picture(), undefined);
	});

	it('starts afresh when the connection turns to another store', async () => {
		await openMap();
		await press('5,000');
		await press('New sample');
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.deepEqual(asked().at(-1), { limit: 500, seed: 0 });
	});
});

describe('answers that come late', () => {
	it('ignores one for a size that is no longer chosen', async () => {
		await openMap();
		const held = hold('project');
		await press('1,000');
		await press('2,000');
		await act(() => held[1]!.land({ success: true, ...WHOLE, total: 2000, seed: 0 }));
		await act(() => held[0]!.land({ success: true, ...WHOLE, total: 1000, seed: 0 }));
		assert.match(text(), /of 2,000 chunks/);
	});

	it('ignores one from the store the connection had before', async () => {
		const held = hold('project');
		await openMap();
		await show({ ...DOCS, storeNodeId: 'rrvector_2' });
		assert.equal(callsOf('project').at(-1)!.nodeId, 'rrvector_2');
		await act(() => held[1]!.land({ success: true, ...WHOLE, total: 22, seed: 0 }));
		await act(() => held[0]!.land({ success: true, ...WHOLE, total: 11, seed: 0 }));
		assert.match(text(), /of 22 chunks/);
	});
});

describe('the picture', () => {
	it('has a name that leads to the table, and one shape and colour per path', async () => {
		await openMap();
		assert.equal(picture()!.getAttribute('aria-label'), 'Map of 3 sampled chunks. The table after it lists the same chunks.');
		const drawn = elementsUnder(picture()!).filter((e) => e.tagName === 'path');
		assert.equal(drawn.length, 2);
		assert.deepEqual(drawn.map((e) => e.getAttribute('fill')), ['var(--rr-chart-1)', 'var(--rr-chart-2)']);
		const legend = elements().find((e) => e.getAttribute('aria-label') === 'Paths on the map')!;
		assert.deepEqual(legend.childNodes.map((e) => e.textContent), ['/files/a.txt (2)', 'No path (1)']);
	});

	it('draws the paths that share a mark first, under the others', async () => {
		project = () => ({ success: true, ...WHOLE, points: Array.from({ length: 10 }, (_, i) => ({ ...POINTS[0]!, x: i, parent: `/${i}` })), seed: 0 });
		await openMap();
		const fills = elementsUnder(picture()!).filter((e) => e.tagName === 'path').map((e) => e.getAttribute('fill'));
		assert.deepEqual(fills, ['var(--rr-text-secondary)', ...Array.from({ length: 8 }, (_, i) => `var(--rr-chart-${i + 1})`)]);
	});

	it('names the chunk under the pointer, and nothing once the pointer is elsewhere', async () => {
		await openMap();
		await point('onPointerMove', spotOf(1));
		assert.match(text(), /\/files\/a\.txt, object ID id-a, chunk 1/);
		await point('onPointerMove', spotOf(2));
		assert.match(text(), /No path, object ID id-b, chunk 7/);
		await point('onPointerMove', { clientX: 101, clientY: 21 });
		assert.doesNotMatch(text(), /object ID id-/);
		await point('onPointerMove', spotOf(2));
		await point('onPointerLeave');
		assert.doesNotMatch(text(), /object ID id-/);
		await point('onPointerMove', spotOf(2));
		await press('New sample');
		assert.doesNotMatch(text(), /object ID id-/);
	});

	it('says how many more chunks share the spot', async () => {
		project = () => ({ success: true, ...WHOLE, points: [...POINTS, { ...POINTS[2]!, object_id: 'id-c' }, { ...POINTS[2]!, y: 0.5 }], seed: 0 });
		await openMap();
		await point('onPointerMove', spotOf(2));
		assert.match(text(), /object ID id-b, chunk 7, and 1 more at the same spot/);
	});

	it('a click opens the document of the mark, and one beside every mark nothing', async () => {
		await openMap();
		await point('onClick', { clientX: 101, clientY: 21 });
		assert.deepEqual(callsOf('get'), []);
		await point('onClick', spotOf(2));
		assert.equal(callsOf('get')[0]!.input.object_id, 'id-b');
		assert.equal(role('dialog')[0]!.getAttribute('aria-label'), 'id-b');
	});
});

describe('the table', () => {
	it('lists the same chunks, and Enter or a click on a row opens its document', async () => {
		await openMap();
		assert.deepEqual(rows(), [
			['/files/a.txt', 'id-a', '0', '-1', '0'],
			['/files/a.txt', 'id-a', '1', '1', '0.5'],
			['', 'id-b', '7', '0', '-0.5'],
		]);
		await key(role('row')[2]!, 'Enter');
		assert.equal(callsOf('get')[0]!.input.object_id, 'id-b');
		await press('Close');
		await click(role('row')[0]!);
		assert.equal(callsOf('get').at(-1)!.input.object_id, 'id-a');
	});
});

describe('when there is no map', () => {
	const NONE = /This node offers no map: its store does not support one, or its server is too old\./;

	for (const [what, set] of [
		['neither tool', () => { sample = () => MISSING('sample'); }],
		['no project tool', () => { project = () => MISSING('project'); }],
		['tools its store cannot carry out', () => { sample = () => ({ success: false, error: 'sample is not available: this store does not sample chunks or read their vectors back' }); }],
	] as const) {
		it(`one sentence, without controls, on a node with ${what}`, async () => {
			set();
			await openMap();
			assert.match(text(), NONE);
			assert.equal(picture(), undefined);
			assert.deepEqual([buttons('500'), buttons('New sample'), alerts(), callsOf('objdir')], [[], [], [], []]);
		});
	}

	it('says what to turn on when the node offers no tools at all', async () => {
		sample = () => MISSING('sample');
		world.stats = () => MISSING('stats');
		await openMap();
		assert.match(alerts()[0]!, /Turn on "Expose as tools"/);
		assert.doesNotMatch(text(), NONE);
	});

	it('does not project a store without chunks', async () => {
		sample = () => ({ success: true, chunks: [], total: 0, seed: 0 });
		await openMap();
		assert.match(text(), /No chunks/);
		assert.deepEqual([callsOf('project'), picture()], [[], undefined]);
	});

	it('shows the node\'s sentence when these chunks make no map, and offers another try', async () => {
		project = () => ({ success: false, error: 'project: a map needs at least 3 chunks with a vector; the sample holds 2' });
		await openMap();
		assert.deepEqual(alerts(), ['project: a map needs at least 3 chunks with a vector; the sample holds 2']);
		assert.equal(buttons('5,000').length, 1);
		project = () => ({ success: true, ...WHOLE, seed: 0 });
		await press('Try again');
		assert.ok(picture());
		assert.deepEqual(alerts(), []);
	});

	it('a refusal takes the old picture away; a call that does not get through keeps it', async () => {
		await openMap();
		project = () => { throw new Error('Connection lost'); };
		await press('New sample');
		assert.deepEqual(alerts(), ['Connection lost']);
		assert.ok(picture());
		assert.match(text(), /\(sample 1\)/);
		project = () => ({ success: false, error: 'project: every sampled chunk has the same vector' });
		await press('Try again');
		assert.equal(picture(), undefined);
	});

	it('says so without a server', async () => {
		connect(null);
		await show(DOCS);
		await press('Map');
		assert.match(role('tabpanel')[2]!.textContent, /Not connected to a server\./);
		assert.deepEqual(callsOf('sample'), []);
	});
});

describe('laying out the points', () => {
	const at = (x: number, y: number, parent: string | null = '/p'): MapPoint => ({ object_id: `${x}:${y}`, chunk_id: 0, parent, x, y });

	it('keeps one scale on both axes, up is up, and every point is inside', () => {
		// A chunk outside the fitted ones can lie beyond 1.
		const { width, height, places } = layoutOf([at(-1, 0), at(3, 0), at(0, 1)]);
		const [a, b, c] = places as [typeof places[0], typeof places[0], typeof places[0]];
		assert.ok(Math.abs((b.x - a.x) / 4 - (a.y - c.y)) < 1e-9);
		assert.ok(c.y < a.y);
		for (const { x, y } of places) assert.ok(x > 0 && x < width && y > 0 && y < height, `${x},${y}`);
	});

	it('draws points on one line, or on one spot, in the middle', () => {
		const line = layoutOf([at(-1, 0), at(1, 0)]);
		assert.deepEqual([line.places[0]!.y, line.height], [150, 300]);
		const upright = layoutOf([at(-0.1, -1), at(0.1, 1)]);
		assert.deepEqual([upright.places[1]!.y, upright.places[0]!.y, upright.height], [20, 980, 1000]);
		const spot = layoutOf([at(0.2, 0.2), at(0.2, 0.2)]);
		assert.deepEqual([spot.places[0]!.x, spot.places[0]!.y], [spot.width / 2, spot.height / 2]);
	});

	it('gives the paths with the most chunks a mark of their own and puts the rest together', () => {
		const points = Array.from({ length: 12 }, (_, i) => Array.from({ length: i === 11 ? 3 : 1 }, () => at(i, 0, `/p${String(i).padStart(2, '0')}`))).flat();
		const groups = groupsOf(points);
		assert.equal(groups.length, 9);
		assert.equal(groups[0]!.name, '/p11');
		assert.equal(groups[1]!.name, '/p00');
		assert.equal(groups.at(-1)!.name, '4 other paths');
		assert.equal(groups.at(-1)!.members.length, 4);
		assert.equal(new Set(groups.map((g) => g.color)).size, 9);
		assert.equal(new Set(groups.map((g) => g.shape)).size, 9);
		assert.deepEqual(groups.flatMap((g) => g.members).sort((a, b) => a - b), points.map((_, i) => i));
	});

	it('takes an empty path for no path', () => {
		assert.deepEqual(groupsOf([at(0, 0, ''), at(1, 0, null)]).map(({ name, members }) => [name, members]), [['No path', [0, 1]]]);
	});

	it('finds the closest point within reach', () => {
		const places = [{ x: 10, y: 10 }, { x: 14, y: 10 }];
		assert.equal(nearestTo(places, 13, 10, 5), 1);
		assert.equal(nearestTo(places, 11, 10, 5), 0);
		assert.equal(nearestTo(places, 14, 16, 5), undefined);
	});
});
