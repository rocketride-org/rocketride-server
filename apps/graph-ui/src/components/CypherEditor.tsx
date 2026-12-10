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
// because its offsets point into the text that was sent.
// =============================================================================

import React, { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import type { CSSProperties } from 'react';
import type * as MonacoNS from 'monaco-editor';
import { MonacoEditor } from 'shared/components/monaco';
import type { Monaco } from 'shared/components/monaco';
import { markRange } from '../graph/errorPosition';
import type { IFailureMark } from '../graph/errorPosition';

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
};

/**
 * Underlines a failure as an error marker and puts the caret where it says, or
 * clears the marker when there is none (the caret then stays where it is).
 *
 * @param editor - The editor showing the query.
 * @param monaco - The Monaco namespace the editor was made with.
 * @param mark - The failure to mark, or null for none.
 */
export function showFailureMark(editor: MonacoNS.editor.ICodeEditor, monaco: Monaco, mark: CypherMark | null): void {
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
	editor.focus();
}

/**
 * The Cypher editor of a query frame.
 *
 * @param props - See {@link CypherEditorProps}.
 */
export const CypherEditor: React.FC<CypherEditorProps> = ({ value, onChange, onRun, mark }) => {
	const editorRef = useRef<MonacoNS.editor.IStandaloneCodeEditor | null>(null);
	const monacoRef = useRef<Monaco | null>(null);
	// Latest props for the once-registered run action and the async mount.
	const onRunRef = useRef(onRun);
	const markRef = useRef(mark);
	useLayoutEffect(() => {
		onRunRef.current = onRun;
		markRef.current = mark;
	}, [onRun, mark]);

	const showMark = useCallback(() => {
		const editor = editorRef.current;
		const monaco = monacoRef.current;
		if (editor && monaco) showFailureMark(editor, monaco, markRef.current);
	}, []);

	useEffect(() => { showMark(); }, [mark, showMark]);

	// Monaco keeps markers per URI in its marker service, outside the model, so they are dropped on unmount.
	useEffect(() => () => {
		const model = editorRef.current?.getModel();
		if (model && !model.isDisposed()) monacoRef.current?.editor.setModelMarkers(model, MARKER_OWNER, []);
	}, []);

	const handleMount = useCallback((editor: MonacoNS.editor.IStandaloneCodeEditor, monaco: Monaco) => {
		editorRef.current = editor;
		monacoRef.current = monaco;
		editor.addAction({
			id: 'graph-ui.run',
			label: 'Run Query',
			keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter],
			run: () => { onRunRef.current(); },
		});
		// A mark that landed before Monaco loaded.
		showMark();
	}, [showMark]);

	return (
		<div style={styles.frame}>
			<MonacoEditor value={value} language="cypher" onChange={onChange} onMount={handleMount} options={OPTIONS} />
		</div>
	);
};
