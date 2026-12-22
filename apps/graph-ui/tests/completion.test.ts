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
// CYPHER COMPLETION — what the editor offers at the caret
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type * as MonacoNS from 'monaco-editor';
import { COMPLETION_EDITOR_OPTIONS, completionContextCount, ensureCypherCompletion, setCompletionContext } from '../src/components/completionProvider';
import { suggestAt } from '../src/cypher/completion';
import type { ICompletionModel } from '../src/cypher/completion';
import { parseSchema } from '../src/graph/schemaView';

/** A get_schema answer as the graph base renders it: one relationships entry per (type, start, end). */
const ANSWER = {
	labels: ['Person', 'Movie', 'Old Film', 'we`ird', 'Person'],
	nodes: { Person: [{ property: 'name', type: 'STRING' }, { property: 'first name', type: 'STRING' }], Movie: [{ property: 'title', type: 'STRING' }] },
	relationships: [{ type: 'ACTED_IN', start: 'Person', end: 'Movie' }, { type: 'ACTED_IN', start: 'Person', end: 'Old Film' }, { type: 'LIKES', start: 'Person', end: 'Movie' }, { type: 'LIKES', start: 'Person', end: 'Movie' }],
};

const model = (dialect: ICompletionModel['dialect'], answer: unknown = ANSWER): ICompletionModel => ({ schema: parseSchema(answer), dialect });
const NEO = model('neo4j');
const labels = (m: ICompletionModel, before: string, explicit = false): string[] => suggestAt(m, before, explicit).map((c) => c.label);
const inserts = (m: ICompletionModel, before: string): string[] => suggestAt(m, before, false).map((c) => c.insertText);

describe('parseSchema', () => {
	it('reads labels, their properties and the relationship types once each', () => {
		const view = parseSchema(ANSWER);
		assert.deepEqual(view.labels.map((l) => l.name), ['Person', 'Movie', 'Old Film', 'we`ird']);
		assert.deepEqual(view.labels[0].properties, [{ name: 'name', type: 'STRING' }, { name: 'first name', type: 'STRING' }]);
		assert.deepEqual(view.relationshipTypes, [{ type: 'ACTED_IN', ends: ['Person -> Movie', 'Person -> Old Film'] }, { type: 'LIKES', ends: ['Person -> Movie'] }]);
	});

	it('never throws on an answer of another shape', () => {
		for (const junk of [null, 'x', [], { labels: 'Person' }, { labels: [1, ''], nodes: [], relationships: [{ type: 2 }, null] }]) assert.deepEqual(parseSchema(junk), { labels: [], relationshipTypes: [], relationshipRows: 0 });
	});
});

describe('suggestAt', () => {
	it('offers the schema labels after `:` in a node pattern', () => {
		const checks = ['MATCH (n) WHERE n:', 'CALL { MATCH (n) WHERE n:', 'MATCH (n) WHERE EXISTS { MATCH (n) WHERE n:', 'MATCH (n:Person) RETURN [x IN [n] WHERE x:'];
		for (const before of ['MATCH (n:', 'MATCH (:', 'MATCH (n:Person)-->(m:Mo', 'MATCH (n:Person&', 'MATCH (n:Person|', ...checks]) assert.deepEqual(labels(NEO, before), ['Person', 'Movie', 'Old Film', 'we`ird'], before);
	});

	it('offers the relationship types after `:` or `|` in a relationship pattern', () => {
		for (const before of ['MATCH (a)-[r:', 'MATCH (a)<-[:ACTED_IN|']) assert.deepEqual(labels(NEO, before), ['ACTED_IN', 'LIKES'], before);
	});

	it('quotes a name as the engine needs, and skips one it cannot take', () => {
		assert.deepEqual(inserts(NEO, 'MATCH (n:'), ['Person', 'Movie', '`Old Film`', '`we``ird`']);
		assert.deepEqual(inserts(model('falkordb'), 'MATCH (n:'), ['Person', 'Movie', '`Old Film`']);
		assert.deepEqual(inserts(model('age'), 'MATCH (n:'), ['Person', 'Movie']);
		assert.deepEqual(inserts(model('neo4j', { labels: ['a\nb', '\ud800', 'a b'.repeat(167), 'ok'] }), 'MATCH (n:'), ['ok']);
	});

	it('offers the properties of the variable\'s label after `var.`', () => {
		assert.deepEqual(inserts(NEO, 'MATCH (p:Person) WHERE p.'), ['`first name`', 'name']);
		assert.deepEqual(inserts(model('age'), 'MATCH (p:Person) WHERE p.'), ['name']);
		assert.deepEqual(labels(NEO, 'MATCH (p:Person)--(m:Movie) RETURN m.ti'), ['title']);
		// An unbound variable gets every key; a relationship variable (typed or not) or a namespace gets none.
		assert.deepEqual(labels(NEO, 'MATCH (x) RETURN x.'), ['first name', 'name', 'title']);
		for (const before of ['MATCH ()-[r:LIKES]->() RETURN r.', 'MATCH (n)-[r]->(m) WHERE r.', 'CALL db.', 'MATCH (a)-[r:LIKES&', 'MATCH (p:Person) RETURN p.name.']) assert.deepEqual(labels(NEO, before), [], before);
		// `|` alternatives are a union, as `:` and `&` are.
		const abc = model('neo4j', { labels: ['A', 'B', 'C'], nodes: { A: [{ property: 'a' }], B: [{ property: 'b' }], C: [{ property: 'c' }] } });
		for (const before of ['MATCH (n:A|B) RETURN n.', 'MATCH (n:A&B) RETURN n.', 'MATCH (n:A:B) RETURN n.']) assert.deepEqual(labels(abc, before), ['a', 'b'], before);
	});

	it('offers nothing inside a string, a comment or an open quoted name', () => {
		for (const before of ["RETURN '(n:", 'RETURN "x.', 'MATCH (n: // x', 'MATCH (n: /* x', 'MATCH (`a:', 'RETURN {a:', 'MATCH (n {a: 1, b:']) assert.deepEqual(labels(NEO, before, true), [], before);
		assert.deepEqual(labels(NEO, "MATCH (n {name: ':'}) MATCH (m:"), ['Person', 'Movie', 'Old Film', 'we`ird']);
		assert.deepEqual(labels(NEO, 'MATCH /* (x) */ (n:'), ['Person', 'Movie', 'Old Film', 'we`ird']);
	});

	it('offers clause words only on an explicit request: at a statement start or after a finished expression', () => {
		for (const before of ['', 'MATCH (n) RETURN n; ']) assert.deepEqual(labels(NEO, before, true), ['MATCH', 'OPTIONAL MATCH', 'WITH', 'UNWIND', 'RETURN', 'CALL'], before);
		assert.deepEqual(suggestAt({ schema: null, dialect: 'neo4j' }, 'MATCH (n:', true), []);
		for (const [before, word] of [['MATCH (n) RE', 'RETURN'], ["MATCH (n) WHERE n.name = 'x' A", 'AND'], ['MATCH (n) RETURN n.name L', 'LIMIT']]) assert.ok(labels(NEO, before, true).includes(word), before);
		// While typing, none: Enter must not rewrite the word (END to ENDS WITH).
		for (const before of ['', 'MATCH (n) RE', "MATCH (n) WHERE n.name = 'x' A", 'RETURN CASE WHEN n.x THEN 1 ELSE 0 END']) assert.deepEqual(labels(NEO, before), [], before);
		for (const before of ["MATCH (n) WHERE n.name = 'x' AND n", 'MATCH (n', 'MATCH (a)-[r', 'RETURN n, m']) assert.deepEqual(labels(NEO, before, true), [], before);
	});
});

/** A Monaco namespace with only what the provider touches; it counts registrations. */
function fakeMonaco(): { monaco: typeof MonacoNS; providers: MonacoNS.languages.CompletionItemProvider[] } {
	const providers: MonacoNS.languages.CompletionItemProvider[] = [];
	const languages = {
		CompletionItemKind: { Struct: 1, Reference: 2, Field: 3, Keyword: 4 },
		CompletionTriggerKind: { Invoke: 0, TriggerCharacter: 1 },
		registerCompletionItemProvider: (language: string, provider: MonacoNS.languages.CompletionItemProvider) => {
			assert.equal(language, 'cypher');
			providers.push(provider);
			return { dispose: () => undefined };
		},
	};
	return { monaco: { languages } as unknown as typeof MonacoNS, providers };
}

/** The labels the provider answers for an editor model whose whole text is `text`, caret at the end (`:` typed, or Ctrl+Space). */
function provide(provider: MonacoNS.languages.CompletionItemProvider, uri: string, text: string, triggerKind = 1): string[] {
	const word = { startColumn: text.length + 1, endColumn: text.length + 1, word: '' };
	const textModel = { uri: { toString: () => uri }, getValue: () => text, getOffsetAt: () => text.length, getWordUntilPosition: () => word };
	const position = { lineNumber: 1, column: text.length + 1 };
	const list = provider.provideCompletionItems(textModel as never, position as never, { triggerKind } as never, {} as never) as MonacoNS.languages.CompletionList;
	return list.suggestions.map((s) => String(s.label));
}

describe('ensureCypherCompletion', () => {
	it('registers once per namespace and answers each editor from its own schema', () => {
		const { monaco, providers } = fakeMonaco();
		for (let i = 0; i < 2; i++) ensureCypherCompletion(monaco);
		assert.equal(providers.length, 1);
		assert.deepEqual(providers[0].triggerCharacters, [':', '.', '|', '&']);
		// Clause words stay off the typing path only with these options (Monaco sends Invoke for both).
		assert.deepEqual(COMPLETION_EDITOR_OPTIONS, { quickSuggestions: false, suggest: { selectionMode: 'whenTriggerCharacter' } });
		setCompletionContext('inmemory://a', model('neo4j', { labels: ['Person'] }));
		setCompletionContext('inmemory://b', model('neo4j', { labels: ['Account'] }));
		assert.deepEqual(provide(providers[0], 'inmemory://a', 'MATCH (n:'), ['Person']);
		assert.deepEqual(provide(providers[0], 'inmemory://b', 'MATCH (n:'), ['Account']);
		setCompletionContext('inmemory://a', model('neo4j', { labels: ['Person', 'Company'] }));
		assert.deepEqual(provide(providers[0], 'inmemory://a', 'MATCH (n:'), ['Person', 'Company']);
		assert.ok(provide(providers[0], 'inmemory://b', 'MATCH (n) RE', 0).includes('RETURN'));
		assert.deepEqual(provide(providers[0], 'inmemory://b', 'MATCH (n) RE'), []);
		for (const uri of ['inmemory://a', 'inmemory://b']) setCompletionContext(uri, null);
		assert.equal(completionContextCount(), 0);
		assert.deepEqual(provide(providers[0], 'inmemory://a', 'MATCH (n:'), []);
	});
});
