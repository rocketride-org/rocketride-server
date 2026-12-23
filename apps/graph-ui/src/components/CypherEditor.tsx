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
// CYPHER EDITOR — the shared Monaco editor in Monaco's own `cypher` mode
// =============================================================================
//
// Ctrl/Cmd+Enter runs. A mark underlines a failure as an error marker and puts
// the caret where it says; the caller clears it (null) on an edit or a new run,
// because its offsets point into the text that was sent. Completion offers the
// connection's labels, relationship types and properties (completionProvider.ts).
// =============================================================================

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import type * as MonacoNS from 'monaco-editor';
import { MonacoEditor } from 'shared/components/monaco';
import type { Monaco } from 'shared/components/monaco';
import type { ICompletionModel } from '../cypher/completion';
import { markRange } from '../graph/errorPosition';
import type { IFailureMark } from '../graph/errorPosition';
import { COMPLETION_EDITOR_OPTIONS, ensureCypherCompletion, setCompletionContext } from './completionProvider';

/** A failure to mark: offsets into the editor text, and the sentence shown on hover. */
export type CypherMark = IFailureMark;

/** Props for the {@link CypherEditor} component. */
export interface CypherEditorProps {
	value: string;
	onChange: (value: string) => void;
	/** Fired on Ctrl/Cmd+Enter. */
	onRun: () => void;
	/** The failure to mark, or null for none. */
	mark: CypherMark | null;
	/** What completion offers: this editor's connection schema and engine; none when null or absent. */
	completion?: ICompletionModel | null;
}

const MARKER_OWNER = 'graph-ui';

const styles = {
	frame: {
		display: 'flex',
		flexShrink: 0,
		height: 160,
		minHeight: 96,
		resize: 'vertical',
		overflow: 'hidden',
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
	} as CSSProperties,
};

const OPTIONS: MonacoNS.editor.IStandaloneEditorConstructionOptions = {
	ariaLabel: 'Cypher query',
	minimap: { enabled: false },
	fontSize: 13,
	lineNumbersMinChars: 3,
	scrollBeyondLastLine: false,
	automaticLayout: true,
	wordWrap: 'on',
	// Suggestions open on `:` `.` `|` `&` and Ctrl+Space only; see COMPLETION_EDITOR_OPTIONS.
	...COMPLETION_EDITOR_OPTIONS,
};

/**
 * Underlines a failure as an error marker and puts the caret where it says, or
 * clears the marker when there is none (the caret then stays where it is).
 *
 * @param editor - The editor showing the query.
 * @param monaco - The Monaco namespace the editor was made with.
 * @param mark - The failure to mark, or null for none.
 * @param focus - Whether to focus the editor at the caret.
 */
export function showFailureMark(editor: MonacoNS.editor.ICodeEditor, monaco: Monaco, mark: CypherMark | null, focus = true): void {
	const model = editor.getModel();
	if (!model) return;
	if (!mark) {
		monaco.editor.setModelMarkers(model, MARKER_OWNER, []);
		return;
	}
	const [from, to, at] = markRange(mark, model.getValueLength());
	const start = model.getPositionAt(from);
	const end = model.getPositionAt(to);
	monaco.editor.setModelMarkers(model, MARKER_OWNER, [{
		severity: monaco.MarkerSeverity.Error,
		message: mark.message,
		startLineNumber: start.lineNumber,
		startColumn: start.column,
		endLineNumber: end.lineNumber,
		endColumn: end.column,
	}]);
	const caret = model.getPositionAt(at);
	editor.setPosition(caret);
	editor.revealPositionInCenterIfOutsideViewport(caret);
	if (focus) editor.focus();
}

/**
 * The Cypher editor of a query frame.
 *
 * @param props - See {@link CypherEditorProps}.
 */
export const CypherEditor: React.FC<CypherEditorProps> = ({ value, onChange, onRun, mark, completion = null }) => {
	const editorRef = useRef<MonacoNS.editor.IStandaloneCodeEditor | null>(null);
	const monacoRef = useRef<Monaco | null>(null);
	// Latest props for the once-registered run action and the async mount.
	const onRunRef = useRef(onRun);
	const markRef = useRef(mark);
	const completionRef = useRef(completion);
	useLayoutEffect(() => {
		onRunRef.current = onRun;
		markRef.current = mark;
		completionRef.current = completion;
	}, [onRun, mark, completion]);
	// State, not only a ref: the editor mounts asynchronously, and the effect below must re-run once it has.
	const [modelUri, setModelUri] = useState<string | null>(null);
	const modelUriRef = useRef<string | null>(null);

	useEffect(() => {
		if (modelUri) setCompletionContext(modelUri, completion);
	}, [modelUri, completion]);

	const showMark = useCallback((focus = true) => {
		const editor = editorRef.current;
		const monaco = monacoRef.current;
		if (editor && monaco) showFailureMark(editor, monaco, markRef.current, focus);
	}, []);

	useEffect(() => { showMark(); }, [mark, showMark]);

	// Monaco keeps markers per URI in its marker service, outside the model, so they are dropped on unmount.
	// A closed frame's completion entry goes with it.
	useEffect(() => () => {
		const model = editorRef.current?.getModel();
		if (model && !model.isDisposed()) monacoRef.current?.editor.setModelMarkers(model, MARKER_OWNER, []);
		if (modelUriRef.current) setCompletionContext(modelUriRef.current, null);
	}, []);

	const handleMount = useCallback((editor: MonacoNS.editor.IStandaloneCodeEditor, monaco: Monaco) => {
		editorRef.current = editor;
		monacoRef.current = monaco;
		const uri = editor.getModel()?.uri.toString() ?? null;
		modelUriRef.current = uri;
		setModelUri(uri);
		// Published now too: the state lands a render later, and a fast typist can open suggestions before then.
		if (uri) setCompletionContext(uri, completionRef.current);
		editor.addAction({
			id: 'graph-ui.run',
			label: 'Run Query',
			keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter],
			run: () => { onRunRef.current(); },
		});
		// A mark that landed before Monaco loaded, or was kept while the query tab was hidden; unfocused, so showing a tab leaves focus on the tab strip.
		showMark(false);
	}, [showMark]);

	return (
		<div style={styles.frame}>
			<MonacoEditor value={value} language="cypher" onChange={onChange} beforeMount={ensureCypherCompletion} onMount={handleMount} options={OPTIONS} />
		</div>
	);
};
