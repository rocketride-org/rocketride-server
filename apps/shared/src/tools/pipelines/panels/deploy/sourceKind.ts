// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Which sources take a schedule and a run-now, by how work reaches them.
 *
 * A source's kind is its service's declared `sourceKind` in the services
 * catalog (`ServiceSummary.sourceKind`), the one rule the server applies too:
 *
 * - `request`: its callers start it (webhook, chat, dropper, tools, the
 *   Pipeline Tool). Nothing waits for it at fire time, so it takes no
 *   schedule and no run-now. A schedule stored on one before the rule (or on
 *   a source whose provider changed since) will not fire; it can only be
 *   cleared.
 * - `listener`: it waits for messages of its own (Telegram, Discord) and
 *   never finishes by itself, so its schedule needs a run window; a run-now
 *   runs until it is stopped.
 * - `scan`: it reads a store on its own and finishes; it takes both. A
 *   service that declares no kind, or one the catalog does not know (a custom
 *   node), is a scan, so it stays schedulable.
 * - `dispatched`: the start carries the work (the Agent source). Its callers
 *   start it as a request source's do, but a schedule of it carries a
 *   dispatch of its own, which IS the work the firing does, so it takes both
 *   a schedule and a run-now like a scan. This is the kind that lets one
 *   published agent answer a question asked now and one asked every morning.
 *
 * A source the UI knows only from a stored schedule has no kind here (its
 * component is not in the pipeline held): its controls stay as they are and
 * the server's refusal is the authority.
 *
 * Pure: the DEPLOY page, the schedule editor and the deployment record read
 * their rules here, tested under node:test.
 */

// =============================================================================
// TYPES
// =============================================================================

/** How work reaches a source, as its service declares it. */
export type SourceKind = 'request' | 'listener' | 'scan' | 'dispatched';

/** What a where-live source row shows for its schedule. */
export interface IScheduleControls {
	/** The schedule pill shows, and opens the editor. */
	pill: boolean;
	/** Words after the pill's schedule ('' for none), e.g. that it will not fire. */
	pillNote: string;
	/** The plain text shown in place of the pill ('' while the pill shows). */
	text: string;
}

/** What the schedule editor offers for one source. */
export interface IScheduleEditorRules {
	/** The stored schedule can only be cleared: no trigger, no window, no pause, no run. */
	clearOnly: boolean;
	/** A schedule needs a run window: "until the pipeline finishes" is not offered. */
	windowRequired: boolean;
	/** The one line that says why ('' when nothing is restricted). */
	note: string;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** The kinds a service may declare. */
const SOURCE_KINDS: ReadonlySet<string> = new Set<SourceKind>(['request', 'listener', 'scan', 'dispatched']);

/** The kind of a source whose service declares none: it reads on its own. */
export const DEFAULT_SOURCE_KIND: SourceKind = 'scan';

/** Why a request source shows no schedule or run-now, in one line. */
export const REQUEST_SOURCE_TEXT = 'on request: its callers start it, so it takes no schedule or run-now';

/** The pill's words on a schedule stored on a request source. */
export const REQUEST_SOURCE_PILL_NOTE = "won't fire: request source";

/** Why a listener's schedule needs a run window, in one line. */
export const LISTENER_WINDOW_NOTE = 'A listener does not finish on its own: each run lasts until its window closes, so its schedule needs a fixed window.';

/** What a dispatched source's schedule carries, said where the editor shows it. */
export const DISPATCHED_PAYLOAD_NOTE = 'The start carries the work: each firing asks the question stored below, with the parameter values stored beside it.';

/** Why a dispatched source's schedule cannot be saved without a question. */
export const DISPATCHED_PAYLOAD_PROBLEM = 'This source is asked a question at every firing: write the prompt the schedule should send.';

// =============================================================================
// RULES
// =============================================================================

/**
 * A source's kind from its service's catalog entry: the declared
 * `sourceKind` when it is one of the kinds, else a scan.
 *
 * @param service - The catalog entry of the source's provider, or undefined when unknown.
 * @returns The kind.
 */
export function sourceKindOf(service: unknown): SourceKind {
	// Step 1: the service's own declaration, when it is one of the kinds
	const declared = typeof service === 'object' && service !== null ? (service as { sourceKind?: unknown }).sourceKind : undefined;
	if (typeof declared === 'string' && SOURCE_KINDS.has(declared)) return declared as SourceKind;

	// Step 2: anything else reads on its own
	return DEFAULT_SOURCE_KIND;
}

/**
 * The kind of one source of a pipeline (a deployed artifact, a document):
 * its component's provider's declared kind.
 *
 * @param pipeline - The pipeline; its `components` are read.
 * @param sourceId - The source component's id.
 * @param services - The services catalog, keyed by provider.
 * @returns The kind, or undefined when the pipeline holds no such component.
 */
export function sourceKindIn(pipeline: unknown, sourceId: string, services: Record<string, unknown> | undefined): SourceKind | undefined {
	// Step 1: the source's component in the pipeline, if it holds one
	const components = typeof pipeline === 'object' && pipeline !== null ? (pipeline as { components?: unknown }).components : undefined;
	const component = Array.isArray(components) ? components.find((c) => typeof c === 'object' && c !== null && (c as { id?: unknown }).id === sourceId) : undefined;
	if (!component) return undefined;

	// Step 2: its provider's declaration (a provider the catalog does not know is a scan)
	const provider = (component as { provider?: unknown }).provider;
	return sourceKindOf(typeof provider === 'string' ? services?.[provider] : undefined);
}

/**
 * Whether a source takes a run-now. Only a request source does not (its
 * callers start it); a source of unknown kind keeps the verb.
 *
 * @param kind - The source's kind; undefined when unknown.
 * @returns True when the run-now verb is offered.
 */
export function takesRunNow(kind: SourceKind | undefined): boolean {
	return kind !== 'request';
}

/**
 * What a where-live source row shows for its schedule.
 *
 * @param kind - The source's kind; undefined for a source known only from a stored schedule.
 * @param cron - The stored schedule ('' for none).
 * @returns The row's controls.
 */
export function scheduleControlsOf(kind: SourceKind | undefined, cron: string): IScheduleControls {
	// Step 1: a request source with nothing stored shows why it has no pill
	if (kind === 'request' && !cron.trim()) return { pill: false, pillNote: '', text: REQUEST_SOURCE_TEXT };

	// Step 2: a schedule stored on one keeps its pill, which says it will not fire (its editor clears it)
	if (kind === 'request') return { pill: true, pillNote: REQUEST_SOURCE_PILL_NOTE, text: '' };

	// Step 3: a listener, a scan and a source of unknown kind keep the pill
	return { pill: true, pillNote: '', text: '' };
}

/**
 * What the schedule editor offers for one source.
 *
 * @param kind - The source's kind; undefined when unknown.
 * @param sourceName - The source's display name, for the note.
 * @returns The editor's rules.
 */
export function scheduleEditorRulesOf(kind: SourceKind | undefined, sourceName: string): IScheduleEditorRules {
	// Step 1: a request source's stored schedule will never fire: the editor clears it
	if (kind === 'request') {
		return { clearOnly: true, windowRequired: false, note: `${sourceName} is a request source: its callers start it, so it takes no schedule. This stored schedule will not fire; clear it.` };
	}

	// Step 2: a listener's schedule needs a window to end each run
	if (kind === 'listener') return { clearOnly: false, windowRequired: true, note: LISTENER_WINDOW_NOTE };

	// Step 3: a dispatched source's firing carries its own work, and the run
	// ends when that round trip does — no window, but a question
	if (kind === 'dispatched') return { clearOnly: false, windowRequired: false, note: DISPATCHED_PAYLOAD_NOTE };

	// Step 4: a scan, or a source of unknown kind, is unrestricted
	return { clearOnly: false, windowRequired: false, note: '' };
}

/**
 * Why a staged schedule cannot be saved, or null when it can: the server's
 * rule, checked before the round trip. Clearing (no cron) is always allowed.
 *
 * @param kind - The source's kind; undefined when unknown.
 * @param cron - The staged cron ('' clears).
 * @param ttl - The staged run window in seconds; null for none.
 * @param payload - The staged dispatch's text, for a kind whose firing
 *                  carries one; ignored for every other kind.
 * @returns The problem in one sentence, or null.
 */
export function scheduleSaveProblem(kind: SourceKind | undefined, cron: string, ttl: number | null, payload?: string): string | null {
	// Step 1: clearing a schedule is always allowed
	if (!cron.trim()) return null;

	// Step 2: a request source takes none; a listener's needs a window
	if (kind === 'request') return 'A request source takes no schedule: clear it instead.';
	if (kind === 'listener' && !ttl) return 'A listener needs a run window: choose a fixed window before saving.';

	// Step 3: a dispatched source's firing IS a dispatch, and a dispatch with
	// no payload would run the pipeline with nothing to answer
	if (kind === 'dispatched' && !payload?.trim()) return DISPATCHED_PAYLOAD_PROBLEM;
	return null;
}
