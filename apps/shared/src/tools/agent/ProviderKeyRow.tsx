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
// PROVIDER KEY ROW — choose a provider, paste its key, press Connect
// =============================================================================
//
// The one row a person connects a model provider with, wherever they are asked
// to: the model panel (ModelPanel, in the chat's composer and the start
// screen's prompt box) and the key card (ModelKeyCard, on the assistant's
// first screen and in the bubble of a turn that needs a key).
//
//   [ Provider menu v ] [ Paste your … key            ] [ Connect ]
//
// The parts are here so both draw the same thing: the provider menu (the
// shell's SelectMenu, the providers in the start screen's order under its
// headings), the key field with its Connect button, and the row that lays the
// two out. What stands beside the menu when a key is not what the provider
// needs (a model menu, a button that opens the connection screen) is the
// caller's.
// =============================================================================

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Button, commonStyles, InputField, SelectMenu } from 'shell';
import { providerMenu } from '../../modules/agent/connectModel';
import type { ProviderOffer } from '../../modules/agent/model';

// =============================================================================
// TEXT
// =============================================================================

/** What the Connect button says while the key is being saved. */
export const CONNECTING = 'Connecting...';

/** The menu heading of the providers a start screen does not show first. */
export const MORE_PROVIDERS = 'More providers';

/** The menu heading of the providers that run on a server of the person's own (a typed model name). */
export const OWN_SERVER = 'Your own server';

// =============================================================================
// FOCUS
// =============================================================================

/** Marks what a panel that just opened focuses: an input or the provider menu, or a wrapper of a button. */
export const FIRST = 'data-rr-panel-first';

// =============================================================================
// THE PROVIDERS, IN THE MENU'S ORDER
// =============================================================================

/**
 * The chat providers in the order every provider menu lists them, each with
 * the heading it sits under: the featured ones first under no heading, then
 * the rest by title under "More providers", then those on a server of the
 * person's own under "Your own server".
 *
 * @param providers - The providers.
 * @returns Each provider with its heading; undefined for a featured one.
 */
export function providersInMenuOrder<P extends ProviderOffer>(providers: readonly P[]): { provider: P; group?: string }[] {
	const { featured, more } = providerMenu(providers);
	return [...featured.map((provider) => ({ provider })), ...more.map((provider) => ({ provider, group: provider.models.kind === 'typed' ? OWN_SERVER : MORE_PROVIDERS }))];
}

// =============================================================================
// STYLES
// =============================================================================

/** The row's height: the shell Button's, its tallest control, so the row is as tall in every state. */
export const ROW_HEIGHT = 34;

const styles: Record<string, CSSProperties> = {
	// a menu's grid item: no minimum width, so the row's left column can shrink to fit
	menu: { display: 'block', minWidth: 0 },
	aside: { display: 'grid', alignItems: 'center', minHeight: ROW_HEIGHT, minWidth: 0 },
	keyRow: { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', columnGap: 8, alignItems: 'center' },
};

/**
 * The row's layout: who on the left, what it needs on the right; one column in a narrow pane. The left column
 * is as wide as its menu's longest entry needs, up to 65% of the row (a menu at 100% width gives no minimum, so
 * it shrinks before the row overflows); the right column takes the rest.
 */
const rowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6 } : { display: 'grid', gridTemplateColumns: 'fit-content(65%) minmax(0, 1fr)', columnGap: 8, alignItems: 'center', minHeight: ROW_HEIGHT });

// =============================================================================
// PARTS
// =============================================================================

/** One entry of a menu of the row: its id, what it shows, and the heading it sits under (none for most). */
export interface MenuEntry {
	readonly id: string;
	readonly label: string;
	readonly group?: string;
}

/** Props for {@link RowMenu}. */
export interface IRowMenuProps {
	/** Its accessible name. */
	label: string;
	/** Its entries, in order. */
	entries: readonly MenuEntry[];
	/** The entry shown; undefined for none. */
	value: string | undefined;
	/** What it shows with none ("Choose a model"). */
	placeholder?: string;
	/** Nothing can be chosen. */
	disabled: boolean;
	/** It is what the panel focuses when it opens. */
	first?: boolean;
	/** An entry was chosen. */
	onChoose: (id: string) => void;
}

/**
 * A menu of the row, the provider's or the model's: the shell's SelectMenu (its field look, its list with group
 * headings, its keyboard, type-ahead and focus ring), the entry `value` names shown, else `placeholder`. Its
 * wrapper is the row's grid item, with no minimum width, so the left column shrinks before the row overflows.
 *
 * @param props - {@link IRowMenuProps}.
 * @returns The menu.
 */
export const RowMenu: React.FC<IRowMenuProps> = ({ label, entries, value, placeholder, disabled, first = false, onChoose }) => (
	<span style={styles.menu} {...(first ? { [FIRST]: '' } : {})}>
		<SelectMenu aria-label={label} value={entries.find((entry) => entry.id === value)?.label} placeholder={placeholder} options={entries.map((entry) => ({ id: entry.id, label: entry.label, selected: entry.id === value, ...(entry.group ? { group: entry.group } : {}) }))} disabled={disabled} onSelect={onChoose} />
	</span>
);

/** Props for {@link KeyField}. */
export interface IKeyFieldProps {
	/** The field's id: its label names it, and a caller puts the focus back in it. */
	id: string;
	/** Whose key it is, as the field and its label say it ("Anthropic"). */
	provider: string;
	/** The key as typed so far. */
	value: string;
	/** The key is being saved: the field is read-only (it keeps the focus) and the button says so. */
	busy: boolean;
	/** Nothing can be saved (no connection to a server). */
	disabled: boolean;
	/** The field takes the focus as it is drawn: where pasting the key is the next thing to do. */
	autoFocus?: boolean;
	/** The key was edited. */
	onChange: (text: string) => void;
	/** Connect was pressed, or Enter in the field. */
	onConnect: () => void;
}

/**
 * The key field and its Connect button, in a form so Enter in the field connects as the button does. The field
 * is a password field no password manager fills or offers to save: a provider key is not a login.
 *
 * @param props - {@link IKeyFieldProps}.
 * @returns The form.
 */
export const KeyField: React.FC<IKeyFieldProps> = ({ id, provider, value, busy, disabled, autoFocus = false, onChange, onConnect }) => (
	<form
		style={styles.keyRow}
		onSubmit={(event) => {
			event.preventDefault();
			onConnect();
		}}
	>
		<label htmlFor={id} style={commonStyles.srOnly}>
			{provider} API key
		</label>
		{/* step: never filled from, nor offered for saving as, a login: password managers ignore autocomplete off on a password field */}
		<InputField id={id} {...{ [FIRST]: '' }} name="provider-api-key" type="password" autoComplete="new-password" data-1p-ignore="" data-lpignore="true" data-form-type="other" spellCheck={false} autoFocus={autoFocus} placeholder={`Paste your ${provider} key`} value={value} disabled={disabled} readOnly={busy} aria-busy={busy} style={{ width: '100%' }} onChange={(event) => onChange(event.target.value)} />
		<Button variant="primary" disabled={disabled || busy || !value.trim()} onClick={onConnect}>
			{busy ? CONNECTING : 'Connect'}
		</Button>
	</form>
);

/** Props for {@link ProviderKeyRow}. */
export interface IProviderKeyRowProps {
	/** The provider menu ({@link RowMenu}). */
	menu: ReactNode;
	/** What the provider needs, beside its menu: {@link KeyField}, or the caller's own. */
	children?: ReactNode;
	/** Lays the row out in one column. */
	narrow?: boolean;
}

/**
 * The row: the provider menu on the left, what the provider needs on the right.
 *
 * @param props - {@link IProviderKeyRowProps}.
 * @returns The row.
 */
export const ProviderKeyRow: React.FC<IProviderKeyRowProps> = ({ menu, children, narrow = false }) => (
	<div style={rowStyle(narrow)} data-rr-row="">
		{menu}
		<div style={styles.aside}>{children}</div>
	</div>
);
