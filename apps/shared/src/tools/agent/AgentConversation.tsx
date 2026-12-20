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

// =============================================================================
// AGENT CONVERSATION — one agent conversation as a document tab
// =============================================================================
//
// The editor surface behind an `agent:<sessionId>` document: the standard
// shell chat (ChatView + useChatMessages) composed over one AgentSession.
// The conversation owns the live chat: the session holds its TurnController
// (rows, queue, waiting cards, Stop) and its unsent draft, so every tab of
// the conversation, and a tab a layout change draws again, shows the same
// chat and its running turn. This provider is the thin seam:
//
//   send  → useChatMessages → session.request (execute, which runs the
//           agent) → bot rows render
//   idle  → the session persists the conversation and the catalog row
//           (announced on the shell bus; the sidebar re-lists)
//
// Each turn's bot row carries the card of how it ended (session.decorate); its links and buttons, Undo
// included, come back through onCardAction.
//
// A brand-new conversation renders a welcome panel of example prompts in
// place of the empty thread — clicking one sends it as the first request.
// A host with a start screen (AgentHost.startScreen; rocket-ui's in Builder
// mode) draws that instead, with its own prompt box, and the composer stays
// hidden until the first message: the start screen IS this conversation, so
// its first prompt continues the same session in place.
//
// Each conversation also REPORTS its live state to the agent-status store
// (modules/agent/agentStatus): ready, listening (text in the prompt box),
// thinking (a turn runs), needs-you (a card waits for an answer), done (a
// turn just ended) or stuck (the last row is an error, or the load failed).
// That drives the rail mascot and the mascot in this conversation's welcome.
// The session is held open while a view of it is mounted; focus comes from
// the agent sidebar (AgentTool), which knows the fronted document.
//
// Beside the composer, ApprovalModeSwitch sets the approval mode for every agent chat (the Settings setting),
// and ModelPicker sets this conversation's model.
//
// An open conversation's session is loaded once and shared by its tabs. Only
// a real close (its last tab, or a team switch, from the host's onChatClosed)
// stops a running turn; reopening then re-reads disk.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { Card, ChatView, ConnectionManager, ToggleGroup, getClient, useChatMessages, useShellConnection, useWorkspace, commonStyles } from 'shell';
import type { ChatCardAction, DevToolProps } from 'shell';
import { AgentWatchSlot } from '../../components/agent-watch/AgentWatchSlot';
import { AgentSession } from '../../modules/agent/agent';
import { openAgentSession, reportAgentSession, useAgentSessionState } from '../../modules/agent/agentStatus';
import type { AgentMascotState } from '../../modules/agent/agentStatus';
import { findAgentHost, type ApprovalControls, type ApprovalMode } from '../../modules/agent/host';
import { readModelOffers } from '../../modules/agent/modelEngine';
import { openSettingsAt } from '../pipelines/authRequired';
import { APPROVAL_MODE_TEXT } from '../toolSettings';
import { AgentMascot } from './AgentMascot';
import { ModelPicker } from './ModelPicker';

// =============================================================================
// EXAMPLE PROMPTS
// =============================================================================

/** The welcome panel's example prompts — each sends verbatim on click. */
const EXAMPLE_PROMPTS: Array<{ heading: string; prompt: string }> = [
	{
		heading: 'Build a pipeline',
		prompt: 'Build a pipeline that watches my inbox folder, OCRs every PDF, and indexes the text for search.',
	},
	{
		heading: 'Fix a failure',
		prompt: 'My invoice-intake pipeline drops files on the error lane — find out why and add a retry lane through the OCR profile.',
	},
	{
		heading: 'Scaffold an app',
		prompt: 'Scaffold an app that shows my pipeline runs on a live dashboard with status and throughput charts.',
	},
	{
		heading: 'Create a node',
		prompt: 'Create a summarizer node that condenses long documents before they are indexed.',
	},
];

/**
 * How long the mascot keeps 'listening' after the prompt box empties, so
 * deleting the text and typing again never flickers through 'ready'. A send
 * clears it at once ('thinking' takes over).
 */
const LISTEN_RELEASE_MS = 600;

/** The start screen of a host that has none: never shown. */
const NO_START_SCREEN = { shown: (): boolean => false, subscribe: (): (() => void) => () => {} };

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	root: {
		...commonStyles.columnFill,
		background: 'var(--rr-bg-default)',
		minHeight: 0,
	},
	loading: {
		...commonStyles.textMuted,
		padding: 24,
		fontSize: 12,
		textAlign: 'center',
	},
	// Welcome panel — fills the empty thread area above the composer.
	welcome: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'center',
		justifyContent: 'center',
		height: '100%',
		padding: '24px 28px',
		textAlign: 'center',
	},
	// Header row: the agent glyph beside the title + lede block. The row is
	// left-aligned internally (an icon beside centered text reads lopsided)
	// but centered as a unit by the welcome column.
	welcomeHeader: {
		display: 'flex',
		alignItems: 'center',
		gap: 16,
		textAlign: 'left',
		marginBottom: 28,
	},
	welcomeIcon: {
		flexShrink: 0,
		display: 'flex',
		color: 'var(--rr-text-primary)',
	},
	welcomeTitle: {
		fontSize: 20,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		marginBottom: 8,
	},
	welcomeLede: {
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
		maxWidth: 520,
		lineHeight: 1.5,
	},
	// Example prompt cards — two columns, clicking sends the prompt.
	exampleGrid: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
		gap: 12,
		width: '100%',
		maxWidth: 680,
	},
	// An example card's text, left-aligned inside the centered welcome column.
	exampleBody: {
		textAlign: 'left',
	},
	exampleHeading: {
		fontSize: 12,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
		marginBottom: 4,
	},
	exampleText: {
		fontSize: 12,
		lineHeight: 1.45,
		color: 'var(--rr-text-secondary)',
	},
	/** A disabled example card: dimmed and showing not-allowed, as the old buttonized card was. */
	exampleUnavailable: {
		opacity: 0.5,
		cursor: 'not-allowed',
	},
};

// =============================================================================
// APPROVAL MODE SWITCH
// =============================================================================

/** The two approval modes as the switch names them; the stored values are the ids. */
const MODE_OPTIONS: Array<{ id: ApprovalMode; label: string }> = [
	{ id: 'ask', label: 'Ask before edits' },
	{ id: 'auto', label: 'Auto' },
];

/**
 * The chat's two-part switch for the agent's approval mode. A choice applies to
 * every agent chat. Choosing Auto while a card waits approves that card, since
 * the run hears the setting change. Its hover text is the settings row's, so
 * the two never drift.
 *
 * @param props.controls - The host's approval handle for UI code.
 */
const ApprovalModeSwitch: React.FC<{ controls: ApprovalControls }> = ({ controls }) => {
	const { mode } = useSyncExternalStore(controls.subscribe, controls.read);
	return (
		<span title={APPROVAL_MODE_TEXT[mode]}>
			<ToggleGroup options={MODE_OPTIONS} value={mode} onChange={controls.setMode} />
		</span>
	);
};

/** Opens Settings at a section (the agent's Agent Connections page, or the Connections page), from a card or the model picker. */
const openSettings = (section: string): void => openSettingsAt(ConnectionManager.getInstance(), section);

/** What the model picker shows. */
const readOffers = () => readModelOffers(getClient);

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * One agent conversation tab. Loads its AgentSession, then renders the
 * standard shell chat with the session's transport injected.
 *
 * @param props.sessionId - The session GUID from the `agent:` document URI.
 */
/**
 * The agent tool's FRAME — one conversation document per session, opened by
 * the tool's controller through DevToolProps.documents (docKey = session
 * GUID). The same component in every host that serves the agent tool.
 */
export const AgentConversationTool: React.FC<DevToolProps> = ({ docKey }) => {
	const sessionId = docKey ?? '';
	const { isConnected } = useShellConnection();

	// Session storage is namespaced by the HOSTING APP — a workspace fact,
	// not a sidebar fact. Stamp it from this document too, so a restored
	// conversation loads even when the controller (which also stamps it)
	// has not mounted yet. configureSessions is idempotent for one app id.
	const { activeAppId } = useWorkspace();
	useEffect(() => {
		AgentSession.configure(activeAppId);
	}, [activeAppId]);

	// step: a conversation already open (another tab of it, or this tab before a layout change drew it
	// again) shows at once, on the same session; else it loads once and every tab gets that instance
	const [session, setSession] = useState<AgentSession | null>(() => (sessionId ? AgentSession.loaded(sessionId) : null));
	const [loadError, setLoadError] = useState<string | null>(null);
	// step: this view holds its session open in the agent-status store from mount to unmount; the loaded
	// conversation refines the state, and a failed load is 'stuck'
	useEffect(() => openAgentSession(sessionId), [sessionId]);
	useEffect(() => {
		if (sessionId && loadError) reportAgentSession(sessionId, { state: 'stuck' });
	}, [sessionId, loadError]);
	useEffect(() => {
		if (!sessionId || session) return;
		let disposed = false;
		setLoadError(null);
		AgentSession.getSession(sessionId)
			.then((loaded) => {
				if (!disposed) setSession(loaded);
			})
			.catch((err) => {
				console.log('[AgentConversation] session load failed', err);
				if (!disposed) setLoadError(err instanceof Error ? err.message : String(err));
			});
		return () => {
			disposed = true;
		};
	}, [sessionId, session]);

	if (!sessionId) return <div style={styles.root}><div style={styles.loading}>No session selected.</div></div>;
	if (session) return <AgentConversation session={session} isConnected={isConnected} />;
	// A failed load must say so — an eternal "Loading…" over a rejected read
	// hides real faults (and would silently overwrite history if sends were
	// allowed against an empty session).
	if (loadError) return <div style={styles.root}><div style={styles.loading}>Could not load this session: {loadError}</div></div>;
	return <div style={styles.root}><div style={styles.loading}>Loading session…</div></div>;
};

/**
 * One example-prompt card of the welcome panel.
 *
 * @param props.heading - Short card heading (the task family).
 * @param props.prompt - The full prompt sent verbatim on click.
 * @param props.disabled - Blocks activation (mirrors the composer's connection gate).
 * @param props.onPick - Receives the prompt when the card is activated.
 */
const ExampleCard: React.FC<{ heading: string; prompt: string; disabled?: boolean; onPick: (prompt: string) => void }> = ({ heading, prompt, disabled = false, onPick }) => {
	const card = (
		<Card onClick={disabled ? undefined : () => onPick(prompt)}>
			<div style={styles.exampleBody}>
				<div style={styles.exampleHeading}>{heading}</div>
				<div style={styles.exampleText}>{prompt}</div>
			</div>
		</Card>
	);
	if (!disabled) return card;
	// Raw wrapper: the shell's Card has no disabled state. It keeps the card an unavailable action for screen
	// readers (role and aria-disabled), says why on hover, and dims it; the card itself takes no onClick
	return (
		<div role="button" aria-disabled="true" tabIndex={-1} title="Connect to the server to use an example" style={styles.exampleUnavailable}>
			{card}
		</div>
	);
};

/**
 * The loaded conversation — split from the loader so useChatMessages can
 * seed `initialMessages` exactly once from the hydrated session.
 *
 * @param props.session - The loaded agent session (owns identity + persistence).
 * @param props.isConnected - Shell connection state (gates the composer).
 */
const AgentConversation: React.FC<{ session: AgentSession; isConnected: boolean }> = ({ session, isConnected }) => {
	const [ends, setEnds] = useState(0);
	// step: the conversation's chat, not this tab's: every tab runs session.request on the one controller the
	// session holds, so a layout change that draws this tab again keeps the turn and the draft
	const { messages, isTyping, sendMessage, addSystemMessage, turn: controls } = useChatMessages({ controller: session.chat, initialMessages: session.messages, request: session.request });
	// a host that serves no approval settings gets no switch
	const approvals = findAgentHost()?.approvals?.controls;
	// a host that opens no app pages gives no live view
	const watch = useMemo(() => findAgentHost()?.watchFor?.(session.sessionId) ?? null, [session]);
	// step: each turn's bot row with the card of how it ended; a turn that ends or a card press changes the session, not the rows, so `ends` redraws
	const shown = useMemo(() => {
		void ends;
		return session.decorate(messages);
	}, [session, messages, ends]);
	// step: a turn's end, Undo becoming ready or running, and the chat's adoption change the cards, not the rows
	useEffect(() => session.subscribe(() => setEnds((n) => n + 1)), [session]);

	// step: this view holds its session open in the agent-status store (before it reports: a report
	// counts only while the session is held, and a child's effects run before its parent's hold)
	useEffect(() => openAgentSession(session.sessionId), [session.sessionId]);

	// step: report this session's state. 'listening' means the chat holds an unsent draft: read from the
	// chat's shared draft (so every view of the conversation agrees), not from this view's box. The draft
	// is not observable, so it is re-read after each keystroke in a prompt box here (the input events that
	// bubble out of the chat; the box's own effect has stored the text by the time this one runs), and
	// whenever the turn changes. The end of a turn reports 'done', which the store holds briefly and then
	// turns to 'ready'; a turn that was stopped, or handed text back to the box, ends without it
	const [inputs, setInputs] = useState(0);
	const bump = useCallback(() => setInputs((n) => n + 1), []);
	// The last box text seen, for a chat with no shared draft
	const boxText = useRef('');
	const handleInput = useCallback(
		(e: React.FormEvent<HTMLDivElement>) => {
			const box = e.target as HTMLTextAreaElement;
			if (box.tagName !== 'TEXTAREA') return;
			boxText.current = box.value;
			bump();
		},
		[bump]
	);
	const releaseTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
	const cancelRelease = useCallback(() => {
		if (releaseTimer.current !== undefined) clearTimeout(releaseTimer.current);
		releaseTimer.current = undefined;
	}, []);
	useEffect(() => cancelRelease, [cancelRelease]);
	const waiting = (controls.asks?.length ?? 0) > 0;
	const lastIsError = messages.length > 0 && messages[messages.length - 1].isError === true;
	const draft = controls.draft;
	const listening = useRef(!!draft?.get().trim());
	const wasTyping = useRef(isTyping);
	const stopped = useRef(false);
	const lastReturned = useRef(controls.returned);
	useEffect(() => {
		const started = !wasTyping.current && isTyping;
		const ended = wasTyping.current && !isTyping;
		wasTyping.current = isTyping;
		if (started) stopped.current = false;
		// Stop, or text handed back to the box (Stop's queued messages, Edit), means the turn did not just finish
		if (controls.phase === 'stopping' || (controls.returned !== lastReturned.current && (isTyping || ended))) stopped.current = true;
		lastReturned.current = controls.returned;
		const drafted = (draft ? draft.get() : boxText.current).trim() !== '';
		if (drafted) {
			cancelRelease();
			listening.current = true;
		} else if (listening.current && !isTyping && !ended) {
			// Emptied by the user: hold 'listening' for LISTEN_RELEASE_MS, so deleting and retyping never flickers
			if (releaseTimer.current === undefined) {
				releaseTimer.current = setTimeout(() => {
					releaseTimer.current = undefined;
					listening.current = false;
					bump();
				}, LISTEN_RELEASE_MS);
			}
		} else {
			cancelRelease();
			listening.current = false;
		}
		const base: AgentMascotState = waiting ? 'needs-you' : isTyping ? 'thinking' : listening.current ? 'listening' : lastIsError ? 'stuck' : 'ready';
		reportAgentSession(session.sessionId, { state: ended && !stopped.current && base === 'ready' ? 'done' : base });
	}, [session.sessionId, isTyping, waiting, lastIsError, draft, controls.phase, controls.returned, inputs, bump, cancelRelease]);
	const mascotState = useAgentSessionState(session.sessionId);

	/**
	 * Composer submit. A key is redacted before the row is made; while an Undo runs, the message waits for it,
	 * so the turn it opens reads Undo's note.
	 */
	const handleSend = useCallback(
		(text: string) => {
			const screened = session.screen(text);
			session.afterUndo(() => {
				void sendMessage(screened.text, null, '');
				if (screened.note && isTyping) addSystemMessage(screened.note);
			});
		},
		[session, sendMessage, addSystemMessage, isTyping]
	);

	/** A press on a turn's card: a file opens in its editor, Choose connections opens Settings at Agent Connections, a choice or Continue is sent as the reply, and Undo adds a note row saying what it did. */
	const handleCardAction = useCallback(
		(messageId: number, action: ChatCardAction) => {
			const done = session.cardAction(messageId, action, {
				openFile: (path) => {
					void findAgentHost()?.openFile?.(path);
				},
				openSettings,
				send: handleSend,
				note: addSystemMessage,
			});
			if (done) setEnds((n) => n + 1);
		},
		[session, handleSend, addSystemMessage]
	);

	// The welcome panel shown in place of an empty thread: what the agent is
	// for, plus example prompts that send on click.
	const welcome = (
		<div style={styles.welcome}>
			<div style={styles.welcomeHeader}>
				<div style={styles.welcomeIcon}><AgentMascot state={mascotState} size={60} zoom={1.35} /></div>
				<div>
					<div style={styles.welcomeTitle}>What do you want me to build for you today?</div>
					<div style={styles.welcomeLede}>I work across your whole workspace — I can create and modify pipelines, apps, and nodes, run and validate them, and investigate failures. Try one of these, or describe your own task below.</div>
				</div>
			</div>
			<div style={styles.exampleGrid}>
				{EXAMPLE_PROMPTS.map((example) => (
					<ExampleCard key={example.heading} heading={example.heading} prompt={example.prompt} disabled={!isConnected} onPick={handleSend} />
				))}
			</div>
		</div>
	);

	// step: the host's start screen, when it wants one now, replaces the welcome and hides the composer
	// while the thread is empty; the composer stays mounted, so nothing remounts when it shows again.
	// A turn that runs before its first row lands shows the composer, so the start screen gives way to
	// the welcome then: only one prompt box is ever on screen
	const startScreen = findAgentHost()?.startScreen;
	const startSource = startScreen ?? NO_START_SCREEN;
	const startShown = useSyncExternalStore(startSource.subscribe, startSource.shown) && !!startScreen;
	const StartView = startScreen?.View;
	const composerHidden = startShown && messages.length === 0 && !isTyping;
	// A send from the start screen: the composer that shows next takes the focus (below)
	const startSent = useRef(false);
	const sendFromStart = useCallback(
		(...args: Parameters<typeof handleSend>) => {
			startSent.current = true;
			return handleSend(...args);
		},
		[handleSend]
	);
	const emptySlot = composerHidden && StartView ? <StartView sessionId={session.sessionId} disabled={!isConnected} draft={controls.draft} onSend={sendFromStart} /> : welcome;

	// step: the start screen's box sent the first message and went away with the focus in it: hand the
	// focus to the composer that now shows. Only after a send from the start screen (a mode switch shows
	// the composer too, and Safari leaves a clicked button unfocused), and only when the focus fell to nothing
	const rootRef = useRef<HTMLDivElement>(null);
	const wasHidden = useRef(composerHidden);
	useEffect(() => {
		const showsNow = wasHidden.current && !composerHidden;
		wasHidden.current = composerHidden;
		if (!showsNow) return;
		const sent = startSent.current;
		startSent.current = false;
		if (!sent) return;
		const lost = !document.activeElement || document.activeElement === document.body;
		if (!lost) return;
		// The composer comes after the thread, so its box is the last one in the conversation
		const boxes = rootRef.current?.querySelectorAll<HTMLTextAreaElement>('textarea');
		boxes?.[boxes.length - 1]?.focus();
	}, [composerHidden]);

	// step: the connection also redraws the picker, since nothing can be read before it
	// The composer's first row: the approval switch at the left edge, the model picker at the right
	const composerControls = useMemo(
		() => ({
			start: approvals && <ApprovalModeSwitch controls={approvals} />,
			end: <ModelPicker session={session} disabled={isTyping} offers={readOffers} refreshKey={`${ends}:${isConnected}`} onOpenSettings={openSettings} />,
		}),
		[approvals, session, isTyping, ends, isConnected]
	);

	return (
		<div ref={rootRef} style={styles.root} onInput={handleInput}>
			{watch && <AgentWatchSlot place={watch} variant="strip" />}
			<ChatView messages={shown} isTyping={isTyping} isConnected={isConnected} onSend={handleSend} placeholder="Reply to the agent..." emptySlot={emptySlot} controlsRow={composerControls} turn={controls} onCardAction={handleCardAction} composerHidden={composerHidden} />
		</div>
	);
};


