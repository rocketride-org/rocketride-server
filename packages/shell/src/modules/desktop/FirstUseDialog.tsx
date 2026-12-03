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
// FIRST-USE DIALOG — "How will you use RocketRide?"
// =============================================================================
//
// Shown once, the first time a user reaches the desktop. Two answers and no
// third: the dialog cannot be dismissed, because the answer is what the
// desktop starts from and either one is a single click.

import React, { type CSSProperties } from 'react';
import { Hammer, LayoutGrid } from 'lucide-react';
import { Modal } from '../../components/modal/Modal';
import { Button } from '../../components/button/Button';
import type { FirstUseMode } from '../../components/workspace/firstUse';

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link FirstUseDialog}. */
export interface IFirstUseDialogProps {
	/** Called with the answer. */
	onAnswer: (mode: FirstUseMode) => void;
}

// =============================================================================
// STYLES
// =============================================================================

const S = {
	lead: { margin: '0 0 18px', fontSize: 14, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	roles: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 14 } as CSSProperties,
	role: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'flex-start',
		gap: 6,
		padding: 20,
		borderRadius: 12,
		border: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-paper)',
	} as CSSProperties,
	glyph: {
		width: 40,
		height: 40,
		marginBottom: 4,
		borderRadius: 9,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-brand)',
		backgroundColor: 'var(--rr-bg-surface-alt)',
	} as CSSProperties,
	roleTitle: { fontSize: 17, fontWeight: 700, color: 'var(--rr-text-primary)' } as CSSProperties,
	roleText: { margin: '0 0 12px', fontSize: 14, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	/** Keeps both buttons on one line however long the texts above them run. */
	roleAction: { marginTop: 'auto' } as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The first-use question.
 *
 * @param props - {@link IFirstUseDialogProps}.
 * @returns The dialog.
 */
export function FirstUseDialog({ onAnswer }: IFirstUseDialogProps): React.ReactElement {
	return (
		// No close control and no Escape: the dialog ends only with an answer.
		<Modal title="How will you use RocketRide?" onClose={() => {}} showClose={false} closeOnEscape={false} width={660}>
			<p style={S.lead}>This decides what your desktop starts with. You can add and remove apps at any time.</p>
			<div style={S.roles}>
				<div style={S.role}>
					<span style={S.glyph}>
						<Hammer size={20} />
					</span>
					<span style={S.roleTitle}>I build apps and agents</span>
					<p style={S.roleText}>Design, run and deploy your own. Your desktop starts with the builder and a dashboard.</p>
					<span style={S.roleAction}>
						<Button onClick={() => onAnswer('builder')}>I&rsquo;m a builder</Button>
					</span>
				</div>
				<div style={S.role}>
					<span style={S.glyph}>
						<LayoutGrid size={20} />
					</span>
					<span style={S.roleTitle}>I use apps and agents</span>
					<p style={S.roleText}>Get work done with ones that are ready to go. Your desktop starts with a sample app.</p>
					<span style={S.roleAction}>
						<Button onClick={() => onAnswer('user')}>I&rsquo;m a user</Button>
					</span>
				</div>
			</div>
		</Modal>
	);
}
