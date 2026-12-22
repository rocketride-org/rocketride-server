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
 * A segment served for one reader (the server's run-log view, F74) decodes
 * with this client's own SegmentDecoder to the records the server meant:
 * another user's status records without that user's figures, record for
 * record, keyframe included.
 *
 * The fixture is written by the server's test
 * (packages/ai/tests/ai/modules/task/test_run_log_view.py), which pins it to
 * what the view serves: stored segments, and per reader the chunks served at
 * the stored offsets and the records expected.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from '@jest/globals';

import { SegmentDecoder, normalizeStamps, parseSegmentChunk } from '../src/client/log-codec';
import type { LogEvent } from '../src/client/types/log';

interface ReaderCase {
	served: string[];
	keyframeStatus: Record<string, unknown>;
	events: LogEvent[];
}

interface Fixture {
	cases: Array<{ stored: string; readers: Record<string, ReaderCase> }>;
}

const fixture = JSON.parse(readFileSync(join(__dirname, 'fixtures', 'segment-view.json'), 'utf-8')) as Fixture;

describe('a segment served through the run-log view', () => {
	for (const [index, segment] of fixture.cases.entries()) {
		for (const [reader, expected] of Object.entries(segment.readers)) {
			it(`decodes to the viewed records (segment ${index}, reader ${reader})`, () => {
				const decoder = new SegmentDecoder();
				let keyframeStatus: unknown = undefined;
				const events: LogEvent[] = [];
				for (const chunk of expected.served) {
					const parsed = parseSegmentChunk(chunk, decoder);
					if (parsed.keyframe) keyframeStatus = parsed.keyframe.status;
					events.push(...parsed.events);
				}
				expect(events).toEqual(expected.events.map((event) => normalizeStamps(event)));
				expect(keyframeStatus).toEqual(expected.keyframeStatus);
			});
		}
	}

	it('serves another user’s record without that user’s measured usage', () => {
		const viewed = fixture.cases.flatMap((segment) => segment.readers.alice.events);
		const statuses = viewed.filter((event) => event.event === 'apaevt_status_update').map((event) => event.body as Record<string, unknown>);
		expect(statuses.length).toBeGreaterThan(0);
		for (const body of statuses) {
			if (body.userId !== undefined && body.userId !== 'alice') expect(body.advisoryUsage).toBeUndefined();
		}
	});
});
