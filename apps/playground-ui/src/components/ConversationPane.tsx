// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * ConversationPane — one connection on the right: the agent's header, then
 * either its conversation (the shell's MessageList with the Playground's
 * bubble bodies, and the bottom bar for what its source takes) or, for an
 * agent that takes no requests here, the page of what you can do with it.
 * The browser app and the dev tool frame both mount it.
 */

import React, { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { Banner, Button, EmptyState, MessageList, useShellConnection } from 'shell';
import { AgentHeader } from './AgentHeader';
import { AgentTile } from './AgentTile';
import { BottomBar } from './BottomBar';
import { playgroundBodies } from './Bodies';
import { OnItsOwnPage } from './OnItsOwnPage';
import { loadAgent } from '../core/agentInfo';
import type { AgentSessionMeta } from '../core/history';
import type { AgentInfo, AgentSource } from '../core/model';
import { failureOf } from '../core/send';
import { ParameterForm, parameterRefusal, parameterTexts, parameterValues } from 'shared/components/parameter-form';

import { useConversation } from '../core/useConversation';
import { isWayIn } from '../core/sources';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	pane: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		minHeight: 0,
		backgroundColor: 'var(--rr-bg-default)',
	} as CSSProperties,
	// The agent's settings, between the messages and the composer
	settings: {
		display: 'flex',
		flexDirection: 'column',
		gap: 10,
		padding: '12px 16px',
		borderTop: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-surface-alt)',
		maxHeight: '38%',
		overflowY: 'auto',
	} as CSSProperties,
	settingsLabel: {
		fontSize: 11,
		fontWeight: 700,
		letterSpacing: 0.4,
		textTransform: 'uppercase',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	settingsProblem: {
		fontSize: 12,
		color: 'var(--rr-text-error, #d04437)',
	} as CSSProperties,
	// The simple view's settings problem, above the composer
	notice: {
		padding: '8px 16px 0',
	} as CSSProperties,
	noticeRow: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		gap: 12,
		flexWrap: 'wrap',
	} as CSSProperties,
	center: {
		flex: 1,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		padding: 24,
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

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link ConversationPane}. */
export interface IConversationPaneProps {
	/** The connection's id: the address the agent was opened with (its source's, once the host re-keys it). */
	connectionId: string;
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
	/** Opens another of the agent's sources as its own connection (its page's other ways in, the header's switcher). */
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
 * Renders one connection.
 *
 * @param props - {@link IConversationPaneProps}.
 * @returns The pane.
 */
export const ConversationPane: React.FC<IConversationPaneProps> = ({ connectionId, sessionId, simple, onToggleView, onSaved, onNewConversation, onChooseAnother, onUseSource, onAgentRead }) => {
	const { client, isConnected } = useShellConnection();
	const [agent, setAgent] = useState<AgentInfo | null>(null);
	const [agentError, setAgentError] = useState<string | null>(null);
	const [aboutOpen, setAboutOpen] = useState(false);
	// Whether this pane has read its agent: only its first read is the open.
	const readBefore = useRef(false);

	// step: read the agent once per connection, when connected
	useEffect(() => {
		if (!client || !isConnected) return undefined;
		let cancelled = false;
		setAgent(null);
		setAgentError(null);
		loadAgent(client, connectionId)
			.then((info) => {
				if (cancelled) return;
				setAgent(info);
				// step: the first read that succeeds is the open (a failed one showed no bar, so
				// nothing was sent); every later one re-reads after the connection came back
				const first = !readBefore.current;
				readBefore.current = true;
				onAgentRead?.(info, first);
			})
			.catch((err: unknown) => {
				if (!cancelled) setAgentError(failureOf(err).message);
			});
		return () => {
			cancelled = true;
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- read once per connection; the callback is the host's
	}, [client, isConnected, connectionId]);

	// The agent's own settings for the next send: the form holds text, the
	// shared rules say what it amounts to (apps/shared parameter-form). An
	// empty row means "the publisher's own value", so nothing is sent for it
	const exposed = agent?.parameters ?? [];
	const [paramText, setParamText] = useState<Record<string, string>>({});
	useEffect(() => {
		setParamText(parameterTexts(exposed, undefined));
		// eslint-disable-next-line react-hooks/exhaustive-deps -- re-seeded per agent, not per keystroke
	}, [agent?.pipe]);
	const staged = useMemo(() => parameterValues(exposed, paramText), [exposed, paramText]);
	// A send with a settings problem would go without the value the settings
	// refused, so it is refused instead; the simple view hides the settings,
	// so its sentence says where they are
	const refusal = parameterRefusal(staged.problem, simple ? 'Switch to Advanced to set it.' : undefined);
	const conversation = useConversation({ client, agent, connectionId, sessionId, params: Object.keys(staged.values).length ? staged.values : undefined, refusal, onSaved });
	const renderBody = useMemo(() => playgroundBodies(simple, agent?.listing.name ?? 'The agent'), [simple, agent]);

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
	// The one judgement of what may be sent to (a request source, and a
	// dispatched one: its start carries the work) — `isWayIn`, the same rule
	// the agent's ways-in list uses
	const takesRequests = source !== null && isWayIn(source);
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
		<div style={styles.pane}>
			{header}
			{conversation.loadError ? (
				<div style={styles.center}>
					<EmptyState title="This conversation couldn't be opened" description={conversation.loadError} />
				</div>
			) : (
				<MessageList messages={conversation.messages} isTyping={false} emptySlot={conversation.loading ? <EmptyState title="Opening the conversation…" /> : empty} renderBody={renderBody} />
			)}
			{/* The agent's settings, above the composer: shown only when the
			    pipeline exposes any, and only in the full view — the simple one
			    is a chat box and nothing else. */}
			{!simple && exposed.length > 0 && !conversation.loading && !conversation.loadError && (
				<div style={styles.settings}>
					<div style={styles.settingsLabel}>Settings for the next message</div>
					<ParameterForm parameters={exposed} texts={paramText} idPrefix={`rr-playground-param-${agent.pipe}`} onChange={(name, text) => setParamText((prev) => ({ ...prev, [name]: text }))} />
					{staged.problem && <div style={styles.settingsProblem}>{staged.problem}</div>}
				</div>
			)}
			{/* The simple view shows no settings, so a problem with them (which
			    stops every send) is told above the composer, with the way to them. */}
			{simple && staged.problem && !conversation.loading && !conversation.loadError && (
				<div style={styles.notice}>
					<Banner variant="warning">
						<span style={styles.noticeRow}>
							<span>{staged.problem} Nothing is sent until it is set.</span>
							<Button variant="secondary" small onClick={onToggleView}>
								Switch to Advanced
							</Button>
						</span>
					</Banner>
				</div>
			)}
			{/* The bar shows once the conversation is open: nothing typed or dropped while it loads, or after it failed to load, has a conversation to land in. */}
			{!conversation.loading && !conversation.loadError && <BottomBar source={source!} agentName={agent.listing.name} connected={isConnected} onText={conversation.sendText} onFiles={conversation.sendFiles} />}
		</div>
	);
};
