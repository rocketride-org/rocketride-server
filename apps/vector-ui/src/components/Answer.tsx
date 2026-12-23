// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Answer: one answer as Markdown, or as plain text when it cannot be
 * formatted. Deeply nested Markdown overflows the renderer's stack, and an
 * error nobody catches here replaces the whole app.
 */

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { MarkdownRenderer } from 'shell';

const styles = {
	plain: { whiteSpace: 'pre-wrap' } as CSSProperties,
	note: { marginBottom: 8 } as CSSProperties,
};

/** Shows `fallback` once drawing its children has failed. */
class Contained extends React.Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
	override state = { failed: false };

	static getDerivedStateFromError(): { failed: boolean } {
		return { failed: true };
	}

	override render(): ReactNode {
		return this.state.failed ? this.props.fallback : this.props.children;
	}
}

/**
 * A line opening more than 100 quotes and lists inside each other. The
 * renderer still draws a couple of thousand, but that many nested elements
 * crash the browser's tab, which nothing on the page can catch.
 */
const TOO_DEEP = /^(?:[ \t]*(?:>|(?:[-*+]|\d{1,9}[.)])[ \t])){101}/m;

/**
 * One answer. A model wrote it from stored documents: untrusted loads no image and runs no HTML.
 *
 * @param props.content - Its Markdown.
 */
const Answer: React.FC<{ content: string }> = ({ content }) => {
	const plain = (
		<>
			<div style={styles.note}>This answer could not be formatted, so it is shown as plain text.</div>
			<div style={styles.plain}>{content}</div>
		</>
	);
	if (TOO_DEEP.test(content)) return plain;
	// Keyed by the text, so the next answer in this place is tried afresh.
	return <Contained key={content} fallback={plain}><MarkdownRenderer untrusted content={content} /></Contained>;
};

export default Answer;
