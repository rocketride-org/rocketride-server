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
