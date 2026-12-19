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
 * UseRow — one use (a node of an app or agent that reaches a service): who
 * it is, what it reaches, and the connection it uses.
 *
 * The control at the right says the state:
 *   - a button naming the connection in use (the person's own by its name, a
 *     team's or the workspace's by whose it is), which opens the picker;
 *   - "Setup" when nothing resolves: the picker when the person has something
 *     to choose, else straight to the add form;
 *   - "Allow" when the connection in use has not allowed what the use needs
 *     and the person may change that connection, beside the button that
 *     opens the picker; a person who may not is told to ask its owner, and
 *     can still open the picker to choose or add a connection of their own.
 *
 * While the page runs an operation the buttons are disabled and an open
 * picker closes, so nothing in it can be chosen meanwhile.
 *
 * The picker's lines are the server's (the use's `options`), in its order:
 * the workspace's, the team's, then the person's own, each reading whose it
 * is and then its name. Only the person's own can be chosen; a team's or the
 * workspace's is shown, with why it is not the one used, and cannot be.
 * Edit sits on a line for whoever may change that connection. "Add a
 * connection…" ends the list.
 */

import { CSSProperties, ReactElement, useEffect, useRef, useState } from 'react';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { BxCheck, BxChevronDown } from '../../components/BoxIcon';
import { Button } from '../../components/button/Button';
import { PopupRow } from '../../components/PopupRow';
import { commonStyles } from '../../themes/styles';

import type { IConnectionType, IUse, IUseOption } from './api';
import { scopeWords } from './model';
import { TypeTile } from './TypeTile';
import { ASK_OWNER_WORDS, NOT_ALLOWED_WORDS, NO_CONNECTION_WORDS, canChangeUsing, optionInUse, optionNote, ownerWords, stateOfUse, typeLabelOf, usingLabel } from './view';
import type { ViewMode } from './view';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The row: who, what it reaches, the connection.
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '5px 0',
		minHeight: 36,
	} as CSSProperties,

	// Who: the app or agent and its node, or the service and its node.
	name: {
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
		display: 'flex',
		alignItems: 'center',
		gap: 6,
		fontSize: 13,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	node: {
		...commonStyles.textEllipsis,
		fontWeight: 400,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	kind: {
		flex: 'none',
		fontSize: 11.5,
		fontWeight: 400,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// What the use reaches; red while the connection has not allowed it.
	scope: (missing: boolean): CSSProperties => ({
		...commonStyles.textEllipsis,
		...commonStyles.fontMono,
		flex: 'none',
		width: 150,
		fontSize: 11.5,
		fontWeight: missing ? 600 : 400,
		color: missing ? 'var(--rr-color-error)' : 'var(--rr-text-secondary)',
	}),

	// The control and, beside it, why the use needs the person.
	control: {
		flex: 'none',
		width: 320,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'flex-end',
		gap: 10,
	} as CSSProperties,

	why: {
		fontSize: 12,
		color: 'var(--rr-color-error)',
		whiteSpace: 'nowrap',
	} as CSSProperties,

	// The picker's chrome and its lines.
	menu: {
		...commonStyles.popupMenu,
		width: 400,
		maxWidth: '90vw',
	} as CSSProperties,

	line: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,

	lineBody: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	// A line that is shown and cannot be chosen: the same cells, quiet, with no hover.
	lineOff: {
		flex: 1,
		minWidth: 0,
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		padding: '6px 10px',
		fontSize: 13,
		color: 'var(--rr-text-disabled)',
		whiteSpace: 'nowrap',
	} as CSSProperties,

	check: {
		display: 'inline-flex',
		flex: 'none',
		width: 14,
		color: 'var(--rr-color-success)',
	} as CSSProperties,

	owner: {
		flex: 'none',
		width: 118,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	optionName: (selectable: boolean): CSSProperties => ({
		...commonStyles.textEllipsis,
		flex: 1,
		minWidth: 0,
		fontWeight: selectable ? 600 : 400,
	}),

	note: {
		flex: 'none',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	divider: {
		...commonStyles.divider,
		margin: '5px 0',
	} as CSSProperties,

	// The words of the last line, which adds a connection.
	add: {
		color: 'var(--rr-text-primary)',
		fontWeight: 600,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** What a row may ask of its page. */
export interface IUseRowHandlers {
	/** The person chose a picker line: a connection of their own. */
	onPick(use: IUse, connectionId: string): void;
	/** Opens the add form for the use's service, to serve this use. */
	onAdd(use: IUse): void;
	/** Asks to allow, on the connection in use, the scopes the use is missing. */
	onAllow(use: IUse): void;
	/** Opens a connection's record. */
	onEdit(connectionId: string): void;
}

/** Props for {@link UseRow}. */
export interface IUseRowProps {
	/** The use. */
	use: IUse;
	/** How the page groups: by service (the row names its app or agent), or by app or agent (the row names its service). */
	mode: ViewMode;
	/** The types the server serves (labels and scope words). */
	types: readonly IConnectionType[];
	/** The page is running an operation: nothing may be chosen. */
	busy?: boolean;
	/** What the row asks of its page. */
	handlers: IUseRowHandlers;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders one use's row, with its picker.
 *
 * @param props - {@link IUseRowProps}.
 * @returns The row.
 */
export function UseRow({ use, mode, types, busy = false, handlers }: IUseRowProps): ReactElement {
	const anchorRef = useRef<HTMLSpanElement | null>(null);
	const [open, setOpen] = useState(false);
	const type = types.find((candidate) => candidate.type === use.type);
	const typeLabel = typeLabelOf(use.type, types);
	const state = stateOfUse(use);
	// With something to choose, Setup opens the picker; with nothing, it goes straight to the add form
	const choosable = use.options.some((option) => option.selectable);
	// Allow is offered only to whoever may change the connection in use
	const canAllow = state === 'allow' && canChangeUsing(use);

	// An operation started: the open picker closes, so nothing in it runs meanwhile
	useEffect(() => {
		if (busy) setOpen(false);
	}, [busy]);

	/**
	 * A picker line chosen: a connection of the person's own (the only lines the server lets them choose).
	 *
	 * @param option - The line.
	 */
	const handleChoose = (option: IUseOption): void => {
		setOpen(false);
		handlers.onPick(use, option.connectionId);
	};

	/** Setup: the picker, or the add form when there is nothing to pick. */
	const handleSetup = (): void => {
		if (choosable) setOpen((was) => !was);
		else handlers.onAdd(use);
	};

	/**
	 * One picker line: whose the connection is, its name, a note, and Edit for whoever may change it.
	 *
	 * @param option - The line.
	 * @returns The line.
	 */
	const renderOption = (option: IUseOption): ReactElement => {
		const cells = (
			<>
				<span style={styles.check}>{optionInUse(use, option) && <BxCheck size={14} />}</span>
				<span style={styles.owner}>{ownerWords(option)}</span>
				<span style={styles.optionName(option.selectable)}>{option.name}</span>
				<span style={styles.note}>{optionNote(option)}</span>
			</>
		);
		return (
			<div key={option.connectionId} style={styles.line}>
				{option.selectable ? (
					<div style={styles.lineBody}>
						<PopupRow onClick={() => handleChoose(option)}>{cells}</PopupRow>
					</div>
				) : (
					<div style={styles.lineOff} aria-disabled="true">
						{cells}
					</div>
				)}
				{option.canEdit && (
					<Button
						variant="ghost"
						small
						ariaLabel={`Edit ${option.name}`}
						onClick={() => {
							setOpen(false);
							handlers.onEdit(option.connectionId);
						}}
					>
						Edit
					</Button>
				)}
			</div>
		);
	};

	return (
		<div style={styles.row}>
			{/* Who: under a service, its app or agent; under an app or agent, its service */}
			<span style={styles.name}>
				{mode === 'app' && <TypeTile label={typeLabel} size={18} />}
				<span>{mode === 'service' ? use.agentName : typeLabel}</span>
				<span style={styles.node}>{`› ${use.nodeTitle}`}</span>
				{mode === 'service' && <span style={styles.kind}>{use.kind}</span>}
			</span>

			{/* What it reaches */}
			<span style={styles.scope(state === 'allow')} title={state === 'allow' ? NOT_ALLOWED_WORDS : undefined}>
				{scopeWords(use.scopes, type)}
			</span>

			{/* The connection it uses, or what it needs from the person */}
			<span style={styles.control}>
				{state === 'setup' && <span style={styles.why}>{NO_CONNECTION_WORDS}</span>}
				{state === 'allow' && (
					<span style={styles.why} title={canAllow || !use.using ? undefined : `${use.using.name} is not yours to change. Ask its owner to allow it, or choose or add a connection of your own.`}>
						{canAllow ? NOT_ALLOWED_WORDS : ASK_OWNER_WORDS}
					</span>
				)}
				{canAllow && (
					<Button variant="primary" small disabled={busy} onClick={() => handlers.onAllow(use)}>
						Allow
					</Button>
				)}
				<span ref={anchorRef}>
					{state === 'setup' && (
						<Button variant="primary" small disabled={busy} ariaExpanded={choosable ? open : undefined} onClick={handleSetup}>
							Setup
						</Button>
					)}
					{use.using && (
						<Button variant="secondary" small disabled={busy} ariaExpanded={open} title={use.using.name} onClick={() => setOpen((was) => !was)}>
							{usingLabel(use.using)} <BxChevronDown size={12} />
						</Button>
					)}
				</span>
				<AnchoredPopup anchorRef={anchorRef} open={open} onClose={() => setOpen(false)} align="end" style={styles.menu}>
					{use.options.map(renderOption)}
					{use.options.length > 0 && <div style={styles.divider} />}
					<PopupRow
						onClick={() => {
							setOpen(false);
							handlers.onAdd(use);
						}}
					>
						<span style={styles.check} />
						<span style={styles.add}>Add a connection…</span>
					</PopupRow>
				</AnchoredPopup>
			</span>
		</div>
	);
}
