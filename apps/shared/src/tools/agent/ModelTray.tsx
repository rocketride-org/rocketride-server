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
// MODEL TRAY — the model panel as a band inside a prompt box
// =============================================================================
//
// One tray, two mounts: the start screen's prompt box (rocket-ui's connect
// tray, opened from its chip) and the chat's composer box (the shell's
// controlsRow.tray, opened from the model button). The host's box draws the
// rule above it; the tray holds the panel, the focus it can take itself (its
// outline shows while it does), and Escape.
// =============================================================================

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { ModelPanel, type ModelPanelProps } from './ModelPanel';

/** The tray: its outline shows while it holds the focus itself (a host focuses it when it has no control to focus). */
const trayStyle = (focused: boolean): CSSProperties => ({ position: 'relative', outline: focused ? '2px solid var(--rr-border-focus)' : 'none', outlineOffset: 2 });

export interface ModelTrayProps extends ModelPanelProps {
	/** Its element id: the control that opens it names it in aria-controls. */
	id?: string;
	/** Its accessible name. */
	label: string;
	/** Escape: the tray asks to close (never while a key is saved). */
	onClose?: () => void;
}

/**
 * The model panel in a band of a prompt box. Escape closes it, never while a key is saved (its answer would be
 * lost), nor from a menu's list or another popup drawn elsewhere (React passes their events up through the
 * portal, but the element the key went to is not in the tray). Its ref is the band, which a host focuses, and
 * whose focus it reads, to put the focus back where it belongs.
 */
export const ModelTray = React.forwardRef<HTMLElement, ModelTrayProps>(({ id, label, onClose, onBusy, ...panel }, ref) => {
	const [busy, setBusy] = useState(false);
	const [focused, setFocused] = useState(false);
	/** The panel's save started or ended: Escape waits for it, and the host hears it. */
	const reportBusy = (next: boolean): void => {
		setBusy(next);
		onBusy?.(next);
	};

	return (
		<section
			ref={ref}
			id={id}
			tabIndex={-1}
			aria-label={label}
			style={trayStyle(focused)}
			onFocus={(e) => {
				if (e.target === e.currentTarget) setFocused(true);
			}}
			onBlur={(e) => {
				if (e.target === e.currentTarget) setFocused(false);
			}}
			onKeyDown={(e) => {
				if (e.key !== 'Escape' || busy || e.defaultPrevented || !onClose) return;
				// a key goes to the focused element, and every control the tray holds is an HTML element
				const target = e.target;
				if (!(target instanceof HTMLElement) || !e.currentTarget.contains(target)) return;
				e.preventDefault();
				e.stopPropagation();
				onClose();
			}}
		>
			<ModelPanel {...panel} onBusy={reportBusy} />
		</section>
	);
});
ModelTray.displayName = 'ModelTray';
