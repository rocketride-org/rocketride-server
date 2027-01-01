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
// MODEL KEY CARD — the one place a person with no model connection adds a key
// =============================================================================
//
// The assistant shows it on its first screen while no model connection can
// serve, and in the bubble of a turn that asked for a key. It draws the row
// the model panel draws (ProviderKeyRow): the provider menu, the key field
// and Connect, so a key is added the same way wherever it is asked for. The
// providers are the engine's (keyProviders), one per connection type, in the
// menu's order under its headings. For a provider whose
// connection is nothing but its key (the shell's keyFieldOf), the card asks
// for the key alone and adds the person's own connection under the type's
// standard name in one press (addKeyConnection); any other provider, or one
// the person already has a connection of, opens the connection screen. Enter
// in the paste field adds the key as Connect does; a card in a turn's bubble
// puts the focus in its paste field. The key lives in this card's state until
// it is added, and is never shown back.
// =============================================================================

import React, { useId, useState } from 'react';
import type { CSSProperties } from 'react';
import { addKeyConnection, Banner, Button, Card, keyFieldOf, useConnections } from 'shell';
import type { ProviderOffer } from '../../modules/agent/model';
import { messageOf, redactText } from '../../modules/agent/toolkits/common';
import { keyProviders, startingProvider } from './modelKey';
import { KeyField, ProviderKeyRow, providersInMenuOrder, RowMenu } from './ProviderKeyRow';

// =============================================================================
// TEXT
// =============================================================================

/** The card's title on the assistant's first screen. */
export const ADD_KEY_TITLE = 'Add your model key to start';

/** What the card says of the key. */
const KEY_LEDE = 'RocketRide uses your own key with the provider you choose. It is kept encrypted and never shown again.';

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, CSSProperties> = {
	body: { display: 'flex', flexDirection: 'column', gap: 10, textAlign: 'left' },
	title: { fontSize: 14, fontWeight: 600, color: 'var(--rr-text-primary)' },
	lede: { fontSize: 12, lineHeight: 1.45, color: 'var(--rr-text-secondary)' },
	muted: { fontSize: 12, color: 'var(--rr-text-secondary)' },
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link ModelKeyCard}. */
export interface IModelKeyCardProps {
	/** The card's title. */
	title: string;
	/** Every provider, as the model menu reads them; null while they are read or when they cannot be. */
	offers: readonly ProviderOffer[] | null;
	/** The chat node of the provider the card starts on, when a conversation asked one. */
	service?: string;
	/** Nothing can be added: no server to ask. */
	disabled?: boolean;
	/** A key was added as the provider's connection. */
	onAdded(provider: ProviderOffer): void;
	/** The provider needs the connection screen: more than a key, or a connection of its name the person has already. */
	onOpenConnection(provider: ProviderOffer): void;
	/**
	 * The paste field takes the focus as the card shows: a card that answers a turn, where pasting the
	 * key is the next thing to do. The first screen's card leaves the focus where it is.
	 */
	focusKey?: boolean;
}

/**
 * The model key card: its title, what becomes of the key, and the row that connects a provider.
 *
 * @param props - {@link IModelKeyCardProps}.
 * @returns The card.
 */
export const ModelKeyCard: React.FC<IModelKeyCardProps> = ({ title, offers, service, disabled = false, onAdded, onOpenConnection, focusKey = false }) => {
	const { types } = useConnections();
	const keyId = useId();
	const [picked, setPicked] = useState<string | null>(null);
	const [key, setKey] = useState('');
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const providers = offers ? keyProviders(offers, service) : [];
	const current = providers.find((offer) => offer.id === picked) ?? startingProvider(providers, service);
	const type = current && types.find((candidate) => candidate.type === current.credentialType);
	// step: the key alone only for a type that is nothing but its key, and only while the person has no connection of its name
	const keyOnly = current !== undefined && current.connection === null && type !== undefined && keyFieldOf(type, current.credentialModes) !== null;
	const label = current?.typeLabel ?? '';

	const pick = (id: string): void => {
		setPicked(id);
		setError(null);
	};

	const add = async (): Promise<void> => {
		if (!current || !type || busy || !key.trim()) return;
		setBusy(true);
		setError(null);
		try {
			await addKeyConnection(type, key, current.credentialModes);
			setKey('');
			onAdded(current);
		} catch (caught) {
			// the shell never puts the key in its refusal; a server's words pass through redactText all the same
			setError(redactText(messageOf(caught)));
		} finally {
			setBusy(false);
		}
	};

	return (
		<Card>
			<div style={styles.body}>
				<div style={styles.title}>{title}</div>
				<div style={styles.lede}>{KEY_LEDE}</div>
				{!offers && <div style={styles.muted}>Reading the providers…</div>}
				{current && (
					<ProviderKeyRow menu={<RowMenu label="Your key's provider" entries={providersInMenuOrder(providers).map(({ provider, group }) => ({ id: provider.id, label: provider.typeLabel, ...(group ? { group } : {}) }))} value={current.id} disabled={busy || disabled} onChoose={pick} />}>
						{keyOnly ? (
							<KeyField id={keyId} provider={label} value={key} busy={busy} disabled={disabled} autoFocus={focusKey} onChange={setKey} onConnect={() => void add()} />
						) : (
							<Button variant="secondary" disabled={disabled} onClick={() => onOpenConnection(current)}>
								{current.connection ? `Open your ${label} connection…` : `Add your ${label} connection…`}
							</Button>
						)}
					</ProviderKeyRow>
				)}
				{error && <Banner variant="error">{error}</Banner>}
			</div>
		</Card>
	);
};
