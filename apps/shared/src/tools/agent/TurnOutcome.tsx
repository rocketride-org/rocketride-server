// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * turnOutcome: how a turn ended, drawn under its row in the transcript chat
 * (ChatView's `renderCard`) from the turn the session keeps: checks as
 * lines, a failure line, the files it edited with Undo, and a question or
 * a missing connection as the one bordered ask card. The buttons are the
 * stock card's, and presses go through its handler.
 */

import React, { useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Check, CircleHelp, Minus, Plug, Undo2, X } from 'lucide-react';
import { Button, Disclosure } from 'shell';
import type { ChatCard, ChatCardAction, ChatMessage } from 'shell';

import { CHECKED, checkLine, CONTINUE, CONTINUE_TEXT, OPEN_CONNECTIONS, OPEN_MODELS, OPEN_UPLOAD, UNDO } from '../../modules/agent/turn';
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
}

// =============================================================================
// STYLES
// =============================================================================

const ICON = 16;

const styles = {
	// The whole outcome: the prose scale, blocks a little apart.
	root: { display: 'flex', flexDirection: 'column', gap: 10, fontSize: 15, lineHeight: 1.6, color: 'var(--rr-text-primary)' } as CSSProperties,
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
export function turnOutcome({ message, turn, undo, onAction }: TurnOutcomeProps): ReactNode {
	const card = message.card;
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
	switch (turn.outcome) {
		case 'done':
			body = checks(turn.checks);
			break;
		case 'stopped':
			body = <div style={styles.quiet}>Stopped</div>;
			break;
		case 'failed':
		case 'incomplete':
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

	return (
		<div style={styles.root}>
			{body}
			{files}
		</div>
	);
}
