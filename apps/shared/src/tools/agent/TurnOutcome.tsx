// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * turnOutcome: how a turn ended, drawn under its row in the transcript chat
 * (ChatView's `renderCard`) from the turn the session keeps: checks as
 * lines, a failure line, the files it edited with Undo, and a question or
 * a missing connection as the one bordered ask card. The buttons are the
 * stock card's, and presses go through its handler. For a person who does
 * not write code (`plain`, a host's Builder mode) a finished or unfinished
 * turn is one sentence, then one row of controls that is laid out the same
 * under every turn: the way on, Copy, and Details (its checks and usage).
 */

import React, { useEffect, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Check, ChevronRight, CircleHelp, Copy, Minus, Plug, Undo2, X } from 'lucide-react';
import { Button, Disclosure } from 'shell';
import type { ChatCard, ChatCardAction, ChatMessage } from 'shell';

import { CHECKED, checkLine, CONTINUE, CONTINUE_TEXT, COULD_NOT_FINISH, NOT_CHECKED, OPEN_CONNECTIONS, OPEN_MODELS, OPEN_UPLOAD, UNDO, usageMeta } from '../../modules/agent/turn';
import type { AgentSession } from '../../modules/agent/agent';
import type { NeedsInputRequest, TurnCheck, TurnFile, TurnRecord } from '../../modules/agent/turn';

// =============================================================================
// TYPES
// =============================================================================

/** What {@link turnOutcome} draws from. */
interface TurnOutcomeProps {
	/** The row the turn closes, with the card the session put on it. */
	message: ChatMessage;
	/** The turn the session keeps for that row; undefined for a row no turn is linked to. */
	turn: TurnRecord | undefined;
	/** The Undo the row offers (AgentSession.undoFor); undefined for none. */
	undo?: ReturnType<AgentSession['undoFor']>;
	/** A press on a file or a button, as the stock card reports it. */
	onAction: (messageId: number, action: ChatCardAction) => void;
	/** Draw it in plain words. `say` sends a message as the person's own; unset on every row but the last answer of an idle chat, which alone offers a button that does. */
	plain?: { say?: (text: string) => void; disabled?: boolean };
}

// =============================================================================
// STYLES
// =============================================================================

const ICON = 16;

const styles = {
	// The whole outcome: the prose scale, blocks a little apart.
	root: { display: 'flex', flexDirection: 'column', gap: 10, fontSize: 15, lineHeight: 1.6, color: 'var(--rr-text-primary)' } as CSSProperties,
	// The same in plain words: as far apart as the thread sets the answer from it, so the controls sit as far under either.
	plainRoot: { display: 'flex', flexDirection: 'column', gap: 8, fontSize: 15, lineHeight: 1.6, color: 'var(--rr-text-primary)' } as CSSProperties,
	// A list of lines with a glyph each.
	list: { listStyle: 'none', margin: 0, padding: 0, display: 'flex', flexDirection: 'column', gap: 6 } as CSSProperties,
	// One glyph line.
	line: { display: 'flex', gap: 8, alignItems: 'flex-start', overflowWrap: 'anywhere' } as CSSProperties,
	// The glyph, centred on the first line of text.
	glyph: (color: string): CSSProperties => ({ flex: 'none', marginTop: 4, color }),
	// A failure line: the cross, the words, then its buttons.
	failure: { display: 'flex', gap: 8, alignItems: 'flex-start', flexWrap: 'wrap' } as CSSProperties,
	failureText: { flex: '1 1 200px', minWidth: 0, overflowWrap: 'anywhere' } as CSSProperties,
	buttons: { display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' } as CSSProperties,
	// A quiet line (Stopped, an answered ask).
	quiet: { display: 'flex', gap: 8, alignItems: 'center', fontSize: 14, color: 'var(--rr-text-secondary)', overflowWrap: 'anywhere' } as CSSProperties,
	// The files line: the Disclosure, then Undo at the right.
	filesHead: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	undoNote: { flex: 'none', fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	// The open file list: hangs off a thin guide line.
	files: { listStyle: 'none', margin: '4px 0 0 7px', padding: '2px 0 2px 12px', borderLeft: '1px solid var(--rr-border)', display: 'flex', flexDirection: 'column', gap: 4 } as CSSProperties,
	file: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, minWidth: 0 } as CSSProperties,
	// The controls under a turn in plain words: one line of one height, whatever is on it.
	foot: { display: 'flex', alignItems: 'center', gap: 4, height: 26 } as CSSProperties,
	// The quiet controls. With no button ahead of them they start past the text's edge by their own padding, so what is drawn sits on it.
	quietControls: (first: boolean): CSSProperties => ({ display: 'flex', alignItems: 'center', gap: 2, marginLeft: first ? -6 : 0 }),
	chevron: (open: boolean): CSSProperties => ({ flex: 'none', transform: open ? 'rotate(90deg)' : 'none', transition: 'transform 0.15s ease' }),
	// What Details opens: the turn's checks, its usage and what it gathered.
	details: { display: 'flex', flexDirection: 'column', gap: 6, fontSize: 13, color: 'var(--rr-text-secondary)' } as CSSProperties,
	gathered: { maxHeight: 240, overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as CSSProperties,
	deleted: { fontSize: 13, color: 'var(--rr-text-caption)', textDecoration: 'line-through', overflowWrap: 'anywhere' } as CSSProperties,
	counts: { flex: 'none', fontSize: 13, color: 'var(--rr-text-secondary)', fontVariantNumeric: 'tabular-nums' } as CSSProperties,
	// "new" for an added file the turn kept no counts for: quieter than the counts.
	newFile: { flex: 'none', fontSize: 13, color: 'var(--rr-text-caption)' } as CSSProperties,
	// The ask card: the only bordered box.
	ask: { display: 'flex', flexDirection: 'column', gap: 12, maxWidth: 560, boxSizing: 'border-box', padding: 16, border: '1px solid var(--rr-border)', borderRadius: 12, background: 'var(--rr-bg-paper)' } as CSSProperties,
	askHead: { display: 'flex', gap: 10, alignItems: 'flex-start' } as CSSProperties,
	askTitles: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0, overflowWrap: 'anywhere' } as CSSProperties,
	askTitle: { fontSize: 15, fontWeight: 600 } as CSSProperties,
	askText: { fontSize: 14, lineHeight: 1.5, color: 'var(--rr-text-secondary)' } as CSSProperties,
	choices: { display: 'flex', flexDirection: 'column', alignItems: 'stretch', gap: 6 } as CSSProperties,
	askButtons: { display: 'flex', justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' } as CSSProperties,
};

// =============================================================================
// WORDS
// =============================================================================

/** The head of a failed turn. */
const NOT_FINISHED = 'Not finished';

/** The sentence keyRequest adds after a refused key's reason; the failure line drops it (the button says it). */
const FIX_KEY_TAIL = /\.?\s*Fix the key: the chat carries on once it is saved\.?$/;

/** What a new file with no line counts shows in place of "+N −M". */
const NEW_FILE = 'new';

/** A file's "+N −M"; "new" for an added file whose lines were not counted (a scaffold); '' for any other file without counts. */
function countsText(file: TurnFile): string {
	if (file.added === undefined && file.removed === undefined) return file.change === 'added' ? NEW_FILE : '';
	return `+${file.added ?? 0} \u2212${file.removed ?? 0}`;
}

/**
 * The model's answer as the transcript shows it under a turn whose checks are drawn as lines: the paragraph the code
 * writes ("Checked: …", run.ts checksLine) is left out, so each check shows once. Only that paragraph goes; the model's
 * own "Checked:" lines never reach the row (finalText drops them). The row's text itself, which the model reads back,
 * is unchanged.
 *
 * @returns The text without the checks paragraph, or null when it has none.
 */
export function proseWithoutChecks(text: string): string | null {
	const paragraphs = text.split(/\n{2,}/);
	const kept = paragraphs.filter((p) => !p.startsWith(CHECKED));
	return kept.length === paragraphs.length ? null : kept.join('\n\n').trim();
}

/** What "Keep going" and "Try it" send, as the person's own message. */
const KEEP_GOING_TEXT = 'Keep going and finish what is left.';
const TRY_IT_TEXT = 'Try the AI steps with a test input.';

/** How every stop row opens (the chat's closingRow, and the session's own for a closed tab). */
const STOPPED_ROW = 'Stopped by you';

/**
 * A bot row's text in plain words: a stopped turn's row is one sentence (the progress it quotes is for the model,
 * and the fold above holds it), a run that ended with no answer leaves the words to its outcome, and no answer
 * shows the paragraphs the code adds about checks. The row's text itself is unchanged.
 *
 * @returns The text to draw ('' for none), or null to draw the row as it is.
 */
export function plainProse(message: ChatMessage, turn: TurnRecord | undefined): string | null {
	// step: a stop whose request is still ending has its row before its turn
	if (turn?.outcome === 'stopped' || (!turn && message.text.startsWith(STOPPED_ROW))) return turn?.files.length ? 'Stopped. Changes made so far are saved.' : 'Stopped.';
	if (!turn || message.isError) return null;
	if (isUnfinished(turn) && message.text.startsWith(COULD_NOT_FINISH)) return '';
	const paragraphs = message.text.split(/\n{2,}/);
	const kept = paragraphs.filter((p) => !p.startsWith(CHECKED) && p !== NOT_CHECKED);
	return kept.length === paragraphs.length ? null : kept.join('\n\n').trim();
}

/** Whether a turn ended before its work was done, and not by the person. */
function isUnfinished(turn: TurnRecord): boolean {
	return turn.outcome === 'failed' || turn.outcome === 'incomplete';
}

/**
 * A finished turn's checks as one line. The app's part and the AI steps' part are said apart, since one can work
 * while the other was never tried. The app "builds": the checks come from check_app, and none says whether the
 * agent opened the app and used it.
 *
 * @returns The line, whether everything passed, and whether the AI steps wait for a test; null for a turn that checked nothing.
 */
export function plainResult(checks: readonly TurnCheck[]): { text: string; good: boolean; untried: boolean } | null {
	if (checks.length === 0) return null;
	const steps = checks.filter((c) => c.step === 'validate' || c.step === 'test run');
	const app = checks.filter((c) => !steps.includes(c));
	const failed = (list: readonly TurnCheck[]): boolean => list.some((c) => c.status === 'fail');
	const skipped = (list: readonly TurnCheck[]): boolean => list.some((c) => c.status === 'not_run');
	// the check reports a page's console errors as a passed step, there only when there were any
	const warned = app.some((c) => c.step === 'console');
	const appText = !app.length ? '' : failed(app) ? 'The app still has errors.' : skipped(app) ? "The app hasn't been fully checked yet." : warned ? 'The app builds, with a few warnings.' : 'The app builds without errors.';
	const tested = steps.some((c) => c.step === 'test run');
	const stepsText = !steps.length ? '' : failed(steps) ? 'The AI steps still have a problem.' : skipped(steps) ? "The AI steps haven't been fully tested yet." : tested ? 'The AI steps passed a test.' : 'The AI steps are set up correctly.';
	return { text: [appText, stepsText].filter(Boolean).join(' '), good: !failed(checks) && !skipped(checks) && !warned, untried: !failed(checks) && skipped(steps) };
}

/** Why an unfinished turn ended, in one sentence. The model's own error is in Details. */
function plainEnd(turn: TurnRecord): string {
	// empty_plan: the model's replies could not be used (blank, or not in the shape asked for), which is the model's doing
	const why = turn.outcome === 'failed' ? "The model stopped answering, so this isn't finished." : turn.reason === 'empty_plan' ? "The model didn't give a usable answer, so this isn't finished." : "The agent got stuck, so this isn't finished.";
	return turn.files.length ? `${why} Your changes are saved.` : why;
}

/** The kinds of request this file draws its own card for; any other falls back to the stock card. */
const DRAWN_REQUESTS = new Set(['question', 'connection', 'sample', 'media']);

/** Whether the transcript draws this turn's checks as lines (so its prose drops the code's "Checked: …" paragraph). */
export function drawsChecks(message: ChatMessage, turn: TurnRecord | undefined): boolean {
	return !!message.card && !!turn && turn.outcome === 'done' && turn.checks.length > 0 && (!turn.request || DRAWN_REQUESTS.has(turn.request.kind));
}

/** The connection a request names, as the person knows it. */
function connectionName(request: NeedsInputRequest): string {
	return request.name || request.title || request.type || 'The connection';
}

/**
 * The one line an answered request folds to: "Answered: <answer>", "Continued: <connection>" for Continue,
 * or "Answered" when no answer was kept (a session saved before answers were, or a press still on its way).
 */
function answeredText(request: NeedsInputRequest): string {
	const { answer } = request;
	if (answer === undefined || answer === '') return 'Answered';
	if (request.kind === 'connection' && answer === CONTINUE_TEXT) return `Continued: ${connectionName(request)}`;
	return `Answered: ${answer}`;
}

/** Whether a request is answered: the turn says so, or the card shows its buttons pressed (the reply is on its way). */
function isAnswered(request: NeedsInputRequest, card: ChatCard): boolean {
	if (request.answeredBy !== undefined) return true;
	return card.actions?.some((a) => (a.id === CONTINUE || a.id.startsWith('choice:')) && a.disabled === true) ?? false;
}

// =============================================================================
// PARTS
// =============================================================================

/**
 * A check line: tick, cross or dash, then the plain label. The status is the glyph's accessible name, not hidden
 * text: an absolutely placed span escapes the thread's scroll box and makes the page around the chat scroll.
 */
const CheckLine: React.FC<{ check: TurnCheck }> = ({ check }) => {
	const [Icon, color, said] = check.status === 'pass' ? [Check, 'var(--rr-color-success)', 'Passed'] : check.status === 'fail' ? [X, 'var(--rr-color-error)', 'Failed'] : [Minus, 'var(--rr-text-caption)', 'Not run'];
	return (
		<li style={styles.line}>
			<span role="img" aria-label={said} style={styles.glyph(color)}>
				<Icon size={ICON} aria-hidden="true" style={{ display: 'block' }} />
			</span>
			<span>{checkLine(check)}</span>
		</li>
	);
};

/** The card's buttons by id, each sending its press. */
const ActionButtons: React.FC<{ actions: NonNullable<ChatCard['actions']>; press: (id: string) => void; primary?: string }> = ({ actions, press, primary }) => (
	<>
		{actions.map((a) => (
			<Button key={a.id} variant={a.id === primary ? 'primary' : 'secondary'} small disabled={a.disabled} onClick={() => press(a.id)}>
				{a.label}
			</Button>
		))}
	</>
);

/** "Not finished: …" with a cross, then its buttons. */
const FailureLine: React.FC<{ text: string; children?: ReactNode }> = ({ text, children }) => (
	<div style={styles.failure}>
		<X size={ICON} aria-hidden="true" style={styles.glyph('var(--rr-color-error)')} />
		<span style={styles.failureText}>{text}</span>
		{children && <div style={styles.buttons}>{children}</div>}
	</div>
);

/** One sentence with a tick or a dash. */
const PlainLine: React.FC<{ good: boolean; text: string }> = ({ good, text }) => {
	const Icon = good ? Check : Minus;
	return (
		<div style={styles.line}>
			<Icon size={ICON} aria-hidden="true" style={styles.glyph(good ? 'var(--rr-color-success)' : 'var(--rr-text-caption)')} />
			<span>{text}</span>
		</div>
	);
};

/** What the plain sentence leaves out: each check, the model and what it used, and what a run that ended early wrote. */
const DetailsBody: React.FC<{ turn: TurnRecord; id: string; text?: string }> = ({ turn, id, text }) => {
	const used = usageMeta(turn);
	return (
		<div id={id} style={styles.details}>
			{turn.checks.length > 0 && (
				<ul style={styles.list}>
					{turn.checks.map((c) => (
						<CheckLine key={`${c.target}\u0000${c.step}`} check={c} />
					))}
				</ul>
			)}
			{turn.error && <span>{turn.error}</span>}
			{text && <div style={styles.gathered}>{text}</div>}
			{used && <span>{used}</span>}
		</div>
	);
};

/** The class of a quiet control under a turn; the conversation's plain-words style sheet draws it, hover included. */
export const QUIET_CONTROL = 'rr-turn-quiet';

/** How long Copy shows its tick. */
const COPIED_MS = 1500;

/** Copies an answer's text; a tick for a moment says it did. Not drawn where the page may not write the clipboard (plain http). */
const CopyAnswer: React.FC<{ text: string }> = ({ text }) => {
	const [copied, setCopied] = useState(false);
	useEffect(() => {
		if (!copied) return;
		const timer = setTimeout(() => setCopied(false), COPIED_MS);
		return () => clearTimeout(timer);
	}, [copied]);
	const copy = (): void => {
		navigator.clipboard.writeText(text).then(
			() => setCopied(true),
			(err) => console.log('[TurnOutcome] could not copy the answer', err)
		);
	};
	const Icon = copied ? Check : Copy;
	return (
		<button type="button" className={QUIET_CONTROL} aria-label="Copy" title="Copy" onClick={copy}>
			<Icon size={14} aria-hidden="true" />
		</button>
	);
};

/** Whether the page may write the clipboard. */
const canCopy = (): boolean => typeof navigator !== 'undefined' && !!navigator.clipboard;

/**
 * The one row of controls under a turn in plain words, always in this order: the button that goes on, Copy, Details.
 * What Details opens is under the row, so the row never moves.
 *
 * @param props.action - The button that goes on, when the turn offers one.
 * @param props.copy - The answer Copy takes; none or '' for no Copy.
 * @param props.details - What Details opens; none for no Details.
 */
const TurnFoot: React.FC<{ action?: ReactNode; copy?: string; details?: { turn: TurnRecord; id: string; text?: string } }> = ({ action, copy, details }) => {
	const [open, setOpen] = useState(false);
	const copied = canCopy() ? copy : '';
	if (!action && !copied && !details) return null;
	return (
		<>
			<div style={styles.foot}>
				{action}
				{(copied || details) && (
					<div style={styles.quietControls(!action)}>
						{copied && <CopyAnswer text={copied} />}
						{details && (
							<button type="button" className={QUIET_CONTROL} aria-expanded={open} aria-controls={details.id} onClick={() => setOpen(!open)}>
								Details
								<ChevronRight size={14} aria-hidden="true" style={styles.chevron(open)} />
							</button>
						)}
					</div>
				)}
			</div>
			{open && details && <DetailsBody {...details} />}
		</>
	);
};

/** "Edited N files" that opens the paths with their counts; Undo at the right of the line, alone when no path is left to list. */
const EditedFiles: React.FC<{ files: TurnFile[]; undo: TurnOutcomeProps['undo']; id: string; press: (action: ChatCardAction) => void }> = ({ files, undo, id, press }) => {
	const [open, setOpen] = useState(false);
	return (
		<div style={styles.filesHead}>
			{files.length > 0 && (
				<Disclosure id={id} summary={`Edited ${files.length} ${files.length === 1 ? 'file' : 'files'}`} open={open} onToggle={setOpen} style={{ flex: 1, minWidth: 0 }}>
					<ul style={styles.files}>
						{files.map((f) => {
							const counts = countsText(f);
							return (
								<li key={f.path} style={styles.file}>
									{f.change === 'deleted' ? (
										<span style={styles.deleted}>{f.path}</span>
									) : (
										<Button variant="ghost" small wrap title={f.path} onClick={() => press({ kind: 'file', path: f.path })}>
											{f.path}
										</Button>
									)}
									{counts && <span style={counts === NEW_FILE ? styles.newFile : styles.counts}>{counts}</span>}
								</li>
							);
						})}
					</ul>
				</Disclosure>
			)}
			{typeof undo === 'object' ? (
				<span style={styles.undoNote} title={`Undo is unavailable: ${undo.unavailable}.`}>
					Undo unavailable
				</span>
			) : undo ? (
				<Button variant="ghost" small disabled={undo === 'waiting'} title={undo === 'waiting' ? 'Waiting for the agent to finish' : undefined} onClick={() => press({ kind: 'action', id: UNDO })}>
					<Undo2 size={14} aria-hidden="true" />
					Undo
				</Button>
			) : null}
		</div>
	);
};

/** The bordered ask card: an icon, a title, a line of text, then its buttons. */
const AskCard: React.FC<{ icon: ReactNode; title: string; text?: string; children: ReactNode; label: string }> = ({ icon, title, text, children, label }) => (
	<div role="group" aria-label={label} style={styles.ask}>
		<div style={styles.askHead}>
			{icon}
			<div style={styles.askTitles}>
				<span style={styles.askTitle}>{title}</span>
				{text && <span style={styles.askText}>{text}</span>}
			</div>
		</div>
		{children}
	</div>
);

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * A row's outcome in the transcript look, or null to keep the stock card (no card, no kept turn, a pasted key,
 * a model key, a request kind no longer asked). A plain function, not a component: ChatView's renderCard falls
 * back to the stock card only on null, which an element never is.
 */
export function turnOutcome({ message, turn, undo, onAction, plain }: TurnOutcomeProps): ReactNode {
	const card = message.card;
	const sayButton = (label: string, text: string): ReactNode =>
		plain?.say && (
			<Button variant="primary" small disabled={plain.disabled} onClick={() => plain.say?.(text)}>
				{label}
			</Button>
		);
	// step: an error row has no card and says why itself, so all it lacks is the way on; a refused message needs another one, not this
	if (plain?.say && message.isError && turn?.outcome === 'failed' && turn.reason !== 'refused') return <TurnFoot action={sayButton('Keep going', KEEP_GOING_TEXT)} />;
	if (!card || !turn) return null;
	const { request } = turn;
	if (request && !DRAWN_REQUESTS.has(request.kind)) return null;
	if (turn.outcome === 'needs_input' && !request) return null;

	const send = (action: ChatCardAction): void => onAction(message.id, action);
	const press = (id: string): void => send({ kind: 'action', id });
	// Undo rides on any outcome's card; the rest of the buttons are the outcome's own
	const own = (card.actions ?? []).filter((a) => a.id !== UNDO);
	const files = turn.files.length || undo ? <EditedFiles files={turn.files} undo={undo} id={`rr-turn-files-${message.id}`} press={send} /> : null;
	const checks = (list: TurnCheck[]): ReactNode =>
		list.length ? (
			<ul style={styles.list}>
				{list.map((c) => (
					<CheckLine key={`${c.target}\u0000${c.step}`} check={c} />
				))}
			</ul>
		) : null;

	let body: ReactNode;
	const detailsId = `rr-turn-details-${message.id}`;
	// the answer as the thread shows it in plain words, for Copy
	const shownText = plain ? (plainProse(message, turn) ?? message.text) : '';
	switch (turn.outcome) {
		case 'done': {
			const result = plain ? plainResult(turn.checks) : null;
			if (!plain) {
				body = checks(turn.checks);
				break;
			}
			// the row above shows only the time taken, so Details also opens for a turn that checked nothing
			const details = result || usageMeta(turn) ? { turn, id: detailsId } : undefined;
			body = (details || (shownText && canCopy())) && (
				<>
					{result && <PlainLine good={result.good} text={result.text} />}
					<TurnFoot action={result?.untried ? sayButton('Try it', TRY_IT_TEXT) : undefined} copy={shownText} details={details} />
				</>
			);
			break;
		}
		case 'stopped':
			// in plain words the row's own text says it (plainProse)
			body = plain ? null : <div style={styles.quiet}>Stopped</div>;
			break;
		case 'failed':
		case 'incomplete':
			if (plain) {
				body = (
					<>
						<PlainLine good={false} text={plainEnd(turn)} />
						<TurnFoot action={sayButton('Keep going', KEEP_GOING_TEXT)} copy={shownText} details={{ turn, id: detailsId, text: message.text.startsWith(COULD_NOT_FINISH) ? message.text : undefined }} />
					</>
				);
				break;
			}
			body = (
				<>
					<FailureLine text={turn.error ? `${NOT_FINISHED}: ${turn.error}` : NOT_FINISHED}>{own.length ? <ActionButtons actions={own} press={press} /> : null}</FailureLine>
					{checks(turn.checks.filter((c) => c.status === 'fail'))}
				</>
			);
			break;
		case 'needs_input': {
			const asked = request as NeedsInputRequest;
			if (isAnswered(asked, card)) {
				body = (
					<div style={styles.quiet}>
						<Check size={14} aria-hidden="true" style={{ flex: 'none' }} />
						<span>{answeredText(asked)}</span>
					</div>
				);
			} else if (asked.kind === 'connection' && asked.rejected) {
				// A refused key is no ask: it reads as the failure it is, with Fix key (and Continue once it is fixed)
				const why = asked.question.replace(FIX_KEY_TAIL, '.');
				body = (
					<FailureLine text={`${NOT_FINISHED}: ${why}`}>
						<ActionButtons actions={own} press={press} primary={OPEN_CONNECTIONS} />
					</FailureLine>
				);
			} else if (asked.kind === 'connection') {
				const name = connectionName(asked);
				// Continue first, the connection button last and primary, as the approve card orders its buttons
				const ordered = [...own.filter((a) => a.id !== OPEN_CONNECTIONS), ...own.filter((a) => a.id === OPEN_CONNECTIONS)];
				body = (
					<AskCard label="Needs you" icon={<Plug size={ICON} aria-hidden="true" style={styles.glyph('var(--rr-text-primary)')} />} title={asked.found ? `${name} needs fixing` : `${name} isn't connected yet`} text={(asked.node && asked.text ? card.lines?.[0] : undefined) ?? (asked.found ? `Open the ${name} connection and fix it, then continue.` : `Add a ${name} connection, then continue.`)}>
						<div style={styles.askButtons}>
							<ActionButtons actions={ordered} press={press} primary={OPEN_CONNECTIONS} />
						</div>
					</AskCard>
				);
			} else if (asked.kind === 'media') {
			// The model panel opens by itself when the request arrives; Choose a model opens it again, Leave … off answers it
			body = (
				<AskCard label="Needs you" icon={<CircleHelp size={ICON} aria-hidden="true" style={styles.glyph('var(--rr-text-primary)')} />} title={message.text.includes(asked.question) ? 'Choose a model' : asked.question}>
					<div style={styles.askButtons}>
						<ActionButtons actions={own} press={press} primary={OPEN_MODELS} />
					</div>
				</AskCard>
			);
		} else if (asked.kind === 'sample') {
				body = (
					<AskCard label="Needs a sample" icon={<CircleHelp size={ICON} aria-hidden="true" style={styles.glyph('var(--rr-text-primary)')} />} title={message.text.includes(asked.question) ? 'Upload a real file to test with' : asked.question}>
						<div style={styles.askButtons}>
							<ActionButtons actions={own} press={press} primary={OPEN_UPLOAD} />
						</div>
					</AskCard>
				);
			} else {
				const choices = own.filter((a) => a.id.startsWith('choice:'));
				// With no choices the question in the prose above is the whole ask: the reply goes in the composer
				if (!choices.length) {
					body = null;
					break;
				}
				const inProse = message.text.includes(asked.question);
				body = (
					<AskCard label="Needs your answer" icon={<CircleHelp size={ICON} aria-hidden="true" style={styles.glyph('var(--rr-text-primary)')} />} title={inProse ? 'Pick an answer' : asked.question}>
						<div style={styles.choices}>
							<ActionButtons actions={choices} press={press} />
						</div>
					</AskCard>
				);
			}
			break;
		}
	}

	// step: nothing to add, but the stock card must not come back; null would bring it
	if (plain && !body && !files) return <></>;
	// step: in plain words the row of controls is the last thing under a turn, so the files go ahead of it; an ask card keeps them under it
	const filesFirst = !!plain && turn.outcome !== 'needs_input';
	return (
		<div style={plain ? styles.plainRoot : styles.root}>
			{filesFirst && files}
			{body}
			{!filesFirst && files}
		</div>
	);
}
