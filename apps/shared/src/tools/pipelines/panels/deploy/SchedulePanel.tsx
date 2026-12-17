// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * SchedulePanel — the per-source schedule editor (deploy v4 mockup panel).
 *
 * A stock DetailPanel hosting the v4 design: a SCHEDULE section of radio
 * options — On demand / Repeating interval / Daily / Weekly / Advanced cron
 * — where the selected option expands in place, a RUN FOR section, a
 * human-worded summary line whose next-occurrence comes from the SERVER's
 * single cron evaluator (nothing here ever parses cron for display), and a
 * Cancel / Save footer.
 *
 * The pickers GENERATE the 5-field cron the wire stores; an existing cron
 * is reverse-mapped into the matching picker when it has one of the picker
 * shapes, and lands in Advanced otherwise. Choosing "On demand" clears the
 * schedule (confirmed — it stops future runs).
 *
 * The source's kind (sourceKind.ts) narrows what the editor offers: a
 * listener never finishes on its own, so its schedule needs a fixed window
 * ("until the pipeline finishes" is not offered); a request source takes no
 * schedule, so a schedule stored on one can only be cleared, and the editor
 * says why. No run-now is offered for a request source.
 */

import React, { useEffect, useMemo, useState, CSSProperties, ReactNode } from 'react';

import { commonStyles } from 'shell';
import { Button } from 'shell';
import { ConfirmDialog } from 'shell';
import { DetailPanel } from 'shell';
import { InputField } from 'shell';
import { formatTime } from 'shell';
import { ParameterForm, parameterTexts, parameterValues } from 'shared/components/parameter-form';
import type { IFormParameter, IParameterValues } from 'shared/components/parameter-form';

import type { SchedulePreviewResult } from './DeploymentView';
import { scheduleEditorRulesOf, scheduleSaveProblem, takesRunNow } from './sourceKind';
import type { SourceKind } from './sourceKind';

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link SchedulePanel}. */
export interface ISchedulePanelProps {
	/** Whether the panel is open (DetailPanel renders nothing when closed). */
	open: boolean;
	/** The source being scheduled (subtitle identity; title uses the name). */
	sourceId: string;
	/** Source display name from the artifact (falls back to the id). */
	sourceName?: string;
	/** How work reaches the source (narrows what the editor offers); absent = unknown, nothing narrowed. */
	sourceKind?: SourceKind;
	/** Context line: team display name. */
	teamName: string;
	/** Context line: pipeline display name. */
	pipelineName: string;
	/** The source's current cron ('' = manual / on demand). */
	initialCron: string;
	/** The source's current run window in seconds (undefined = until finished). */
	initialTtl?: number;
	/** The DISPATCH this deployment stores for the source: the question every
	    firing asks, and the parameter values it runs with. Read for a
	    `dispatched` source; every other kind carries none. */
	initialDispatch?: { payload?: string; params?: Record<string, unknown> };
	/** The pipeline's public parameters, as `interfaces()` describes them; the
	    form renders from these and shows nothing when the list is empty. */
	parameters?: readonly IFormParameter[];
	/** Persist the schedule: cron (null clears) + run window (null = until
	    finished), and the dispatch a `dispatched` source's firings carry. */
	onSave: (cron: string | null, ttl: number | null, dispatch?: { payload: string; params: Record<string, unknown> }) => Promise<void>;
	/** The schedule's paused state (renders the Pause/Resume footer verb). */
	paused?: boolean;
	/** Pause/resume THIS schedule, preserving cron/ttl (footer verb; only a
	    stored schedule can pause, so it renders only when one exists). */
	onSetPaused?: (paused: boolean) => Promise<void>;
	/** Dismiss without saving. */
	onClose: () => void;
	/** Cron preview via the server's single evaluator. */
	previewSchedule?: (cron: string, count: number) => Promise<SchedulePreviewResult>;
	/** True while this source has a live run (shows Stop instead of Run). */
	running?: boolean;
	/** Start this source now (the record panel owns the verbs — house rule). */
	onRunNow?: () => void;
	/** Stop this source's live run (confirmed by the owner view). */
	onStopRun?: () => void;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Trigger choices, in mockup order. */
type TriggerKind = 'demand' | 'interval' | 'daily' | 'weekly' | 'cron';

/** Interval units the picker offers. */
type IntervalUnit = 'minutes' | 'hours';

/** Largest interval each unit can express in a 5-field cron — a step
    expression only divides within its own field (59 minutes, 23 hours). */
const INTERVAL_MAX: Record<IntervalUnit, number> = { minutes: 59, hours: 23 };

/** Day chips, Monday-first (labels) with their cron day-of-week numbers. */
const DAY_CHIPS: Array<{ label: string; cron: number }> = [
	{ label: 'M', cron: 1 },
	{ label: 'T', cron: 2 },
	{ label: 'W', cron: 3 },
	{ label: 'T', cron: 4 },
	{ label: 'F', cron: 5 },
	{ label: 'S', cron: 6 },
	{ label: 'S', cron: 0 },
];

/** Debounce for server preview requests while editing (ms). */
const PREVIEW_DEBOUNCE_MS = 400;

// =============================================================================
// STYLES (v4 mockup panel vocabulary over --rr-* tokens)
// =============================================================================

const S = {
	sectionLabel: {
		...commonStyles.labelUppercase,
		padding: '14px 0 4px',
	} as CSSProperties,
	option: (selected: boolean, enabled: boolean): CSSProperties => ({
		margin: '6px 0',
		border: selected ? '2px solid var(--rr-brand)' : '1px solid var(--rr-border)',
		borderRadius: 9,
		padding: selected ? '9px 13px' : '10px 14px',
		display: 'flex',
		gap: 11,
		background: selected ? 'color-mix(in srgb, var(--rr-brand) 3%, transparent)' : 'transparent',
		cursor: enabled ? 'pointer' : 'default',
		opacity: enabled ? 1 : 0.55,
	}),
	optionDashed: {
		borderStyle: 'dashed',
	} as CSSProperties,
	radio: (selected: boolean): CSSProperties => ({
		width: 16,
		height: 16,
		border: selected ? '2px solid var(--rr-brand)' : '2px solid var(--rr-border-hover)',
		borderRadius: '50%',
		flex: 'none',
		marginTop: 2,
		boxShadow: selected ? 'inset 0 0 0 3.5px var(--rr-bg-paper), inset 0 0 0 10px var(--rr-brand)' : undefined,
	}),
	optionTitle: {
		fontSize: 13.5,
		fontWeight: 600,
	} as CSSProperties,
	optionSub: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		marginTop: 2,
	} as CSSProperties,
	// WHAT IT ASKS: the question a dispatched source's firing carries, and
	// the parameter values beside it (one block, like an option row's body)
	asksBlock: {
		display: 'flex',
		flexDirection: 'column',
		gap: 10,
		border: '1px solid var(--rr-border)',
		borderRadius: 9,
		padding: '10px 14px',
		margin: '6px 0',
	} as CSSProperties,
	promptBox: {
		...commonStyles.inputField,
		width: '100%',
		minHeight: 76,
		padding: '8px 12px',
		resize: 'vertical',
		fontFamily: 'inherit',
		lineHeight: 1.45,
	} as CSSProperties,
	optionForm: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		marginTop: 6,
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
		flexWrap: 'wrap',
	} as CSSProperties,
	numBox: {
		...commonStyles.inputField,
		height: 26,
		width: 64,
		padding: '0 8px',
		fontSize: 12.5,
	} as CSSProperties,
	unitSelect: {
		...commonStyles.inputField,
		height: 26,
		padding: '0 6px',
		fontSize: 12.5,
	} as CSSProperties,
	dayChip: (on: boolean): CSSProperties => ({
		display: 'inline-flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: 28,
		height: 26,
		border: `1px solid ${on ? 'var(--rr-bg-list-active)' : 'var(--rr-border)'}`,
		borderRadius: 6,
		fontSize: 11.5,
		fontWeight: 700,
		background: on ? 'var(--rr-bg-list-active)' : 'var(--rr-bg-paper)',
		color: on ? 'var(--rr-fg-list-active)' : 'var(--rr-text-secondary)',
		cursor: 'pointer',
	}),
	summary: {
		marginTop: 12,
		padding: '9px 12px',
		border: '1px solid var(--rr-border)',
		borderRadius: 7,
		background: 'var(--rr-bg-surface-alt)',
		fontSize: 12.5,
	} as CSSProperties,
	summaryMuted: {
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,
	/** Left-anchored verb group in the panel footer (footer is flex-end). */
	footerLeftVerbs: {
		marginRight: 'auto',
		display: 'flex',
		gap: 8,
	} as CSSProperties,
	errorText: {
		color: 'var(--rr-color-error)',
		fontSize: 12.5,
		marginTop: 8,
	} as CSSProperties,
};

// =============================================================================
// CRON MAPPING (generation + reverse-mapping — display never parses cron)
// =============================================================================

/** Picker state, the panel's source of truth. */
interface PickerState {
	kind: TriggerKind;
	intervalN: number;
	intervalUnit: IntervalUnit;
	/** 'HH:MM' 24h for daily/weekly. */
	time: string;
	/** Selected cron day-of-week numbers (weekly). */
	days: number[];
	/** Raw expression (advanced). */
	cron: string;
}

/** Generate the wire cron from the picker state ('' = on demand). */
function toCron(state: PickerState): string {
	// Step 1: on demand stores no cron at all.
	if (state.kind === 'demand') return '';
	// Step 2: advanced passes the raw expression through untouched.
	if (state.kind === 'cron') return state.cron.trim();
	// Step 3: the pickers construct the canonical 5-field shapes.
	if (state.kind === 'interval') {
		return state.intervalUnit === 'minutes' ? `*/${state.intervalN} * * * *` : `0 */${state.intervalN} * * *`;
	}
	const [hour, minute] = state.time.split(':').map((part) => parseInt(part, 10));
	if (state.kind === 'daily') return `${minute} ${hour} * * *`;
	const days = [...state.days].sort((a, b) => a - b).join(',');
	return `${minute} ${hour} * * ${days || '*'}`;
}

/** Reverse-map an existing cron into the picker that expresses it. */
function fromCron(cron: string): PickerState {
	const base: PickerState = { kind: 'demand', intervalN: 1, intervalUnit: 'hours', time: '08:00', days: [1, 3, 5], cron: '' };
	const trimmed = cron.trim();
	if (!trimmed) return base;

	// The three picker shapes; anything else lands in Advanced verbatim.
	const minuteInterval = /^\*\/(\d{1,2}) \* \* \* \*$/.exec(trimmed);
	if (minuteInterval) return { ...base, kind: 'interval', intervalN: parseInt(minuteInterval[1], 10), intervalUnit: 'minutes' };
	const hourInterval = /^0 \*\/(\d{1,2}) \* \* \*$/.exec(trimmed);
	if (hourInterval) return { ...base, kind: 'interval', intervalN: parseInt(hourInterval[1], 10), intervalUnit: 'hours' };
	const daily = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(trimmed);
	if (daily) return { ...base, kind: 'daily', time: `${daily[2].padStart(2, '0')}:${daily[1].padStart(2, '0')}` };
	const weekly = /^(\d{1,2}) (\d{1,2}) \* \* ([\d,]+)$/.exec(trimmed);
	if (weekly) return { ...base, kind: 'weekly', time: `${weekly[2].padStart(2, '0')}:${weekly[1].padStart(2, '0')}`, days: weekly[3].split(',').map((d) => parseInt(d, 10)) };
	return { ...base, kind: 'cron', cron: trimmed };
}

/** Day names for weekly wording, cron day-of-week order. */
const DAY_NAMES = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/**
 * Render a wire 'HH:MM' (24h — the cron/time-input format) as a clock time
 * in the BROWSER's locale, the same ambient format every other time in the
 * product uses ('18:15' -> '6:15 PM' for en-US, '18:15' for de-DE).
 *
 * @param time - 24h 'HH:MM' from the picker/cron.
 * @returns The locale-formatted clock time (the input verbatim if malformed).
 */
function formatClock(time: string): string {
	const [hour, minute] = time.split(':').map((part) => parseInt(part, 10));
	if (Number.isNaN(hour) || Number.isNaN(minute)) return time;
	// A throwaway local date carries the pair through the locale formatter;
	// only the clock fields render, so the date chosen is irrelevant.
	const date = new Date();
	date.setHours(hour, minute, 0, 0);
	return date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

/** Human wording for the summary line (from picker state, never cron). */
function summaryWording(state: PickerState): string {
	switch (state.kind) {
		case 'demand':
			return 'On demand: runs only when you trigger it';
		case 'interval':
			return state.intervalN === 1 ? `Runs every ${state.intervalUnit.slice(0, -1)}` : `Runs every ${state.intervalN} ${state.intervalUnit}`;
		case 'daily':
			return `Runs daily at ${formatClock(state.time)}`;
		case 'weekly': {
			const days = [...state.days].sort((a, b) => (a === 0 ? 7 : a) - (b === 0 ? 7 : b)).map((d) => DAY_NAMES[d] ?? String(d));
			return `Runs ${days.join(', ')} at ${formatClock(state.time)}`;
		}
		default:
			return 'Runs on the cron schedule';
	}
}

/**
 * Human wording for a stored run window.
 *
 * @param ttl - Seconds, or undefined for finish-bounded runs.
 * @returns e.g. 'up to 30 minutes', '' when finish-bounded.
 */
export function describeTtl(ttl?: number): string {
	if (!ttl) return '';
	if (ttl % 3600 === 0) return `up to ${ttl / 3600} ${ttl === 3600 ? 'hour' : 'hours'}`;
	const minutes = Math.round(ttl / 60);
	return `up to ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
}

/**
 * Human wording for a stored cron — THE one mapper every surface uses
 * (schedule rows, tiles, where-live summaries). Reverse-maps the picker
 * shapes; anything else renders the raw expression (the Advanced case).
 *
 * @param cron - The stored 5-field expression ('' = manual).
 * @returns Short human wording, e.g. 'every 30 minutes', 'daily at 08:00'.
 */
export function describeCron(cron: string): string {
	const state = fromCron(cron);
	if (state.kind === 'demand') return 'manual';
	if (state.kind === 'cron') return cron.trim();
	// Reuse the editor's wording, without the leading 'Runs '.
	return summaryWording(state).replace(/^Runs /, '');
}

/**
 * A values map as text, key order removed: two maps with the same values
 * compare equal however they were built.
 *
 * @param values - The map.
 * @returns Its JSON with the keys sorted.
 */
function sortedJson(values: Record<string, unknown>): string {
	return JSON.stringify(Object.fromEntries(Object.entries(values).sort(([a], [b]) => a.localeCompare(b))));
}

/** What a save does with a dispatched source's question and values. */
export interface IDispatchSave {
	/** Why the dispatch stops the save, or null. */
	problem: string | null;
	/** The dispatch to store, or undefined to leave the stored one as it is. */
	dispatch?: { payload: string; params: Record<string, unknown> };
}

/**
 * What a save does with the dispatch fields, given what the save does to the schedule.
 *
 * A save that keeps or sets a schedule, or stores the dispatch an on-demand
 * run asks with, stores these fields, so a value the form refuses (or a
 * required one left empty) stops it. CLEARING a stored schedule fires
 * nothing, so the fields' problems do not stop it; but the values a form
 * with a problem amounts to leave out what it refused, so they are not
 * stored over the stored dispatch either.
 *
 * @param asks - The source is dispatched (its schedule stores a dispatch).
 * @param clearing - The save clears a stored schedule.
 * @param payload - The staged question.
 * @param staged - What the parameter form amounts to.
 * @returns The problem that stops the save, and the dispatch to store.
 */
export function dispatchSaveOf(asks: boolean, clearing: boolean, payload: string, staged: IParameterValues): IDispatchSave {
	if (!asks) return { problem: null };
	if (clearing && staged.problem) return { problem: null };
	return { problem: staged.problem, dispatch: { payload, params: staged.values } };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The v4 schedule editor panel. See the module docstring.
 */
export const SchedulePanel: React.FC<ISchedulePanelProps> = ({ open, sourceId, sourceName, sourceKind, teamName, pipelineName, initialCron, initialTtl, initialDispatch, parameters, onSave, onClose, paused = false, onSetPaused, previewSchedule, running, onRunNow, onStopRun }) => {
	// What the source's kind allows: a request source's stored schedule can
	// only be cleared (the picker starts at On demand, which clears it, and
	// no window applies); a listener's schedule needs a fixed window, so it
	// starts on one
	const rules = scheduleEditorRulesOf(sourceKind, sourceName || sourceId);
	const [picker, setPicker] = useState<PickerState>(() => fromCron(rules.clearOnly ? '' : initialCron));
	// RUN FOR: finish-bounded, or a fixed window (seconds on the wire).
	const [runFor, setRunFor] = useState<'finish' | 'window'>((initialTtl && !rules.clearOnly) || rules.windowRequired ? 'window' : 'finish');
	const [windowN, setWindowN] = useState<number>(initialTtl ? (initialTtl % 3600 === 0 ? initialTtl / 3600 : Math.max(1, Math.round(initialTtl / 60))) : 30);
	const [windowUnit, setWindowUnit] = useState<'minutes' | 'hours'>(initialTtl && initialTtl % 3600 === 0 ? 'hours' : 'minutes');
	const [preview, setPreview] = useState<SchedulePreviewResult | null>(null);
	const [clearConfirm, setClearConfirm] = useState(false);
	const [discardConfirm, setDiscardConfirm] = useState(false);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');

	// WHAT IT ASKS — only a dispatched source has it: the start carries the
	// work, so the schedule stores the question and the values to ask it with
	const asks = sourceKind === 'dispatched';
	const exposed = useMemo(() => parameters ?? [], [parameters]);
	// The stored dispatch as two VALUES: the host builds `initialDispatch` in
	// its JSX, so the object is new on every render of it, and an effect that
	// depended on its identity would re-seed these fields — wiping what is
	// being typed — every time the host re-rendered. A string compares by
	// value, as the cron and the ttl seeds do
	const storedPayload = initialDispatch?.payload ?? '';
	const storedParams = JSON.stringify(initialDispatch?.params ?? {});
	const [payload, setPayload] = useState(storedPayload);
	const [paramText, setParamText] = useState<Record<string, string>>(() => parameterTexts(exposed, initialDispatch?.params));

	// Re-seed the picker whenever the panel opens on a (new) source.
	useEffect(() => {
		if (open) {
			// Step 1: the stored schedule into the pickers, as the source's kind allows it
			setPicker(fromCron(rules.clearOnly ? '' : initialCron));
			setRunFor((initialTtl && !rules.clearOnly) || rules.windowRequired ? 'window' : 'finish');
			setWindowN(initialTtl ? (initialTtl % 3600 === 0 ? initialTtl / 3600 : Math.max(1, Math.round(initialTtl / 60))) : 30);
			setWindowUnit(initialTtl && initialTtl % 3600 === 0 ? 'hours' : 'minutes');
			// Step 2: the stored dispatch into its own fields
			setPayload(storedPayload);
			setParamText(parameterTexts(exposed, JSON.parse(storedParams) as Record<string, unknown>));
			// Step 3: nothing of the previous source's editing carries over
			setPreview(null);
			setDiscardConfirm(false);
			setError('');
		}
	}, [open, sourceId, initialCron, initialTtl, rules.clearOnly, rules.windowRequired, storedPayload, storedParams, exposed]);

	const cron = useMemo(() => toCron(picker), [picker]);

	// Debounced SERVER preview: validity + the next occurrence — the single
	// evaluator renders every "next:" in the product.
	useEffect(() => {
		if (!open || !cron || !previewSchedule) {
			setPreview(null);
			return;
		}
		const timer = setTimeout(() => {
			previewSchedule(cron, 1)
				.then(setPreview)
				.catch(() => setPreview(null));
		}, PREVIEW_DEBOUNCE_MS);
		return () => clearTimeout(timer);
	}, [open, cron, previewSchedule]);

	// The staged run window in seconds ('until finished' and 'on demand' both
	// store none), and the DIRTY flag against the stored schedule — Save's
	// presence IS the dirty indicator (style guide), and dirty arms the
	// panel's X / Escape discard guard.
	const stagedTtl = cron && runFor === 'window' ? windowN * (windowUnit === 'hours' ? 3600 : 60) : null;
	// What the typed parameter values amount to: the values to store, and the
	// first thing wrong with them (a required one left empty, a value its
	// field refuses). The same rules the Playground's form follows
	const staged = useMemo(() => parameterValues(exposed, paramText), [exposed, paramText]);
	// Dirty by VALUE, key order included: a map the server returned in another
	// order is the same stored dispatch, and must not offer a Save that saves
	// nothing
	const dispatchDirty = asks && (payload !== storedPayload || sortedJson(staged.values) !== sortedJson(JSON.parse(storedParams) as Record<string, unknown>));
	const dirty = cron !== initialCron.trim() || stagedTtl !== (initialTtl ?? null) || dispatchDirty;
	// The server's rule for this source, checked before the round trip; a
	// dispatched source's question and its required values are part of it
	// unless the save clears a stored schedule
	const clearing = picker.kind === 'demand' && Boolean(initialCron.trim());
	const dispatchSave = dispatchSaveOf(asks, clearing, payload, staged);
	const saveProblem = scheduleSaveProblem(sourceKind, cron, stagedTtl, payload) || dispatchSave.problem;

	/** Persist (confirming a clear — it stops future runs). */
	const save = async (): Promise<void> => {
		setBusy(true);
		setError('');
		try {
			await onSave(cron || null, stagedTtl, dispatchSave.dispatch);
			onClose();
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err));
		} finally {
			setBusy(false);
		}
	};

	/** Pause/resume this schedule in place (the panel stays open). */
	const togglePause = async (): Promise<void> => {
		if (!onSetPaused) return;
		setBusy(true);
		setError('');
		try {
			await onSetPaused(!paused);
		} catch (err) {
			setError(err instanceof Error ? err.message : String(err));
		} finally {
			setBusy(false);
		}
	};

	const invalidCron = Boolean(cron) && preview !== null && preview.valid === false;

	/** One selectable option row (mockup .opt/.radio grammar). Carries real
	    radio semantics — role/aria-checked/tab stop and Enter/Space — so the
	    form is keyboard-completable. The keydown ignores events bubbling out
	    of the row's embedded inputs (Space typed in the cron box must never
	    flip the trigger). */
	const option = (kind: TriggerKind, title: ReactNode, sub: ReactNode, dashed = false): ReactNode => {
		// A row is inert while saving; on a request source every trigger but On demand is (its schedule only clears)
		const locked = busy || (rules.clearOnly && kind !== 'demand');
		return (
			<div
				style={{ ...S.option(picker.kind === kind, !locked), ...(dashed ? S.optionDashed : {}) }}
				role="radio"
				aria-checked={picker.kind === kind}
				aria-disabled={locked || undefined}
				tabIndex={locked ? -1 : 0}
				onClick={() => !locked && setPicker((prev) => ({ ...prev, kind }))}
				onKeyDown={(e) => {
					if (locked || e.target !== e.currentTarget) return;
					if (e.key === 'Enter' || e.key === ' ') {
						e.preventDefault();
						setPicker((prev) => ({ ...prev, kind }));
					}
				}}
			>
				<span style={S.radio(picker.kind === kind)} />
				<div style={{ flex: 1 }}>
					<div style={S.optionTitle}>{title}</div>
					{sub}
				</div>
			</div>
		);
	};

	// RUN FOR's rows: a listener never runs until it finishes, and on a
	// request source neither row applies (its schedule only clears)
	const finishLocked = busy || rules.windowRequired || rules.clearOnly;
	const windowLocked = busy || rules.clearOnly;

	return (
		<>
			<DetailPanel
				open={open}
				onClose={onClose}
				title={`Schedule: ${pipelineName ? `${pipelineName}/` : ''}${sourceName || sourceId}`}
				subtitle={`When this source's deployed pipeline runs on ${teamName}, and how long each run stays up.`}
				busy={busy}
				dirty={dirty && !rules.clearOnly}
				editing
				onExitMode={onClose}
				footer={
					<>
						{/* Record-level verbs at the LEFT edge (footer convention):
						    Pause/Resume (only a stored schedule can pause) and the
						    run verbs. [Save schedule] + [Cancel] MATERIALIZE on the
						    first change — their presence IS the dirty indicator; a
						    dirty Cancel routes through the discard confirm. Pristine
						    panels close via X / Escape. A request source's stored
						    schedule offers only [Clear schedule] + [Cancel]: no
						    pause, no run (its callers start it), nothing to discard. */}
						<span style={S.footerLeftVerbs}>
							{onSetPaused && Boolean(initialCron.trim()) && !rules.clearOnly && (
								<Button variant="secondary" small disabled={busy} onClick={() => void togglePause()}>
									{paused ? 'Resume' : 'Pause'}
								</Button>
							)}
							{onRunNow && !running && takesRunNow(sourceKind) && (
								<Button variant="danger" small disabled={busy} onClick={onRunNow}>
									Run
								</Button>
							)}
							{onStopRun && running && (
								<Button variant="danger" small disabled={busy} onClick={onStopRun}>
									Stop
								</Button>
							)}
						</span>
						{dirty && (
							<>
								<Button variant="primary" small disabled={busy || invalidCron || Boolean(saveProblem) || (picker.kind === 'cron' && !picker.cron.trim()) || (picker.kind === 'weekly' && picker.days.length === 0)} onClick={() => (clearing ? setClearConfirm(true) : void save())}>
									{busy ? 'Saving…' : rules.clearOnly ? 'Clear schedule' : 'Save schedule'}
								</Button>
								<Button variant="ghost" small disabled={busy} onClick={() => (rules.clearOnly ? onClose() : setDiscardConfirm(true))}>
									Cancel
								</Button>
							</>
						)}
					</>
				}
			>
				<div>
					{/* ── SCHEDULE — the trigger ────────────────────────────── */}
					<div style={S.sectionLabel} id="schedule-trigger-label">
						Schedule
					</div>
					<div role="radiogroup" aria-labelledby="schedule-trigger-label">
						{option('demand', 'On demand', <div style={S.optionSub}>Stored on the server; runs only when you trigger it.</div>)}
						{option(
							'interval',
							'Repeating interval',
							picker.kind === 'interval' ? (
								<div style={S.optionForm}>
									Every
									<input style={S.numBox} type="number" min={1} max={INTERVAL_MAX[picker.intervalUnit]} value={picker.intervalN} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setPicker((prev) => ({ ...prev, intervalN: Math.min(INTERVAL_MAX[prev.intervalUnit], Math.max(1, parseInt(e.target.value, 10) || 1)) }))} />
									{/* Switching units re-clamps N — 45 minutes is valid, 45 hours is not. */}
									<select style={S.unitSelect} value={picker.intervalUnit} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setPicker((prev) => { const unit = e.target.value as IntervalUnit; return { ...prev, intervalUnit: unit, intervalN: Math.min(INTERVAL_MAX[unit], prev.intervalN) }; })}>
										<option value="minutes">minutes</option>
										<option value="hours">hours</option>
									</select>
								</div>
							) : (
								<div style={S.optionSub}>Every N minutes or hours.</div>
							)
						)}
						{option(
							'daily',
							'Daily',
							picker.kind === 'daily' ? (
								<div style={S.optionForm}>
									Run at
									<input style={{ ...S.numBox, width: 118 }} type="time" value={picker.time} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setPicker((prev) => ({ ...prev, time: e.target.value || prev.time }))} />
								</div>
							) : (
								<div style={S.optionSub}>Once a day at a set time.</div>
							)
						)}
						{option(
							'weekly',
							'Weekly',
							picker.kind === 'weekly' ? (
								<div style={S.optionForm}>
									{DAY_CHIPS.map((day, index) => (
										<span
											key={index}
											style={S.dayChip(picker.days.includes(day.cron))}
											role="checkbox"
											aria-checked={picker.days.includes(day.cron)}
											aria-label={day.label}
											tabIndex={busy ? -1 : 0}
											onClick={(e) => {
												e.stopPropagation();
												if (busy) return;
												setPicker((prev) => ({ ...prev, days: prev.days.includes(day.cron) ? prev.days.filter((d) => d !== day.cron) : [...prev.days, day.cron] }));
											}}
											onKeyDown={(e) => {
												// Chip toggles never reach the row radio (stop both paths).
												e.stopPropagation();
												if (busy) return;
												if (e.key === 'Enter' || e.key === ' ') {
													e.preventDefault();
													setPicker((prev) => ({ ...prev, days: prev.days.includes(day.cron) ? prev.days.filter((d) => d !== day.cron) : [...prev.days, day.cron] }));
												}
											}}
										>
											{day.label}
										</span>
									))}
									<span>at</span>
									<input style={{ ...S.numBox, width: 118 }} type="time" value={picker.time} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setPicker((prev) => ({ ...prev, time: e.target.value || prev.time }))} />
								</div>
							) : (
								<div style={S.optionSub}>On chosen weekdays at a set time.</div>
							)
						)}
						{option(
							'cron',
							<span style={{ color: 'var(--rr-text-secondary)' }}>Advanced: cron expression</span>,
							picker.kind === 'cron' ? (
								<div style={S.optionForm}>
									<InputField value={picker.cron} placeholder="*/30 * * * *" disabled={busy} style={{ width: '100%' }} onClick={(e) => e.stopPropagation()} onChange={(e) => setPicker((prev) => ({ ...prev, cron: e.target.value }))} />
								</div>
							) : (
								<div style={S.optionSub}>Last resort for shapes the pickers cannot express. Validated and previewed by the server before it can be saved.</div>
							),
							true
						)}
					</div>

					{/* ── WHAT IT ASKS — a dispatched source's firing carries it ── */}
					{asks && (
						<>
							<div style={S.sectionLabel} id="schedule-asks-label">
								What it asks
							</div>
							<div style={S.asksBlock} aria-labelledby="schedule-asks-label">
								<div style={S.optionSub}>{rules.note}</div>
								{/* A raw <textarea>: the shell barrel has no multi-line
								    input, and a prompt is written in paragraphs. */}
								<textarea
									style={S.promptBox}
									value={payload}
									disabled={busy}
									rows={4}
									placeholder="Research current trends in the AI industry and write a one-page brief with sources."
									aria-label="The question every firing asks"
									onChange={(e) => setPayload(e.target.value)}
								/>
								{exposed.length > 0 && (
									<ParameterForm
										parameters={exposed}
										texts={paramText}
										disabled={busy}
										idPrefix={`rr-schedule-param-${sourceId}`}
										onChange={(name, text) => setParamText((prev) => ({ ...prev, [name]: text }))}
									/>
								)}
							</div>
						</>
					)}

					{/* ── RUN FOR — duration is part of the schedule ─────────── */}
					<div style={S.sectionLabel} id="schedule-runfor-label">
						Run for
					</div>
					<div role="radiogroup" aria-labelledby="schedule-runfor-label">
						{/* A listener never finishes on its own: this option is not
						    offered for one, and its line says why. */}
						<div
							style={S.option(runFor === 'finish', !finishLocked)}
							role="radio"
							aria-checked={runFor === 'finish'}
							aria-disabled={finishLocked || undefined}
							tabIndex={finishLocked ? -1 : 0}
							onClick={() => !finishLocked && setRunFor('finish')}
							onKeyDown={(e) => {
								if (finishLocked || e.target !== e.currentTarget) return;
								if (e.key === 'Enter' || e.key === ' ') {
									e.preventDefault();
									setRunFor('finish');
								}
							}}
						>
							<span style={S.radio(runFor === 'finish')} />
							<div style={{ flex: 1 }}>
								<div style={S.optionTitle}>Until the pipeline finishes</div>
								<div style={S.optionSub}>{rules.windowRequired ? rules.note : 'The task ends when the source completes. Right for batch sources.'}</div>
							</div>
						</div>
						<div
							style={S.option(runFor === 'window', !windowLocked)}
							role="radio"
							aria-checked={runFor === 'window'}
							aria-disabled={windowLocked || undefined}
							tabIndex={windowLocked ? -1 : 0}
							onClick={() => !windowLocked && setRunFor('window')}
							onKeyDown={(e) => {
								if (windowLocked || e.target !== e.currentTarget) return;
								if (e.key === 'Enter' || e.key === ' ') {
									e.preventDefault();
									setRunFor('window');
								}
							}}
						>
							<span style={S.radio(runFor === 'window')} />
							<div style={{ flex: 1 }}>
								<div style={S.optionTitle}>Fixed window</div>
								{runFor === 'window' ? (
									<div style={S.optionForm}>
										Stay up for
										<input style={S.numBox} type="number" min={1} max={999} value={windowN} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setWindowN(Math.max(1, parseInt(e.target.value, 10) || 1))} />
										<select style={S.unitSelect} value={windowUnit} disabled={busy} onClick={(e) => e.stopPropagation()} onChange={(e) => setWindowUnit(e.target.value as 'minutes' | 'hours')}>
											<option value="minutes">minutes</option>
											<option value="hours">hours</option>
										</select>
										then shut down. Essential for endpoint-style sources that never terminate on their own.
									</div>
								) : (
									<div style={S.optionSub}>Stay up for a set window, then shut down. For endpoint-style sources that never terminate on their own.</div>
								)}
							</div>
						</div>
					</div>

					{/* ── Summary — server-previewed; on a request source, why its schedule only clears ── */}
					<div style={S.summary}>
						{rules.clearOnly ? (
							rules.note
						) : invalidCron ? (
							<span style={{ color: 'var(--rr-color-error)' }}>{preview?.error || 'Invalid cron expression'}</span>
						) : (
							<>
								{summaryWording(picker)}
								{picker.kind !== 'demand' ? (runFor === 'window' ? `, each run up to ${windowN} ${windowUnit}` : ', each run until the pipeline finishes') : ''}
								{cron && preview?.valid && preview.next?.length ? (
									<>
										{' '}
										&middot; next: <b>{formatTime(preview.next[0])}</b> <span style={S.summaryMuted}>(previewed by the server)</span>
									</>
								) : null}
							</>
						)}
					</div>
					{dirty && saveProblem && <div style={S.errorText}>{saveProblem}</div>}
					{error && <div style={S.errorText}>{error}</div>}
				</div>
			</DetailPanel>

			{/* ── Discard guard for the footer Cancel (stock ConfirmDialog) ── */}
			{discardConfirm && (
				<ConfirmDialog
					title="Discard changes?"
					message="Your unsaved changes will be lost."
					confirmLabel="Discard"
					cancelLabel="Keep Editing"
					destructive
					onConfirm={() => {
						setDiscardConfirm(false);
						onClose();
					}}
					onCancel={() => setDiscardConfirm(false)}
				/>
			)}

			{/* ── Clearing confirmation (On demand removes the schedule) ──── */}
			{clearConfirm && (
				<ConfirmDialog
					title={`Stop scheduling ${sourceName || sourceId}?`}
					message={rules.clearOnly ? 'Clearing removes the stored schedule. Its callers still start the source, as they always have.' : 'On demand removes the schedule: the source stops firing automatically and only runs when triggered.'}
					confirmLabel="Save"
					cancelLabel="Cancel"
					onConfirm={() => {
						setClearConfirm(false);
						void save();
					}}
					onCancel={() => setClearConfirm(false)}
				/>
			)}
		</>
	);
};
