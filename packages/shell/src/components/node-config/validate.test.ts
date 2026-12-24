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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * node:test suite for the browser half of the resolver's validation — the
 * matrix of plan §14 Step 2 as the form sees it: required / type / enum /
 * bounds on reachable leaves, unknown keys, stale selector values, tolerated
 * switched-away branches, hoisted leaves, a retired secret block. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { validateConfig, validateLeafValue } from './validate';

// =============================================================================
// Fixture — the qdrant shape (per-branch host, hoisted port) plus a param leaf
// =============================================================================

const QDRANT = {
	properties: [
		{
			name: 'profile',
			type: 'string',
			default: 'cloud',
			path: 'profile',
			enum: {
				cloud: {
					properties: [
						{ name: 'host', type: 'string', required: true, path: 'cloud.host' },
						{ name: 'port', type: 'integer', default: 6333, minimum: 1, maximum: 65535, path: 'port' },
						{ name: 'apikey', type: 'string', secret: true, required: true, path: 'cloud.apikey' },
					],
				},
				local: {
					properties: [
						{ name: 'host', type: 'string', default: 'localhost', path: 'local.host' },
						{ name: 'port', type: 'integer', default: 6333, minimum: 1, maximum: 65535, path: 'port' },
					],
				},
			},
		},
		{ name: 'maxEdge', type: 'integer', default: 1024, minimum: 256, maximum: 4096, path: 'maxEdge' },
		{ name: 'colormap', type: 'string', default: 'viridis', enum: [['viridis', 'Viridis'], ['magma', 'Magma']], path: 'colormap' },
	],
	params: [{ field: 'maxEdge', type: 'integer', title: 'Max edge', description: null, default: 1024, minimum: 256, maximum: 4096 }],
};

const messages = (config: Record<string, unknown>) => validateConfig(QDRANT, config).map((problem) => `${problem.path}: ${problem.message}`);

// =============================================================================
// Leaf rules
// =============================================================================

test('validateLeafValue mirrors the server rules', () => {
	assert.equal(validateLeafValue({ type: 'string', required: true }, ''), 'is required');
	assert.equal(validateLeafValue({ type: 'string', required: true }, undefined), 'is required');
	assert.equal(validateLeafValue({ type: 'string' }, undefined), null);
	assert.equal(validateLeafValue({ type: 'integer' }, 1.5), 'expects integer');
	assert.equal(validateLeafValue({ type: 'number' }, 'x'), 'expects number');
	assert.equal(validateLeafValue({ type: 'integer', minimum: 256 }, 10), 'must be >= 256');
	assert.equal(validateLeafValue({ type: 'integer', maximum: 4096 }, 5000), 'must be <= 4096');
	// The exclusive bounds. The value ON the bound is the case that matters: an inclusive bound
	// accepts it and an exclusive one must not.
	assert.equal(validateLeafValue({ type: 'number', exclusiveMinimum: 0 }, 0), 'must be > 0');
	assert.equal(validateLeafValue({ type: 'number', exclusiveMaximum: 1 }, 1), 'must be < 1');
	assert.equal(validateLeafValue({ type: 'number', exclusiveMinimum: 0, maximum: 120 }, 0.001), null);
	assert.equal(validateLeafValue({ type: 'number', minimum: 0, exclusiveMaximum: 1 }, 0.999), null);
	assert.equal(validateLeafValue({ type: 'string', minLength: 3 }, 'ab'), 'must be at least 3 characters');
	assert.equal(validateLeafValue({ type: 'string', enum: [['a', 'A'], ['b', 'B']] }, 'c'), 'must be one of a, b');
	assert.equal(validateLeafValue({ type: 'array', minItems: 1 }, []), 'must have at least 1 items');
	assert.equal(validateLeafValue({ type: 'array', item: { type: 'integer', minimum: 0 } }, [1, -1]), 'item 2 must be >= 0');
	// A ${...} value is checked as written, like any other (nothing fills it); unchecked types pass
	assert.notEqual(validateLeafValue({ type: 'integer' }, '${ROCKETRIDE_PORT}'), null);
	assert.equal(validateLeafValue({ type: 'oauth2', required: true }, undefined), null);
});

// =============================================================================
// Whole-config rules
// =============================================================================

test('an empty config is valid where defaults cover the required leaves, else reports them', () => {
	// cloud is the default branch: host and apikey are required with no default
	assert.deepEqual(messages({}), ['cloud.host: is required', 'cloud.apikey: is required']);
	assert.deepEqual(messages({ profile: 'local' }), []);
});

test('defaults are never needed in the file: a ghost default validates like a stored one', () => {
	assert.deepEqual(messages({ profile: 'local', port: 80 }), []);
	assert.deepEqual(messages({ profile: 'local', port: 0 }), ['port: must be >= 1']);
	assert.deepEqual(messages({ profile: 'local', maxEdge: 100 }), ['maxEdge: must be >= 256']);
	assert.deepEqual(messages({ profile: 'local', colormap: 'gray' }), ['colormap: must be one of viridis, magma']);
});

test('a key under the switched-away branch is tolerated, kept and not validated', () => {
	// cloud.apikey missing would be an error on the cloud branch; on local it is unreachable
	assert.deepEqual(messages({ profile: 'local', cloud: { host: 'x.qdrant.io' } }), []);
});

test('an unknown key and a flat dotted key are hard errors', () => {
	assert.deepEqual(messages({ profile: 'local', bogus: 1 }), ['bogus: unknown config key "bogus"']);
	assert.deepEqual(messages({ profile: 'local', 'local.host': 'h' }), ['local.host: config key "local.host" must be written nested, not as one dotted key']);
	// The editor-owned root key, and a retired one an old pipe may still carry, pass
	assert.deepEqual(messages({ profile: 'local', name: 'My store', secureParameters: { secure: [], token: '' } }), []);
});

test('a stale selector value is an error, never a silent fallback', () => {
	assert.deepEqual(messages({ profile: 'edge' }), ['profile: is set to "edge", which is not one of its options cloud, local']);
});

test('a stale secureParameters block holds no secret: a required secret it lists is still required', () => {
	const config = { cloud: { host: 'x.qdrant.io' }, secureParameters: { secure: ['cloud.apikey'], token: 'abc' } };
	assert.deepEqual(messages(config), ['cloud.apikey: is required']);
});

// =============================================================================
// The form a schema asks for
// =============================================================================

test('empty text the rule of a setting with a default refuses is refused, in the words the engine refuses it with', () => {
	const blank = (leaf: Record<string, unknown>) => validateLeafValue({ type: 'string', default: 'text', ...leaf }, '', true);
	assert.equal(blank({ minLength: 1 }), 'must be at least 1 characters');
	assert.equal(blank({ pattern: '^[a-z]+$' }), 'must have the form ^[a-z]+$');
	assert.equal(blank({ pattern: '^[a-z]+$', patternDescription: 'must be a word' }), 'must be a word');
	assert.equal(blank({ minLength: 1, required: true }), 'is required');
	// Taken, as before: no rule, no default of its own, a choice, a number, a pattern that does not compile
	for (const leaf of [{}, { minLength: 0 }, { pattern: '^[a-z]*$' }, { default: undefined, minLength: 1 }, { default: '', minLength: 3 }, { minLength: 1, enum: [['a', 'A']] }, { type: 'integer', default: 9200 }, { pattern: '^[a-z' }]) {
		assert.equal(blank(leaf), null, JSON.stringify(leaf));
	}
	// Inside a list the rule is not asked
	assert.equal(validateLeafValue({ type: 'array', item: { type: 'string', default: 'a', minLength: 1 } }, [''], true), null);
});

test('the form refuses stored empty text the save refuses', () => {
	const schema = { properties: [{ name: 'laneName', path: 'laneName', type: 'string', default: 'text', minLength: 1 }] } as unknown as Parameters<typeof validateConfig>[0];
	assert.deepEqual(validateConfig(schema, { laneName: '' }), [{ path: 'laneName', message: 'must be at least 1 characters' }]);
	assert.deepEqual(validateConfig(schema, {}), []);
	// A selector's value must name a branch
	assert.deepEqual(messages({ profile: '' }), ['profile: is set to "", which is not one of its options cloud, local']);
});

test('a null in a list is refused, naming its place', () => {
	const list = (item: Record<string, unknown> | undefined, value: unknown[]) => validateLeafValue({ type: 'array', ...(item && { item }) }, value, true);
	for (const item of [{ type: 'string' }, { type: 'integer' }, { type: 'object' }, { type: 'array', item: { type: 'string' } }, { properties: [{ name: 'topic', type: 'string' }] }]) {
		assert.equal(list(item, [null]), 'item 1 needs a value', JSON.stringify(item));
	}
	assert.equal(list({ type: 'string' }, ['a', undefined]), 'item 2 needs a value');
	// In an inner list, and in a list a row holds
	const words = { type: 'array', item: { type: 'string' } };
	assert.equal(list(words, [['a'], ['b', null]]), 'item 2, item 2 needs a value');
	assert.equal(list({ type: 'object', properties: [{ name: 'topics', ...words }, { name: 'note', type: 'string' }] }, [{ topics: ['a'] }, { topics: [null] }]), 'item 2, topics: item 1 needs a value');
	assert.equal(list({ type: 'object', properties: [{ name: 'topics', ...words }] }, [{ topics: null }, {}]), null);
	// In a group of fields inside a row, at any depth, and in the block of the branch a selector selects
	const group = { type: 'object', properties: [{ name: 'options', properties: [{ name: 'topics', ...words }, { name: 'more', properties: [{ name: 'tags', ...words }] }] }] };
	assert.equal(list(group, [{ options: { topics: [null] } }]), 'item 1, options, topics: item 1 needs a value');
	assert.equal(list(group, [{}, { options: { topics: ['a'], more: { tags: ['b', null] } } }]), 'item 2, options, more, tags: item 2 needs a value');
	for (const row of [{}, { options: null }, { options: {} }, { options: { topics: null, more: null } }, { options: { topics: ['a'] } }]) assert.equal(list(group, [row]), null, JSON.stringify(row));
	const choice = { type: 'object', properties: [{ name: 'mode', type: 'string', default: 'plain', enum: { plain: { properties: [{ name: 'topics', ...words }] }, other: { properties: [{ name: 'tags', ...words }] }, none: {} } }] };
	assert.equal(list(choice, [{ plain: { topics: [null] } }]), 'item 1, plain, topics: item 1 needs a value');
	assert.equal(list(choice, [{ mode: 'other', other: { tags: [null] } }]), 'item 1, other, tags: item 1 needs a value');
	for (const row of [{ mode: 'none' }, { mode: 'other' }, { mode: 'other', other: { tags: ['a'] } }]) assert.equal(list(choice, [row]), null, JSON.stringify(row));
	// A row's value that has no text form is no branch name: the check answers, whatever kind the field is
	const odd = { toString: null };
	for (const field of [{ type: 'object' }, { type: 'string' }, { ...choice.properties[0] }]) assert.equal(list({ type: 'object', properties: [{ ...field, name: 'payload' }] }, [{ payload: odd }]), null, JSON.stringify(field));
	// Items of no declared kind are not judged
	for (const item of [undefined, {}, { type: 'auto' }, { properties: [] }]) assert.equal(list(item, [null]), null);
	assert.equal(validateLeafValue({ type: 'array', item: { type: 'string' } }, null, true), null);
});

test('a value its pattern refuses is refused, in the words the engine refuses it with', () => {
	const leaf = { type: 'string', pattern: '^[A-Za-z0-9:_-]{0,127}:$' };
	// The pattern is named and the value never: it comes from the schema and is safe to show,
	// while a secret pasted into the wrong field must not be
	assert.equal(validateLeafValue(leaf, 'no-colon-at-the-end'), 'must have the form ^[A-Za-z0-9:_-]{0,127}:$');
	assert.equal(validateLeafValue(leaf, 'tenant:'), null);
	// Empty is absence, not a form problem; a ${...} value is checked as written, like any other
	assert.equal(validateLeafValue(leaf, ''), null);
	assert.equal(validateLeafValue(leaf, '${ROCKETRIDE_PREFIX}'), 'must have the form ^[A-Za-z0-9:_-]{0,127}:$');
});

test('the pattern is read with the u flag, so a character beyond the BMP is one character', () => {
	// `\u{...}` is only valid with the u flag: without it this pattern means something else
	// entirely and would not take the character it names
	const spelled = '^\\u{1F600}$';
	assert.equal(validateLeafValue({ type: 'string', pattern: spelled }, '\u{1F600}'), null);
	// Without the flag, `\u{1F600}` is read as a quantifier on 'u' instead, and this would pass
	assert.equal(validateLeafValue({ type: 'string', pattern: spelled }, 'u'), `must have the form ${spelled}`);
});

test('a length is counted in code points, as the engine counts it', () => {
	// 64 characters beyond the BMP are 128 UTF-16 units: counting units would refuse a name here
	// that the save takes, and the person would meet a form that will not submit a correct value
	const leaf = { type: 'string', maxLength: 65 };
	assert.equal(validateLeafValue(leaf, '@' + '\u{1F600}'.repeat(64)), null);
	assert.equal(validateLeafValue(leaf, '@' + '\u{1F600}'.repeat(65)), 'must be at most 65 characters');
	assert.equal(validateLeafValue(leaf, '@' + '中'.repeat(64)), null);
	assert.equal(validateLeafValue(leaf, '@' + '中'.repeat(65)), 'must be at most 65 characters');
});

test('a patterned leaf that names no maxLength is bounded before the search', () => {
	// A search costs time in the length of the value, and the value is whatever was typed. This
	// pattern would take a printable value of any length, so the limit is the only thing bounding
	// the work -- and the reason given is the length, which is the honest one.
	const leaf = { type: 'string', pattern: '^[ -~]*$' };
	assert.equal(validateLeafValue(leaf, 'a'.repeat(1024)), null);
	assert.equal(validateLeafValue(leaf, 'a'.repeat(1025)), 'must be at most 1024 characters');
	// With a maxLength of its own, that is the bound and the limit is never mentioned
	assert.equal(validateLeafValue({ ...leaf, maxLength: 24 }, 'a'.repeat(25)), 'must be at most 24 characters');
});

test('a leaf that says its form in words shows those words, not its pattern', () => {
	// A pattern is no answer to put under a field: the database nodes' is 737 characters. The
	// sentence is the engine's, word for word, so the two halves say the same thing.
	const leaf = { type: 'string', pattern: '^[a-z]+$', patternDescription: 'must be lower-case letters, nothing else' };
	assert.equal(validateLeafValue(leaf, 'NotLowerCase'), 'must be lower-case letters, nothing else');
	assert.equal(validateLeafValue(leaf, 'lowercase'), null);
	// Without a sentence, the pattern is still the fallback for a form short enough to read
	assert.equal(validateLeafValue({ type: 'string', pattern: '^[a-z]+$' }, 'X'), 'must have the form ^[a-z]+$');
});

test('a pattern that does not compile refuses nothing', () => {
	// The schema's defect, not the value's. A test over every pattern every node ships catches it
	// where it can be fixed, in both engines.
	assert.equal(validateLeafValue({ type: 'string', pattern: '^[a-z$' }, 'anything at all'), null);
});

// =============================================================================
// The resolver's root "type" rule, which the editors have to read the same way
// =============================================================================

test('a root type that only echoes the provider is tolerated, as the resolver tolerates it', () => {
	// The server's resolver skips a root `type` that is null, or exactly the component's own
	// provider, on a node whose settings declare no `type` of their own. Many saved pipelines carry
	// that echo, so marking it here made the canvas call a node misconfigured for a pipeline the
	// server runs. The echo is skipped, not rewritten: the editor neither adds it nor drops it.
	const stored = { profile: 'local', type: 'qdrant' };
	assert.deepEqual(validateConfig(QDRANT, { ...stored, type: null }, 'qdrant'), []);
	assert.deepEqual(validateConfig(QDRANT, stored, 'qdrant'), []);
	assert.deepEqual(stored, { profile: 'local', type: 'qdrant' });
});

test("another provider's name in a root type is still an unknown key", () => {
	// Tolerance is the echo and nothing else: a value naming some other component is the mistake
	// the unknown-key rule exists for, and the words are the resolver's own.
	assert.deepEqual(
		validateConfig(QDRANT, { profile: 'local', type: 'milvus' }, 'qdrant').map((problem) => `${problem.path}: ${problem.message}`),
		['type: unknown config key "type"']
	);
});

test('with no provider known, only a null root type is skipped', () => {
	// A caller that cannot name the component can still skip the null, which names nothing either
	assert.deepEqual(validateConfig(QDRANT, { profile: 'local', type: null }), []);
	assert.deepEqual(
		validateConfig(QDRANT, { profile: 'local', type: 'qdrant' }).map((problem) => problem.message),
		['unknown config key "type"']
	);
});

test("a node that declares its own type keeps it as a setting, echo or not", () => {
	// Sources declare `type` (their constant), and so does search_exa (its search mode). A declared
	// name never reaches the tolerance: it is read and checked as the node's own leaf, so a value
	// outside its options is still reported, by the leaf rules, even when it equals the provider.
	const source = {
		properties: [
			{ name: 'type', type: 'string', required: true, enum: [['Source', 'Source']], path: 'type' },
			{ name: 'maxEdge', type: 'integer', default: 1024, minimum: 256, maximum: 4096, path: 'maxEdge' },
		],
	};
	assert.deepEqual(validateConfig(source, { type: 'Source' }, 'webhook'), []);
	assert.deepEqual(
		validateConfig(source, { type: 'webhook' }, 'webhook').map((problem) => `${problem.path}: ${problem.message}`),
		['type: must be one of Source']
	);
	// And null is a missing required value here, not a tolerated echo
	assert.deepEqual(
		validateConfig(source, { type: null }, 'webhook').map((problem) => `${problem.path}: ${problem.message}`),
		['type: is required']
	);
});

test('a value stored on a constant is refused unless it is the constant, as the engine refuses it', () => {
	// llm_openai's shape: a constant on a selector branch, and the root type constant
	const llm = {
		properties: [
			{ name: 'type', type: 'constant', default: 'rocketride.llm_openai', path: 'type' },
			{
				name: 'model',
				type: 'string',
				default: 'gpt-4o',
				path: 'model',
				enum: {
					'gpt-4o': { properties: [{ name: 'modelTotalTokens', type: 'constant', default: 128000, path: 'gpt-4o.modelTotalTokens' }, { name: 'reasoning', type: 'constant', default: true, path: 'gpt-4o.reasoning' }] },
					custom: { properties: [{ name: 'tokens', type: 'integer', default: 1, path: 'custom.tokens' }] },
				},
			},
			{ name: 'topics', type: 'constant', default: [], path: 'topics' },
			{ name: 'shape', type: 'constant', default: { a: 1 }, path: 'shape' },
		],
	};
	const problems = (config: Record<string, unknown>) => validateConfig(llm, config).map((problem) => `${problem.path}: ${problem.message}`);

	// Nothing stored, or the constant itself, passes; so does any key under a branch not selected
	for (const config of [{}, { 'gpt-4o': { modelTotalTokens: 128000 } }, { 'gpt-4o': { modelTotalTokens: null, reasoning: true } }, { type: 'rocketride.llm_openai', topics: [] }, { model: 'custom', 'gpt-4o': { modelTotalTokens: 5 } }]) {
		assert.deepEqual(problems(config), [], JSON.stringify(config));
	}
	// Anything else is refused, naming the constant and never the stored value
	assert.deepEqual(problems({ 'gpt-4o': { modelTotalTokens: 5 } }), ['gpt-4o.modelTotalTokens: is fixed by the node at 128000 and cannot be set; remove it']);
	assert.deepEqual(problems({ 'gpt-4o': { modelTotalTokens: 'lots' } }), ['gpt-4o.modelTotalTokens: is fixed by the node at 128000 and cannot be set; remove it']);
	assert.deepEqual(problems({ 'gpt-4o': { reasoning: 1 } }), ['gpt-4o.reasoning: is fixed by the node at true and cannot be set; remove it']);
	// The root type is the engine's key, which the pipeline's own checks judge
	assert.deepEqual(problems({ type: 'webhook' }), []);
	assert.deepEqual(problems({ topics: ['x'] }), ['topics: is fixed by the node at [] and cannot be set; remove it']);
	assert.deepEqual(problems({ shape: { a: 1 } }), []);
	assert.deepEqual(problems({ shape: { a: 1, b: 2 } }), ['shape: is fixed by the node at {"a":1} and cannot be set; remove it']);
	assert.deepEqual(problems({ shape: {} }), ['shape: is fixed by the node at {"a":1} and cannot be set; remove it']);
	// A list of constants: each element is held to the constant, as the engine holds it
	const listed = { type: 'array', item: { type: 'constant', default: 'v1' } };
	assert.equal(validateLeafValue(listed, ['v1', null, 'v1']), null);
	assert.equal(validateLeafValue(listed, ['v1', 'v2']), 'item 2 is fixed by the node at "v1" and cannot be set; remove it');
	// A list of lists recurses into its own item, as the engine does (before: never checked here)
	const nested = { type: 'array', item: { type: 'array', item: { type: 'constant', default: 'v1' } } };
	assert.equal(validateLeafValue(nested, [['v1'], [], ['v1', null]]), null);
	assert.equal(validateLeafValue(nested, [['v1'], ['v1', 'v2']]), 'item 2 item 2 is fixed by the node at "v1" and cannot be set; remove it');
	assert.equal(validateLeafValue({ type: 'array', item: { type: 'array', item: { type: 'integer', minimum: 0 } } }, [[1], [2, -1]]), 'item 2 item 2 must be >= 0');
	assert.notEqual(validateLeafValue(nested, ['v1']), null);
	// The fields of a list's rows are still left to the engine
	assert.equal(validateLeafValue({ type: 'array', item: { type: 'object', properties: [{ name: 'v', type: 'constant', default: 'v1' }] } }, [{ v: 'v2' }]), null);
	// A stored member is matched by its own keys only: "__proto__" read from JSON is not the constant's prototype
	assert.deepEqual(problems({ shape: JSON.parse('{"__proto__": {}}') }), ['shape: is fixed by the node at {"a":1} and cannot be set; remove it']);
	assert.deepEqual(problems({ shape: JSON.parse('{"toString": 1}') }), ['shape: is fixed by the node at {"a":1} and cannot be set; remove it']);
});
