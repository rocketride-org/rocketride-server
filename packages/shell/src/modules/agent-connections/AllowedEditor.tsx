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
 * AllowedEditor — what a connection allows, drawn from the settings its type
 * narrows (`IConnectionType.scopes`): one field per setting, headed `Allowed
 * <plural>` when the setting declares its plural, else `Allowed: <title>`, in
 * the type's order. How each is drawn follows its kind, never the kind of
 * node:
 *
 *   - choice: "All, including ones added later" (the entry `'*'`). While All
 *     is ticked one line under it says how many choices there are, "and any
 *     added later"; unticked, a checkbox per choice is drawn under it.
 *     Unticking All starts with nothing ticked, and
 *     while nothing is ticked a line says the connection allows none of
 *     them. Over several services, unticking All empties the group the
 *     screen was opened from; every other group keeps each of its choices
 *     ticked but those it shares with that group (from Settings, every group
 *     keeps all: `entryUntickedAll`). Choices from more than one service are groups, one per service
 *     (`choiceGroups`: named by the kind of node, else the service's title):
 *     a line says why there are several (`groupsLine`), then each group is
 *     one collapsed line, its name, count, how many are allowed and how many
 *     it shares with which groups (the
 *     shell's Disclosure); opened, its first line "All <name>" ticks or
 *     unticks that group's choices, then its choices. The group of the
 *     service the screen was opened from (`from`) comes first, open. A
 *     deprecated choice is offered only while the
 *     connection as saved lists it: then it is drawn in its place, marked
 *     deprecated, and can be unticked; once saved without it, it is gone. A
 *     value two services list is one value: ticked in one group it shows
 *     ticked in both. The list is kept in the type's order. A value no
 *     service declares now is drawn ticked, "(no longer available)", after
 *     the choices; unticking it removes it. A setting no node of the type
 *     narrows now is one line with Remove, after the fields. Neither blocks
 *     a save: the server drops them, and says so.
 *   - number: a range, from and to, inside the setting's declared range.
 *     While an end is not a number, or the range is outside the declared
 *     one, a line under it says why and the pane holds Save (`onValidChange`).
 *   - text: the same first line, "All, including ones added later" (the
 *     entry `['*']`, every value the setting's text rule keeps), ticked for a
 *     new connection; while it is ticked no row is drawn. Unticked, rows of
 *     values with Add and Remove (the settings form's array control), empty
 *     to start; a row may be a pattern (`logs-*`), a lone `*` typed there
 *     included, which stays a row while the person lists. Each row that
 *     cannot be saved says why under the field. With no row, a warning
 *     under the rows says the connection allows none yet and nodes that use
 *     it are refused. Ticking All again over listed values asks the pane
 *     first (`onAskAll`), which discards the list once the person agrees;
 *     over no value it allows every value at once.
 *
 * Read only, the same fields are drawn and nothing can be changed.
 */

import { CSSProperties, ReactElement, useEffect, useState } from 'react';
import type { CredentialScopeChoice, CredentialScopes, CredentialScopeValue, CredentialTypeScope, ServiceProperty } from 'rocketride';
import { Checkbox } from '../../components/checkbox/Checkbox';
import { Disclosure } from '../../components/disclosure/Disclosure';
import { InputField } from '../../components/input-field/InputField';
import { markDeprecated } from '../../components/node-config/model';
import { ALL } from '../../components/node-config/scopes';
import ArrayWidget from '../../components/node-config/widgets/ArrayWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { commonStyles } from '../../themes/styles';

import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { allChoicesLine, allowedHeading, allowsEveryValue, allowsNoneWarning, allowsNothing, choiceEntryWith, choiceGroups, entryUntickedAll, groupEntryWith, groupLine, groupsLine, rangeProblem, textValueProblems, unknownChoices, unknownSettings } from './model';
import type { IChoiceGroup } from './model';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The words beside the checkbox that allows every choice, or every value of a text setting. */
export const ALL_CHOICES_LABEL = 'All, including ones added later';

/** The line a choice setting shows while nothing is ticked. */
export const NONE_ALLOWED_LINE = 'This connection allows none of these.';

/** The line under a range while one of its ends is not a number. */
const RANGE_ENDS_LINE = 'Enter both ends of the range.';

/** What an empty text row offers to be typed. */
const TEXT_PLACEHOLDER = 'name, or a pattern such as logs-*';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The box a choice setting's checkboxes sit in.
	box: {
		...commonStyles.cardFlat,
		padding: '8px 10px',
		display: 'flex',
		flexDirection: 'column',
		gap: 4,
	} as CSSProperties,

	// A choice under "All": set in from it.
	choice: {
		paddingLeft: 22,
	} as CSSProperties,

	// The line between "All" and the choices.
	divider: {
		borderTop: '1px solid var(--rr-border)',
		margin: '4px 0',
	} as CSSProperties,

	// The line that says why there are groups, and each group: set in like the choices.
	groups: {
		paddingLeft: 22,
	} as CSSProperties,

	// The line that says why there are groups.
	groupsLine: {
		...commonStyles.textMuted,
		display: 'block',
		margin: '2px 0 4px',
	} as CSSProperties,

	// The line said while nothing is ticked, set in like the choices.
	none: {
		...commonStyles.textMuted,
		display: 'block',
		paddingLeft: 22,
		marginTop: 4,
	} as CSSProperties,

	// A setting the catalogue no longer knows: its line and Remove.
	gone: {
		...commonStyles.textMuted,
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 8,
		marginBottom: 14,
	} as CSSProperties,

	// From and to, on one line.
	range: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	// Each end of a range.
	rangeInput: {
		width: 96,
	} as CSSProperties,

	// The word between the ends.
	rangeWord: {
		...commonStyles.textMuted,
	} as CSSProperties,

	// The warning under a text setting's rows.
	warning: {
		marginTop: 6,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link AllowedEditor}. */
export interface IAllowedEditorProps {
	/** The settings the connection's type narrows, in the type's order. */
	scopes: readonly CredentialTypeScope[];
	/** What the connection allows, by setting. */
	value: CredentialScopes;
	/** What the connection allows as saved: a deprecated choice is offered only while it lists it. */
	saved: CredentialScopes;
	/** Called with the whole map after each change. */
	onChange(next: CredentialScopes): void;
	/**
	 * Called when the person ticks "All" on a text setting that lists values:
	 * the pane asks whether to discard them, and sets the entry to `['*']` if so.
	 */
	onAskAll(field: string): void;
	/** The service the screen was opened from: its group of a choice's choices comes first, open. */
	from?: string;
	/** Draws the fields with nothing changeable (a connection the person views). */
	readOnly?: boolean;
	/** Disables the fields while the pane is busy. */
	disabled?: boolean;
	/**
	 * Called when whether every range can be saved changes, and once to start:
	 * false while an end is not a number or a range is outside its declared range.
	 */
	onValidChange?(valid: boolean): void;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The element id of one setting's field.
 *
 * @param field - The setting's name.
 * @returns The id.
 */
function fieldId(field: string): string {
	return `rr-connection-allowed-${field}`;
}

/**
 * A range entry's ends, when the entry is a range.
 *
 * @param entry - The entry.
 * @returns The ends, or undefined.
 */
function rangeEntry(entry: CredentialScopeValue | undefined): { min: number; max: number } | undefined {
	return entry !== undefined && entry !== ALL && !Array.isArray(entry) ? entry : undefined;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * What a connection allows, one field per setting its type narrows.
 *
 * @param props - {@link IAllowedEditorProps}.
 * @returns The fields.
 */
export function AllowedEditor({ scopes, value, saved, onChange, onAskAll, from, readOnly, disabled, onValidChange }: IAllowedEditorProps): ReactElement {
	// What is typed in a range's end that is not a number yet, by setting and end
	const [drafts, setDrafts] = useState<Record<string, string>>({});
	/** A number setting's problem: an end that is not a number, else what the range itself breaks. */
	const numberProblem = (scope: CredentialTypeScope): string | null => (`${scope.field}:min` in drafts || `${scope.field}:max` in drafts ? RANGE_ENDS_LINE : rangeProblem(scope, value[scope.field]));
	const rangesValid = readOnly === true || scopes.every((scope) => scope.kind !== 'number' || numberProblem(scope) === null);
	// The pane holds Save while a range cannot be saved
	useEffect(() => onValidChange?.(rangesValid), [rangesValid, onValidChange]);
	// The text settings whose "All" the person unticked here: their rows stay rows, a lone "*" typed included
	const [listing, setListing] = useState<ReadonlySet<string>>(() => new Set());
	// The open groups of choices, by setting and service: the group of the service the screen was opened from, to start
	const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set(from ? scopes.map((scope) => `${scope.field}:${from}`) : []));
	const locked = Boolean(readOnly || disabled);

	/**
	 * Sets one setting's entry, every other kept.
	 *
	 * @param field - The setting.
	 * @param entry - Its entry.
	 */
	const set = (field: string, entry: CredentialScopeValue): void => onChange({ ...value, [field]: entry });

	/**
	 * One end of a range typed: a number is stored; anything else is held as typed until it is one.
	 *
	 * @param scope - The setting.
	 * @param end - Which end.
	 * @param text - What is typed.
	 */
	const typed = (scope: CredentialTypeScope, end: 'min' | 'max', text: string): void => {
		const key = `${scope.field}:${end}`;
		const number = text.trim() === '' ? Number.NaN : Number(text);
		if (!Number.isFinite(number)) {
			setDrafts((was) => ({ ...was, [key]: text }));
			return;
		}
		setDrafts((was) => Object.fromEntries(Object.entries(was).filter(([held]) => held !== key)));
		const range = rangeEntry(value[scope.field]) ?? { min: scope.min ?? number, max: scope.max ?? number };
		set(scope.field, { ...range, [end]: number });
	};

	/**
	 * Opens or closes one group of a setting's choices.
	 *
	 * @param key - The setting and the group's service, `<field>:<service>`.
	 * @param open - Whether it is open.
	 */
	const toggleGroup = (key: string, open: boolean): void =>
		setOpened((was) => {
			const next = new Set(was);
			if (open) next.add(key);
			else next.delete(key);
			return next;
		});

	/**
	 * A choice setting: All, then its choices; choices of several services as
	 * one group each, the group of the service the screen was opened from first.
	 *
	 * @param scope - The setting.
	 * @returns The field's control.
	 */
	const choiceControl = (scope: CredentialTypeScope): ReactElement => {
		const entry = value[scope.field];
		const all = entry === ALL;
		const listed = Array.isArray(entry) ? entry : [];
		const savedEntry = saved[scope.field];
		const inUse = new Set([...listed, ...(Array.isArray(savedEntry) ? savedEntry : [])]);
		// A deprecated choice is offered only while the connection lists it
		const choices = (scope.choices ?? []).filter((choice) => !choice.deprecated || inUse.has(choice.value));
		const groups = choiceGroups(choices, from);
		const why = groupsLine(groups, from);

		/** One choice's checkbox, ticked by its value wherever it is listed. */
		const row = (choice: CredentialScopeChoice, style?: CSSProperties): ReactElement => <Checkbox key={`${choice.service}:${choice.value}`} label={markDeprecated(choice.title, choice.deprecated === true)} checked={all || listed.includes(choice.value)} disabled={locked || all} style={style} onChange={(ticked) => set(scope.field, choiceEntryWith(scope, entry, choice.value, ticked))} />;

		/** One group: its line, and, open, "All <name>" then its choices. */
		const group = (held: IChoiceGroup): ReactElement => {
			const key = `${scope.field}:${held.service}`;
			const open = opened.has(key);
			const every = held.choices.every((choice) => listed.includes(choice.value));
			return (
				<Disclosure key={key} id={`${fieldId(scope.field)}-${held.service}`} summary={groupLine(held, entry, groups)} open={open} onToggle={(next) => toggleGroup(key, next)}>
					{open && (
						<>
							<Checkbox label={`All ${held.name}`} checked={every} disabled={locked} onChange={(ticked) => set(scope.field, groupEntryWith(scope, entry, held, ticked))} />
							{held.choices.map((choice) => row(choice))}
						</>
					)}
				</Disclosure>
			);
		};

		return (
			<div id={fieldId(scope.field)} role="group" aria-labelledby={`${fieldId(scope.field)}-label`} style={styles.box}>
				{/* Unticked, the group the screen was opened from allows nothing until the person ticks what it should; the other groups keep theirs but the values they share with it */}
				<Checkbox label={ALL_CHOICES_LABEL} checked={all} disabled={locked} onChange={(ticked) => set(scope.field, ticked ? ALL : entryUntickedAll(scope, groups, from))} />
				<div style={styles.divider} />
				{/* While All is ticked the choices are one line; unticked, each is drawn to be ticked, by group when there are several */}
				{all ? (
					<span style={styles.none}>{allChoicesLine(new Set(choices.map((choice) => choice.value)).size)}</span>
				) : groups.length > 1 ? (
					<div style={styles.groups}>
						{why && <span style={styles.groupsLine}>{why}</span>}
						{groups.map(group)}
					</div>
				) : (
					choices.map((choice) => row(choice, styles.choice))
				)}
				{/* A value no service declares now: shown ticked, to be unticked (the server drops it on the next save) */}
				{unknownChoices(scope, entry).map((gone) => (
					<Checkbox key={`gone:${gone}`} label={`${gone} (no longer available)`} checked disabled={locked} style={styles.choice} onChange={(ticked) => !ticked && set(scope.field, listed.filter((value) => value !== gone))} />
				))}
				{!all && listed.length === 0 && <span style={styles.none}>{NONE_ALLOWED_LINE}</span>}
			</div>
		);
	};

	/**
	 * A number setting: from and to, inside its declared range.
	 *
	 * @param scope - The setting.
	 * @returns The field's control.
	 */
	const numberControl = (scope: CredentialTypeScope): ReactElement => {
		const range = rangeEntry(value[scope.field]);
		const shown = (end: 'min' | 'max'): string => drafts[`${scope.field}:${end}`] ?? (range ? String(range[end]) : '');
		const end = (which: 'min' | 'max', words: string, id?: string): ReactElement => (
			<InputField id={id} type="number" step="any" min={scope.min} max={scope.max} value={shown(which)} readOnly={readOnly} disabled={disabled} aria-label={`${scope.title} ${words}`} style={styles.rangeInput} onChange={(event) => typed(scope, which, event.target.value)} />
		);
		return (
			<div style={styles.range}>
				{end('min', 'from', fieldId(scope.field))}
				<span style={styles.rangeWord}>to</span>
				{end('max', 'to')}
			</div>
		);
	};

	/**
	 * Marks a text setting as listed by the person, or no longer.
	 *
	 * @param field - The setting.
	 * @param on - Whether its rows are being listed.
	 */
	const markListing = (field: string, on: boolean): void =>
		setListing((was) => {
			const next = new Set(was);
			if (on) next.add(field);
			else next.delete(field);
			return next;
		});

	/**
	 * A text setting: All, then, unticked, rows of values with Add and Remove.
	 *
	 * @param scope - The setting.
	 * @returns The field's control.
	 */
	const textControl = (scope: CredentialTypeScope): ReactElement => {
		const entry = value[scope.field];
		const all = allowsEveryValue(entry) && !listing.has(scope.field);
		const list = Array.isArray(entry) ? entry : [];
		const property = { name: scope.field, title: scope.title, type: 'array', item: { type: 'string', placeholder: TEXT_PLACEHOLDER } } as ServiceProperty;

		/** All ticked or unticked: unticked lists from no value; ticked over listed values asks the pane first. */
		const tickAll = (ticked: boolean): void => {
			if (!ticked) {
				markListing(scope.field, true);
				set(scope.field, []);
				return;
			}
			markListing(scope.field, false);
			if (allowsEveryValue(entry) || !list.some((row) => row.trim() !== '')) set(scope.field, [ALL]);
			else onAskAll(scope.field);
		};

		return (
			<>
				<div style={styles.box}>
					<Checkbox label={ALL_CHOICES_LABEL} checked={all} disabled={locked} onChange={tickAll} />
				</div>
				{!all && <ArrayWidget id={fieldId(scope.field)} property={property} stored={list} value={list} disabled={locked} onChange={(next) => set(scope.field, next.map((row) => (typeof row === 'string' ? row : String(row ?? ''))))} />}
				{/* Nothing allowed yet: a node naming this connection would be refused */}
				{!readOnly && allowsNothing(scope, entry) && (
					<div style={styles.warning}>
						<Banner variant="warning">{allowsNoneWarning(scope)}</Banner>
					</div>
				)}
			</>
		);
	};

	return (
		<>
			{scopes.map((scope) => {
				const entry = value[scope.field];
				const problem = scope.kind === 'text' ? textValueProblems(Array.isArray(entry) ? entry : [], { segment: scope.segment === true }).join(' ') : scope.kind === 'number' ? numberProblem(scope) : null;
				return (
					<PropertyField key={scope.field} id={fieldId(scope.field)} title={allowedHeading(scope)} error={readOnly ? null : problem || null}>
						{scope.kind === 'choice' ? choiceControl(scope) : scope.kind === 'number' ? numberControl(scope) : textControl(scope)}
					</PropertyField>
				);
			})}
			{/* A setting no node of the type narrows now: said, with Remove (the server drops it on the next save) */}
			{unknownSettings(scopes, value).map((field) => (
				<div key={`gone:${field}`} style={styles.gone}>
					<span>{`"${field}" is no longer available.`}</span>
					{!readOnly && (
						<Button
							variant="ghost"
							small
							disabled={locked}
							onClick={() => {
								const { [field]: _removed, ...rest } = value;
								onChange(rest);
							}}
						>
							Remove
						</Button>
					)}
				</div>
			))}
		</>
	);
}
