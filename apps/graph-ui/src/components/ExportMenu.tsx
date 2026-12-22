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
// EXPORT MENU — the graph canvas as SVG or PNG
// =============================================================================
//
// The Graph tab's Export button. It saves every node drawn on the canvas (not
// just the part in view) through canvas/exportImage.ts. A VS Code webview
// refuses downloads, so there the SVG is copied to the clipboard and PNG is
// off. Rows go out as CSV or JSON from the results grid's own gear menu, not
// from here.
// =============================================================================

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { AnchoredPopup, Button, commonStyles, isInVSCode } from 'shell';
import { announce } from 'shared/explorer';
import { ACCENT_TOKEN, EDGE_TOKEN } from '../canvas/canvasStyle';
import { buildSvg, cssResolver, downloadBlob, exportImage, rasterise } from '../canvas/exportImage';
import type { ExportFailure, IExportTheme, PictureSource } from '../canvas/exportImage';

const THEME: IExportTheme = { paper: 'var(--rr-bg-paper)', text: 'var(--rr-text-primary)', accent: `var(${ACCENT_TOKEN})`, edge: `var(${EDGE_TOKEN})` };

const FAILURE: Record<ExportFailure, string> = {
	'too-large': 'Too large for a PNG; save the SVG instead.',
	'not-ready': 'The graph is still loading; try again in a moment.',
	'render-failed': 'Could not make the image.',
};

const styles = {
	popup: { ...commonStyles.popupMenu, minWidth: 180 } as CSSProperties,
	items: { display: 'flex', flexDirection: 'column', alignItems: 'stretch', gap: 2 } as CSSProperties,
};

/**
 * A file name stamped with the UTC time: `graph-20261210-143000.svg`.
 *
 * @param ext - The extension.
 * @returns The name.
 */
const fileName = (ext: string): string => `graph-${new Date().toISOString().slice(0, 19).replace(/[-:]/g, '').replace('T', '-')}.${ext}`;

/** The text of an export's outcome, and the result it was made from. */
interface IOutcome {
	text: string;
	result: object;
}

/**
 * The outcome to show: none once another result is on the canvas.
 *
 * @param outcome - The last export's outcome.
 * @param result - The result on the canvas now.
 * @returns The text, or ''.
 */
export const statusFor = (outcome: IOutcome | null, result: object): string => (outcome?.result === result ? outcome.text : '');

/**
 * The Export button and its menu.
 *
 * @param props.picture - Filled by the canvas with what it draws.
 * @param props.result - The result on the canvas; a new one drops the last outcome.
 * @returns The outcome, the button and its popup.
 */
export const ExportMenu: React.FC<{ picture: PictureSource; result: object }> = ({ picture, result }) => {
	const [open, setOpen] = useState(false);
	const [outcome, setOutcome] = useState<IOutcome | null>(null);
	const status = statusFor(outcome, result);
	const anchor = useRef<HTMLSpanElement>(null);
	const menu = useRef<HTMLDivElement>(null);
	const copies = isInVSCode();

	// Focus the first item once the popup is placed (as the pipeline canvas's MoreMenu does).
	useEffect(() => {
		if (!open) return undefined;
		const frame = requestAnimationFrame(() => menu.current?.querySelector('button')?.focus());
		return () => cancelAnimationFrame(frame);
	}, [open]);

	const focusButton = (): void => anchor.current?.querySelector('button')?.focus();

	const done = (text: string): void => {
		setOutcome({ text, result });
		announce(text);
	};

	const run = async (format: 'svg' | 'png'): Promise<void> => {
		setOpen(false);
		focusButton();
		const drawn = picture.current?.() ?? null;
		const built = drawn ? buildSvg(drawn.nodes, drawn.edges, THEME, cssResolver(drawn.element)) : null;
		const what = `${drawn?.nodes.length ?? 0} nodes as ${format.toUpperCase()}`;
		if (copies && built) {
			const copied = await navigator.clipboard.writeText(built.svg).then(() => true, () => false);
			return done(copied ? `Copied ${what}.` : 'The clipboard refused the SVG.');
		}
		const out = await exportImage(format, built, rasterise);
		if (!out.blob) return done(FAILURE[out.reason]);
		downloadBlob(out.blob, fileName(format));
		done(`Saved ${what}.`);
	};

	const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>): void => {
		const items = Array.from(event.currentTarget.querySelectorAll('button'));
		const at = items.indexOf(document.activeElement as HTMLButtonElement);
		const next = { ArrowDown: (at + 1) % items.length, ArrowUp: at <= 0 ? items.length - 1 : at - 1, Home: 0, End: items.length - 1 }[event.key];
		if (event.key === 'Escape') {
			// Claimed here, so only the menu closes.
			event.preventDefault();
			setOpen(false);
			focusButton();
		} else if (next !== undefined && items.length > 0) {
			event.preventDefault();
			items[next].focus();
		}
	};

	return (
		<>
			{/* Read out through announce(); shown here until the next export or result. */}
			{status && <span>{status}</span>}
			<span ref={anchor}>
				<Button variant="ghost" small ariaExpanded={open} title="Save every node drawn on the canvas as an image" onClick={() => setOpen((v) => !v)}>
					Export
				</Button>
			</span>
			<AnchoredPopup anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" style={styles.popup}>
				<div ref={menu} role="group" aria-label="Export" style={styles.items} onKeyDown={onKeyDown}>
					<Button variant="ghost" small onClick={() => void run('svg')}>{copies ? 'Copy SVG' : 'Download SVG'}</Button>
					<Button variant="ghost" small disabled={copies} disabledReason="VS Code does not allow downloads here; copy the SVG instead" onClick={() => void run('png')}>
						Download PNG
					</Button>
				</div>
			</AnchoredPopup>
		</>
	);
};

export default ExportMenu;
