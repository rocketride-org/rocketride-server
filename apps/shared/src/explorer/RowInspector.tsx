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
// EXPLORER — ROW INSPECTOR (one result row, in full, in a drawer)
// =============================================================================
//
// A grid cell truncates; this shows one row's values whole, with a copy
// button per value. Fields are positional, so a result that names the same
// column twice shows both. The app supplies the "Copy row as JSON" text and
// the note under the values, since only it knows what its values lose in
// transit. A record is modal (the shell's DetailPanel `modeless` is not for
// records).
// =============================================================================

import React from 'react';
import type { CSSProperties } from 'react';
import { Button, DetailPanel, LabelValue, Section } from 'shell';
import { announce } from './a11y/announce';

/** One value of the row. */
export interface IInspectorField {
	/** The column name (may repeat). */
	label: string;
	value: unknown;
}

/** Props for the {@link RowInspector} component. */
export interface IRowInspectorProps {
	open: boolean;
	/** Drawer title, e.g. `Row 3 of 120`. */
	title: string;
	/** The row's values, in column order. */
	fields: readonly IInspectorField[];
	/** What "Copy row as JSON" copies. */
	json: string;
	/** The note under the values. */
	note: string;
	onClose: () => void;
}

const styles = {
	// Value and copy button on one line; the value wraps, the button does not.
	valueRow: { display: 'flex', alignItems: 'flex-start', gap: 8 } as CSSProperties,
	value: { flex: 1, minWidth: 0, margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word' } as CSSProperties,
	note: { fontSize: 11, color: 'var(--rr-text-secondary)', padding: '8px 0 0' } as CSSProperties,
};

/**
 * One value as text: null spelled out, objects pretty-printed.
 *
 * @param value - The value.
 * @returns The text to show and to copy.
 */
function inspectorText(value: unknown): string {
	if (value === null || value === undefined) return 'null';
	if (typeof value === 'object') return JSON.stringify(value, null, '\t');
	return String(value);
}

/**
 * Copy text to the clipboard and announce the outcome; a missing or refused
 * Clipboard API announces the failure, since nothing else shows it.
 *
 * @param text - The text to copy.
 * @param what - What was copied, for the announcement.
 */
function copy(text: string, what: string): void {
	if (!navigator.clipboard) {
		announce(`Could not copy ${what}`);
		return;
	}
	void navigator.clipboard.writeText(text).then(
		() => announce(`Copied ${what}`),
		() => announce(`Could not copy ${what}`),
	);
}

/**
 * The row inspector drawer.
 *
 * @param props - {@link IRowInspectorProps}.
 * @returns The drawer element.
 */
export const RowInspector: React.FC<IRowInspectorProps> = ({ open, title, fields, json, note, onClose }) => (
	<DetailPanel
		open={open}
		onClose={onClose}
		title={title}
		width={460}
		footer={
			<>
				<Button variant="secondary" onClick={() => copy(json, 'row as JSON')}>Copy row as JSON</Button>
				<Button variant="ghost" onClick={onClose}>Close</Button>
			</>
		}
	>
		{fields.map((field, index) => {
			const text = inspectorText(field.value);
			return (
				<Section key={index} label={field.label}>
					<LabelValue label="Value" mono>
						<div style={styles.valueRow}>
							<pre style={styles.value}>{text}</pre>
							<Button variant="ghost" small title={`Copy ${field.label}`} onClick={() => copy(text, field.label)}>Copy</Button>
						</div>
					</LabelValue>
				</Section>
			);
		})}
		<div style={styles.note}>{note}</div>
	</DetailPanel>
);
