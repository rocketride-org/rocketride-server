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
// SCOPE LOSS NOTICE — what a workspace switch could not keep (F62)
// =============================================================================

/**
 * The notice a scope switch that lost unsaved buffers leaves over the
 * workspace: the shell's Banner (warning) naming the files, with a Dismiss
 * Button. It stays inside the viewport whatever the paths are: the message
 * shrinks, breaks long path segments and scrolls when it is taller than the
 * window, and the Dismiss button keeps its place.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button } from 'shell';

import { scopeSwitchLossMessage } from './vfs/workspace';
import type { ScopeSwitchLoss } from './vfs/workspace';

/** The notice's layout: over the bottom right of the workspace, above the status bar, never wider than the viewport. */
export const SCOPE_LOSS_STYLES: Record<'notice' | 'row' | 'message' | 'action', CSSProperties> = {
	notice: {
		position: 'fixed',
		right: 16,
		bottom: 40,
		zIndex: 1000,
		maxWidth: 'min(560px, calc(100vw - 32px))',
		maxHeight: 'calc(100vh - 56px)',
		boxSizing: 'border-box',
	},
	row: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 12,
		minWidth: 0,
	},
	message: {
		flex: 1,
		minWidth: 0,
		overflowWrap: 'anywhere',
		// A tall list scrolls inside the message; the Dismiss button beside it stays on screen. At a very
		// short window the message still shows about three lines rather than none
		maxHeight: 'max(calc(100vh - 120px), 4.5em)',
		overflowY: 'auto',
	},
	action: {
		flexShrink: 0,
	},
};

/** Props for {@link ScopeLossNotice}. */
export interface IScopeLossNoticeProps {
	/** What the switches lost and the person has not dismissed; null draws nothing. */
	loss: ScopeSwitchLoss | null;
	/** The person dismissed the notice showing `loss`. */
	onDismiss: (shown: ScopeSwitchLoss) => void;
}

/**
 * The scope-switch loss notice.
 *
 * @param props - {@link IScopeLossNoticeProps}.
 * @returns The notice, or null when nothing is lost.
 */
export function ScopeLossNotice({ loss, onDismiss }: IScopeLossNoticeProps): React.ReactElement | null {
	if (!loss) return null;
	return (
		<div style={SCOPE_LOSS_STYLES.notice} role="alert">
			<Banner variant="warning">
				<div style={SCOPE_LOSS_STYLES.row}>
					{/* A scroll region the keyboard can reach, so a long list can be read without a pointer */}
					<span style={SCOPE_LOSS_STYLES.message} role="region" aria-label="Unsaved files that could not be kept" tabIndex={0}>
						{scopeSwitchLossMessage(loss)}
					</span>
					{/* Raw wrapper: the shell's Button takes no layout props; it only keeps the button from shrinking */}
					<div style={SCOPE_LOSS_STYLES.action}>
						<Button variant="secondary" small onClick={() => onDismiss(loss)}>
							Dismiss
						</Button>
					</div>
				</div>
			</Banner>
		</div>
	);
}
