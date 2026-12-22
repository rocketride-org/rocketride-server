// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DeploymentRecordPanel — the deployment record drawer.
 *
 * The record-panel form of one team deployment (sibling precedent:
 * ConnectionRecordPanel / TaskRecordPanel): a WIDE viewport DetailPanel —
 * defaulting to ~75% of the host surface, drag-resizable and persisted —
 * hosting the full {@link DeploymentView} (STATUS | RUNS | DESIGN strip)
 * as a flush body. Replaces the per-deployment document tab: a deployment
 * is the record behind a where-live row / version badge, so clicking one
 * opens the record panel (house rule), and the DVR/history content
 * reconstructs from the server-persisted run-log continuum on every open.
 *
 * Record-panel standard: EVERY record verb lives in the DRAWER FOOTER —
 * Remove (destructive) left-anchored, Pause/Resume · Rollback · Deploy
 * version… right-aligned, each ConfirmDialog-guarded. Without task.control
 * the panel is pure inspect: NO footer. The drawer's EntityHeader names the
 * deployment, so the hosted view gets no `documentTitle` (no double title).
 */

import React, { useMemo, useRef, useState, CSSProperties } from 'react';

import { Button } from 'shell';
import { ConfirmDialog } from 'shell';
import { DetailPanel } from 'shell';
import { DeploymentView } from './DeploymentView';
import type { IDeploymentViewProps } from './DeploymentView';
import { takesRunNow } from './sourceKind';
import type { SourceKind } from './sourceKind';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Default drawer width as a fraction of the host surface (clamped by the
    DetailPanel's own band: never wider than 85% minus the context sliver). */
const DEFAULT_HOST_FRACTION = 0.75;

// =============================================================================
// STYLES
// =============================================================================

const S = {
	stateMessage: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		height: '100%',
		color: 'var(--rr-text-secondary)',
		fontSize: 13.5,
	} as CSSProperties,
	/** Left-anchored verb group in the panel footer (footer is flex-end). */
	footerVerbs: {
		marginRight: 'auto',
		display: 'flex',
		gap: 8,
	} as CSSProperties,
	footerError: {
		color: 'var(--rr-color-error)',
		fontSize: 12.5,
		alignSelf: 'center',
	} as CSSProperties,
	/** Why a verb is not offered (a request source's run-now), in the verbs' place. */
	footerNote: {
		color: 'var(--rr-text-secondary)',
		fontSize: 12.5,
		alignSelf: 'center',
	} as CSSProperties,
	pickerRow: (enabled: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '9px 12px',
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
		marginBottom: 8,
		cursor: enabled ? 'pointer' : 'default',
		opacity: enabled ? 1 : 0.55,
	}),
};

// =============================================================================
// PROPS
// =============================================================================

/** The loaded record: the DeploymentView prop set (minus the page title the
    drawer header replaces) plus the record verbs the footer runs. */
export interface IDeploymentRecordData extends Omit<IDeploymentViewProps, 'documentTitle'> {
	/** Team display name (e.g. 'Production'). The DRAWER names the record
	    with it — the view itself never renders it. */
	teamName: string;
	/** sourceId -> true while a run of that source is live on the server.
	    Read by the footer verbs (Run/Stop); the view never reads it. */
	runningSources?: Record<string, boolean>;
	/** sourceId -> the control id of the live run Stop acts on (the
	    server's lookup: your own run, else the scheduled one). Stop takes it
	    when pressed and acts on that run alone. */
	runningControls?: Record<string, string>;
	/** Why a live source offers no Stop: its run is another member's call. */
	stopNote?: string;
	/** The focused source's schedule paused flag; undefined = no schedule
	    (the Pause/Resume verb renders only when a schedule exists). */
	sourcePaused?: boolean;
	/** The focused source's SERVER-TRUTH execution settings. */
	sourceConfig?: { traceLevel: 'none' | 'metadata' | 'summary' | 'full' | null; debugOut: boolean };
	/** Persist staged execution settings (the Save verb). */
	onSetSourceConfig?: (traceLevel: 'none' | 'metadata' | 'summary' | 'full' | null, debugOut: boolean) => Promise<void>;
	/** Pause/resume the focused source's schedule, preserving cron/ttl. */
	onSetSchedulePaused?: (paused: boolean) => Promise<void>;
	/** Start the FOCUSED source now (footer verb; the smoke-test path). */
	onRunSource?: (sourceId: string) => Promise<void>;
	/** How work reaches the focused source: a request source takes no run-now
	    (its callers start it), so the footer says why instead of offering Run.
	    Absent = unknown, the verb stays. */
	sourceKind?: SourceKind;
	/** Stop the run shown, by its control id (footer verb, confirm-guarded). */
	onStopSource?: (controlId: string) => Promise<void>;
}

/** Props for {@link DeploymentRecordPanel}. ONE drawer instance covers the
    whole lifecycle: `data` absent renders the loading/error body in the SAME
    panel — never a second mount, so the slide-in and the width happen once. */
export interface IDeploymentRecordPanelProps {
	/** Whether the drawer is open (renders nothing when closed). */
	open: boolean;
	/** Dismiss the drawer (close glyph / Escape / sliver). */
	onClose: () => void;
	/** Drawer title until the record names itself (e.g. 'Staging / proj'). */
	fallbackTitle: string;
	/** Load failure message (rendered as the body while data is absent). */
	loadError?: string;
	/** The loaded record; absent = loading (or failed, when loadError set). */
	data?: IDeploymentRecordData;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders one team deployment as a wide record drawer with its verbs in the
 * footer (the record-panel standard).
 *
 * @param props - {@link IDeploymentRecordPanelProps}.
 * @returns The drawer element, or null while closed.
 */
export const DeploymentRecordPanel: React.FC<IDeploymentRecordPanelProps> = ({ open, onClose, fallbackTitle, loadError, data }) => {
	// Default width per MOUNT: 75% of the viewport at first render (the
	// DetailPanel clamps to its usable band and a persisted drag width
	// overrides, so a later host resize only moves the clamp).
	const width = useMemo(() => Math.round(window.innerWidth * DEFAULT_HOST_FRACTION), []);

	// --- Verb flow state (dialog-guarded; the record panel owns its verbs) ---

	// A staged stop awaiting confirmation: the control id of the run shown
	// when Stop was pressed (null = no dialog). The confirmation acts on this
	// id, never on whatever runs on the source by the time it is confirmed.
	const [stopRun, setStopRun] = useState<string | null>(null);
	// Staged Execution-card edits; null = pristine (mirror the server). The
	// guideline form: Save/Cancel MATERIALIZE in the footer on the first
	// change — their presence IS the dirty indicator.
	const [stagedConfig, setStagedConfig] = useState<{ traceLevel: 'none' | 'metadata' | 'summary' | 'full' | null; debugOut: boolean } | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState('');
	/** Verb-run generation counter: an in-flight verb from the PREVIOUS
	    record must not land its error/busy on the NEXT one — the record-key
	    render-reset bumps this, and every post-await setState in run() (and
	    the Save closure) checks it before touching state. */
	const runGenRef = useRef(0);

	// Identity of the focused record. ONE drawer instance persists across
	// selections (sibling precedent), so the verb state above is cleared
	// whenever the focused record changes — a staged edit, an open confirm
	// dialog, or an error from the PREVIOUS record must never arm a verb
	// against the NEXT one. Reset DURING render, not in an effect: an effect
	// leaves one frame where the PREVIOUS record's staged edit/dialog/error
	// arm the NEXT one.
	const recordKey = data ? `${data.teamName}:${data.deployment.pipelineName}:${data.sourceId}` : null;
	const prevRecordKeyRef = useRef<string | null>(null);
	if (recordKey !== null && recordKey !== prevRecordKeyRef.current) {
		prevRecordKeyRef.current = recordKey;
		// Supersede any in-flight verb run before clearing its state.
		runGenRef.current += 1;
		setStagedConfig(null);
		setStopRun(null);
		setError('');
		// The superseded run's guarded finally may no longer clear busy (its
		// generation check fails), so the reset must drop the flag itself.
		setBusy(false);
	}

	/** Run one verb with shared busy/error handling (dialogs close first). */
	const run = async (action: () => Promise<void>): Promise<void> => {
		// Capture this run's generation: after the record switches, every
		// settle path below is void — the reset already owns the state.
		const mine = runGenRef.current;
		setBusy(true);
		setError('');
		try {
			await action();
			if (mine === runGenRef.current) setStopRun(null);
		} catch (err) {
			if (mine === runGenRef.current) setError(err instanceof Error ? err.message : String(err));
		} finally {
			if (mine === runGenRef.current) setBusy(false);
		}
	};

	if (!open) return null;

	// Not loaded yet: the SAME drawer shell with the state message — the
	// opening gesture is never a dead click and never a double slide-in.
	if (!data) {
		return (
			<DetailPanel open onClose={onClose} title={fallbackTitle} subtitle="Team deployment: scheduled runs, monitoring, and replay" width={width} persistKey="panelDeploymentRecordWidth" flushBody>
				<div style={S.stateMessage}>{loadError ? `Failed to load deployment: ${loadError}` : 'Loading deployment\u2026'}</div>
			</DetailPanel>
		);
	}

	// teamName and runningSources are DRAWER inputs (title + footer verbs), so
	// they are peeled off here — what remains is exactly the view's prop set.
	const { teamName, runningSources, runningControls, stopNote, sourcePaused, onSetSchedulePaused, sourceConfig, onSetSourceConfig, onRunSource, onStopSource, sourceKind, ...viewProps } = data;
	const sourceRunning = Boolean(runningSources?.[viewProps.sourceId]);
	// The run shown: Stop is offered only with its control id
	const shownRun = runningControls?.[viewProps.sourceId];
	// A request source's callers start it: no Run, and the footer says why
	const runNow = takesRunNow(sourceKind);
	// Effective Execution settings = staged edits over server truth; dirty
	// only when they actually differ (re-selecting the same values is a
	// no-op, so Save/Cancel stay hidden).
	const serverConfig = sourceConfig ?? { traceLevel: null, debugOut: false };
	const effectiveConfig = stagedConfig ?? serverConfig;
	const configDirty = stagedConfig !== null && (stagedConfig.traceLevel !== serverConfig.traceLevel || stagedConfig.debugOut !== serverConfig.debugOut);
	const { deployment } = viewProps;

	// Pure inspect without task.control: NO footer (the guideline). The
	// verbs are the SOURCE-schedule pair — [Pause|Resume][Run|Stop], the
	// SchedulePanel's own verbs — LEFT-anchored; errors surface to their
	// right. Run/Stop are the dev-run pair (danger red, one slot: Run flips
	// to Stop while the source is live). Deployment-level verbs
	// (enable/disable, remove, pointer moves) live on the DEPLOY page.
	const footer = viewProps.canControl ? (
		<>
			<span style={S.footerVerbs}>
				{onSetSchedulePaused && sourcePaused !== undefined && (
					<Button variant="secondary" small disabled={busy} onClick={() => void run(() => onSetSchedulePaused(!sourcePaused))}>
						{sourcePaused ? 'Resume' : 'Pause'}
					</Button>
				)}
				{onRunSource && !sourceRunning && deployment.state === 'enabled' && runNow && (
					<Button variant="danger" small disabled={busy} onClick={() => void run(() => onRunSource(viewProps.sourceId))}>
						Run
					</Button>
				)}
				{onRunSource && !runNow && <span style={S.footerNote}>No Run: a request source is started by its callers.</span>}
				{onStopSource && sourceRunning && !shownRun && stopNote && <span style={S.footerNote}>{stopNote}</span>}
				{onStopSource && sourceRunning && shownRun && (
					<Button variant="danger" small disabled={busy} onClick={() => setStopRun(shownRun)}>
						Stop
					</Button>
				)}
			</span>
			{error && <span style={S.footerError}>{error}</span>}
			{configDirty && stagedConfig && onSetSourceConfig && (
				<>
					<Button
						variant="primary"
						small
						disabled={busy}
						onClick={() => {
							// Same generation guard as run(): a save settling after a
							// record switch must not clear the NEXT record's staged edits.
							const mine = runGenRef.current;
							void run(async () => {
								await onSetSourceConfig(stagedConfig.traceLevel, stagedConfig.debugOut);
								if (mine === runGenRef.current) setStagedConfig(null);
							});
						}}
					>
						{busy ? 'Saving…' : 'Save'}
					</Button>
					<Button variant="ghost" small disabled={busy} onClick={() => setStagedConfig(null)}>
						Cancel
					</Button>
				</>
			)}
		</>
	) : undefined;

	return (
		<>
			<DetailPanel open={open} onClose={onClose} title={`${teamName} / ${deployment.pipelineName} / ${viewProps.sourceName || viewProps.sourceId}`} subtitle="Team deployment: scheduled runs, monitoring, and replay" width={width} persistKey="panelDeploymentRecordWidth" flushBody busy={busy} {...(footer ? { footer } : {})}>
				{/* The view renders its own TabControl strip + panels; the drawer
				    header carries the title, so no documentTitle (no doubling). */}
				<DeploymentView {...viewProps} {...(sourceConfig && onSetSourceConfig ? { sourceConfig: effectiveConfig, onSourceConfigChange: setStagedConfig } : {})} />
			</DetailPanel>

			{/* ── Stop-run confirmation ───────────────────────────────────── */}
			{stopRun && onStopSource && (
				<ConfirmDialog
					title={`Stop ${viewProps.sourceName || viewProps.sourceId}?`}
					message="Terminates the run shown here. If it has ended meanwhile, nothing is stopped, not even a run that started since. Everything logged so far stays in the team continuum."
					confirmLabel="Stop run"
					cancelLabel="Cancel"
					onConfirm={() => {
						// The dialog closes first: a refusal is shown in the footer, and pressing again never resends this id
						const id = stopRun;
						setStopRun(null);
						void run(() => onStopSource(id));
					}}
					onCancel={() => setStopRun(null)}
				/>
			)}
		</>
	);
};
