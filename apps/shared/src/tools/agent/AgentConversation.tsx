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
// A brand-new conversation renders a welcome panel of example prompts in
// place of the empty thread — clicking one sends it as the first request.
// Until a model connection can serve, the panel first asks for the key
// (ModelKeyCard). A turn sent with none draws the same card in its bubble;
// once a key is added there, or on the connection screen a card opened, the
// turn carries on by itself (KEY_ADDED): the kept message, or Continue.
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
import { addKeyConnection, Button, Card, ChatView, ConnectionPane, ConsentDialog, ToggleGroup, findConnection, getClient, useChatMessages, useConnections, useShellConnection, useWorkspace, commonStyles } from 'shell';
import type { ChatCardAction, ChatMessage, ConnectionPaneRequest, DevToolProps, IConnection } from 'shell';
import { AgentWatchSlot } from '../../components/agent-watch/AgentWatchSlot';
import { AgentSession } from '../../modules/agent/agent';
import { findAgentHost, type ApprovalControls, type ApprovalMode } from '../../modules/agent/host';
import type { ProviderOffer } from '../../modules/agent/model';
import { readModelOffers } from '../../modules/agent/modelEngine';
import { KEY_ADDED, KEY_NEEDED, MODEL_KEY_BODY } from '../../modules/agent/turn';
import { APPROVAL_MODE_TEXT } from '../toolSettings';
import { AgentIcon } from './AgentIcon';
import { keyProviders } from './modelKey';
import { ADD_KEY_TITLE, ModelKeyCard } from './ModelKeyCard';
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
	// The key card above the examples, as wide as their grid.
	keyCard: {
		width: '100%',
		maxWidth: 680,
		marginBottom: 16,
	},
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

/**
 * Which screen of the connection pane opens for a connection of a type and a name: the one the name finds for
 * the person, to edit when it is theirs to change and to view (and override) otherwise, or a new one of that
 * type with that name offered; on the choices of `service` (a provider's chat node) when one is given.
 */
function paneRequestFor(found: IConnection | undefined, type: string, name: string, service: string | undefined): ConnectionPaneRequest {
	const from = service ? { service } : {};
	if (!found) return { mode: 'add', type, name, ...from };
	return { mode: found.canEdit ? 'edit' : 'view', connectionId: found.id, ...from };
}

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

	// step: a card's connection button, the key card and the model picker's Add… open the connection pane over the conversation, on the
	// connection the name finds for the person; the pane remembers the card row it was opened from (null: the picker or the first screen)
	// and the provider a key card opened it for, so a save carries that turn on
	const { connections, types } = useConnections();
	const [pane, setPane] = useState<{ request: ConnectionPaneRequest; from: number | null; provider: ProviderOffer | null } | null>(null);
	const openFrom = useCallback(
		(from: number | null, type: string, name: string, service?: string, provider: ProviderOffer | null = null) => setPane({ request: paneRequestFor(findConnection(connections, type, name), type, name, service), from, provider }),
		[connections]
	);
	const openConnection = useCallback((type: string, name: string, service?: string) => openFrom(null, type, name, service), [openFrom]);
	const closePane = useCallback(() => setPane(null), []);

	// step: the providers as the model menu reads them, for the key card, read again when the person's connections change
	const [offers, setOffers] = useState<readonly ProviderOffer[] | null>(null);
	const newestOffers = useRef(0);
	useEffect(() => {
		const id = ++newestOffers.current;
		void readOffers().then((next) => {
			if (newestOffers.current === id) setOffers(next);
		});
	}, [connections, isConnected]);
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
			await addKeyConnection(known, key);
			const provider = offers ? keyProviders(offers).find((offer) => offer.credentialType === type) : undefined;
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
	const handleCardAction = useCallback(
		(messageId: number, action: ChatCardAction) => {
			const done = session.cardAction(messageId, action, {
				openFile: (path) => {
					void findAgentHost()?.openFile?.(path);
				},
				openConnection: (type, name, service) => openFrom(messageId, type, name, service),
				send: handleSend,
				note: addSystemMessage,
				saveKey,
			});
			if (done) setEnds((n) => n + 1);
		},
		[session, handleSend, addSystemMessage, openFrom, saveKey]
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

	/** The pane saved a connection, then closes: one a card opened carries that card's turn on. */
	const paneSaved = useCallback(() => {
		if (pane) keyAdded(pane.from, pane.provider);
		setPane(null);
	}, [pane, keyAdded]);

	/**
	 * The bubble of a turn that asked for a model key: the key card while it is open, then its sentence. When a
	 * key was added some other way (the model menu) it offers Ask again, which sends the kept message.
	 */
	const renderBody = useCallback(
		(message: ChatMessage) => {
			if (message.body?.kind !== MODEL_KEY_BODY) return null;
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
		[offers, ready, isConnected, keyAdded, openFrom]
	);

	// The welcome panel shown in place of an empty thread: what the agent is
	// for, plus example prompts that send on click.
	const welcome = (
		<div style={styles.welcome}>
			<div style={styles.welcomeHeader}>
				<div style={styles.welcomeIcon}><AgentIcon size={64} /></div>
				<div>
					<div style={styles.welcomeTitle}>What do you want me to build for you today?</div>
					<div style={styles.welcomeLede}>I work across your whole workspace — I can create and modify pipelines, apps, and nodes, run and validate them, and investigate failures. Try one of these, or describe your own task below.</div>
				</div>
			</div>
			{/* Until a model connection can serve, the first thing asked is the key */}
			{offers !== null && !ready && (
				<div style={styles.keyCard}>
					<ModelKeyCard title={ADD_KEY_TITLE} offers={offers} disabled={!isConnected} onAdded={(provider) => keyAdded(null, provider)} onOpenConnection={(provider) => openFrom(null, provider.credentialType, provider.connectionName, provider.service, provider)} />
				</div>
			)}
			<div style={styles.exampleGrid}>
				{EXAMPLE_PROMPTS.map((example) => (
					<ExampleCard key={example.heading} heading={example.heading} prompt={example.prompt} disabled={!isConnected} onPick={handleSend} />
				))}
			</div>
		</div>
	);

	// step: the connection also redraws the picker, since nothing can be read before it
	// The composer's first row: the approval switch at the left edge, the model picker at the right
	const composerControls = useMemo(
		() => ({
			start: approvals && <ApprovalModeSwitch controls={approvals} />,
			end: <ModelPicker session={session} disabled={isTyping} offers={readOffers} refreshKey={`${ends}:${isConnected}`} onOpenConnection={openConnection} onPicked={focusComposer} />,
		}),
		[approvals, session, isTyping, ends, isConnected, openConnection, focusComposer]
	);

	return (
		<div ref={rootRef} style={styles.root}>
			{watch && <AgentWatchSlot place={watch} variant="strip" />}
			<ChatView messages={shown} isTyping={isTyping} isConnected={isConnected} onSend={handleSend} placeholder="Reply to the agent..." emptySlot={welcome} controlsRow={composerControls} turn={controls} onCardAction={handleCardAction} renderBody={renderBody} />
			<ConnectionPane request={pane?.request ?? null} onClose={closePane} onSaved={paneSaved} onDeleted={closePane} />
			{/* A run the agent started waits on its uses' answers: the dialog over the conversation answers it, and the run starts once more when allowed */}
			{asked && <ConsentDialog question={asked} onRun={() => session.answerConsent(true)} onClose={() => session.answerConsent(false)} />}
		</div>
	);
};


