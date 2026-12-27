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
// included, come back through onCardAction. A run the agent started that waits on its uses' answers
// shows the shell's consent dialog over the conversation (session.consentAsked) until it is answered.
//
// A brand-new conversation renders a welcome panel in place of the empty
// thread: a title and a row of starting points ("Build a pipeline"), each of
// which fills the composer with the start of a sentence and sends nothing.
// Until a model connection can serve, the panel first asks for the key
// (ModelKeyCard). A turn sent with none draws the same card in its bubble;
// once a key is added there, or on the connection screen a card opened, the
// turn carries on by itself (KEY_ADDED): the kept message, or Continue.
// A host with a start screen (AgentHost.startScreen; rocket-ui's in Builder
// mode) draws that in place of the chat, with its own prompt box, until the
// first message: the start screen IS this conversation, so its first prompt
// continues the same session in place. It picks the models and opens the
// connection screen through the conversation (AgentStartModel), so the same
// connection pane opens over it.
//
// Each conversation also REPORTS its live state to the agent-status store
// (modules/agent/agentStatus): ready, listening (text in the prompt box),
// thinking (a turn runs), needs-you (a card waits for an answer), done (a
// turn just ended) or stuck (a failure since the conversation opened is the
// last row, or the load failed; an error row it was loaded ending on is old news).
// That drives the rail mascot and the mascot in this conversation's welcome.
// The session is held open while a view of it is mounted.
//
// Beside the composer, ApprovalModeSwitch sets the approval mode for every agent chat (the Settings setting),
// and the model button (useModelPicker) this conversation's chat model and the person's media settings, the nodes and
// models every chat generates media with, in a tray it opens inside the composer's box (ModelTray).
//
// An open conversation's session is loaded once and shared by its tabs. Only
// a real close (its last tab, or a team switch, from the host's onChatClosed)
// stops a running turn; reopening then re-reads disk.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { addKeyConnection, AnchoredPopup, Button, ChatView, ConnectionPane, ConsentDialog, MarkdownRenderer, PopupRow, findConnection, getClient, useChatMessages, useConnections, useShellConnection, useWorkspace, commonStyles } from 'shell';
import type { ChatCardAction, ChatMessage, ConnectionPaneRequest, DevToolProps, IConnection } from 'shell';
import { AgentWatchSlot } from '../../components/agent-watch/AgentWatchSlot';
import { AgentSession } from '../../modules/agent/agent';
import { openAgentSession, reportAgentSession, useAgentSessionState } from '../../modules/agent/agentStatus';
import type { AgentMascotState } from '../../modules/agent/agentStatus';
import { findAgentHost, type AgentStartModel, type AgentStartViewProps, type ApprovalControls, type ApprovalMode } from '../../modules/agent/host';
import type { ProviderOffer } from '../../modules/agent/model';
import { readMediaOffers, readModelOffers } from '../../modules/agent/modelEngine';
import { KEY_ADDED, KEY_NEEDED, LEAVE_MEDIA_OFF, MEDIA_CHOSEN, MODEL_KEY_BODY } from '../../modules/agent/turn';
import { APPROVAL_MODE_TEXT } from '../toolSettings';
import { segmentAvatar } from './AgentAvatar';
import { AgentMascot } from './AgentMascot';
import { keyProviders } from './modelKey';
import { ADD_KEY_TITLE, ModelKeyCard } from './ModelKeyCard';
import { useModelPicker, type ModelPickerAsk } from './ModelPicker';
import { drawsChecks, proseWithoutChecks, turnOutcome } from './TurnOutcome';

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
		// the connection pane is contained: it stacks over the conversation
		position: 'relative',
		background: 'var(--rr-bg-default)',
		minHeight: 0,
	},
	// the start screen in place of the chat: centred, as the chat's empty thread is
	start: {
		flex: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: '16px 20px',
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
	// The key card above the starting points, as wide as their row.
	keyCard: {
		width: '100%',
		maxWidth: 680,
		marginBottom: 16,
	},
	modeCheck: { display: 'flex', flexShrink: 0, width: 14 },
	// A key card's turn once a key was added some other way: its sentence and Ask again.
	keyAdded: {
		display: 'flex',
		flexDirection: 'column',
		alignItems: 'flex-start',
		gap: 8,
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
 * The chat's menu for the agent's approval mode. A choice applies to
 * every agent chat. Choosing Auto while a card waits approves that card, since
 * the run hears the setting change. Its hover text is the settings row's, so
 * the two never drift.
 *
 * @param props.controls - The host's approval handle for UI code.
 */
const ApprovalModeSwitch: React.FC<{ controls: ApprovalControls }> = ({ controls }) => {
	const { mode } = useSyncExternalStore(controls.subscribe, controls.read);
	const [open, setOpen] = useState(false);
	const anchorRef = useRef<HTMLDivElement>(null);
	const pick = (id: ApprovalMode): void => {
		controls.setMode(id);
		setOpen(false);
	};
	return (
		<div ref={anchorRef}>
			<Button variant="ghost" small ariaExpanded={open} title={APPROVAL_MODE_TEXT[mode]} onClick={() => setOpen(!open)}>
				{MODE_OPTIONS.find((option) => option.id === mode)?.label}
				<ChevronDown size={12} />
			</Button>
			<AnchoredPopup anchorRef={anchorRef} open={open} onClose={() => setOpen(false)} placement="above" style={commonStyles.popupMenu}>
				{MODE_OPTIONS.map(({ id, label }) => (
					<PopupRow key={id} onClick={() => pick(id)}>
						<span style={styles.modeCheck}>{id === mode && <Check size={14} />}</span>
						<span title={APPROVAL_MODE_TEXT[id]}>{label}</span>
					</PopupRow>
				))}
			</AnchoredPopup>
		</div>
	);
};

/**
 * Which screen of the connection pane opens for a connection of a type and a name: the one the name finds for
 * the person, to edit when it is theirs to change and to view (and override) otherwise, or a new one of that
 * type with that name offered, in the credential modes the provider's node takes when it takes only some (a
 * Gemini key opens on the API key, never on "Sign in as a user"); on the choices of `service` (a provider's
 * chat node) when one is given.
 */
function paneRequestFor(found: IConnection | undefined, type: string, name: string, service: string | undefined, credentialModes: readonly string[] | undefined): ConnectionPaneRequest {
	const from = service ? { service } : {};
	const modes = credentialModes && credentialModes.length > 0 ? { credentialModes: [...credentialModes] } : {};
	if (!found) return { mode: 'add', type, name, ...modes, ...from };
	return { mode: found.canEdit ? 'edit' : 'view', connectionId: found.id, ...from };
}

/** The chat providers the model panel shows. */
const readOffers = () => readModelOffers(getClient);

/** The media nodes the model panel shows. */
const readMedia = () => readMediaOffers(getClient);

// =============================================================================
// STATUS REPORT
// =============================================================================

/** The chat's turn controls, as useChatMessages returns them. */
type TurnControls = ReturnType<typeof useChatMessages>['turn'];

/** A counter a keystroke bumps, one per conversation view; the status report reads it through useSyncExternalStore. */
function createPulse() {
	let count = 0;
	const listeners = new Set<() => void>();
	return {
		get: () => count,
		subscribe: (listener: () => void) => {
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

type Pulse = ReturnType<typeof createPulse>;

/**
 * The welcome's mascot, which follows this conversation's state by itself, so a change of state redraws it
 * and not the conversation.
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
 * @param props.draft - The chat's shared draft.
 * @param props.phase - The turn slot's phase.
 * @param props.returned - Text the chat last handed back to the box.
 * @param props.pulse - Bumped on each keystroke and start screen draft write.
 */
const StatusReport: React.FC<{
	session: AgentSession;
	isTyping: boolean;
	asks: number;
	lastIsError: boolean;
	draft: TurnControls['draft'];
	phase: TurnControls['phase'];
	returned: TurnControls['returned'];
	pulse: Pulse;
}> = ({ session, isTyping, asks, lastIsError, draft, phase, returned, pulse }) => {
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
	// step: a finished turn's needs-you card (a question, a key, or a connection to add or fix) waits on the user too, until a reply answers it
	const subscribeSession = useCallback((listener: () => void) => session.subscribe(listener), [session]);
	const openRequest = useSyncExternalStore(subscribeSession, () => session.hasOpenRequest);
	const waiting = asks > 0 || (openRequest && !isTyping);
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
		const drafted = !!draft?.get().trim();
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
	}, [sessionId, isTyping, waiting, lastIsError, draft, phase, returned, inputs, pulse, cancelRelease]);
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
	// which pulses the reporter; nothing here changes state on a keystroke
	const pulse = useMemo(createPulse, []);
	const handleInput = useCallback(
		(e: React.FormEvent<HTMLDivElement>) => {
			if ((e.target as HTMLElement).tagName === 'TEXTAREA') pulse.bump();
		},
		[pulse]
	);

	// step: the providers as the model menu reads them, for the key card and the modes an add takes, read again when the person's
	// connections change
	const { connections, types } = useConnections();
	const [offers, setOffers] = useState<readonly ProviderOffer[] | null>(null);
	const newestOffers = useRef(0);
	useEffect(() => {
		const id = ++newestOffers.current;
		void readOffers().then((next) => {
			if (newestOffers.current === id) setOffers(next);
		});
	}, [connections, isConnected]);

	// step: a card's connection button, the key card, the model picker's Add… and the start screen open the connection pane over the
	// conversation, on the connection the name finds for the person; an add takes the credential modes of the provider's node (the key
	// card's provider, else the offer of the service named). The pane remembers the card row it was opened from (null: the picker or the
	// first screen) and the provider a key card opened it for, so a save carries that turn on
	// `chooseService`: a new connection saved on the pane starts the conversation on the provider of that chat node, read when it is saved
	const [pane, setPane] = useState<{ request: ConnectionPaneRequest; from: number | null; provider: ProviderOffer | null; chooseService?: string } | null>(null);
	const openFrom = useCallback(
		(from: number | null, type: string, name: string, service?: string, provider: ProviderOffer | null = null, chooseNew = false) => {
			const modes = (provider ?? offers?.find((offer) => offer.service === service))?.credentialModes;
			const request = paneRequestFor(findConnection(connections, type, name), type, name, service, modes);
			setPane({ request, from, provider, chooseService: chooseNew && request.mode === 'add' ? service : undefined });
		},
		[connections, offers]
	);
	const openConnection = useCallback((type: string, name: string, service?: string) => openFrom(null, type, name, service), [openFrom]);
	const closePane = useCallback(() => setPane(null), []);
	// Whether a model connection can serve: until one can, the first screen asks for a key
	const ready = offers?.some((offer) => offer.connection?.ready) ?? false;
	const rootRef = useRef<HTMLDivElement>(null);

	/** A key was added for a provider: a provider that lists its models starts this chat on its default, so the person can ask at once. */
	const choose = useCallback(
		(provider: ProviderOffer) => {
			if (provider.models.kind === 'listed') session.setModel({ provider: provider.id, model: provider.models.default });
		},
		[session]
	);
	// The consent question a run of this conversation waits on; the session's change redraws every tab
	const asked = session.consentAsked;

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

	/** The composer takes the focus, so the next question is typed without a click. */
	const focusComposer = useCallback(() => rootRef.current?.querySelector('textarea')?.focus(), []);

	/**
	 * Saves a pasted key as the person's own connection of its type. A chat whose model cannot answer now
	 * moves to that provider's default, so the next question is answered; the composer takes the focus.
	 */
	const saveKey = useCallback(
		async (type: string, key: string) => {
			const known = types.find((candidate) => candidate.type === type);
			if (!known) throw new Error('This server does not offer that kind of connection.');
			const provider = offers ? keyProviders(offers).find((offer) => offer.credentialType === type) : undefined;
			// In the one credential mode the provider's node takes, for a type with modes
			await addKeyConnection(known, key, provider?.credentialModes);
			const usable = offers?.find((offer) => offer.id === session.model?.provider)?.connection?.ready;
			if (provider && !usable) choose(provider);
			focusComposer();
		},
		[types, offers, session, choose, focusComposer]
	);

	/**
	 * A press on a turn's card: a file opens in its editor, the connection button opens the connection pane (remembering the row),
	 * Save saves a pasted key, a choice or Continue is sent as the reply, and Undo adds a note row saying what it did.
	 */
	// step: the agent's ask for a media model the model button's tray is opened for, and the row whose card holds it;
	// a new object each time it opens (by itself as the request arrives, or from the card's Choose a model)
	const [mediaAsk, setMediaAsk] = useState<{ ask: ModelPickerAsk; messageId: number } | null>(null);
	const handleCardAction = useCallback(
		(messageId: number, action: ChatCardAction) => {
			const done = session.cardAction(messageId, action, {
				openFile: (path) => {
					void findAgentHost()?.openFile?.(path);
				},
				openConnection: (type, name, service) => openFrom(messageId, type, name, service),
				openUpload: (address, node) => findAgentHost()?.openUpload?.(address, node),
				send: handleSend,
				note: addSystemMessage,
				saveKey,
				openModels: (kind, question) => setMediaAsk({ ask: { kind, question }, messageId }),
			});
			if (done) setEnds((n) => n + 1);
		},
		[session, handleSend, addSystemMessage, openFrom, saveKey]
	);
	// step: a media request that arrives while this view is open opens the model button's tray on its kind by itself,
	// once; one the conversation was opened with waits for its card's Choose a model (it may be old news)
	const openAsk = session.mediaAsk;
	const askedFor = useRef<string | undefined>(openAsk?.id);
	useEffect(() => {
		if (!openAsk || askedFor.current === openAsk.id) return;
		askedFor.current = openAsk.id;
		setMediaAsk({ ask: { kind: openAsk.kind, question: openAsk.question }, messageId: openAsk.messageId });
	}, [openAsk?.id, openAsk?.kind, openAsk?.question, openAsk?.messageId]);
	/** The ask the tray served is answered: a model chosen for the kind carries the turn on; Disabled chosen for it leaves the kind off. */
	const askEnded = useCallback(
		(chosen: boolean) => {
			if (mediaAsk) handleCardAction(mediaAsk.messageId, { kind: 'action', id: chosen ? MEDIA_CHOSEN : LEAVE_MEDIA_OFF });
		},
		[mediaAsk, handleCardAction]
	);

	/**
	 * A key was added for the turn of row `from` (null: from the first screen or the model menu): a provider the key card
	 * named starts the chat on its default model, that turn carries on by itself, once, and the composer takes the focus.
	 */
	const keyAdded = useCallback(
		(from: number | null, provider: ProviderOffer | null) => {
			if (provider) choose(provider);
			if (from !== null) handleCardAction(from, { kind: 'action', id: KEY_ADDED });
			focusComposer();
		},
		[choose, handleCardAction, focusComposer]
	);

	/**
	 * The pane saved a connection, then closes: one a card opened carries that card's turn on. A new connection
	 * the start screen opened finds its provider in the offers read after the save, so offers not read yet at
	 * the open still start the conversation on it.
	 */
	const paneSaved = useCallback(() => {
		if (pane?.chooseService !== undefined) {
			const { from, chooseService } = pane;
			void readOffers().then((fresh) => keyAdded(from, fresh?.find((offer) => offer.service === chooseService) ?? null));
		} else if (pane) keyAdded(pane.from, pane.provider);
		setPane(null);
	}, [pane, keyAdded]);

	/**
	 * The bubble of a turn that asked for a model key: the key card while it is open, then its sentence. When a
	 * key was added some other way (the model menu) it offers Ask again, which sends the kept message. A finished
	 * turn whose checks its outcome draws as lines shows its answer without the code's "Checked: …" paragraph.
	 */
	const renderBody = useCallback(
		(message: ChatMessage) => {
			if (message.body?.kind !== MODEL_KEY_BODY) {
				const prose = message.sender === 'bot' && drawsChecks(message, session.turnFor(message.id)) ? proseWithoutChecks(message.text) : null;
				return prose === null ? null : <MarkdownRenderer content={prose} untrusted inheritText />;
			}
			const data = (message.body.data ?? {}) as { open?: boolean; service?: string };
			if (!data.open) return null;
			if (ready) {
				return (
					<div style={styles.keyAdded}>
						<span>A model key is ready.</span>
						<Button variant="primary" small disabled={!isConnected} onClick={() => keyAdded(message.id, null)}>
							Ask again
						</Button>
					</div>
				);
			}
			return <ModelKeyCard title={KEY_NEEDED} offers={offers} service={data.service} disabled={!isConnected} focusKey onAdded={(provider) => keyAdded(message.id, provider)} onOpenConnection={(provider) => openFrom(message.id, provider.credentialType, provider.connectionName, provider.service, provider)} />;
		},
		[offers, ready, isConnected, keyAdded, openFrom, session]
	);

	// step: the agent segments (the rows after a user row) whose turn failed, by their first row: an older
	// segment's avatar shows them stuck, so a failure can be found by scanning back
	const failedSegments = useMemo(() => {
		const failed = new Set<number>();
		let segment: number[] = [];
		for (const m of shown) {
			if (m.sender === 'user') {
				segment = [];
				continue;
			}
			segment.push(m.id);
			const outcome = session.turnFor(m.id)?.outcome;
			if (m.isError || outcome === 'failed' || outcome === 'incomplete') segment.forEach((id) => failed.add(id));
		}
		return failed;
	}, [shown, session]);

	/** The avatar of an agent segment (transcript look): the live one on the latest, else a still grey one. */
	const renderAvatar = useCallback((message: ChatMessage, at: { isLatest: boolean }) => segmentAvatar(session.sessionId, at.isLatest, failedSegments.has(message.id)), [session, failedSegments]);

	/** A row's outcome drawn from its kept turn; null keeps the stock card (old rows, pasted keys). */
	const renderCard = useCallback((message: ChatMessage) => turnOutcome({ message, turn: session.turnFor(message.id), undo: session.undoFor(message.id), onAction: handleCardAction }), [session, handleCardAction]);

	// step: a starting point fills the composer's box (the last one in the conversation: the composer comes
	// after the thread) and puts the cursor at its end; the person finishes the sentence and sends it
	const fillComposer = useCallback((text: string) => {
		const boxes = rootRef.current?.querySelectorAll<HTMLTextAreaElement>('textarea');
		const box = boxes?.[boxes.length - 1];
		if (box) fillPromptBox(box, text);
	}, []);

	// The welcome panel shown in place of an empty thread: a title, the key card until a model connection can
	// serve, and starting points that fill the box
	const welcome = (
		<div style={styles.welcome}>
			<div style={styles.welcomeHeader}>
				<div style={styles.welcomeIcon}>
					<SessionMascot sessionId={session.sessionId} />
				</div>
				<div style={styles.welcomeTitle}>What do you want to work on?</div>
			</div>
			{/* Until a model connection can serve, the first thing asked is the key */}
			{offers !== null && !ready && (
				<div style={styles.keyCard}>
					<ModelKeyCard title={ADD_KEY_TITLE} offers={offers} disabled={!isConnected} onAdded={(provider) => keyAdded(null, provider)} onOpenConnection={(provider) => openFrom(null, provider.credentialType, provider.connectionName, provider.service, provider)} />
				</div>
			)}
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

	// step: the host's start screen, when it wants one now, is drawn in place of the chat while the thread is
	// empty. A turn that runs before its first row lands brings the chat back, so the start screen gives way to
	// the welcome then: only one prompt box is ever on screen
	const startScreen = findAgentHost()?.startScreen;
	const startSource = startScreen ?? NO_START_SCREEN;
	const startShown = useSyncExternalStore(startSource.subscribe, startSource.shown);
	const StartView = startScreen?.View;
	const startOn = startShown && messages.length === 0 && !isTyping;
	// A send from the start screen: the composer drawn next takes the focus (below)
	const startSent = useRef(false);
	const sendFromStart = useCallback(
		(...args: Parameters<typeof handleSend>) => {
			startSent.current = true;
			return handleSend(...args);
		},
		[handleSend]
	);
	// step: the conversation's model button, on the composer's bar, and the tray it opens in the composer's box;
	// the connection also redraws them, since nothing can be read before it
	const picker = useModelPicker({ session, mediaStore: findAgentHost()?.media, disabled: isTyping, offers: readOffers, mediaOffers: readMedia, refreshKey: `${ends}:${isConnected}`, onOpenConnection: openConnection, onPicked: focusComposer, ask: mediaAsk?.ask, onAskEnded: askEnded });
	// step: the start screen's model: the turn's own rule, the setter and the connection pane over this conversation. Its
	// tray draws the same model panel the composer's button opens; a key its panel adds is saved as the person's own
	// connection by the panel, which then sets the provider's default model, and the media models are the person's
	// settings, which the panel reads and writes itself (AgentHost.media)
	const startModel = useMemo<AgentStartModel>(
		() => ({
			pick: (providers, readyOnes, unread) => session.modelAmong(providers, readyOnes, unread),
			set: (choice) => session.setModel(choice),
			// a new connection saved on the pane starts the conversation on its provider (paneSaved); a found one keeps the model
			openConnection: (type, name, service) => openFrom(null, type, name, service, null, true),
		}),
		[session, openFrom]
	);
	// The draft the start screen writes on every change of its box, typed or filled by code (a starting point):
	// the composer reads it when it is drawn, and each write pulses the reporter, so 'listening' follows the box with no input event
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
	const startProps: AgentStartViewProps = { sessionId: session.sessionId, disabled: !isConnected, draft: startDraft, onSend: sendFromStart, model: startModel };

	// step: the start screen's box sent the first message and went away with the focus in it: hand the
	// focus to the composer drawn now. Only after a send from the start screen (a mode switch draws the
	// composer too, and Safari leaves a clicked button unfocused), and only when the focus fell to nothing
	const wasStart = useRef(startOn);
	useEffect(() => {
		const showsNow = wasStart.current && !startOn;
		wasStart.current = startOn;
		if (!showsNow) return;
		const sent = startSent.current;
		startSent.current = false;
		if (!sent) return;
		const lost = !document.activeElement || document.activeElement === document.body;
		if (!lost) return;
		// The composer comes after the thread, so its box is the last one in the conversation
		const boxes = rootRef.current?.querySelectorAll<HTMLTextAreaElement>('textarea');
		boxes?.[boxes.length - 1]?.focus();
	}, [startOn]);

	// Along the composer box's bottom edge: the approval switch at the left, the model button at the right; its tray in the box above them
	const composerControls = useMemo(
		() => ({
			start: approvals && <ApprovalModeSwitch controls={approvals} />,
			end: picker.button,
			tray: picker.tray,
		}),
		[approvals, picker.button, picker.tray]
	);

	return (
		<div ref={rootRef} style={styles.root} onInput={handleInput}>
			{watch && <AgentWatchSlot place={watch} variant="strip" />}
			{startOn && StartView ? (
				<div style={styles.start}>
					<StartView {...startProps} />
				</div>
			) : (
				<ChatView messages={shown} isTyping={isTyping} isConnected={isConnected} onSend={handleSend} placeholder="Reply to the agent..." emptySlot={welcome} controlsRow={composerControls} turn={controls} onCardAction={handleCardAction} renderBody={renderBody} variant="transcript" renderAvatar={renderAvatar} renderCard={renderCard} />
			)}
			{/* After the chat: its effects run after the box's, which has stored the draft by then */}
			<StatusReport session={session} isTyping={isTyping} asks={controls.asks?.length ?? 0} lastIsError={lastIsError} draft={controls.draft} phase={controls.phase} returned={controls.returned} pulse={pulse} />
			<ConnectionPane request={pane?.request ?? null} onClose={closePane} onSaved={paneSaved} onDeleted={closePane} />
			{/* A run the agent started waits on its uses' answers: the dialog over the conversation answers it, and the run starts once more when allowed */}
			{asked && <ConsentDialog question={asked} onRun={() => session.answerConsent(true)} onClose={() => session.answerConsent(false)} />}
		</div>
	);
};
