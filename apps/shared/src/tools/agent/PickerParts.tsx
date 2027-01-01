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
// PICKER PARTS — what the model button and the model panel share
// =============================================================================
//
// The model button on the composer's bar (useModelPicker) is a ghost button
// that opens a tray inside the composer's box holding the model panel
// (ModelTray, ModelPanel), which the start screen's prompt box draws too. The
// button reads the offers (on mount, on each open, when the conversation asks,
// and when the person's connections change, the newest read winning) and the
// tray closes when a turn starts; both follow
// the person's media settings; the panel draws a model's title and a typed
// model name with these parts.
// =============================================================================

import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { CSSProperties } from 'react';
import { Button, commonStyles, InputField, useConnections, useLatest } from 'shell';
import type { MediaSettingsStore } from '../../modules/agent/host';
import type { MediaChoice, MediaKind, MediaSettings, ProviderModels } from '../../modules/agent/model';

// =============================================================================
// STYLES
// =============================================================================

/** The button's and the panel's styles: the button's label, mark and chevron, the tray's lines, the model name box. */
export const pickerStyles: Record<string, CSSProperties> = {
	label: { ...commonStyles.textEllipsis, maxWidth: 160 },
	warning: { flexShrink: 0, color: 'var(--rr-color-warning)' },
	// turned while the tray is open, as the start screen's chip turns its own
	chevron: { display: 'inline-flex' },
	// a line above the panel in the tray (no provider can serve, the chat's own model is not offered)
	trayLine: { marginBottom: 8, fontSize: 12, color: 'var(--rr-text-secondary)' },
	typed: { display: 'flex', gap: 6 },
	input: { flex: 1, minWidth: 0 },
};

// =============================================================================
// READING THE OFFERS
// =============================================================================

/** The offers as last read: not yet, unreadable (no client, or a read failed), or every one. */
export type OfferRead<T> = 'reading' | 'unreadable' | readonly T[];

/**
 * A picker's offers: read on mount, when `refreshKey` changes, when the person's connections change (the
 * connection screen saved, or the window got focus), and on each call of `read` (a picker reads on each open).
 * Only the newest read lands, so a slow old one cannot bring back a warning the user fixed.
 *
 * @param offers - Reads the offers; null when they cannot be read. It never rejects.
 * @param refreshKey - A change reads them again.
 * @returns The offers as last read, and a function that reads them again.
 */
export function useOfferRead<T>(offers: () => Promise<readonly T[] | null>, refreshKey: unknown): { offered: OfferRead<T>; read: () => void } {
	const [offered, setOffered] = useState<OfferRead<T>>('reading');
	const { connections } = useConnections();
	const readOffers = useLatest(offers);
	const newestRead = useRef(0);
	const read = useCallback(() => {
		const id = ++newestRead.current;
		void readOffers.current().then((next) => {
			if (newestRead.current === id) setOffered(next ?? 'unreadable');
		});
	}, [readOffers]);
	useEffect(read, [read, refreshKey, connections]);
	return { offered, read };
}

/**
 * A picker's open state. A turn that starts while the popup is open closes it, so it does not come back
 * when the turn ends.
 *
 * @param disabled - A turn is running.
 * @returns Whether the popup is open, and its setter.
 */
export function usePickerOpen(disabled: boolean): [boolean, (open: boolean) => void] {
	const [open, setOpen] = useState(false);
	useEffect(() => {
		if (disabled) setOpen(false);
	}, [disabled]);
	return [open, setOpen];
}

// =============================================================================
// THE PERSON'S MEDIA SETTINGS
// =============================================================================

/** No kind set: every kind takes mediaAmong's start. One object, so a view reading it never sees a change. */
const NONE_SET: MediaSettings = {};

/** The settings of a host that keeps none: none set, and a write goes nowhere. */
const NO_MEDIA_SETTINGS: MediaSettingsStore = { read: () => NONE_SET, subscribe: () => () => undefined, write: () => undefined };

/**
 * The person's media settings as the host keeps them (AgentHost.media), followed live: a write here, in another
 * chat or on the start screen draws every view that reads them again.
 *
 * @param from - The host's store; undefined for a host that keeps none.
 * @returns The settings as they stand, and the write of one kind's setting.
 */
export function useMediaSettings(from: MediaSettingsStore | undefined): { settings: MediaSettings; write: (kind: MediaKind, setting: MediaChoice | undefined) => void } {
	const store = from ?? NO_MEDIA_SETTINGS;
	const subscribe = useCallback((listener: () => void) => store.subscribe(listener), [store]);
	// the same read serves a render with no browser (a server render): the settings are the store's either way
	const read = useCallback(() => store.read(), [store]);
	const settings = useSyncExternalStore(subscribe, read, read);
	const write = useCallback((kind: MediaKind, setting: MediaChoice | undefined) => store.write(kind, setting), [store]);
	return { settings, write };
}

// =============================================================================
// WHAT A MODEL IS CALLED
// =============================================================================

/**
 * A model's title as its node lists it: an offered model's own, or a retired one's marked deprecated (a
 * conversation saved on it keeps it).
 *
 * @param models - The node's models.
 * @param model - The model's id.
 * @returns Its title; undefined for a node that takes any name, or a model it does not list.
 */
export function modelTitle(models: ProviderModels, model: string): string | undefined {
	if (models.kind !== 'listed') return undefined;
	const offered = models.offers.find((offer) => offer.model === model);
	if (offered) return offered.title;
	const retired = models.retired.find((offer) => offer.model === model);
	return retired ? `${retired.title} (deprecated)` : undefined;
}

// =============================================================================
// FIELDS
// =============================================================================

/**
 * A node that takes any model name (OpenAI-compatible): the user types the name their server uses.
 *
 * @param props.initial - The name the box starts with.
 * @param props.onPick - Picks the typed name.
 */
export const TypedModel: React.FC<{ initial: string; onPick: (name: string) => void }> = ({ initial, onPick }) => {
	const [name, setName] = useState(initial);
	const typed = name.trim();
	const use = (): void => {
		if (typed) onPick(typed);
	};
	return (
		<form
			style={pickerStyles.typed}
			onSubmit={(event) => {
				event.preventDefault();
				use();
			}}
		>
			<InputField style={pickerStyles.input} placeholder="Model name" aria-label="Model name" value={name} onChange={(event) => setName(event.target.value)} />
			<Button variant="ghost" small disabled={!typed} onClick={use}>
				Use
			</Button>
		</form>
	);
};
