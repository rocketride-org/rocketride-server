// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The syntax highlighter, in a file of its own so that it downloads with the
 * first code block instead of with the shell. Import it only through
 * MarkdownRenderer's lazy `CodeHighlighter`.
 */

import React from 'react';
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter';
import { oneDark } from 'react-syntax-highlighter/dist/esm/styles/prism';

export interface CodeHighlighterProps {
	code: string;
	lang: string;
	fontSize: number | string;
}

const CodeHighlighter: React.FC<CodeHighlighterProps> = ({ code, lang, fontSize }) => (
	<SyntaxHighlighter style={oneDark} language={lang} PreTag="div" customStyle={{ margin: 0, borderRadius: 6, fontSize }}>
		{code}
	</SyntaxHighlighter>
);

export default CodeHighlighter;
