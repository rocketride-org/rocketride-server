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
 * ConsentDialog — the question a start refused for consent asks the owner of
 * each connection the agent would use.
 *
 * The person's form (from the refusal's question): one line per use, with
 * its connection, its type, what it is for, whose it is, and where its
 * answer stands; "Allow for this agent", "Trust <publisher>" (platform nodes
 * only), "Ask an admin" for a team's or the workspace's connection the
 * person does not administer ("Ask again", with when it was asked, once a
 * request waits), "Add my own <name>…" in its place, and Cancel. A use that
 * asks for more than an earlier grant allowed says what was granted then.
 * After an answer that allowed what was asked, the host starts the refused
 * run again (`onRun`); after Cancel nothing runs. After "Ask an admin" the
 * dialog says when it asked and whose admins answer, and nothing runs until
 * the person's account is refreshed (an admin's answer pushes it): then the
 * host starts the run again, and the server's start says whether it runs.
 *
 * "Add my own…" opens the connection pane in the dialog's place; closed
 * without saving, the dialog is back. A save is the person's answer for that
 * use, on the new connection: it is answered for this agent, and the run is
 * tried again. Other uses are still asked.
 *
 * The admin's form (from a member's waiting request, opened in the allowed
 * list): "Allow for this agent", "Trust <publisher> for <level>", Refuse.
 *
 * The dialog informs the connection's owner and records the answer. The
 * words and every decision are words.ts's; this file draws them and makes
 * the calls through `client.consent`.
 */

import { useRef, useState } from 'react';
import type { CSSProperties, ReactElement } from 'react';
import { useShellEvent } from '../../hooks/useShellEvent';
import type { ConsentQuestion, ConsentRecord } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Chip } from '../../components/chip/Chip';
import { Modal } from '../../components/modal/Modal';
import { commonStyles } from '../../themes/styles';

import type { ConnectionPaneRequest } from '../agent-connections/api';
import { ConnectionPane } from '../agent-connections/ConnectionPane';
import { useConnections } from '../agent-connections/useConnections';
import { realmConsentApi } from './api';
import type { IConsentApi } from './api';
import { consentCallsOf, consentOutcomeOf, consentViewOf, ownConnectionCallOf, waitingWordsOf } from './words';
import type { ConsentAction, ConsentAsk, IConsentReader } from './words';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	byline: {
		...commonStyles.textMuted,
		marginBottom: 8,
	} as CSSProperties,

	// The agent's address, small beneath the byline.
	address: {
		fontSize: 11,
		fontFamily: 'var(--rr-font-family-mono, monospace)',
		color: 'var(--rr-text-secondary)',
		marginTop: -4,
		marginBottom: 8,
	} as CSSProperties,

	// One use: its words, whose it is, and its action.
	line: (granted: boolean): CSSProperties => ({
		display: 'flex',
		alignItems: 'center',
		flexWrap: 'wrap',
		gap: 10,
		padding: '9px 0',
		borderBottom: '1px solid var(--rr-border)',
		opacity: granted ? 0.55 : 1,
	}),

	what: {
		flex: 1,
		minWidth: 160,
	} as CSSProperties,

	label: {
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	detail: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	needs: {
		fontSize: 12.5,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	// What an earlier grant allowed, or a request already waiting: under the line's detail.
	since: {
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
		fontStyle: 'italic',
	} as CSSProperties,

	notes: {
		display: 'flex',
		flexDirection: 'column',
		gap: 8,
		marginTop: 10,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link ConsentDialog}. */
export interface IConsentDialogProps {
	/** The question a refused start carried (`TASK_AUTH_REQUIRED`'s `consent`). */
	question: ConsentQuestion;
	/** How the host names the agent or app; the subject's name when absent. */
	agentName?: string;
	/**
	 * Starts the refused run again: after an answer that allowed everything it
	 * asked, and after "Add my own…" saved a connection and answered with it.
	 * The host closes the dialog as it starts the run.
	 */
	onRun(): void;
	/** Closes the dialog: Cancel, or Close once a request was sent to the admins. Nothing runs. */
	onClose(): void;
	/**
	 * A request was sent to the admins: the words the dialog now shows (when
	 * it was asked, whose admins answer it), for the host to keep beside the
	 * refused run once the dialog closes. While the dialog is still open, an
	 * admin's answer (the shell's account update) calls `onRun`; once it is
	 * closed, the host listens for that update itself.
	 */
	onWaiting?(words: string): void;
}

/** Props for {@link ConsentDialogOver}: either form, over given calls and reader. */
export interface IConsentDialogOverProps extends Omit<IConsentDialogProps, 'question' | 'onRun'> {
	/** The question, or a member's waiting request (the admin's form). */
	ask: ConsentAsk;
	/** The consent calls; null with no server to ask. */
	api: IConsentApi | null;
	/** Who reads it. */
	reader: IConsentReader;
	/** The person's form: starts the refused run again. */
	onRun?(): void;
	/** The admin's form: an answer or a refusal was recorded (the list reads again). */
	onDone?(): void;
	/** A request to the admins is on its way: an admin's answer may arrive before its reply. */
	onAsking?(): void;
}

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * The consent dialog for a refused start, over the realm's connected client.
 *
 * @param props - {@link IConsentDialogProps}.
 * @returns The dialog.
 */
export function ConsentDialog({ question, ...props }: IConsentDialogProps): ReactElement {
	const { context, connections, types } = useConnections();
	// Once a request waits, an admin's answer refreshes the person's account (the server pushes it to the
	// one who asked): the host starts the refused run again, and the server's start says whether it runs
	const waiting = useRef(false);
	// While a request is on its way: 'asking', or 'answered' once an answer came before its reply
	const asking = useRef<'asking' | 'answered' | null>(null);
	useShellEvent('shell:accountUpdate', () => {
		if (asking.current) {
			asking.current = 'answered';
			return;
		}
		if (!waiting.current) return;
		waiting.current = false;
		props.onRun();
	});
	const onAsking = (): void => {
		asking.current = 'asking';
	};
	const onWaiting = (words: string): void => {
		const answered = asking.current === 'answered';
		asking.current = null;
		if (answered) {
			props.onRun();
			return;
		}
		waiting.current = true;
		props.onWaiting?.(words);
	};
	return <ConsentDialogOver {...props} onAsking={onAsking} onWaiting={onWaiting} ask={{ question }} api={realmConsentApi()} reader={{ context, connections, types }} />;
}

/**
 * The consent dialog over given calls and reader: the realm's for the hosts,
 * a recording stand-in for tests.
 *
 * @param props - {@link IConsentDialogOverProps}.
 * @returns The dialog, or the connection pane while "Add my own…" is open in it.
 */
export function ConsentDialogOver({ ask, api, reader, agentName, onRun, onClose, onDone, onWaiting, onAsking }: IConsentDialogOverProps): ReactElement {
	const [busy, setBusy] = useState(false);
	// Once a request was sent: what the dialog says about it
	const [waiting, setWaiting] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);
	// "Add my own…": the pane in the dialog's place, and the use it answers once it saves
	const [pane, setPane] = useState<{ request: ConnectionPaneRequest; key: string } | null>(null);
	const view = consentViewOf(ask, reader, agentName);

	/**
	 * A button: its calls in order, then what follows them.
	 *
	 * @param action - The button.
	 */
	const handle = async (action: ConsentAction): Promise<void> => {
		// Step 1: Cancel asks nothing
		if (action === 'cancel') {
			onClose();
			return;
		}
		if (!api) {
			setError('Not connected to a server.');
			return;
		}

		// Step 2: the calls, in order; a failure stops and is said
		setBusy(true);
		setError(null);
		const results: Array<{ refused?: { type: string; name: string; connectionId: string; text: string }[] }> = [];
		const requested: ConsentRecord[] = [];
		try {
			for (const call of consentCallsOf(ask, action)) {
				if (call.method === 'answer') results.push(await api.answer(call.params));
				else if (call.method === 'request') {
					onAsking?.();
					const reply = await api.request(call.params);
					requested.push(...(reply.requests ?? []));
					results.push(reply);
				} else {
					await api.refuse(call.id);
					results.push({});
				}
			}
		} catch (caught) {
			setBusy(false);
			setError(caught instanceof Error ? caught.message : String(caught));
			return;
		}
		setBusy(false);

		// Step 3: what follows
		const outcome = consentOutcomeOf(ask, action, results);
		if (outcome.kind === 'run') onRun?.();
		else if (outcome.kind === 'waiting') {
			const words = waitingWordsOf(requested);
			setWaiting(words);
			onWaiting?.(words);
		}
		else if (outcome.kind === 'done') {
			onDone?.();
			onClose();
		} else if (outcome.kind === 'refused') setError(outcome.text);
		else onClose();
	};

	/**
	 * The person's own connection was saved from "Add my own…": it is their
	 * answer for that use, for this agent; then the run is tried again. A
	 * failed or refused answer brings the dialog back with its words.
	 *
	 * @param key - The use's key.
	 * @param connectionId - The new connection.
	 */
	const answerWithOwn = async (key: string, connectionId: string): Promise<void> => {
		setPane(null);
		const call = 'question' in ask ? ownConnectionCallOf(ask.question, key, connectionId) : null;
		if (call && call.method === 'answer' && api) {
			setBusy(true);
			setError(null);
			try {
				const result = await api.answer(call.params);
				const outcome = consentOutcomeOf(ask, 'allow', [result]);
				if (outcome.kind === 'refused') {
					setError(outcome.text);
					return;
				}
			} catch (caught) {
				setError(caught instanceof Error ? caught.message : String(caught));
				return;
			} finally {
				setBusy(false);
			}
		}
		onRun?.();
	};

	// "Add my own…" stands in the dialog's place; closed without saving, the dialog is back
	if (pane) {
		const { key } = pane;
		return <ConnectionPane request={pane.request} onClose={() => setPane(null)} onSaved={(connection) => void answerWithOwn(key, connection.id)} />;
	}

	// A request was sent: nothing runs until an admin answers
	if (waiting) {
		return (
			<Modal
				title={view.title}
				onClose={onClose}
				width={520}
				footer={
					<Button variant="primary" onClick={onClose}>
						Close
					</Button>
				}
			>
				<Banner variant="info">{waiting}</Banner>
			</Modal>
		);
	}

	return (
		<Modal
			title={view.title}
			onClose={onClose}
			// An answer on its way is waited for, as the buttons wait: a dialog closed under it would still run
			closeOnEscape={!busy}
			width={560}
			footer={
				<>
					{view.buttons.map((button) => (
						<Button key={button.action} variant={button.primary ? 'primary' : 'secondary'} disabled={busy} onClick={() => void handle(button.action)}>
							{button.label}
						</Button>
					))}
				</>
			}
		>
			<div style={styles.byline}>{view.byline}</div>
			{view.address && <div style={styles.address}>{view.address}</div>}
			{view.lines.map((line) => (
				<div key={line.key} style={styles.line(line.state === 'granted')}>
					<div style={styles.what}>
						<strong>{line.name}</strong>
						<span style={styles.label}>{line.after}</span>
						{line.detail && <div style={styles.detail}>{line.detail}</div>}
						{line.was && <div style={styles.since}>{line.was}</div>}
						{line.requested && <div style={styles.since}>{line.requested}</div>}
					</div>
					<Chip label={line.whose} />
					{line.needs && <span style={styles.needs}>{line.needs}</span>}
					{line.own && (
						<Button variant="secondary" small disabled={busy} onClick={() => setPane({ request: line.own!.request, key: line.own!.key })}>
							{line.own.label}
						</Button>
					)}
				</div>
			))}
			{(view.notes.length > 0 || view.info || error) && (
				<div style={styles.notes}>
					{view.info && <Banner variant="info">{view.info}</Banner>}
					{view.notes.map((note) => (
						<Banner key={note} variant="warning">
							{note}
						</Banner>
					))}
					{error && <Banner variant="error">{error}</Banner>}
				</div>
			)}
		</Modal>
	);
}
