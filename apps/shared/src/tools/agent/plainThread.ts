// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * plainThread: a conversation's rows as a person who does not write code reads
 * them (a host's Builder mode; see AgentStartScreen.shown). It changes only
 * what is drawn: the saved rows, and what the model reads back, stay whole.
 * While the agent decides what to do next no step is running, so a line of
 * words stands in for one (useWaitLine).
 */

import { useEffect, useState } from 'react';
import type { ChatMessage } from 'shell';

import type { AgentSession } from '../../modules/agent/agent';
import { DECLINED } from '../../modules/agent/toolkits/approval';
import { MEDIA_ROW } from '../../modules/agent/toolkits/media';
import { NOT_CHECKED, thinkMs } from '../../modules/agent/turn';
import { durationText } from '../../modules/agent/usage';
import { splitThinking } from '../../modules/agent/wave/loop';
import { STEP_CHUNK } from '../../modules/agent/wave/stepLabel';

// =============================================================================
// THE WAIT — the line shown while no step runs
// =============================================================================

/** The id of the row that shows the wait line: no kept row has a negative id. */
const WAIT_ROW_ID = -1;

/** The `sseType` of the row an answered card leaves (the shell's turnController). */
const ASK_ROW = 'approval';

/** The id a card's title ends with after the name: "Use Daybook (daybook)". Words in brackets hold a space and stay. */
const CARD_ID = / \([^\s()]+\)$/;

/** How long one wait lasts before its line says it is still going. */
const SLOW_MS = 40_000;

const OPENING = 'Reading your request';
const BETWEEN = 'Working out the next step';
const RETRYING = "That didn't work. Trying another way";
const SLOW = 'Still working. Bigger changes can take a few minutes.';
/** What a wait says as it goes on: each line from its time, the last one kept. */
const LONG_WAITS: ReadonlyArray<readonly [number, string]> = [
	[SLOW_MS, SLOW],
	[100_000, 'Still going. Writing a big file takes a while.'],
	[180_000, 'This is a long one. It is still running.'],
	[260_000, 'Almost out of time for this step. If it stops, the agent tries a smaller version.'],
];

/** The wait the running turn is in: the row it follows, and its words. Null while a step runs. */
function waitAfter(messages: readonly ChatMessage[]): { after: number; text: string } | null {
	// the newest row of words with no call lines: the model's thought before a step, or a line of a step's own progress
	let words: number | undefined;
	for (let i = messages.length - 1; i >= 0; i--) {
		const row = messages[i];
		if (row.queued) continue;
		// step: a generated image, sound or video is shown while its step still runs, so it ends nothing
		if (row.sender === 'bot' && row.resultKey === MEDIA_ROW) continue;
		// step: the turn before ended here, so this one has done nothing yet
		if (row.sender === 'bot') break;
		// step: a step with no call lines after it still runs, whatever progress it has shown since
		if (row.sseType === STEP_CHUNK) return null;
		if (row.sseType !== 'thinking') continue;
		const { lines } = splitThinking(row.text);
		if (lines === '') {
			words ??= row.id;
			continue;
		}
		if (words !== undefined) break;
		// step: only a wave where nothing worked says so, and never one the person declined
		const failed = !/ — ok$/m.test(lines) && !lines.includes(DECLINED);
		return { after: row.id, text: failed ? RETRYING : BETWEEN };
	}
	// step: the model's thought with no step after it yet: the next step is being worked out
	if (words !== undefined) return { after: words, text: BETWEEN };
	return { after: 0, text: OPENING };
}

/**
 * The line to show while the agent works and no step runs; a long wait changes it once.
 *
 * @param messages - The conversation's rows.
 * @param on - A turn runs, is not stopping, and waits on nothing from the person.
 * @returns The line, or null when a step runs or `on` is false.
 */
export function useWaitLine(messages: readonly ChatMessage[], on: boolean): string | null {
	const wait = on ? waitAfter(messages) : null;
	const after = wait?.after;
	// the wait that has gone on long, by its row, so the next one never opens on this one's words
	const [slow, setSlow] = useState<{ after: number; text: string } | null>(null);
	useEffect(() => {
		if (after === undefined) return;
		const timers = LONG_WAITS.map(([ms, text]) => setTimeout(() => setSlow({ after, text }), ms));
		return () => {
			timers.forEach(clearTimeout);
			setSlow(null);
		};
	}, [after]);
	return wait && (slow?.after === wait.after ? slow.text : wait.text);
}

// =============================================================================
// THE ROWS
// =============================================================================

/**
 * The rows to draw: thinking keeps the model's words and loses its call lines, a step that repeats the one before it
 * is counted on that one's line when it is over (while it runs it takes the wait line's place, so the thread keeps its
 * height), an answered card names a thing without its id, and one that repeats the card before it is counted on that card's line
 * (the working rows between them fold away, so they are drawn one under the other), a turn's row says how long it
 * took in place of its model and tokens (TurnOutcome's Details has them), and the wait line, when there is one, is
 * the last working row, a step like the one that will replace it: the live fold keeps its last few steps, so any
 * other row would add a line at each wait and take it away at each step.
 *
 * @param rows - The rows with their cards (AgentSession.decorate).
 * @param session - The conversation, for each row's turn.
 * @param wait - What useWaitLine gave.
 */
export function plainThread(rows: readonly ChatMessage[], session: Pick<AgentSession, 'turnFor'>, wait: string | null): ChatMessage[] {
	const out: ChatMessage[] = [];
	let lastStep = '';
	// the row lastStep is drawn on, and how many steps in a row it stands for
	let counted = { at: 0, times: 1 };
	// the last row drawn is a step that repeats the one before it
	let repeats = false;
	let answered: { at: number; text: string; times: number } | undefined;
	for (const row of rows) {
		if (repeats && !row.queued) {
			out.pop();
			repeats = false;
			counted = { ...counted, times: counted.times + 1 };
			out[counted.at] = { ...out[counted.at], text: `${lastStep}, ${counted.times} times`, times: counted.times };
		}
		if (row.sseType === ASK_ROW) {
			// step: matched on the whole line, so two apps of one name are never counted as one
			const again = answered?.text === row.text;
			answered = again && answered ? { ...answered, times: answered.times + 1 } : { at: out.length, text: row.text, times: 1 };
			const named = row.text.replace(CARD_ID, '');
			out[answered.at] = { ...(again ? out[answered.at] : row), text: again ? `${named}, ${answered.times} times` : named };
			lastStep = '';
			continue;
		} else if (row.sseType !== 'thinking' && row.sseType !== STEP_CHUNK) answered = undefined;
		if (row.sseType === 'thinking') {
			const { thought, lines } = splitThinking(row.text);
			if (!thought || thought === NOT_CHECKED) continue;
			out.push(lines ? { ...row, text: thought } : row);
			lastStep = '';
			continue;
		}
		if (row.sseType === STEP_CHUNK) {
			repeats = row.text === lastStep;
			if (!repeats) counted = { at: out.length, times: 1 };
			lastStep = row.text;
		} else lastStep = '';
		const turn = row.meta === undefined ? undefined : session.turnFor(row.id);
		const took = turn && thinkMs(turn);
		out.push(turn ? { ...row, meta: took === undefined ? undefined : `Took ${durationText(took)}` } : row);
	}
	if (wait === null) return out;
	// step: queued rows are always the last ones, and the chat draws them apart
	const queued = out.findIndex((row) => row.queued);
	out.splice(queued < 0 ? out.length : queued, 0, { id: WAIT_ROW_ID, text: wait, sender: 'status', sseType: STEP_CHUNK, timestamp: '' });
	return out;
}
