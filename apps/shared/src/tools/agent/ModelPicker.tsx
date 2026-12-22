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
import { AnchoredPopup, Button, commonStyles, InputField, PopupRow, ToggleGroup, useConnections, useLatest } from 'shell';
import type { AgentSession } from '../../modules/agent/agent';
import type { ProviderId, ProviderOffer } from '../../modules/agent/model';

// =============================================================================
// TEXT
// =============================================================================

/** What the picker says when no provider has a connection that can serve it. */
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
		boxShadow: '0 4px 14px var(--rr-shadow-widget)',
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

/** The offers as last read: not yet, unreadable (no client, or a read failed), or every provider. */
type Offers = 'reading' | 'unreadable' | readonly ProviderOffer[];

export interface ModelPickerProps {
	session: AgentSession;
	/** A turn is running: its model is held, so the next one must be picked after it. */
	disabled: boolean;
	/** Reads the offers; null when they cannot be read. It never rejects. */
	offers: () => Promise<readonly ProviderOffer[] | null>;
	/** Offers are read on mount, on each open, when this changes, and when the person's connections change. */
	refreshKey: unknown;
	/** Opens the connection screen for a connection of the type and the name: the one the name finds, or a new one; on the choices of `service` (the provider's chat node). */
	onOpenConnection: (type: string, name: string, service: string) => void;
	/** A model was picked and the menu closed: the conversation gives the message box the focus. */
	onPicked: () => void;
}

/**
 * The conversation's model: a ghost button showing the model a turn would ask (the conversation's own
 * id until the offers are read), with a warning mark when its provider's connection cannot serve it or no
 * provider's can. A tab per provider; each says which connection its pipeline uses (`<name> · <whose>`), or
 * that there is none, with Add… (or Open… for one that cannot serve) opening the connection screen. A
 * provider whose connection can serve it lists the models its node offers; the toggle only changes the
 * list, choosing a row (or entering a typed name) picks, closes the menu and says so (`onPicked`). The model selected stays when its provider's
 * connection cannot serve it (the warning mark says so; a turn there shows its connection card). A
 * conversation whose own model is not offered now says so, and which model it uses instead.
 */
export const ModelPicker: React.FC<ModelPickerProps> = ({ session, disabled, offers, refreshKey, onOpenConnection, onPicked }) => {
	const subscribe = useCallback((listener: () => void) => session.subscribe(listener), [session]);
	const own = useSyncExternalStore(subscribe, () => session.model);
	const [offered, setOffered] = useState<Offers>('reading');
	const [open, setOpen] = useState(false);
	const all = typeof offered === 'string' ? null : offered;
	const reachable = all && all.filter((offer) => offer.connection?.ready);
	// The selected provider is kept when only its connection is out of reach: the button then warns
	const model = (all && reachable && session.modelAmong(all, reachable)) || own;
	const [viewed, setViewed] = useState<ProviderId>(model?.provider ?? '');
	const anchorRef = useRef<HTMLDivElement>(null);
	// the person's connections: a change (the connection screen saved, or the window got focus) reads the offers again
	const { connections } = useConnections();

	// step: only the newest read lands, so a slow old one cannot bring back a warning the user fixed
	const readOffers = useLatest(offers);
	const newestRead = useRef(0);
	const read = useCallback(() => {
		const id = ++newestRead.current;
		void readOffers.current().then((next) => {
			if (newestRead.current === id) setOffered(next ?? 'unreadable');
		});
	}, [readOffers]);
	useEffect(read, [read, refreshKey, connections]);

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

	const current = model && all?.find((offer) => offer.id === model.provider);
	// a saved conversation on a model its node marks deprecated shows that model, marked so
	const retiredTitle = model && current?.models.kind === 'listed' ? current.models.retired.find((offer) => offer.model === model.model)?.title : undefined;
	const listedTitle = model && current?.models.kind === 'listed' ? (current.models.offers.find((offer) => offer.model === model.model)?.title ?? (retiredTitle && `${retiredTitle} (deprecated)`)) : undefined;
	const title = listedTitle ?? model?.model ?? MODEL_LABEL;
	const connectionMissing = current !== undefined && !current.connection?.ready;
	const noProvider = reachable?.length === 0;
	// step: a conversation whose own model is no longer offered (retired, or gone) still opens, and says what it uses instead; one whose provider's connection cannot serve keeps it, and the warning says why
	const notOffered = own && model && (own.provider !== model.provider || own.model !== model.model) ? own.model : undefined;
	const listed = all?.find((offer) => offer.id === viewed) ?? all?.[0];
	const pick = (provider: ProviderId, name: string): void => {
		session.setModel({ provider, model: name });
		setOpen(false);
		onPicked();
	};
	const openConnection = (offer: ProviderOffer): void => {
		setOpen(false);
		onOpenConnection(offer.credentialType, offer.connectionName, offer.service);
	};

	return (
		<div ref={anchorRef} style={styles.anchor}>
			<Button variant="ghost" small disabled={disabled} ariaExpanded={open} title={noProvider ? NO_PROVIDER : connectionMissing ? current.connectionText : notOffered ? notOfferedText(notOffered, title) : 'The model this chat uses'} onClick={toggle}>
				{(connectionMissing || noProvider) && <TriangleAlert size={12} style={styles.warning} />}
				<span style={styles.label}>{title}</span>
				<ChevronDown size={12} />
			</Button>
			<AnchoredPopup anchorRef={anchorRef} open={open && !disabled} onClose={() => setOpen(false)} placement="above" style={styles.popup}>
				{!all && <div style={styles.status}>{offered === 'unreadable' ? 'The model list could not be read.' : 'Reading the models…'}</div>}
				{noProvider && <div style={styles.status}>{NO_PROVIDER}</div>}
				{notOffered && <div style={styles.status}>{notOfferedText(notOffered, title)}</div>}
				{all && listed && (
					<>
						<ToggleGroup wrap options={all.map((offer) => ({ id: offer.id, label: offer.title }))} value={listed.id} onChange={setViewed} />
						{listed.connection?.ready ? (
							<>
								<div style={styles.status}>{listed.connectionText}</div>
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
							</>
						) : (
							<div style={styles.status}>
								<TriangleAlert size={12} style={styles.warning} />
								<span style={styles.title}>{listed.connectionText}</span>
								<Button variant="ghost" small onClick={() => openConnection(listed)}>
									{listed.connection ? 'Open…' : 'Add…'}
								</Button>
							</div>
						)}
					</>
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
