// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ConversationPane — one opened agent on the right: the agent's header, then
 * either its conversation (the shell's MessageList with the Playground's
 * bubble bodies, and the bottom bar for what its source takes) or, for an
 * agent that takes no requests here, the page of what you can do with it.
 * A published agent's run is started as it is opened, so what its start asks
 * comes up then, before anything is typed, in the server's order: the
 * shell's connection screen for a connection the person lacks, then, once it
 * is saved, the consent dialog; a question typed meanwhile is sent once it
 * all is answered. A request refused for its connections opens the
 * connection screen over the pane from its answer's button; one refused
 * until its uses are allowed opens the shell's consent dialog by itself, and
 * is sent again once the dialog allowed them. One whose request waits for an
 * admin is sent again when the shell hears the person's account change (an
 * admin's answer refreshes it). The browser app and the dev tool frame both
 * mount it.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { Banner, Button, ConnectionPane, ConsentDialog, EmptyState, MessageList, useAuthUser, useConnections, useShellConnection, useShellEvent } from 'shell';
import type { ConnectionPaneRequest } from 'shell';
import type { ConsentQuestion } from 'rocketride';
import { AgentHeader } from './AgentHeader';
import { AgentTile } from './AgentTile';
import { BottomBar } from './BottomBar';
import { playgroundBodies } from './Bodies';
import { OnItsOwnPage } from './OnItsOwnPage';
import { loadAgent } from '../core/agentInfo';
import { planHeld } from '../core/friendly';
import type { FailureViewer } from '../core/friendly';
import type { AgentSessionMeta } from '../core/history';
import type { AgentInfo, AgentSource } from '../core/model';
import { retryDelay } from '../core/notRunning';
import { openingNeed } from '../core/refusal';
import { askOnOpen, failureOf, openingFor } from '../core/send';
import type { Opening, SendFailure } from '../core/send';
import { useConversation } from '../core/useConversation';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	pane: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		minHeight: 0,
		// The connection screen is a contained panel: it covers this pane
		position: 'relative',
		backgroundColor: 'var(--rr-bg-default)',
	} as CSSProperties,
	center: {
		flex: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: 24,
	} as CSSProperties,
	notSaved: {
		padding: '0 16px 8px',
	} as CSSProperties,
	empty: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'center',
		gap: 8,
		textAlign: 'center',
	} as CSSProperties,
	emptyName: {
		fontSize: 18,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
		margin: '6px 0 0',
	} as CSSProperties,
	emptyTagline: {
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
		margin: 0,
		maxWidth: 420,
	} as CSSProperties,
};

/** The agents whose run was started as they were opened on this page, by pipe (one start each, unless its question was cancelled). */
const openingsOnPage = new Map<string, Opening>();

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link ConversationPane}. */
export interface IConversationPaneProps {
	/** The agent's id: the address the agent was opened with (its source's, once the host re-keys it). */
	agentId: string;
	/** The conversation to show, or null for a new one. */
	sessionId: string | null;
	/** Simple view. */
	simple: boolean;
	/** Flips Simple / Advanced. */
	onToggleView: () => void;
	/** A conversation's file was saved; commit its row (`current`: the pane still shows it). */
	onSaved: (meta: AgentSessionMeta, current: boolean) => void;
	/** Starts a new conversation with this agent. */
	onNewConversation: () => void;
	/** Back to the picker. */
	onChooseAnother: () => void;
	/** Opens another of the agent's sources as its own agent (its page's other ways in, the header's switcher). */
	onUseSource: (address: string, name: string) => void;
	/**
	 * The agent was read (its name, icon and whether it takes requests here).
	 * `first` is true for the pane's first successful read, the one its open
	 * makes, before anything can be sent; a later read is a re-read after the
	 * connection came back.
	 */
	onAgentRead?: (agent: AgentInfo, first: boolean) => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders one agent.
 *
 * @param props - {@link IConversationPaneProps}.
 * @returns The pane.
 */
export const ConversationPane: React.FC<IConversationPaneProps> = ({ agentId, sessionId, simple, onToggleView, onSaved, onNewConversation, onChooseAnother, onUseSource, onAgentRead }) => {
	const { client, isConnected } = useShellConnection();
	const [agent, setAgent] = useState<AgentInfo | null>(null);
	const [agentError, setAgentError] = useState<string | null>(null);
	const [aboutOpen, setAboutOpen] = useState(false);
	// Whether this pane has read its agent: only its first read is the open.
	const readBefore = useRef(false);
	// Counts the reads made again while the agent is not running; the effect tells one from an open by it, and
	// counts the attempts from the last open (retryDelay slows them down, then stops them)
	const [retry, setRetry] = useState(0);
	const lastRetry = useRef(0);
	const openedAtRetry = useRef(0);
	// The pane's conversation, where the question box is
	const rootRef = useRef<HTMLDivElement>(null);

	// step: read the agent once per opened agent, when connected; one that is not running is read again,
	// ever less often and for a while only (Open in Playground on a stopped run starts it under the address this
	// pane already shows; the same answer also means an agent that was removed or is not shared with you)
	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let cancelled = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const again = () => setRetry((n) => n + 1);
		// A tab in the background reads again only once it is shown
		const whenShown = () => {
			if (document.hidden) return;
			document.removeEventListener('visibilitychange', whenShown);
			again();
		};
		// A read made again leaves the card up until it is answered; an open starts the attempts over
		if (lastRetry.current === retry) {
			setAgent(null);
			setAgentError(null);
			openedAtRetry.current = retry;
		}
		lastRetry.current = retry;
		const attempt = retry - openedAtRetry.current;
		loadAgent(client, agentId)
			.then((info) => {
				if (cancelled) return;
				setAgent(info);
				setAgentError(null);
				// step: the first read that succeeds is the open (a failed one showed no bar, so
				// nothing was sent); every later one re-reads after the connection came back
				const first = !readBefore.current;
				readBefore.current = true;
				onAgentRead?.(info, first);
				// step: an agent opened for the first time on this page starts its run now, so what its
				// start asks (a connection, then consent) is asked before anything is typed; a question typed
				// meanwhile is kept
				if (first && client) {
					const opening = openingFor(openingsOnPage, info.pipe, () => askOnOpen(client, info));
					if (opening) void opening.result.then((failure) => askNeed(failure, () => cancelled || opening.asked, opening, false));
				}
			})
			.catch((err: unknown) => {
				if (cancelled) return;
				const failure = failureOf(err);
				setAgentError(failure.message);
				const delay = retryDelay(failure.code, attempt);
				if (delay === null) return;
				timer = setTimeout(() => {
					if (document.hidden) document.addEventListener('visibilitychange', whenShown);
					else again();
				}, delay);
			});
		return () => {
			cancelled = true;
			clearTimeout(timer);
			document.removeEventListener('visibilitychange', whenShown);
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- read once per opened agent; the callback is the host's
	}, [client, isConnected, agentId, retry]);

	// The consent dialog, with the refused answer's row it was opened from (null: asked as the agent was opened); null while closed.
	// A request refused for consent opens it by itself; one already open stays.
	const [consent, setConsent] = useState<{ question: ConsentQuestion; answerId: number | null } | null>(null);
	// What answers for the address can change between questions: a stopped Play run gives way to the published
	// version, which a call by name starts, and a Play run started since takes it back. So the header's facts
	// (rung, version, team) are read again once a conversation is saved, which is after each answer. Only
	// those are replaced, and only for the same pipe; a read that fails leaves the line as it was
	const rereadFacts = useCallback(() => {
		if (!client) return;
		void loadAgent(client, agentId).then(
			(info) => setAgent((shown) => (shown && shown.pipe === info.pipe && (shown.rung !== info.rung || shown.version !== info.version || shown.team !== info.team) ? { ...shown, rung: info.rung, version: info.version, team: info.team } : shown)),
			() => undefined
		);
	}, [client, agentId]);
	const savedAndReread = useCallback(
		(meta: Parameters<typeof onSaved>[0], current: boolean) => {
			onSaved(meta, current);
			rereadFacts();
		},
		[onSaved, rereadFacts]
	);
	const conversation = useConversation({ client, agent, agentId, sessionId, onSaved: savedAndReread, onConsentAsked: (question, answerId) => setConsent((open) => open ?? { question, answerId }) });
	// The connection screen, with the refused answer's row whose button opened it (null: opened by the opening); null while closed.
	// Saving closes it and sends that answer's request again by itself; one the opening opened asks the opening's next question.
	const [pane, setPane] = useState<{ request: ConnectionPaneRequest; answerId: number | null } | null>(null);
	// The refused answers whose request waits for an admin (null: the one asked on opening), sent again once one answers
	const waitingFor = useRef(new Set<number | null>());
	// The connections the person may edit: a refusal's line offers Edit for those, View for the rest
	const { connections } = useConnections();
	const editable = useMemo(() => new Set(connections.filter((connection) => connection.canEdit).map((connection) => connection.id)), [connections]);
	const editableNow = useRef(editable);
	editableNow.current = editable;
	// Who reads a failure: an admin is told where to buy tokens, a member is not.
	// No platformPlan means a server that sells no plans: never offer one there.
	const authUser = useAuthUser();
	const who = useMemo<FailureViewer>(() => {
		const plan = authUser?.platformPlan;
		return { admin: authUser?.organization?.permissions?.includes('org.admin') ?? false, held: planHeld(plan) };
	}, [authUser]);
	const renderBody = useMemo(() => playgroundBodies(simple, agent?.listing.name ?? 'The agent', editable, (request, answerId) => setPane({ request, answerId }), (question, answerId) => setConsent({ question, answerId }), who, conversation.sendAgain), [simple, agent, editable, who, conversation.sendAgain]);

	/**
	 * Starts the agent's run, and asks what its start refused for, in the server's order: the connection
	 * screen for a connection the person lacks, else the consent dialog. Once the start asks nothing more
	 * after an answer (`again`), a question sent meanwhile and refused at the start is sent again.
	 *
	 * @param failure - The start's refusal, or null once the run started.
	 * @param gone - True once this pane was replaced or another pane asked: the pane shown asks instead.
	 * @param opening - The page's opening this answers, marked asked here; null for a start asked again.
	 * @param again - True when asked again after the screen the opening opened saved.
	 */
	function askNeed(failure: SendFailure | null, gone: () => boolean, opening: Opening | null, again: boolean): void {
		if (gone()) return;
		if (opening) opening.asked = true;
		const need = openingNeed(failure, editableNow.current);
		if (need?.kind === 'connection') setPane({ request: need.request, answerId: null });
		else if (need?.kind === 'consent') setConsent((open) => open ?? { question: need.question, answerId: null });
		else if (again) conversation.consentAnswered(null, true);
	}

	/** The question box takes the focus once the screen or the dialog over it closes, so the question is typed without a click. */
	const focusQuestion = (): void => {
		rootRef.current?.querySelector('textarea')?.focus();
	};

	/** The connection screen saved: it closes; the opening asks its next question, or the refused answer it was opened from is asked again. */
	const paneSaved = (): void => {
		const from = pane;
		setPane(null);
		focusQuestion();
		if (from && from.answerId === null && agent && client) void askOnOpen(client, agent).then((failure) => askNeed(failure, () => false, null, true));
		else conversation.connectionSaved(from?.answerId ?? null);
	};

	/** The connection screen closed unsaved: one the opening opened asks again the next time the agent is opened. */
	const closePane = (): void => {
		if (pane?.answerId === null && agent) openingsOnPage.delete(agent.pipe);
		setPane(null);
		focusQuestion();
	};

	/**
	 * The consent dialog closed: once it allowed what was asked, the refused request is sent again; after Cancel nothing is.
	 * A dialog asked on opening that was cancelled asks again the next time the agent is opened.
	 *
	 * @param allowed - True when the dialog ran.
	 */
	const closeConsent = (allowed: boolean): void => {
		const answered = consent;
		setConsent(null);
		focusQuestion();
		if (!answered) return;
		if (answered.answerId === null && !allowed && !waitingFor.current.has(null) && agent) openingsOnPage.delete(agent.pipe);
		if (allowed) waitingFor.current.delete(answered.answerId);
		conversation.consentAnswered(answered.answerId, allowed);
	};

	// step: an admin's answer refreshes the person's account (the server pushes it to the one who asked):
	// each request waiting here is sent again, once; the server's start says whether it now runs. The
	// one whose dialog is still open is the dialog's to start again (its onRun)
	useShellEvent('shell:accountUpdate', () => {
		const waiting = [...waitingFor.current].filter((answerId) => !consent || answerId !== consent.answerId);
		for (const answerId of waiting) {
			waitingFor.current.delete(answerId);
			conversation.consentAnswered(answerId, true);
		}
	});

	// ── Not yet read ──────────────────────────────────────────────────────
	if (agentError) {
		return (
			<div style={styles.pane}>
				<div style={styles.center}>
					<EmptyState
						title="This agent isn't available to you"
						description={simple ? "It may have been removed, or it isn't shared with you." : agentError}
						action={
							<Button variant="primary" small onClick={onChooseAnother}>
								Choose an agent
							</Button>
						}
					/>
				</div>
			</div>
		);
	}
	if (!agent) {
		return (
			<div style={styles.pane}>
				<div style={styles.center}>
					<EmptyState title={isConnected ? 'Opening the agent…' : 'Connecting…'} />
				</div>
			</div>
		);
	}

	const source = agent.source;
	const takesRequests = source !== null && source.kind === 'request' && source.entry === 'data';
	const header = <AgentHeader agent={agent} simple={simple} onToggleView={onToggleView} onNewConversation={takesRequests ? onNewConversation : undefined} canStartNew={conversation.messages.length > 0 || sessionId !== null} aboutOpen={aboutOpen} onAboutChange={setAboutOpen} onPickWay={(way: AgentSource) => onUseSource(way.address, agent.listing.name)} />;

	// ── An agent that takes no requests here ──────────────────────────────
	if (!takesRequests) {
		return (
			<div style={styles.pane}>
				{header}
				{source ? (
					<OnItsOwnPage agent={agent} source={source} simple={simple} onAbout={() => setAboutOpen(true)} onUseSource={(s: AgentSource) => onUseSource(s.address, agent.listing.name)} onChooseAnother={onChooseAnother} />
				) : (
					<div style={styles.center}>
						<EmptyState title={`${agent.listing.name} has no source`} description="There is nothing here to send to." />
					</div>
				)}
			</div>
		);
	}

	// ── The conversation ──────────────────────────────────────────────────
	const empty = (
		<div style={styles.empty}>
			<AgentTile name={agent.listing.name} icon={agent.listing.icon} size="xl" />
			<h2 style={styles.emptyName}>{agent.listing.name}</h2>
			{agent.listing.tagline && <p style={styles.emptyTagline}>{agent.listing.tagline}</p>}
		</div>
	);
	return (
		<div ref={rootRef} style={styles.pane}>
			{header}
			{conversation.loadError ? (
				<div style={styles.center}>
					<EmptyState title="This conversation couldn't be opened" description={conversation.loadError} />
				</div>
			) : (
				<MessageList messages={conversation.messages} isTyping={false} emptySlot={conversation.loading ? <EmptyState title="Opening the conversation…" /> : empty} renderBody={renderBody} />
			)}
			{conversation.saveError && (
				<div style={styles.notSaved}>
					<Banner variant="error">{`This conversation could not be saved: ${conversation.saveError}`}</Banner>
				</div>
			)}
			{/* The bar shows once the conversation is open: nothing typed or dropped while it loads, or after it failed to load, has a conversation to land in. */}
			{!conversation.loading && !conversation.loadError && <BottomBar source={source!} agentName={agent.listing.name} connected={isConnected} onText={conversation.sendText} onFiles={conversation.sendFiles} />}
			<ConnectionPane request={pane?.request ?? null} onClose={closePane} onSaved={paneSaved} />
			{consent && (
				<ConsentDialog
					question={consent.question}
					agentName={agent.listing.name}
					onRun={() => closeConsent(true)}
					onClose={() => closeConsent(false)}
					onWaiting={(words) => {
						waitingFor.current.add(consent.answerId);
						conversation.consentWaiting(consent.answerId, words);
					}}
				/>
			)}
		</div>
	);
};
