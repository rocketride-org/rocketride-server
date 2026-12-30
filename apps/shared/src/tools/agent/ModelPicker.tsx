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
// MODEL PICKER — the conversation's models: a button on the composer's bar, and its tray in the composer's box
// =============================================================================

import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { ChevronDown, TriangleAlert } from 'lucide-react';
import { Button } from 'shell';
import type { AgentSession } from '../../modules/agent/agent';
import { builderMedia, builderProviders } from '../../modules/agent/connectModel';
import { findAgentHost, type MediaSettingsStore } from '../../modules/agent/host';
import type { MediaKind, MediaOffer, ProviderOffer } from '../../modules/agent/model';
import { cannotRun, DISABLED_ENTRY, focusFirstIn, mayMoveFocus, MODEL_KINDS, NO_PROVIDER, type ModelKind } from './ModelPanel';
import { ModelTray } from './ModelTray';
import { modelTitle, pickerStyles as styles, useMediaSettings, useOfferRead, usePickerOpen } from './PickerParts';

// =============================================================================
// TEXT
// =============================================================================

/** The button's label before the models are read, for a chat that has no model of its own yet. */
const MODEL_LABEL = 'Model';

/** The tray's accessible name. */
const TRAY_LABEL = 'Models';

/** The button's hover text while every chosen model can run. */
const MODELS_TITLE = 'The models this chat uses';

/** The start screen of a host that has none: never shown. */
const NO_START_SCREEN = { shown: () => false, subscribe: () => () => undefined };

/** What the picker says of a chat whose own model is not offered now, and the model it uses instead. */
export function notOfferedText(own: string, uses: string): string {
	return `${own} is not offered now, so this chat uses ${uses}.`;
}


// =============================================================================
// COMPONENT
// =============================================================================

/** What the model button reads and sets on the conversation. */
export type ModelPickerSession = Pick<AgentSession, 'model' | 'modelAmong' | 'setModel' | 'subscribe'>;

export interface ModelPickerProps {
	session: ModelPickerSession;
	/** The person's media settings (AgentHost.media), the same in every chat; undefined for a host that keeps none. */
	mediaStore: MediaSettingsStore | undefined;
	/** A turn is running: it holds its own models, so the next ones must be picked after it. */
	disabled: boolean;
	/** Reads the chat providers; null when they cannot be read. It never rejects. */
	offers: () => Promise<readonly ProviderOffer[] | null>;
	/** Reads the media nodes; null when they cannot be read. It never rejects. */
	mediaOffers: () => Promise<readonly MediaOffer[] | null>;
	/** Both are read on mount, on each open, when this changes, and when the person's connections change. */
	refreshKey: unknown;
	/** Opens the connection screen for a connection of the type and the name: the one the name finds, or a new one; on the choices of `service` (the provider's chat node, or the media node). */
	onOpenConnection: (type: string, name: string, service: string) => void;
	/** A model was picked (or connected) and the tray closed: the conversation gives the message box the focus. */
	onPicked: () => void;
	/**
	 * The agent asks for a model of a media kind (an open `media` request): each new object opens the tray on that
	 * kind's pill, the question as its line, whatever the person was doing in the composer (opening takes no focus).
	 */
	ask?: ModelPickerAsk;
	/**
	 * The ask the open tray serves is answered: `chosen` when a model was picked (or a key connected) for the asked
	 * kind, false when Disabled was chosen for it. Closing the tray (its button, Escape), leaving for the connection
	 * screen or Settings, or a pick of another kind answers nothing: the request stays open, and its card's Choose
	 * a model opens the tray again.
	 */
	onAskEnded?: (chosen: boolean) => void;
}

/** What the agent asks for: a model of a media kind, and why (the request's question). */
export interface ModelPickerAsk {
	readonly kind: MediaKind;
	readonly question: string;
}

/** The model button and its tray: the button goes along the composer's bar, the tray into its box (controlsRow.tray). */
export interface ModelPickerParts {
	readonly button: ReactNode;
	/** The tray while it is open; null while it is closed. */
	readonly tray: ReactNode;
}

/**
 * The conversation's models: a ghost button showing the chat model a turn would ask (the conversation's own
 * id until the offers are read), with a warning mark when a kind's current choice cannot run (the chat model's
 * provider's connection cannot serve it, no provider's can, or the node a media setting uses cannot; a kind
 * that is off is no blocker), and the tray it opens inside the composer's box, which draws the model panel
 * (ModelTray, the one the start screen's prompt box draws). A pick there, of any kind, or a key that connects a
 * provider, sets it, closes the tray and says so (`onPicked`). The chat model selected stays when its provider's
 * connection cannot serve it (the warning mark says so; a turn there shows its connection card). A conversation
 * whose own model is not offered now says so, and which model it uses instead. The tray stays while a key is
 * saved, closes when a turn starts, and takes the focus when the button opens it (back to the button when it
 * closes). When the agent asks for a media model (`ask`) the tray opens on that kind's pill with the ask as its
 * line; a model chosen for the kind, or Disabled, answers the ask (`onAskEnded`).
 *
 * @returns The button, for the composer's bar, and the tray, for its box.
 */
export function useModelPicker({ session, mediaStore, disabled, offers, mediaOffers, refreshKey, onOpenConnection, onPicked, ask, onAskEnded }: ModelPickerProps): ModelPickerParts {
	const subscribe = useCallback((listener: () => void) => session.subscribe(listener), [session]);
	const own = useSyncExternalStore(subscribe, () => session.model);
	// step: the person's media settings, followed live: a change made in any chat or on the start screen redraws the button's warning
	const { settings: mediaSettings } = useMediaSettings(mediaStore);
	const { offered, read } = useOfferRead(offers, refreshKey);
	const { offered: mediaRead, read: readMedia } = useOfferRead(mediaOffers, refreshKey);
	// step: a host whose start screen is on (Builder mode) offers its own providers, under its own names; any other host every one
	const startScreen = findAgentHost()?.startScreen ?? NO_START_SCREEN;
	const builder = useSyncExternalStore(startScreen.subscribe, startScreen.shown);
	const mediaOffered = builder && typeof mediaRead !== 'string' ? builderMedia(mediaRead) : mediaRead;
	const [open, setOpen] = usePickerOpen(disabled);
	// a key being saved keeps the tray, so its answer is shown
	const [busy, setBusy] = useState(false);
	const all = typeof offered === 'string' ? null : offered;
	const reachable = all && all.filter((offer) => offer.connection?.ready);
	// The selected provider is kept when only its connection is out of reach: the button then warns
	const model = (all && reachable && session.modelAmong(all, reachable)) || own;
	const trayId = useId();
	const buttonRef = useRef<HTMLButtonElement>(null);
	const trayRef = useRef<HTMLElement>(null);
	// step: a press on the button opens the tray with the focus in it, once it is drawn; an ask opens it with none
	const focusTray = useRef(false);
	useEffect(() => {
		if (!focusTray.current || !open || !trayRef.current) return;
		focusTray.current = false;
		focusFirstIn(trayRef.current);
	});
	// step: the agent's ask the open tray serves: it opened on the ask's kind, and a choice for that kind answers it
	const [serving, setServing] = useState<ModelPickerAsk | null>(null);
	useEffect(() => {
		if (!ask) return;
		setServing(ask);
		read();
		readMedia();
		setOpen(true);
	}, [ask, read, readMedia, setOpen]);
	// a turn that starts closes the tray (usePickerOpen), and it serves the ask no more
	useEffect(() => {
		if (disabled) setServing(null);
	}, [disabled]);

	/** Closes the tray, unless a key is being saved, answering nothing; the focus goes back to the button when it was in the tray. */
	const close = (): void => {
		if (busy) return;
		if (mayMoveFocus(trayRef.current)) buttonRef.current?.focus();
		setOpen(false);
		setServing(null);
	};
	/** Opens the tray, reading both offers again, with the focus in it; or closes it. */
	const toggle = (): void => {
		if (open) {
			close();
			return;
		}
		read();
		readMedia();
		focusTray.current = true;
		setOpen(true);
	};

	const current = model && all?.find((offer) => offer.id === model.provider);
	// a saved conversation on a model its node marks deprecated shows that model, marked so
	const title = (model && current && modelTitle(current.models, model.model)) ?? model?.model ?? MODEL_LABEL;
	const noProvider = reachable?.length === 0;
	// step: the first kind that cannot run, in the pills' order, is what the button's mark and hover text say
	const blocked = cannotRun(offered, mediaOffered, model, mediaSettings);
	const warned = MODEL_KINDS.find((kind) => blocked[kind] !== undefined);
	// step: a conversation whose own model is no longer offered (retired, or gone) still opens, and says what it uses instead; one whose provider's connection cannot serve keeps it, and the warning says why
	const notOffered = own && model && (own.provider !== model.provider || own.model !== model.model) ? own.model : undefined;
	/** A pick of any kind closes the tray and tells the conversation; one for the asked kind answers the ask: chosen, or declined by Disabled. */
	const picked = (kind: ModelKind, chosen: string): void => {
		setOpen(false);
		setServing(null);
		if (serving && kind === serving.kind) onAskEnded?.(chosen !== DISABLED_ENTRY);
		onPicked();
	};
	/** The tray closes for the connection screen or Settings; an ask it served stays open, unanswered. */
	const leave = (): void => {
		setOpen(false);
		setServing(null);
	};
	/** The connection screen opens with the tray closed. */
	const openConnection = (type: string, name: string, service: string): void => {
		leave();
		onOpenConnection(type, name, service);
	};

	const button = (
		<Button ref={buttonRef} variant="ghost" small disabled={disabled} ariaExpanded={open && !disabled} aria-controls={open && !disabled ? trayId : undefined} title={warned ? blocked[warned] : notOffered ? notOfferedText(notOffered, title) : MODELS_TITLE} onClick={toggle}>
			{warned && <TriangleAlert size={12} style={styles.warning} />}
			<span style={styles.label}>{title}</span>
			<span style={{ ...styles.chevron, transform: open && !disabled ? 'rotate(180deg)' : undefined }}>
				<ChevronDown size={12} aria-hidden />
			</span>
		</Button>
	);
	const tray =
		open && !disabled ? (
			<>
				{noProvider && <div style={styles.trayLine}>{NO_PROVIDER}</div>}
				{notOffered && <div style={styles.trayLine}>{notOfferedText(notOffered, title)}</div>}
				<ModelTray key={serving ? `ask-${serving.kind}` : 'models'} ref={trayRef} id={trayId} label={TRAY_LABEL} onClose={close} providers={builder && all ? builderProviders(all, model?.provider) : offered} media={mediaOffered} model={model} setModel={(choice) => session.setModel(choice)} mediaStore={mediaStore} disabled={disabled} onOpenConnection={openConnection} onPicked={picked} onBusy={setBusy} onLeave={leave} ask={serving ?? undefined} />
			</>
		) : null;
	return { button, tray };
}
