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
// CYPHER COMPLETION PROVIDER — one per Monaco namespace
// =============================================================================
//
// `registerCompletionItemProvider` is global to a language id, and every open
// frame has its own editor. One provider per editor would show each suggestion
// once per editor, so ONE is registered per Monaco namespace for the module's
// lifetime (as SqlEditor does), and what varies per editor (its connection's
// schema and engine) is looked up by the editor model's URI, in a map each
// editor adds to on mount and removes from on unmount.
//
// Kept apart from CypherEditor so the registration is tested without Monaco.
// =============================================================================

import type * as MonacoNS from 'monaco-editor';
import { suggestAt } from '../cypher/completion';
import type { CandidateKind, ICompletionModel } from '../cypher/completion';

/**
 * Editor options the provider relies on. Monaco asks a provider with the Invoke kind both on Ctrl+Space and
 * while a word is typed, so clause words stay off the typing path only while quick suggestions are off. A list
 * reopened mid-word inside an automatic session then shows with nothing selected, so Enter does not accept it.
 */
export const COMPLETION_EDITOR_OPTIONS = {
	quickSuggestions: false,
	suggest: { selectionMode: 'whenTriggerCharacter' },
} as const satisfies MonacoNS.editor.IEditorOptions;

/** Per-editor completion state, keyed by the editor model's URI. */
const contexts = new Map<string, ICompletionModel>();

/** The Monaco namespaces the provider is registered on. */
const registered = new WeakSet<object>();

/**
 * Set or clear what an editor's suggestions are made from.
 *
 * @param uri - The editor model's URI.
 * @param model - The schema and engine, or null to remove the editor's entry.
 */
export function setCompletionContext(uri: string, model: ICompletionModel | null): void {
	if (model === null) contexts.delete(uri);
	else contexts.set(uri, model);
}

/**
 * How many editors have an entry (a closed frame leaves none).
 *
 * @returns The number of entries.
 */
export function completionContextCount(): number {
	return contexts.size;
}

/**
 * The Monaco item kind for a suggestion.
 *
 * @param monaco - The Monaco namespace.
 * @param kind - The suggestion's kind.
 * @returns The item kind.
 */
function itemKind(monaco: typeof MonacoNS, kind: CandidateKind): MonacoNS.languages.CompletionItemKind {
	const kinds = monaco.languages.CompletionItemKind;
	if (kind === 'label') return kinds.Struct;
	if (kind === 'type') return kinds.Reference;
	if (kind === 'property') return kinds.Field;
	return kinds.Keyword;
}

/**
 * Register the Cypher provider on a Monaco namespace, once. It triggers on `:`,
 * `|`, `&` (labels and types) and `.` (properties); clause words come only from
 * an explicit request (Ctrl+Space). It is never disposed: disposing it when one
 * frame closes would break every other frame.
 *
 * @param monaco - The Monaco namespace.
 */
export function ensureCypherCompletion(monaco: typeof MonacoNS): void {
	if (registered.has(monaco)) return;
	registered.add(monaco);
	monaco.languages.registerCompletionItemProvider('cypher', {
		triggerCharacters: [':', '.', '|', '&'],
		provideCompletionItems: (model, position, completionContext) => {
			const context = contexts.get(model.uri.toString());
			if (!context) return { suggestions: [] };
			const word = model.getWordUntilPosition(position);
			// Replace the word being typed, so accepting does not leave its first letters in front.
			const range: MonacoNS.IRange = { startLineNumber: position.lineNumber, endLineNumber: position.lineNumber, startColumn: word.startColumn, endColumn: word.endColumn };
			const before = model.getValue().slice(0, model.getOffsetAt(position));
			// Invoke is Ctrl+Space: CypherEditor turns quick suggestions off, so typing a word opens nothing.
			const explicit = completionContext.triggerKind === monaco.languages.CompletionTriggerKind.Invoke;
			return {
				suggestions: suggestAt(context, before, explicit).map((candidate) => ({
					label: candidate.label,
					kind: itemKind(monaco, candidate.kind),
					detail: candidate.detail,
					sortText: candidate.sortText,
					insertText: candidate.insertText,
					range,
				})),
			};
		},
	});
}
