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
// MODEL PICKER — the conversation's model, beside the composer
// =============================================================================

import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { Check, ChevronDown, TriangleAlert } from 'lucide-react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { AnchoredPopup, Button, commonStyles, InputField, PopupRow, ToggleGroup, useLatest } from 'shell';
import type { AgentSession } from '../../modules/agent/agent';
import type { ProviderId, ProviderOffer } from '../../modules/agent/model';
import { CHOOSE_CONNECTIONS } from '../pipelines/authRequired';

// =============================================================================
// TEXT
// =============================================================================

/** The foot link, to the Connections page that lists every service. */
export const ADD_PROVIDER = 'Add a provider';

/** What the picker says when the user has no connection to any provider. */
export const NO_PROVIDER = 'Add a connection to use the agent';

/** The button's label before the models are read, for a chat that has no model of its own yet. */
const MODEL_LABEL = 'Model';

/** What the picker says of a chat whose own model is not offered now, and the model it uses instead. */
export function notOfferedText(own: string, uses: string): string {
	return `${own} is not offered now, so this chat uses ${uses}.`;
}

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	anchor: { flexShrink: 0 },
	label: { ...commonStyles.textEllipsis, maxWidth: 160 },
	warning: { flexShrink: 0, color: 'var(--rr-color-warning)' },
	popup: {
		display: 'flex',
		flexDirection: 'column',
		gap: 8,
		width: 320,
		padding: 8,
		background: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		borderRadius: 6,
		boxShadow: '0 4px 14px rgba(0,0,0,0.18)',
	},
	check: { display: 'flex', flexShrink: 0, width: 14 },
	title: { ...commonStyles.textEllipsis, flex: 1, minWidth: 0 },
	status: { display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--rr-text-secondary)' },
	typed: { display: 'flex', gap: 6 },
	input: { flex: 1, minWidth: 0 },
};

// =============================================================================
// COMPONENT
// =============================================================================

/** The offers as last read: not yet, unreadable (no client, or a read failed), or the providers the user can reach. */
type Offers = 'reading' | 'unreadable' | readonly ProviderOffer[];

export interface ModelPickerProps {
	session: AgentSession;
	/** A turn is running: its model is held, so the next one must be picked after it. */
	disabled: boolean;
	/** Reads the offers; null when they cannot be read. It never rejects. */
	offers: () => Promise<readonly ProviderOffer[] | null>;
	/** Offers are read on mount, on each open, and when this changes, so a chosen connection clears the warning. */
	refreshKey: unknown;
	/** Opens Settings at a section: an agent's Agent Connections page, or the Connections page. */
	onOpenSettings: (section: string) => void;
}

/**
 * The conversation's model: a ghost button showing the model a turn would ask (the conversation's own
 * id until the offers are read), with a warning mark when its provider has no connection chosen or no
 * provider is reachable. A tab per provider the user can reach, listing the models its node offers;
 * the toggle only changes the list, choosing a row (or entering a typed name) picks. A conversation
 * whose own model is not offered now says so, and which model it uses instead. "Add a provider" opens
 * the Connections page.
 */
export const ModelPicker: React.FC<ModelPickerProps> = ({ session, disabled, offers, refreshKey, onOpenSettings }) => {
	const subscribe = useCallback((listener: () => void) => session.subscribe(listener), [session]);
	const own = useSyncExternalStore(subscribe, () => session.model);
	const [offered, setOffered] = useState<Offers>('reading');
	const [open, setOpen] = useState(false);
	const reachable = typeof offered === 'string' ? null : offered;
	// step: the turn's own rule, starting among the providers whose agent has a connection chosen, so the label is the model the turn asks
	const model = (reachable && session.modelAmong(reachable, (id) => reachable.some((offer) => offer.id === id && offer.connection === 'chosen'))) || own;
	const [viewed, setViewed] = useState<ProviderId>(model?.provider ?? '');
	const anchorRef = useRef<HTMLDivElement>(null);

	// step: only the newest read lands, so a slow old one cannot bring back a warning the user fixed
	const readOffers = useLatest(offers);
	const newestRead = useRef(0);
	const read = useCallback(() => {
		const id = ++newestRead.current;
		void readOffers.current().then((next) => {
			if (newestRead.current === id) setOffered(next ?? 'unreadable');
		});
	}, [readOffers]);
	useEffect(read, [read, refreshKey]);

	// step: a turn that starts while the popup is open closes it, so it does not come back when the turn ends
	useEffect(() => {
		if (disabled) setOpen(false);
	}, [disabled]);

	const toggle = (): void => {
		if (!open) {
			setViewed(model?.provider ?? '');
			read();
		}
		setOpen(!open);
	};

	const current = model && reachable?.find((offer) => offer.id === model.provider);
	const listedTitle = model && current?.models.kind === 'listed' ? current.models.offers.find((offer) => offer.model === model.model)?.title : undefined;
	const title = listedTitle ?? model?.model ?? MODEL_LABEL;
	const connectionMissing = current?.connection === 'missing';
	const noProvider = reachable?.length === 0;
	// step: a conversation whose own model is no longer offered (retired, gone, or its provider out of reach) still opens, and says what it uses instead
	const notOffered = own && model && (own.provider !== model.provider || own.model !== model.model) ? own.model : undefined;
	const listed = reachable?.find((offer) => offer.id === viewed) ?? reachable?.[0];
	const pick = (provider: ProviderId, name: string): void => {
		session.setModel({ provider, model: name });
		setOpen(false);
	};
	const goTo = (section: string): void => {
		setOpen(false);
		onOpenSettings(section);
	};

	return (
		<div ref={anchorRef} style={styles.anchor}>
			<Button variant="ghost" small disabled={disabled} ariaExpanded={open} title={noProvider ? NO_PROVIDER : connectionMissing ? `No ${current.title} connection chosen` : notOffered ? notOfferedText(notOffered, title) : 'The model this chat uses'} onClick={toggle}>
				{(connectionMissing || noProvider) && <TriangleAlert size={12} style={styles.warning} />}
				<span style={styles.label}>{title}</span>
				<ChevronDown size={12} />
			</Button>
			<AnchoredPopup anchorRef={anchorRef} open={open && !disabled} onClose={() => setOpen(false)} placement="above" style={styles.popup}>
				{!reachable && <div style={styles.status}>{offered === 'unreadable' ? 'The model list could not be read.' : 'Reading the models…'}</div>}
				{noProvider && <div style={styles.status}>{NO_PROVIDER}</div>}
				{notOffered && <div style={styles.status}>{notOfferedText(notOffered, title)}</div>}
				{reachable && listed && (
					<>
						<ToggleGroup wrap options={reachable.map((offer) => ({ id: offer.id, label: offer.title }))} value={listed.id} onChange={setViewed} />
						{listed.models.kind === 'listed' ? (
							<div>
								{listed.models.offers.map((offer) => (
									<PopupRow key={offer.model} onClick={() => pick(listed.id, offer.model)}>
										<span style={styles.check}>{listed.id === model?.provider && offer.model === model.model && <Check size={14} />}</span>
										<span style={styles.title}>{offer.title}</span>
									</PopupRow>
								))}
							</div>
						) : (
							<TypedModel key={listed.id} initial={listed.id === model?.provider ? model.model : ''} onPick={(name) => pick(listed.id, name)} />
						)}
						{listed.connection === 'chosen' && <div style={styles.status}>Uses your {listed.title} connection</div>}
						{listed.connection === 'missing' && (
							<div style={styles.status}>
								<TriangleAlert size={12} style={styles.warning} />
								No {listed.title} connection chosen
								<Button variant="ghost" small onClick={() => goTo(listed.section)}>
									{CHOOSE_CONNECTIONS}
								</Button>
							</div>
						)}
					</>
				)}
				{reachable && (
					<div>
						<Button variant="ghost" small onClick={() => goTo(CONNECTIONS_LANDING_SECTION)}>
							{ADD_PROVIDER}
						</Button>
					</div>
				)}
			</AnchoredPopup>
		</div>
	);
};

/** A provider that takes any model name (OpenAI-compatible): the user types the name their server uses. */
const TypedModel: React.FC<{ initial: string; onPick: (name: string) => void }> = ({ initial, onPick }) => {
	const [name, setName] = useState(initial);
	const typed = name.trim();
	const use = (): void => {
		if (typed) onPick(typed);
	};
	return (
		<form
			style={styles.typed}
			onSubmit={(event) => {
				event.preventDefault();
				use();
			}}
		>
			<InputField style={styles.input} placeholder="Model name" aria-label="Model name" value={name} onChange={(event) => setName(event.target.value)} />
			<Button variant="ghost" small disabled={!typed} onClick={use}>
				Use
			</Button>
		</form>
	);
};
