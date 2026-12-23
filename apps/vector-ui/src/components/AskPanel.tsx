// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AskPanel: a connection's Ask page. It reads the pipeline's chat source on
 * open (and after a reconnect) and sends each question there. The pipeline
 * decides how it answers; the page shows only what comes back.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { Banner, Button, ContentHeader, EmptyState, MarkdownRenderer, commonStyles, useShellConnection } from 'shell';
import { announce } from 'shared/explorer';
import { askQuestion, findChatSource, recordQuestion } from '../connect';
import type { SavedVectorConnection } from '../connect';
import { VectorIcon } from '../icons';
import QuestionHistory from './QuestionHistory';

const styles = {
	body: { padding: '20px 24px 24px', fontSize: 13, color: 'var(--rr-text-secondary)', maxWidth: 860 } as CSSProperties,
	// The shared field drops the focus outline; a text area has no other focus mark.
	box: { ...commonStyles.inputField, outline: undefined, resize: 'vertical' } as CSSProperties,
	row: { display: 'flex', alignItems: 'center', gap: 12, marginTop: 8 } as CSSProperties,
	turn: { marginTop: 24 } as CSSProperties,
	question: { fontWeight: 600, color: 'var(--rr-text-primary)', marginBottom: 8, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as CSSProperties,
	answer: { overflowWrap: 'anywhere', marginBottom: 12 } as CSSProperties,
	retry: { marginTop: 8 } as CSSProperties,
};

/** The pipeline's chat source, as far as it is known. */
type Source = { kind: 'reading' } | { kind: 'failed'; message: string } | { kind: 'none' } | { kind: 'found'; address: string; name: string };

/** The last question and what became of it. */
type Turn = { question: string } & ({ kind: 'asking' } | { kind: 'failed'; message: string } | { kind: 'answered'; answers: string[] });

/** What a failure says. */
const messageOf = (err: unknown): string => (err instanceof Error ? err.message : String(err));

/**
 * A failure's reason and the button that tries again.
 *
 * @param props.message - The reason.
 * @param props.onRetry - Tries again.
 */
const Failure: React.FC<{ message: string; onRetry: () => void }> = ({ message, onRetry }) => (
	<>
		<Banner variant="error">{message}</Banner>
		<div style={styles.retry}><Button variant="secondary" onClick={onRetry}>Try again</Button></div>
	</>
);

/**
 * A connection's Ask page.
 *
 * @param props.conn - The saved connection.
 */
const AskPanel: React.FC<{ conn: SavedVectorConnection }> = ({ conn }) => {
	const { client, isConnected } = useShellConnection();
	const [source, setSource] = useState<Source>({ kind: 'reading' });
	const [attempt, setAttempt] = useState(0);
	const [draft, setDraft] = useState('');
	const [turn, setTurn] = useState<Turn | null>(null);
	// The question being waited on. Set before the call, so a second press in the same render sends nothing.
	const waiting = useRef<object | null>(null);
	const box = useRef<HTMLTextAreaElement>(null);

	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let current = true;
		findChatSource(client, conn.address).then(
			(chat) => { if (current) setSource(chat ? { kind: 'found', address: chat.address, name: chat.name } : { kind: 'none' }); },
			(err: unknown) => { if (current) setSource({ kind: 'failed', message: messageOf(err) }); },
		);
		return () => { current = false; };
	}, [client, isConnected, conn.address, attempt]);

	// A closed page waits for nothing: the SDK cannot cancel a chat, so its late answer is dropped.
	useEffect(() => () => { waiting.current = null; }, []);

	const ask = async (text: string): Promise<void> => {
		const question = text.trim();
		if (!client || !isConnected || source.kind !== 'found' || !question || waiting.current) return;
		const own = {};
		const at = Date.now();
		waiting.current = own;
		setTurn({ question, kind: 'asking' });
		let next: Turn;
		try {
			next = { question, kind: 'answered', answers: await askQuestion(client, source.address, question) };
		} catch (err) {
			next = { question, kind: 'failed', message: messageOf(err) };
		}
		if (waiting.current !== own) return;
		waiting.current = null;
		setTurn(next);
		recordQuestion(conn.id, question, at);
		if (next.kind === 'answered') announce(next.answers.length > 0 ? `${conn.name} answered.` : `${conn.name} returned no answer.`);
	};

	let body: React.ReactNode;
	if (source.kind === 'none') {
		body = <EmptyState icon={<VectorIcon />} title="This pipeline has no chat source, so it takes no questions." />;
	} else if (source.kind === 'failed') {
		body = <Failure message={source.message} onRetry={() => { setSource({ kind: 'reading' }); setAttempt((n) => n + 1); }} />;
	} else if (source.kind === 'reading') {
		body = isConnected ? 'Loading…' : 'Not connected to a server.';
	} else {
		body = (
			<>
				<textarea
					ref={box}
					style={styles.box}
					rows={3}
					value={draft}
					aria-label="Question"
					placeholder="Ask this pipeline a question"
					onChange={(e) => setDraft(e.target.value)}
					onKeyDown={(e) => {
						if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return;
						e.preventDefault();
						void ask(draft);
					}}
				/>
				<div style={styles.row}>
					<Button onClick={() => { void ask(draft); }} disabled={!isConnected || turn?.kind === 'asking' || !draft.trim()}>Ask</Button>
					<span>Each question is asked on its own.</span>
				</div>
				{turn && (
					<div style={styles.turn}>
						<div style={styles.question}>{turn.question}</div>
						{turn.kind === 'asking' && 'Waiting for the answer…'}
						{turn.kind === 'failed' && <Failure message={turn.message} onRetry={() => { void ask(turn.question); }} />}
						{turn.kind === 'answered' && turn.answers.length === 0 && 'The pipeline returned no answer.'}
						{/* Written by a model from stored documents: untrusted loads no image and runs no HTML. */}
						{turn.kind === 'answered' && turn.answers.map((answer, idx) => <div key={idx} style={styles.answer}><MarkdownRenderer untrusted content={answer} /></div>)}
					</div>
				)}
				<QuestionHistory conn={conn} onChoose={(question) => { setDraft(question); box.current?.focus(); }} />
			</>
		);
	}

	return (
		<div>
			<ContentHeader title="Ask" subtitle={source.kind === 'found' ? `${source.name} (${source.address})` : conn.address} />
			<div style={styles.body}>{body}</div>
		</div>
	);
};

export default AskPanel;
