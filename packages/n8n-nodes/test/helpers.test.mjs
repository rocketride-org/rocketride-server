import { describe, it, expect } from 'vitest';
import {
	buildRunBody,
	coerceJsonObject,
	declaredBinaryBytes,
	parseRocketRideResponse,
	webhookUrl,
} from '../nodes/RocketRide/helpers.ts';

describe('buildRunBody', () => {
	it('json mode with object -> stringified application/json', () => {
		const built = buildRunBody('json', { jsonBody: { a: 1 } });
		expect(built.contentType).toBe('application/json');
		expect(JSON.parse(built.body)).toEqual({ a: 1 });
	});

	it('json mode with string -> passed through unchanged', () => {
		expect(buildRunBody('json', { jsonBody: '{"a":1}' }).body).toBe('{"a":1}');
	});
});

describe('coerceJsonObject', () => {
	it('returns {} for junk, empty, or nullish', () => {
		expect(coerceJsonObject('not json')).toEqual({});
		expect(coerceJsonObject('')).toEqual({});
		expect(coerceJsonObject(undefined)).toEqual({});
		expect(coerceJsonObject(42)).toEqual({});
	});
	it('rejects arrays — plain objects only', () => {
		expect(coerceJsonObject([1, 2])).toEqual({});
		expect(coerceJsonObject('[1,2]')).toEqual({});
	});
});

describe('parseRocketRideResponse', () => {
	it('parses a JSON string then unwraps', () => {
		expect(parseRocketRideResponse('{"status":"OK","data":{"a":1}}')).toEqual({ a: 1 });
	});
	it('returns an object without a data envelope as-is', () => {
		expect(parseRocketRideResponse({ a: 1 })).toEqual({ a: 1 });
	});
	it('wraps non-JSON strings under result', () => {
		expect(parseRocketRideResponse('plain text')).toEqual({ result: 'plain text' });
	});
});

describe('declaredBinaryBytes', () => {
	it('returns the exact decoded length for in-memory base64 data', async () => {
		const payload = Buffer.from('hello!!');
		const b64 = payload.toString('base64');
		expect(await declaredBinaryBytes({ data: b64, mimeType: 'x' })).toBe(payload.length);
	});

	it('returns undefined when no reliable size is available', async () => {
		// External binary, no metadata helper — and a metadata helper that throws.
		expect(await declaredBinaryBytes({ data: '', mimeType: 'x', id: 'bin-1' })).toBeUndefined();
		expect(
			await declaredBinaryBytes({ data: '', mimeType: 'x', id: 'bin-1' }, async () => {
				throw new Error('gone');
			}),
		).toBeUndefined();
	});
});

describe('webhookUrl', () => {
	it('puts the address in the path', () => {
		expect(webhookUrl('http://h:5567', 'acme.docBrain.chat')).toBe('http://h:5567/webhook/acme.docBrain.chat');
		expect(webhookUrl('http://h:5567', 'acme.docBrain')).toBe('http://h:5567/webhook/acme.docBrain');
	});

	it('gives the bare /webhook for an empty address (a key scoped to one endpoint)', () => {
		expect(webhookUrl('http://h:5567', '')).toBe('http://h:5567/webhook');
		expect(webhookUrl('http://h:5567', '   ')).toBe('http://h:5567/webhook');
	});

	it('refuses anything that is not two or three dot-free segments', () => {
		for (const bad of ['docBrain', 'a.b.c.d', 'acme/docBrain', 'acme..chat', 'acme.doc brain']) {
			expect(() => webhookUrl('http://h:5567', bad)).toThrow('is not a pipeline address');
		}
	});
});
