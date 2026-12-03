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

/**
 * ConnectionTestView — what a connection's test came to, beside the "Test
 * connection" verb: a pass with the provider's words, a failure as an error,
 * or, for a type with no test yet, a neutral note (not an error: nothing was
 * found wrong with it).
 */

import { CSSProperties, ReactElement } from 'react';
import { Banner } from '../../components/banner/Banner';
import { StatusDot } from '../../components/status-badge/StatusBadge';
import { commonStyles } from '../../themes/styles';

import type { IConnectionTestResult } from './api';
import { connectionTestOutcome } from './connectionForm';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	muted: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// A pass: a status dot and the provider's words.
	result: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		fontSize: 13,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link ConnectionTestView}. */
export interface IConnectionTestViewProps {
	/** The connection type's display word. */
	typeLabel: string;
	/** What the test returned. */
	result: IConnectionTestResult;
}

/**
 * Draws a test's outcome.
 *
 * @param props - {@link IConnectionTestViewProps}.
 * @returns The outcome.
 */
export function ConnectionTestView({ typeLabel, result }: IConnectionTestViewProps): ReactElement {
	switch (connectionTestOutcome(result)) {
		case 'unavailable':
			// No test to run: the server's reason when it gave one, in muted words
			return (
				<div style={styles.muted} role="status">
					{result.message || `Testing is not available for ${typeLabel} yet.`}
				</div>
			);
		case 'passed':
			return (
				<div style={styles.result} role="status">
					<StatusDot variant="success" />
					<span>{result.message || 'The test passed.'}</span>
				</div>
			);
		default:
			// The provider refused it: an error, with its words when it gave some
			return <Banner variant="error">{result.message ? `The test failed: ${result.message}` : 'The test failed.'}</Banner>;
	}
}
