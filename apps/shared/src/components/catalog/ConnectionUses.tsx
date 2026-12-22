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
// WHAT THIS AGENT USES — the section, drawn from the version's record
// =============================================================================

/**
 * "What this agent uses" (mockup screen 11): the section the detail page of
 * an app or agent ends its README with. It is drawn from the record the
 * server keeps with the version (`uses`), never from the README, and says
 * for each connection whether the reader has one, with Add… beside one
 * they lack when the host can open the connection screen. The lines are
 * `ConnectionUseLines`, so a dialog that lists what an agent uses draws the
 * same ones.
 *
 * Raw elements: the catalog draws with its host's palette, which the shell's
 * Section, LabelValue and Chip (drawn in the shell theme) do not follow.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import type { ConnectionUse } from 'rocketride';
import { Button } from 'shell';
import type { ConnectionPaneRequest, IConnection } from 'shell';

import { SHELL_PALETTE } from './palette';
import type { ICatalogPalette } from './palette';
import { addRequestOf, haveWords, USES_HEADING, USES_SOURCE, usesSectionOf } from './agentUses';

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link ConnectionUseLines} and {@link ConnectionUses}. */
export interface IConnectionUsesProps {
	/** The version's record; undefined when nothing was recorded. */
	uses: ConnectionUse[] | undefined;
	/** The connections the reader can see; null while not known (no "you have" words). */
	connections: IConnection[] | null;
	/** The colours; the shell's theme when absent. */
	palette?: ICatalogPalette;
	/** Opens the connection screen to add one the reader lacks; absent: no Add… beside "you have none". */
	onAdd?: (request: ConnectionPaneRequest) => void;
}

// =============================================================================
// STYLES
// =============================================================================

/**
 * The section's styles, from the palette.
 *
 * @param t - The palette.
 * @returns One style per part.
 */
const stylesOf = (t: ICatalogPalette) => ({
	heading: { margin: '0 0 4px', fontSize: 13, fontWeight: 700, color: t.textSec, textTransform: 'uppercase', letterSpacing: 0.6 } as CSSProperties,
	source: { marginBottom: 10, fontSize: 12.5, color: t.textMuted } as CSSProperties,
	note: { fontSize: 13.5, color: t.textTri } as CSSProperties,
	rows: { border: `1px solid ${t.border}`, borderRadius: 6, backgroundColor: t.bgSurface, overflow: 'hidden' } as CSSProperties,
	row: (first: boolean): CSSProperties => ({ display: 'flex', alignItems: 'flex-start', gap: 10, padding: '10px 14px', ...(first ? {} : { borderTop: `1px solid ${t.border}` }) }),
	main: { flex: 1, minWidth: 0, fontSize: 14, color: t.textPri } as CSSProperties,
	small: { display: 'block', marginTop: 3, fontSize: 12.5, color: t.textSec } as CSSProperties,
	pipes: { display: 'block', marginTop: 3, fontFamily: t.fontMono, fontSize: 11.5, color: t.textMuted, overflowWrap: 'anywhere' } as CSSProperties,
	have: (have: boolean): CSSProperties => ({ flexShrink: 0, fontSize: 12.5, fontWeight: have ? 400 : 700, color: have ? t.textSec : t.textPri, whiteSpace: 'nowrap' }),
});

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * The lines: one per connection (its name, its type, what for, the files
 * on an app, and whether the reader has it), then one per node that is not
 * a platform node; or the sentence for a record that is missing or empty.
 *
 * @param props - See {@link IConnectionUsesProps}.
 * @returns The lines.
 */
export const ConnectionUseLines: React.FC<IConnectionUsesProps> = ({ uses, connections, palette = SHELL_PALETTE, onAdd }) => {
	const s = stylesOf(palette);
	const section = usesSectionOf(uses, connections);
	if (section.state !== 'lines') return <div style={s.note}>{section.text}</div>;
	return (
		<div style={s.rows}>
			{section.lines.map((line, index) => {
				const have = haveWords(line.have);
				return (
					<div key={line.key} style={s.row(index === 0)}>
						<div style={s.main}>
							{line.name ? (
								<>
									<b>{line.name}</b>
									{line.after}
								</>
							) : (
								<>{line.label} connection</>
							)}
							{line.purposes.length > 0 ? <span style={s.small}>{line.purposes.join(' · ')}</span> : null}
							{line.pipes.length > 0 ? <span style={s.pipes}>{line.pipes.join(', ')}</span> : null}
						</div>
						{have ? <span style={s.have(line.have === true)}>{have}</span> : null}
						{line.have === false && onAdd ? (
							<Button variant="secondary" small onClick={() => onAdd(addRequestOf(line))}>
								Add…
							</Button>
						) : null}
					</div>
				);
			})}
			{section.nodes.map((node) => (
				<div key={node.key} style={s.row(false)}>
					<div style={{ ...s.main, ...s.small, marginTop: 0 }}>{node.text}</div>
				</div>
			))}
		</div>
	);
};

/**
 * The section: its heading, where it comes from, and the lines.
 *
 * @param props - See {@link IConnectionUsesProps}.
 * @returns The section.
 */
export const ConnectionUses: React.FC<IConnectionUsesProps> = (props) => {
	const s = stylesOf(props.palette ?? SHELL_PALETTE);
	return (
		<section>
			<h3 style={s.heading}>{USES_HEADING}</h3>
			<div style={s.source}>{USES_SOURCE}</div>
			<ConnectionUseLines {...props} />
		</section>
	);
};
