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

// =============================================================================
// PUBLISH NOTICES — what the conversion said of a version just published
// =============================================================================

import React from 'react';
import { Banner, Button } from 'shell';

import type { IPublishOutcome } from '../../ops/pipelineOps';

/**
 * The messages a publish's outcome carries for the panel to show.
 *
 * @param outcome - What the host's publish answered, or nothing (a host that answers no notices).
 * @returns The messages, in order; empty when there are none.
 */
export function publishNoticesOf(outcome: IPublishOutcome | void): string[] {
	const conversion = outcome ? outcome.conversion : undefined;
	return Array.isArray(conversion) ? conversion.map((notice) => notice.message) : [];
}

/** Props of {@link PublishNotices}. */
export interface IPublishNoticesProps {
	/** The messages to show; nothing is drawn when there are none. */
	notices: readonly string[];
	/** Dismiss the notices. */
	onDismiss: () => void;
}

/**
 * The conversion's notices for the version just published, in a warning banner, until dismissed.
 *
 * Each message is shown as text, as the server wrote it.
 *
 * @param props - The notices and the dismiss handler.
 * @returns The banner, or nothing when there are no notices.
 */
export const PublishNotices: React.FC<IPublishNoticesProps> = ({ notices, onDismiss }) => {
	if (notices.length === 0) return null;
	return (
		<div style={{ marginTop: 10 }}>
			<Banner variant="warning">
				{/* A raw list: the shell has no plain list control */}
				<ul style={{ margin: 0, paddingLeft: 18 }}>
					{notices.map((message, index) => (
						<li key={`${index}:${message}`}>{message}</li>
					))}
				</ul>
				<div style={{ marginTop: 8 }}>
					<Button variant="ghost" small onClick={onDismiss}>
						Dismiss
					</Button>
				</div>
			</Banner>
		</div>
	);
};
