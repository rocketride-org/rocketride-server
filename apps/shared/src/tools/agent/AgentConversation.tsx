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
// A brand-new conversation renders a welcome panel in place of the empty
// thread: a title and a row of starting points ("Build a pipeline"), each of
// which fills the composer with the start of a sentence and sends nothing.
// A host with a start screen (AgentHost.startScreen; rocket-ui's in Builder
// mode) draws that instead, with its own prompt box, and the composer stays
// hidden until the first message: the start screen IS this conversation, so
// its first prompt continues the same session in place.
//
// Each conversation also REPORTS its live state to the agent-status store
// (modules/agent/agentStatus): ready, listening (text in the prompt box),
// thinking (a turn runs), needs-you (a card waits for an answer), done (a
// turn just ended) or stuck (a failure since the conversation opened is the
// last row, or the load failed; an error row it was loaded ending on is old news).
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
import { Button, ChatView, ConnectionManager, ToggleGroup, getClient, useChatMessages, useShellConnection, useWorkspace, commonStyles } from 'shell';
import type { ChatCardAction, DevToolProps } from 'shell';
import { AgentWatchSlot } from '../../components/agent-watch/AgentWatchSlot';
import { AgentSession } from '../../modules/agent/agent';
import { openAgentSession, reportAgentSession, useAgentSessionState } from '../../modules/agent/agentStatus';
import type { AgentMascotState } from '../../modules/agent/agentStatus';
import { findAgentHost, type AgentStartModel, type AgentStartViewProps, type ApprovalControls, type ApprovalMode } from '../../modules/agent/host';
import { readModelOffers } from '../../modules/agent/modelEngine';
import { openSettingsAt } from '../pipelines/authRequired';
import { APPROVAL_MODE_TEXT } from '../toolSettings';
import { AgentMascot } from './AgentMascot';
import { ModelPicker } from './ModelPicker';

// =============================================================================
// STARTING POINTS
// =============================================================================

/** The welcome panel's starting points: each fills the composer with the start of a sentence, which the person finishes. */
export const STARTERS: ReadonlyArray<{ label: string; text: string }> = [
	{ label: 'Build a pipeline', text: 'Build a pipeline that ' },
	{ label: 'Build an app', text: 'Build an app that ' },
	{ label: 'Create a node', text: 'Create a node that ' },
	{ label: 'Fix a failure', text: 'Fix a failure in ' },
];

/**
 * Fills a prompt box that is on screen, as typing would: its value is set through the element's own setter
 * and an input event bubbles from it, so React's onChange stores the draft and the conversation hears the
 * box change; then the box takes the focus with the cursor at the end. A disabled box is left alone.
 *
 * @param box - The prompt box.
 * @param text - What it holds afterwards.
 */
export function fillPromptBox(box: HTMLTextAreaElement, text: string): void {
	if (box.getAttribute('disabled') !== null) return;
	const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(box), 'value')?.set;
	if (setter) setter.call(box, text);
	else box.value = text;
	box.dispatchEvent(new Event('input', { bubbles: true }));
	box.focus();
	box.setSelectionRange(text.length, text.length);
}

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
	// Header row: the agent glyph beside the title, centered as a unit by the welcome column. The space is
	// the glyph's margin (flexbox gap needs Chrome 84 and Safari 14.1)
	welcomeHeader: {
		display: 'flex',
		alignItems: 'center',
		textAlign: 'left',
		marginBottom: 24,
	},
	welcomeIcon: {
		flexShrink: 0,
		display: 'flex',
		marginRight: 16,
		color: 'var(--rr-text-primary)',
	},
	welcomeTitle: {
		fontSize: 20,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	},
	// The starting points: centred and wrapping; each item's margin spaces them, taken back by the row's own
	starters: {
		display: 'flex',
		flexWrap: 'wrap',
		justifyContent: 'center',
		margin: -4,
		maxWidth: 680,
	},
	starter: {
		margin: 4,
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
// STATUS REPORT
// =============================================================================

/** The chat's turn controls, as useChatMessages returns them. */
type TurnControls = ReturnType<typeof useChatMessages>['turn'];

/** A counter a keystroke bumps; the status report reads it through useSyncExternalStore. */
interface Pulse {
	readonly get: () => number;
	readonly subscribe: (listener: () => void) => () => void;
	readonly bump: () => void;
}

/** A new pulse, one per conversation view. */
function createPulse(): Pulse {
	let count = 0;
	const listeners = new Set<() => void>();
	return {
		get: () => count,
		subscribe: (listener) => {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
		bump: () => {
			count++;
			listeners.forEach((listener) => listener());
		},
	};
}

/**
 * The welcome's mascot, which follows this conversation's state by itself, so a change of state redraws it
 * and not the conversation.
 *
 * @param props.sessionId - The conversation.
 */
const SessionMascot: React.FC<{ sessionId: string }> = ({ sessionId }) => <AgentMascot state={useAgentSessionState(sessionId)} size={60} zoom={1.35} />;

/**
 * Holds this view's session open in the agent-status store and reports its state; draws nothing. It is a
 * child of its own, so a keystroke (a pulse) redraws only it.
 *
 * 'listening' means the chat holds an unsent draft: read from the chat's shared draft (so every view of the
 * conversation agrees), not from this view's box. The draft is not observable, so it is re-read on each
 * pulse (a keystroke in a prompt box here, or a write by the start screen) and whenever the turn changes.
 * The end of a turn reports 'done', which the store holds briefly and then turns to 'ready'; a turn that
 * was stopped, or handed text back to the box, ends without it.
 *
 * @param props.session - The conversation.
 * @param props.isTyping - A turn runs.
 * @param props.asks - How many cards wait in the running turn.
 * @param props.lastIsError - The thread ends on an error row added since the conversation opened.
 * @param props.draft - The chat's shared draft, when it has one.
 * @param props.phase - The turn slot's phase.
 * @param props.returned - Text the chat last handed back to the box.
 * @param props.boxText - The last box text seen, for a chat with no shared draft.
 * @param props.pulse - Bumped on each keystroke and start screen draft write.
 * @param props.startWaiting - The start screen waits on the person.
 */
const StatusReport: React.FC<{
	session: AgentSession;
	isTyping: boolean;
	asks: number;
	lastIsError: boolean;
	draft: TurnControls['draft'];
	phase: TurnControls['phase'];
	returned: TurnControls['returned'];
	boxText: React.MutableRefObject<string>;
	pulse: Pulse;
	startWaiting: boolean;
}> = ({ session, isTyping, asks, lastIsError, draft, phase, returned, boxText, pulse, startWaiting }) => {
	const sessionId = session.sessionId;
	// step: hold the session open before reporting (a report counts only while the session is held; an
	// effect declared first runs first)
	useEffect(() => openAgentSession(sessionId), [sessionId]);
	const inputs = useSyncExternalStore(pulse.subscribe, pulse.get);
	const releaseTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
	const cancelRelease = useCallback(() => {
		if (releaseTimer.current !== undefined) clearTimeout(releaseTimer.current);
		releaseTimer.current = undefined;
	}, []);
	useEffect(() => cancelRelease, [cancelRelease]);
	// step: a finished turn's needs-you card (a question, or a connection to choose) waits on the user too, until a reply answers it
	const subscribeSession = useCallback((listener: () => void) => session.subscribe(listener), [session]);
	const openRequest = useSyncExternalStore(subscribeSession, () => session.hasOpenRequest);
	const waiting = asks > 0 || (openRequest && !isTyping) || startWaiting;
	const listening = useRef(!!draft?.get().trim());
	const wasTyping = useRef(isTyping);
	const stopped = useRef(false);
	const lastReturned = useRef(returned);
	useEffect(() => {
		const started = !wasTyping.current && isTyping;
		const ended = wasTyping.current && !isTyping;
		wasTyping.current = isTyping;
		if (started) stopped.current = false;
		// Stop, or text handed back to the box (Stop's queued messages, Edit), means the turn did not just finish
		if (phase === 'stopping' || (returned !== lastReturned.current && (isTyping || ended))) stopped.current = true;
		lastReturned.current = returned;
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
					pulse.bump();
				}, LISTEN_RELEASE_MS);
			}
		} else {
			cancelRelease();
			listening.current = false;
		}
		const base: AgentMascotState = waiting ? 'needs-you' : isTyping ? 'thinking' : listening.current ? 'listening' : lastIsError ? 'stuck' : 'ready';
		reportAgentSession(sessionId, { state: ended && !stopped.current && base === 'ready' ? 'done' : base });
	}, [sessionId, isTyping, waiting, lastIsError, draft, phase, returned, inputs, boxText, pulse, cancelRelease]);
	return null;
};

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
	// step: the session's fact, so every tab of the conversation and a tab drawn again agree: the error row it was
	// loaded ending on was seen before, so only a failure since then is 'stuck'
	const last = messages.length > 0 ? messages[messages.length - 1] : undefined;
	const lastIsError = last !== undefined && last.isError === true && last.id !== session.restoredError;
	// step: each turn's bot row with the card of how it ended; a turn that ends or a card press changes the session, not the rows, so `ends` redraws
	const shown = useMemo(() => {
		void ends;
		return session.decorate(messages);
	}, [session, messages, ends]);
	// step: a turn's end, Undo becoming ready or running, and the chat's adoption change the cards, not the rows
	useEffect(() => session.subscribe(() => setEnds((n) => n + 1)), [session]);

	// step: report this session's state from a child that draws nothing (StatusReport, below), so a keystroke
	// redraws it and never the thread. The prompt box's input events bubble out of the chat to the root here,
	// which keeps the box's text and pulses the reporter; nothing here changes state on a keystroke
	const pulse = useMemo(createPulse, []);
	// The last box text seen, for a chat with no shared draft
	const boxText = useRef('');
	const handleInput = useCallback(
		(e: React.FormEvent<HTMLDivElement>) => {
			const box = e.target as HTMLTextAreaElement;
			if (box.tagName !== 'TEXTAREA') return;
			boxText.current = box.value;
			pulse.bump();
		},
		[pulse]
	);
	// step: the start screen is waiting on the person (a prompt kept until a model is connected): that is
	// 'needs-you', as the same blocker is once a sent turn ends on it
	const [startWaiting, setStartWaiting] = useState(false);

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

	// step: a starting point fills the composer's box (the last one in the conversation: the composer comes
	// after the thread) and puts the cursor at its end; the person finishes the sentence and sends it
	const rootRef = useRef<HTMLDivElement>(null);
	const fillComposer = useCallback((text: string) => {
		const boxes = rootRef.current?.querySelectorAll<HTMLTextAreaElement>('textarea');
		const box = boxes?.[boxes.length - 1];
		if (box) fillPromptBox(box, text);
	}, []);

	// The welcome panel shown in place of an empty thread: a title, and starting points that fill the box
	const welcome = (
		<div style={styles.welcome}>
			<div style={styles.welcomeHeader}>
				<div style={styles.welcomeIcon}>
					<SessionMascot sessionId={session.sessionId} />
				</div>
				<div style={styles.welcomeTitle}>What do you want to work on?</div>
			</div>
			<div role="group" aria-label="Starting points" style={styles.starters}>
				{STARTERS.map((starter) => (
					<span key={starter.label} style={styles.starter}>
						<Button variant="ghost" small disabled={!isConnected} onClick={() => fillComposer(starter.text)}>
							{starter.label}
						</Button>
					</span>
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
	// step: the conversation's model picker, drawn by the composer, or by the start screen while the composer is hidden
	// the connection also redraws the picker, since nothing can be read before it
	const picker = useMemo(() => <ModelPicker session={session} disabled={isTyping} offers={readOffers} refreshKey={`${ends}:${isConnected}`} onOpenSettings={openSettings} />, [session, isTyping, ends, isConnected]);
	const startModel = useMemo<AgentStartModel>(() => ({ pick: (ready, reachable) => session.readyModel(ready, reachable), set: (choice) => session.setModel(choice), picker, openSettings }), [session, picker]);
	// The draft the start screen writes on every change of its box, typed or filled by code (a starting point, a
	// kept prompt): each write pulses the reporter, so 'listening' follows the box with no input event
	const chatDraft = controls.draft;
	const startDraft = useMemo(
		() =>
			chatDraft && {
				get: () => chatDraft.get(),
				set: (text: string) => {
					chatDraft.set(text);
					pulse.bump();
				},
			},
		[chatDraft, pulse]
	);
	const startProps: AgentStartViewProps = { sessionId: session.sessionId, disabled: !isConnected, draft: startDraft, onSend: sendFromStart, model: startModel, onWaiting: setStartWaiting };
	const emptySlot = composerHidden && StartView ? <StartView {...startProps} /> : welcome;
	// A start screen that went away waits on nothing; the one drawn next says again if it does
	useEffect(() => {
		if (!composerHidden) setStartWaiting(false);
	}, [composerHidden]);

	// step: the start screen's box sent the first message and went away with the focus in it: hand the
	// focus to the composer that now shows. Only after a send from the start screen (a mode switch shows
	// the composer too, and Safari leaves a clicked button unfocused), and only when the focus fell to nothing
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

	// Along the composer box's bottom edge: the approval switch at the left, the model picker at the right
	const composerControls = useMemo(
		() => ({
			start: approvals && <ApprovalModeSwitch controls={approvals} />,
			end: picker,
		}),
		[approvals, picker]
	);

	return (
		<div ref={rootRef} style={styles.root} onInput={handleInput}>
			{watch && <AgentWatchSlot place={watch} variant="strip" />}
			<ChatView messages={shown} isTyping={isTyping} isConnected={isConnected} onSend={handleSend} placeholder="Reply to the agent..." emptySlot={emptySlot} controlsRow={composerControls} turn={controls} onCardAction={handleCardAction} composerHidden={composerHidden} />
			{/* After the chat: its effects run after the box's, which has stored the draft by then */}
			<StatusReport session={session} isTyping={isTyping} asks={controls.asks?.length ?? 0} lastIsError={lastIsError} draft={controls.draft} phase={controls.phase} returned={controls.returned} boxText={boxText} pulse={pulse} startWaiting={startWaiting && composerHidden} />
		</div>
	);
};


