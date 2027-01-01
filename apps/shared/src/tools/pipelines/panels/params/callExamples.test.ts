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

/** The call examples (M-1.6): every tab names the address and the exposed parameters with their values. */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { buildCallExamples, exampleValue, paramTargetProviders, pipelineExampleParams } from './callExamples';
import { callBodyOf } from './callBody';

const PARAMS = [
	{ name: 'maxEdge', value: 2048 },
	{ name: 'outputFormat', value: 'webp' },
	{ name: 'detail', value: true },
];

/** The `params` object literal of a JavaScript example, evaluated: what a caller's runtime would send. */
function evaluatedJsParams(source: string): Record<string, unknown> {
	const match = /params: (\{.*\}),\n/.exec(source);
	assert.ok(match, 'the params object literal is on one line');
	return new Function(`return (${match[1]});`)() as Record<string, unknown>;
}

describe('buildCallExamples', () => {
	it("names the address and every parameter in each language with that language's literals", () => {
		const out = buildCallExamples({ address: 'acme.myDropper', params: PARAMS, host: 'https://api.example.com/' });
		assert.match(out.javascript, /require\('rocketride'\)/);
		assert.match(out.javascript, /client\.submit\(\{/);
		assert.match(out.javascript, /name: "acme\.myDropper"/);
		assert.match(out.javascript, /params: \{ maxEdge: 2048, outputFormat: "webp", detail: true \}/);
		assert.match(out.typescript, /import \{ RocketRideClient \} from 'rocketride'/);
		assert.match(out.typescript, /params: \{ maxEdge: 2048, outputFormat: "webp", detail: true \}/);
		assert.match(out.python, /await client\.submit\(/);
		assert.match(out.python, /params=\{"maxEdge": 2048, "outputFormat": "webp", "detail": True\}/);
	});

	it('writes the HTTP door request: the dotted address in one segment, params on the query string, header auth', () => {
		const out = buildCallExamples({ address: 'acme.myDropper.chat', params: PARAMS, host: 'https://api.example.com/' });
		assert.match(out.http, /^POST https:\/\/api\.example\.com\/webhook\/acme\.myDropper\.chat\?maxEdge=2048&outputFormat=webp&detail=true$/m);
		assert.match(out.http, /^Authorization: Bearer rr_/m);
		assert.doesNotMatch(out.http, /auth=/);
	});

	it('sends the body the source accepts: its Content-Type and body text, raw bytes when none is given', () => {
		const json = buildCallExamples({ address: 'acme.p.webhook_1', params: [], body: callBodyOf(['json']) });
		assert.match(json.http, /^Content-Type: application\/json$/m);
		assert.match(json.http, /^\{"message": "Hello from RocketRide"\}$/m);
		const raw = buildCallExamples({ address: 'acme.p', params: [] });
		assert.match(raw.http, /^Content-Type: application\/octet-stream$/m);
		assert.match(raw.http, /^<binary request body>$/m);
	});

	it('writes SDK calls that run as copied: the server and key filled in, connected first, the body the HTTP example sends with its type', () => {
		const out = buildCallExamples({ address: 'acme.p.webhook_1', params: [], host: 'https://api.example.com/', apiKey: 'rr_minted', body: callBodyOf(['text']) });
		for (const source of [out.javascript, out.typescript]) {
			assert.match(source, /new RocketRideClient\(\{ uri: "https:\/\/api\.example\.com", auth: "rr_minted" \}\)/);
			assert.match(source, /data: "Hello from RocketRide",\n\s*mimetype: "text\/plain",/);
			assert.ok(source.indexOf('client.connect()') < source.indexOf('client.submit('), 'connects before it calls');
			assert.doesNotMatch(source, /^\s{0,1}(const .*)?await /m, 'no top-level await');
		}
		assert.doesNotThrow(() => new Function('require', out.javascript), 'the JavaScript parses as a script');
		assert.match(out.python, /async with RocketRideClient\(uri="https:\/\/api\.example\.com", auth="rr_minted"\) as client:/);
		assert.match(out.python, /data="Hello from RocketRide",\n\s*mimetype="text\/plain",/);
		assert.match(out.python, /^asyncio\.run\(main\(\)\)$/m);
		assert.doesNotMatch(Object.values(out).join('\n'), /apikey|apiKey|input_?bytes/i);
	});

	it("reads a file for a source that takes files, sent as the file's own type and not as multipart", () => {
		const out = buildCallExamples({ address: 'acme.p', params: [], body: callBodyOf(['tags']) });
		assert.match(out.javascript, /data: await readFile\("document\.pdf"\),\n\s*mimetype: "application\/pdf",/);
		assert.match(out.typescript, /import \{ readFile \} from 'node:fs\/promises'/);
		assert.match(out.python, /data=Path\("document\.pdf"\)\.read_bytes\(\),\n\s*mimetype="application\/pdf",/);
	});

	it('repeats the key for each item of a list on the query string, so an item with a comma stays one item', () => {
		const out = buildCallExamples({ address: 'acme.p', params: [{ name: 'instructions', value: ['A', 'B, C & D'] }, { name: 'opts', value: { a: 1 } }] });
		assert.match(out.http, /\?instructions=A&instructions=B%2C%20C%20%26%20D&opts=%7B%22a%22%3A1%7D$/m);
	});

	it('shows an empty params map and a host placeholder when nothing is exposed and no host is known', () => {
		const out = buildCallExamples({ address: 'acme.p', params: [] });
		assert.match(out.javascript, /params: \{\},/);
		assert.match(out.python, /params=\{\},/);
		assert.match(out.http, /^POST https:\/\/\{host\}\/webhook\/acme\.p$/m);
	});

	it('escapes quotes, line breaks and control characters so every example stays valid source', () => {
		const out = buildCallExamples({ address: 'acme.p', params: [{ name: 'tone', value: 'dry "n" wry\nline two\t\u0001' }] });
		assert.match(out.javascript, /tone: "dry \\"n\\" wry\\nline two\\t\\u0001"/);
		assert.match(out.python, /"tone": "dry \\"n\\" wry\\nline two\\t\\u0001"/);
		assert.doesNotMatch(out.javascript, /\n\s*line two/, 'no raw line break inside a literal (multiline value)');
		assert.doesNotMatch(out.python, /\n\s*line two/);
		assert.equal(evaluatedJsParams(out.javascript).tone, 'dry "n" wry\nline two\t\u0001');
	});

	it('makes every accepted public name an OWN property of the JavaScript params object (1st, __proto__)', () => {
		const out = buildCallExamples({ address: 'acme.p', params: [{ name: '1st', value: 1 }, { name: '__proto__', value: 'x' }] });
		assert.match(out.javascript, /params: \{ \["1st"\]: 1, \["__proto__"\]: "x" \}/);
		const sent = evaluatedJsParams(out.javascript);
		assert.ok(Object.hasOwn(sent, '1st') && Object.hasOwn(sent, '__proto__'), 'both are own properties');
		assert.equal(sent['__proto__'], 'x');
		assert.match(out.python, /params=\{"1st": 1, "__proto__": "x"\}/);
	});

	it('spells structured values in Python without touching the strings inside them', () => {
		const out = buildCallExamples({ address: 'acme.p', params: [{ name: 'opts', value: { message: 'true false null', enabled: true, none: null, list: [false, 'null'] } }] });
		assert.match(out.python, /params=\{"opts": \{"message": "true false null", "enabled": True, "none": None, "list": \[False, "null"\]\}\}/);
		assert.match(out.javascript, /params: \{ opts: \{"message":"true false null","enabled":true,"none":null,"list":\[false,"null"\]\} \}/);
	});
});

describe('exampleValue', () => {
	const descriptor = (over: Record<string, unknown>) => ({ field: 'f', type: 'string', title: null, description: null, default: null, ...over }) as never;

	it('prefers the effective default, then the declared default, then the first enum value, then a type-shaped sample', () => {
		assert.equal(exampleValue(descriptor({}), 'stored'), 'stored');
		assert.equal(exampleValue(descriptor({ default: 'declared' }), undefined), 'declared');
		assert.equal(exampleValue(descriptor({ enum: ['a', 'b'] }), null), 'a');
		assert.equal(exampleValue(descriptor({ type: 'integer', minimum: 256 }), undefined), 256);
		assert.equal(exampleValue(descriptor({ type: 'number' }), undefined), 1);
		assert.equal(exampleValue(descriptor({ type: 'boolean' }), undefined), true);
		assert.equal(exampleValue(descriptor({}), ''), 'value');
	});
});

describe('pipelineExampleParams', () => {
	const descriptor = (over: Record<string, unknown>) => ({ field: 'f', type: 'string', title: null, description: null, default: null, ...over }) as never;
	const DESCRIPTORS: Record<string, never[]> = {
		'rocketride.thumbnail': [descriptor({ field: 'maxEdge', type: 'integer', default: 1024 }), descriptor({ field: 'output.format', enum: ['png', 'webp'] })],
		'rocketride.llm_openai': [descriptor({ field: 'temperature', type: 'number', minimum: 0 })],
	};
	const COMPONENTS = [
		{ id: 'thumb_1', provider: 'rocketride.thumbnail', config: { maxEdge: 2048 } },
		{ id: 'llm_1', provider: 'rocketride.llm_openai', config: {} },
		null,
	];

	it('names every map entry in map order, valued from the node config, else the descriptor, through exampleValue', () => {
		const out = pipelineExampleParams({ maxEdge: 'thumb_1.maxEdge', format: 'thumb_1.output.format', temperature: 'llm_1.temperature' }, COMPONENTS, (provider) => DESCRIPTORS[provider]);
		assert.deepEqual(out, [
			// The config value wins over the node's default
			{ name: 'maxEdge', value: 2048 },
			// A dotted field path: the target splits at its first dot only
			{ name: 'format', value: 'png' },
			// No config value and no default: the sample inside the bounds
			{ name: 'temperature', value: 0 },
		]);
	});

	it('reads a nested config value at the field path', () => {
		const nested = [{ id: 'thumb_1', provider: 'rocketride.thumbnail', config: { output: { format: 'webp' } } }];
		assert.deepEqual(pipelineExampleParams({ format: 'thumb_1.output.format' }, nested, (provider) => DESCRIPTORS[provider]), [{ name: 'format', value: 'webp' }]);
	});

	it('shows the placeholder while a descriptor is unknown: the definition not held, the node gone, or the field not a parameter', () => {
		const out = pipelineExampleParams({ held: 'thumb_1.maxEdge', gone: 'nope_1.x', other: 'thumb_1.unknown' }, COMPONENTS, () => undefined);
		assert.deepEqual(out, [
			{ name: 'held', value: 'value' },
			{ name: 'gone', value: 'value' },
			{ name: 'other', value: 'value' },
		]);
		assert.deepEqual(pipelineExampleParams({ other: 'thumb_1.unknown' }, COMPONENTS, (provider) => DESCRIPTORS[provider]), [{ name: 'other', value: 'value' }]);
	});

	it('leaves out a field under a selector branch the config does not choose, and keeps the chosen one and the shared ones', () => {
		const leaf = (path: string) => ({ name: path.split('.').pop() as string, path, type: 'string' });
		const properties = [
			{ name: 'profile', path: 'profile', type: 'string', default: 'basic', enum: { basic: { properties: [] }, custom: { properties: [leaf('custom.policy')] } } },
			leaf('note'),
		] as never[];
		const params = [descriptor({ field: 'profile' }), descriptor({ field: 'custom.policy', default: 'block' }), descriptor({ field: 'note', default: 'n' })];
		const names = (config: Record<string, unknown>) =>
			pipelineExampleParams({ profile: 'g_1.profile', policy: 'g_1.custom.policy', note: 'g_1.note' }, [{ id: 'g_1', provider: 'g', config }], () => params, () => properties).map((p) => p.name);
		assert.deepEqual(names({ profile: 'basic', custom: { policy: 'warn' } }), ['profile', 'note']);
		assert.deepEqual(names({}), ['profile', 'note'], "the selector's default chooses when the config does not");
		assert.deepEqual(names({ profile: 'custom' }), ['profile', 'policy', 'note']);
	});

	it('reads a selector inside a branch whose name has a dot', () => {
		const policy = { name: 'policy', path: 'gpt-5.2.custom.policy', type: 'string' };
		const inner = { name: 'profile', path: 'gpt-5.2.profile', type: 'string', default: 'basic', enum: { basic: { properties: [] }, custom: { properties: [policy] } } };
		const properties = [{ name: 'model', path: 'model', type: 'string', default: 'other', enum: { other: { properties: [] }, 'gpt-5.2': { properties: [inner] } } }] as never[];
		const config = { model: 'gpt-5.2', 'gpt-5.2': { profile: 'custom', custom: { policy: 'warn' } } };
		const params = [descriptor({ field: 'gpt-5.2.custom.policy', default: 'block' })];
		assert.deepEqual(
			pipelineExampleParams({ policy: 'g_1.gpt-5.2.custom.policy' }, [{ id: 'g_1', provider: 'g', config }], () => params, () => properties),
			[{ name: 'policy', value: 'warn' }]
		);
	});

	it('answers nothing for a pipeline without a parameters map', () => {
		assert.deepEqual(pipelineExampleParams(undefined, COMPONENTS, (provider) => DESCRIPTORS[provider]), []);
	});
});

describe('paramTargetProviders', () => {
	const COMPONENTS = [{ id: 'thumb_1', provider: 'rocketride.thumbnail' }, { id: 'thumb_2', provider: 'rocketride.thumbnail' }, { id: 'llm_1', provider: 'rocketride.llm_openai' }, null];

	it('lists the providers the map targets, each once, in map order', () => {
		assert.deepEqual(paramTargetProviders({ a: 'llm_1.temperature', b: 'thumb_1.maxEdge', c: 'thumb_2.output.format' }, COMPONENTS), ['rocketride.llm_openai', 'rocketride.thumbnail']);
	});

	it('skips a target that names no component, and answers nothing without a map', () => {
		assert.deepEqual(paramTargetProviders({ gone: 'nope_1.x' }, COMPONENTS), []);
		assert.deepEqual(paramTargetProviders(undefined, COMPONENTS), []);
	});
});
