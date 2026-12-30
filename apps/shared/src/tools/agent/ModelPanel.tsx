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
// MODEL PANEL — the models and connections the agent runs on, one kind at a time
// =============================================================================
//
// One panel, drawn in a tray (ModelTray) inside the chat's composer box, opened
// from its model button (useModelPicker), and inside the start screen's prompt box (rocket-ui), so both
// pick the same way. Four rows, the same on every pill and in every state, so
// nothing moves when the pill changes:
//
//   [ Coding | Image | Audio | Video ]            the kind (ToggleGroup)
//   [ Provider menu v ] [ what it needs ]         the provider row, one control high
//   the status line                               one sentence, two lines high
//   Manage connections in Settings   [! warning]  the foot
//
// Coding is this chat's model. Image, Audio and Video are the person's
// settings (AgentHost.media), the same in every chat: their node menu starts
// with Disabled, which turns the kind off for the agent. The provider menu
// lists the chat providers in the start screen's order for Coding, and a
// kind's media nodes by title for the others. Beside it: the key field and
// Connect for a provider a key alone connects, Add connection… for one that
// needs more, Open connection… for one whose connection cannot serve, the
// model menu for one that can and lists its models, the model name box for
// one that takes any name, or nothing for a kind turned off. A pill whose
// kind's current choice cannot run carries the reason as its hover text, and
// the foot names those kinds (the shell's ToggleGroup draws text labels only).
// =============================================================================

import React, { useEffect, useId, useRef, useState } from 'react';
import type { CSSProperties, ReactNode, RefObject } from 'react';
import { AlertCircle, TriangleAlert } from 'lucide-react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { addKeyConnection, Button, commonStyles, ConnectionManager, InputField, SelectMenu, ToggleGroup, useConnections } from 'shell';
import type { IConnectionType } from 'shell';
import { keyNotSavedText, keyTypeOf, providerMenu } from '../../modules/agent/connectModel';
import type { MediaSettingsStore } from '../../modules/agent/host';
import { MEDIA_KINDS, MEDIA_NOUNS, mediaAmong, mediaReady, type MediaKind, type MediaOffer, type MediaSettings, type ModelChoice, type ModelList, type OfferConnection, type ProviderId, type ProviderModels, type ProviderOffer } from '../../modules/agent/model';
import { modelTitle, type OfferRead, pickerStyles, TypedModel, useMediaSettings } from './PickerParts';

// =============================================================================
// THE KINDS
// =============================================================================

/** What a pill picks the model of: the chat model the agent codes with, or a kind of media. */
export type ModelKind = 'coding' | MediaKind;

/** Every kind, in the order the pills show them. */
export const MODEL_KINDS: readonly ModelKind[] = ['coding', ...MEDIA_KINDS];

/** Each kind's pill. */
const KIND_TAB: Readonly<Record<ModelKind, string>> = { coding: 'Coding', image: 'Image', audio: 'Audio', video: 'Video' };

/** Each media kind's plural in a sentence. */
const KIND_PLURAL: Readonly<Record<MediaKind, string>> = { image: 'images', audio: 'audio', video: 'video' };

// =============================================================================
// TEXT
// =============================================================================

/** What the panel says when no provider has a connection that can serve it. */
export const NO_PROVIDER = 'Add a connection to use the agent';

/** The link to the Connections page, where every connection is managed. */
export const ADVANCED_LINK = 'Manage connections in Settings';

/** Connect's words while a key is saved. */
export const CONNECTING = 'Connecting...';

/** The provider menu's headings for the providers after the featured ones. */
const MORE_PROVIDERS = 'More providers';
const OWN_SERVER = 'Your own server';

/** Each media kind as a sentence opens on it, with its verb: the person's setting holds in every chat. */
const KIND_SUBJECT: Readonly<Record<MediaKind, string>> = { image: 'Images are', audio: 'Audio is', video: 'Video is' };

/** The node menu's first entry on a media pill: the kind off, which is no setting at all (the default). */
export const DISABLED_ENTRY = 'Disabled';

/** That entry's value in the menu: a service is a dotted name, so it is no node's. Only the menu holds it; nothing stores it. */
const OFF_ENTRY = 'disabled';

/** The key state's line: what to do, and where the key goes. */
export const KEY_SAVED_TEXT = 'Your key is saved as a connection in Agent Connections.';

/** The status line of a kind no node offers: the agent cannot make it. */
export function noMediaNodeText(kind: MediaKind): string {
	return `This engine has no node that generates ${KIND_PLURAL[kind]}, so the agent cannot make ${MEDIA_NOUNS[kind]}.`;
}

/** The status line of a kind that is off (no model chosen): the agent asks for one when it needs it. */
export function mediaOffText(kind: MediaKind): string {
	return `${KIND_SUBJECT[kind]} turned off. Your agent will ask you to choose a model if it needs one.`;
}

/** The button that opens the connection a provider's name finds and that cannot serve now. */
export function fixButtonText(provider: { readonly title: string; readonly connection: OfferConnection | null; readonly connectionName?: string }): string {
	return `Open the ${provider.connection?.name ?? provider.connectionName ?? provider.title} connection…`;
}

/** What the panel says of a provider or node it cannot connect with a key alone. */
function setupElsewhereText(entry: { readonly title: string; readonly models: ProviderModels }): string {
	return entry.models.kind === 'typed' ? `${entry.title} connects to a server you run. Add its address and key, then come back to enter its model name.` : `${entry.title} needs more than an API key, such as a region or a sign-in.`;
}

/** The kinds that cannot run, as the foot names them. */
function cannotRunText(kinds: readonly ModelKind[]): string {
	return `Cannot run now: ${kinds.map((kind) => KIND_TAB[kind]).join(', ')}.`;
}

/** Where a provider or node runs, as a sentence ends: on its connection, or that it needs none. */
function onConnectionText(entry: { readonly named?: unknown; readonly connectionText: string }): string {
	return entry.named ? `, on the connection ${entry.connectionText}.` : '. No connection needed.';
}

/**
 * The status line of the model a kind uses: Coding's is this chat's, a media kind's the person's setting.
 *
 * @param kind - The kind.
 * @param entry - The provider or node it runs on.
 * @param model - The model's id; a model its node retired reads as modelTitle marks it.
 */
export function usesText(kind: ModelKind, entry: { readonly title: string; readonly models: ProviderModels; readonly named?: unknown; readonly connectionText: string }, model: string): string {
	const named = `${entry.title}, ${modelTitle(entry.models, model) ?? model}${onConnectionText(entry)}`;
	return kind === 'coding' ? `This chat codes with ${named}` : `${KIND_SUBJECT[kind]} made with ${named}`;
}

/** The status line of a provider or node that can run and is not the kind's current choice: nothing is used until a model is chosen. */
function chooseText(kind: ModelKind, entry: { readonly title: string; readonly models: ProviderModels; readonly named?: unknown; readonly connectionText: string }): string {
	const what = kind === 'coding' ? 'code' : `make ${KIND_PLURAL[kind]}`;
	return `${entry.models.kind === 'typed' ? 'Type the model name' : 'Choose a model'} to ${what} with ${entry.title}${onConnectionText(entry)}`;
}

// =============================================================================
// THE PROVIDER MENU'S ENTRIES
// =============================================================================

/** One entry of the provider menu: a chat provider, or a media node, as the row draws it. */
interface Entry {
	/** The provider's id, or the node's service. */
	readonly id: string;
	readonly title: string;
	/** Its node's service: the connection screen opens on its choices. */
	readonly service: string;
	readonly credentialType?: string;
	readonly credentialModes?: readonly string[];
	/** The connection its pipeline names, by type and name; absent for a node that names none. */
	readonly named?: { readonly type: string; readonly name: string };
	readonly connection: OfferConnection | null;
	readonly connectionText: string;
	/** What "Add your … connection" calls its connection. */
	readonly typeLabel: string;
	readonly models: ProviderModels;
	/** A call can run on it now. */
	readonly ready: boolean;
	/** The menu heading it sits under; none for the featured providers and the media nodes. */
	readonly group?: string;
}

/** The chat providers in the start screen's order: the featured ones, then the rest, then those on a server of the person's own. */
function providerEntries(providers: readonly ProviderOffer[]): Entry[] {
	const { featured, more } = providerMenu(providers);
	const entry = (p: ProviderOffer, group?: string): Entry => ({
		id: p.id,
		title: p.title,
		service: p.service,
		credentialType: p.credentialType,
		credentialModes: p.credentialModes,
		named: { type: p.credentialType, name: p.connectionName },
		connection: p.connection,
		connectionText: p.connectionText,
		typeLabel: p.typeLabel,
		models: p.models,
		ready: p.connection?.ready === true,
		group,
	});
	return [...featured.map((p) => entry(p)), ...more.map((p) => entry(p, p.models.kind === 'typed' ? OWN_SERVER : MORE_PROVIDERS))];
}

/** A kind's media nodes, by title as readMediaOffers serves them. */
function mediaEntries(media: readonly MediaOffer[], kind: MediaKind): Entry[] {
	return media
		.filter((offer) => offer.kind === kind)
		.map((offer) => ({
			id: offer.service,
			title: offer.title,
			service: offer.service,
			credentialType: offer.credentialType,
			credentialModes: offer.credentialModes,
			named: offer.credentialType !== undefined && offer.connectionName !== undefined ? { type: offer.credentialType, name: offer.connectionName } : undefined,
			connection: offer.connection,
			connectionText: offer.connectionText,
			typeLabel: offer.connectionName ?? offer.title,
			models: offer.models,
			ready: mediaReady(offer),
		}));
}

/** The entry the menu starts on: the current choice's, else the first that can run, else the first. */
function startOf(entries: readonly Entry[], current: string | undefined): Entry | undefined {
	return entries.find((entry) => entry.id === current) ?? entries.find((entry) => entry.ready) ?? entries[0];
}

/**
 * The chat provider the panel's Coding menu starts on: the current model's provider, else the first in the
 * menu's order whose connection can serve, else the first.
 *
 * @param providers - The chat providers.
 * @param current - The provider of the model a turn would ask, when there is one.
 * @returns The provider; undefined when there is none.
 */
export function codingStart(providers: readonly ProviderOffer[], current: ProviderId | undefined): ProviderOffer | undefined {
	const id = startOf(providerEntries(providers), current)?.id;
	return providers.find((provider) => provider.id === id);
}

// =============================================================================
// WHAT CANNOT RUN
// =============================================================================

/**
 * Why each kind's current choice cannot run now: for Coding, the current model's provider whose connection
 * cannot serve, or no provider whose connection can; for a media kind, the node its setting uses (mediaAmong)
 * whose connection cannot serve. A kind whose offers are not read, that can run, or that the person turned off
 * (it runs nothing, so nothing is in its way) is left out.
 *
 * @param providers - The chat providers as last read.
 * @param media - The media nodes as last read.
 * @param model - The chat model a turn would ask.
 * @param settings - The person's media settings.
 * @returns The reason, by kind.
 */
export function cannotRun(providers: OfferRead<ProviderOffer>, media: OfferRead<MediaOffer>, model: ModelChoice | undefined, settings: MediaSettings): Partial<Record<ModelKind, string>> {
	const why: Partial<Record<ModelKind, string>> = {};
	if (typeof providers !== 'string') {
		const current = model && providers.find((offer) => offer.id === model.provider);
		if (current && !current.connection?.ready) why.coding = `${current.title}: ${current.connectionText}`;
		else if (!providers.some((offer) => offer.connection?.ready)) why.coding = NO_PROVIDER;
	}
	if (typeof media !== 'string') {
		for (const kind of MEDIA_KINDS) {
			const choice = mediaAmong(media, kind, settings[kind]);
			const offer = choice && media.find((candidate) => candidate.kind === kind && candidate.service === choice.service);
			if (offer && !mediaReady(offer)) why[kind] = `${offer.title}: ${offer.connectionText}`;
		}
	}
	return why;
}

// =============================================================================
// FOCUS
// =============================================================================

/**
 * Whether a step that ended may move the focus: only while it is nowhere (the body or the root) or still inside
 * `within` (null: gone); never from where the person went meanwhile, another frame or window included.
 */
export function mayMoveFocus(within: Element | null): boolean {
	if (!document.hasFocus()) return false;
	const active = document.activeElement;
	return !active || active === document.body || active === document.documentElement || (!!within && within.contains(active));
}

/** Marks what a panel that just opened focuses: an input or the provider menu, or a wrapper of a button. */
export const FIRST = 'data-rr-panel-first';

const CONTROL = 'input:not([disabled]), button:not([disabled]), select:not([disabled])';

/**
 * Focuses the first control of the panel under `root`: the key field, else the button beside the provider
 * menu, else the provider menu; the root itself when the panel has none.
 *
 * @param root - The element the panel is drawn in.
 */
export function focusFirstIn(root: HTMLElement): void {
	const marked = root.querySelector(`[${FIRST}]`);
	const target = marked?.matches(CONTROL) ? marked : marked?.querySelector(CONTROL);
	(target instanceof HTMLElement ? target : root).focus();
}

// =============================================================================
// STYLES
// =============================================================================

/** The row's height: the shell Button's, its tallest control, so the row is as tall in every state. */
const ROW_HEIGHT = 34;

/** The status line's height: two lines of its text, so a one-line and a two-line state leave the foot where it is. */
const STATUS_LINE = 18;

const styles: Record<string, CSSProperties> = {
	panel: { display: 'grid', rowGap: 10, minWidth: 0 },
	// a menu's grid item: no minimum width, so the row's left column can shrink to fit
	menu: { display: 'block', minWidth: 0 },
	aside: { display: 'grid', alignItems: 'center', minHeight: ROW_HEIGHT, minWidth: 0 },
	keyRow: { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) auto', columnGap: 8, alignItems: 'center' },
	status: { display: 'grid', columnGap: 6, alignItems: 'start', height: 2 * STATUS_LINE, margin: 0, fontSize: 12, lineHeight: `${STATUS_LINE}px`, color: 'var(--rr-text-secondary)', overflow: 'hidden' },
	// the text in the primary colour (the error colour is too faint on paper in some themes), marked by an
	// icon and a bar in the error colour
	error: { paddingLeft: 8, borderLeft: '2px solid var(--rr-color-error)', color: 'var(--rr-text-primary)' },
	// at most two lines, cut with an ellipsis; the line's title holds it whole
	statusText: { display: '-webkit-box', WebkitBoxOrient: 'vertical', WebkitLineClamp: 2, overflow: 'hidden', minWidth: 0 },
	mark: { display: 'flex', height: STATUS_LINE, alignItems: 'center' },
	errorMark: { color: 'var(--rr-color-error)' },
	foot: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', columnGap: 12, minWidth: 0 },
	footWarning: { display: 'flex', alignItems: 'center', columnGap: 6, minWidth: 0, fontSize: 12, color: 'var(--rr-text-secondary)' },
};

/**
 * The provider row: who on the left, what it needs on the right; one column in a narrow pane. The left column
 * is as wide as its menu's longest entry needs, up to 65% of the row (a menu at 100% width gives no minimum, so
 * it shrinks before the row overflows); the right column takes the rest.
 */
const rowStyle = (narrow: boolean): CSSProperties => (narrow ? { display: 'grid', rowGap: 6 } : { display: 'grid', gridTemplateColumns: 'fit-content(65%) minmax(0, 1fr)', columnGap: 8, alignItems: 'center', minHeight: ROW_HEIGHT });

/** The foot: the link at the left, the warning at the right; the warning goes under the link in a narrow pane. */
const footStyle = (narrow: boolean): CSSProperties => ({ ...styles.foot, ...(narrow ? { flexWrap: 'wrap', rowGap: 4 } : {}) });

// =============================================================================
// PARTS
// =============================================================================

/** One entry of a panel menu: its id, what it shows, and the heading it sits under (none for most). */
export interface MenuEntry {
	readonly id: string;
	readonly label: string;
	readonly group?: string;
}

/**
 * One of the panel's two menus, the provider's and the model's: the shell's SelectMenu (its field look, its list
 * with group headings, its keyboard, type-ahead and focus ring), the entry `value` names shown, else `placeholder`.
 * Its wrapper is the row's grid item, with no minimum width, so the left column shrinks before the row overflows.
 *
 * @param props.label - Its accessible name.
 * @param props.entries - Its entries, in order.
 * @param props.value - The entry shown; undefined for none.
 * @param props.placeholder - What it shows with none ("Choose a model").
 * @param props.disabled - Nothing can be chosen.
 * @param props.first - It is what the panel focuses when it opens.
 * @param props.onChoose - An entry was chosen.
 */
const PanelMenu: React.FC<{ label: string; entries: readonly MenuEntry[]; value: string | undefined; placeholder?: string; disabled: boolean; first?: boolean; onChoose: (id: string) => void }> = ({ label, entries, value, placeholder, disabled, first = false, onChoose }) => (
	<span style={styles.menu} {...(first ? { [FIRST]: '' } : {})}>
		<SelectMenu aria-label={label} value={entries.find((entry) => entry.id === value)?.label} placeholder={placeholder} options={entries.map((entry) => ({ id: entry.id, label: entry.label, selected: entry.id === value, ...(entry.group ? { group: entry.group } : {}) }))} disabled={disabled} onSelect={onChoose} />
	</span>
);

/** What the status line says, and its mark: a warning for something that cannot run, an error for a key not saved. */
export interface Status {
	readonly text: string;
	readonly mark?: 'warning' | 'error';
	/** A button at the line's end, for a line that offers a step (a host's keyOwner guess). */
	readonly action?: ReactNode;
}

/**
 * The status line: always drawn, two lines high whatever it says (cut with an ellipsis past that, its title
 * holding it whole), so the foot never moves. An error is said as an alert.
 *
 * @param props.status - What it says.
 */
const StatusLine: React.FC<{ status: Status }> = ({ status }) => {
	const { text, mark, action } = status;
	const style: CSSProperties = { ...styles.status, gridTemplateColumns: `${mark ? 'auto ' : ''}minmax(0, 1fr)${action ? ' auto' : ''}`, ...(mark === 'error' ? styles.error : {}) };
	return (
		<div role={mark === 'error' ? 'alert' : undefined} data-rr-status="" title={text} style={style}>
			{mark === 'error' && (
				<span style={{ ...styles.mark, ...styles.errorMark }}>
					<AlertCircle size={13} aria-hidden />
				</span>
			)}
			{mark === 'warning' && (
				<span style={styles.mark}>
					<TriangleAlert size={12} style={pickerStyles.warning} aria-hidden />
				</span>
			)}
			<span style={styles.statusText}>{text}</span>
			{action}
		</div>
	);
};

/** The model menu's first entry while the provider on its left is not the current choice's: nothing is picked until the person chooses. */
const CHOOSE_MODEL = 'Choose a model';

// =============================================================================
// ANOTHER LAYOUT
// =============================================================================

/** What stands between a provider or node and a call on it: nothing, a key, its connection fixed or added, or something no step here gives. */
export type EntryState = 'ready' | 'key' | 'fix' | 'add' | 'stuck';

/** One provider or node of the shown kind, as a layout of its own lists it. */
export interface PanelEntry {
	readonly id: string;
	readonly title: string;
	/** Its node's service, whose icon is its logo. */
	readonly service: string;
	readonly state: EntryState;
	/** Its connection, in words, or that it needs none. */
	readonly connectionText: string;
}

/** One kind, with what it uses now. */
export interface PanelKind {
	readonly id: ModelKind;
	readonly label: string;
	/** Its model's title; 'Off' for a media kind turned off. */
	readonly value: string;
	/** Why its current choice cannot run (cannotRun). */
	readonly blocked?: string;
}

/** What a layout of its own draws (ModelPanelProps.layout): the panel's state and its steps, which stay the panel's. */
export interface PanelView {
	/** Goes on the layout's outer element: the panel reads the focus in it. */
	readonly root: RefObject<HTMLDivElement>;
	readonly kind: ModelKind;
	readonly kinds: readonly PanelKind[];
	/** Shows a kind; nothing while a key is saved. */
	readonly showKind: (kind: ModelKind) => void;
	/** The shown kind's providers or nodes; empty while they are read, or when there are none (`status` says which). */
	readonly entries: readonly PanelEntry[];
	/** The entry the panel is about, open in the list; undefined while the kind is off. */
	readonly viewed: string | undefined;
	/** The entry the kind uses now. */
	readonly current: string | undefined;
	/** Turns the shown media kind off; undefined for Coding, or with no node to turn off. */
	readonly turnOff: (() => void) | undefined;
	/** The provider menu's choice (its rules, pickMediaOnChoose among them). */
	readonly choose: (id: string) => void;
	/** The viewed entry's models, when it can run and lists them; `chosen` is the one the kind uses. */
	readonly models: { readonly rows: readonly MenuEntry[]; readonly chosen: string | undefined; readonly pick: (model: string) => void } | undefined;
	/** What the viewed entry needs when `models` is undefined: its key form, its connection button or its model name box. */
	readonly control: ReactNode;
	/** The status line, as the panel's own rows would say it. */
	readonly status: Status;
	/** Nothing can be chosen now: no connection, or a key is being saved. */
	readonly locked: boolean;
	/** Opens the Connections page in Settings. */
	readonly toConnections: () => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

export interface ModelPanelProps {
	/** The chat providers as last read. */
	providers: OfferRead<ProviderOffer>;
	/** The media nodes as last read. */
	media: OfferRead<MediaOffer>;
	/** The chat model a turn would ask now, by its host's rule: shown chosen, and the Coding menu starts on its provider. */
	model: ModelChoice | undefined;
	/** Sets the conversation's chat model. */
	setModel: (choice: ModelChoice) => void;
	/** The person's media settings (AgentHost.media), which the panel follows and writes; undefined for a host that keeps none. */
	mediaStore: MediaSettingsStore | undefined;
	/** Nothing can be sent (no connection): every control is off. */
	disabled: boolean;
	/** Lays the provider row out in one column. */
	narrow?: boolean;
	/** Opens the connection screen for a connection of the type and the name, on the choices of `service` (the provider's or the node's). */
	onOpenConnection: (type: string, name: string, service: string) => void;
	/**
	 * A model was picked for a kind (from the model menu, a typed name, or the default once a key connected it), on
	 * the provider or node `title`; or a media kind was turned off (`title`: DISABLED_ENTRY).
	 */
	onPicked: (kind: ModelKind, title: string) => void;
	/** The pill shown: on mount, and each time it changes. */
	onKind?: (kind: ModelKind) => void;
	/** A key starts being saved (true) or has been (false), even if the panel is gone by then. */
	onBusy?: (busy: boolean) => void;
	/** The panel sent the person to Settings. */
	onLeave?: () => void;
	/**
	 * The agent asks for a model of a media kind (a `media` request): the panel opens on that kind's pill, and while
	 * the kind is off its status line says why (the request's question).
	 */
	ask?: { readonly kind: MediaKind; readonly question: string };
	/** What the key state's line says of where the key goes, in place of KEY_SAVED_TEXT; absent: that. */
	keySavedText?: string;
	/**
	 * Whose key was typed, for a host that tells (the start screen): the chat provider other than `picked` the key
	 * looks like, `sure` when its shape is that provider's alone. A sure one moves the Coding row to that provider
	 * with the key kept; a guess is said in the status line, with a button that moves. Only a provider a key alone
	 * connects is moved to. Absent: a typed key stays where it is.
	 */
	keyOwner?: (providers: readonly ProviderOffer[], picked: ProviderOffer, key: string) => { readonly provider: ProviderOffer; readonly sure: boolean } | undefined;
	/**
	 * For a host whose person does not choose models one by one (the start screen): choosing a media provider that
	 * can run and lists its models sets its default model at once, so the choice is kept without a second menu.
	 * Absent: nothing is set until a model is chosen.
	 */
	pickMediaOnChoose?: boolean;
	/** Draws the panel another way (the start screen's two panes) from the same state and steps. Absent: the four rows. */
	layout?: (view: PanelView) => ReactNode;
}

/** What one field or line of the panel belongs to: a kind's provider or node. */
type Slot = string;

/**
 * The models and connections a conversation runs on, in four rows that stay where they are on every pill and in
 * every state: the pills (Coding, Image, Audio, Video); the kind's provider menu and, beside it, what the provider
 * needs (its model menu once it can run); one status line; and the foot, the link to Settings with the kinds that
 * cannot run beside it. Coding is this chat's model; Image, Audio and Video are the person's settings, the same in
 * every chat, each of which can be Disabled. Picking a model (from the model menu, or a typed name) sets it for
 * the kind and says so (`onPicked`); Connect saves the key as the person's own connection of the provider's type,
 * then picks its default model.
 */
export const ModelPanel: React.FC<ModelPanelProps> = ({ providers, media, model, setModel, mediaStore, disabled, narrow = false, onOpenConnection, onPicked, onKind, onBusy, onLeave, ask, keySavedText = KEY_SAVED_TEXT, keyOwner, pickMediaOnChoose = false, layout }) => {
	const { types } = useConnections();
	const { settings, write: writeMedia } = useMediaSettings(mediaStore);
	const keyId = useId();
	const [kind, setKind] = useState<ModelKind>(() => ask?.kind ?? 'coding');
	useEffect(() => {
		onKind?.(kind);
	}, [kind, onKind]);
	// step: the person's menu choice for a kind holds while that kind's current choice stays what it was when they
	// made it; a pick here or elsewhere (another chat, the start screen) moves the menu back onto the current choice
	const [menu, setMenu] = useState<Partial<Record<ModelKind, { readonly id: string; readonly over: string | undefined }>>>({});
	const [key, setKey] = useState<{ readonly slot: Slot; readonly text: string }>({ slot: '', text: '' });
	const [error, setError] = useState<{ readonly slot: Slot; readonly text: string } | null>(null);
	const [busy, setBusy] = useState(false);
	const root = useRef<HTMLDivElement>(null);
	const [askShown, setAskShown] = useState(ask);
	// The ask drawn last, read when a key save ends: the ask that waited on a refused save is spent then (connect)
	const askNow = useRef(ask);
	askNow.current = ask;

	const providerList = typeof providers === 'string' ? null : providers;
	const mediaList = typeof media === 'string' ? null : media;
	/** A kind's current choice: the provider's id or the node's service, and the model; none for a media kind that is off. */
	const currentOf = (k: ModelKind): { readonly id: string; readonly model: string } | undefined => {
		if (k === 'coding') return model && { id: model.provider, model: model.model };
		const choice = mediaList ? mediaAmong(mediaList, k, settings[k]) : undefined;
		return choice && { id: choice.service, model: choice.model };
	};
	/** What a kind's menu shows while nothing else was chosen in it: its current choice, or Disabled for a media kind with no usable setting. */
	const currentKeyOf = (k: ModelKind, choice = currentOf(k)): string | undefined => (k !== 'coding' && choice === undefined ? OFF_ENTRY : choice?.id);
	const current = currentOf(kind);
	// a media kind with no usable setting is off: nothing is generated, and the agent asks
	const off = kind !== 'coding' && current === undefined;
	const currentKey = currentKeyOf(kind, current);
	const blocked = cannotRun(providers, media, model, settings);
	const blockedElsewhere = MODEL_KINDS.filter((k) => k !== kind && blocked[k] !== undefined);
	/** A new menu choice or kind starts with an empty key field and no error. */
	const clearKey = (): void => {
		setKey({ slot: '', text: '' });
		setError(null);
	};
	// step: a new ask (the card's Choose a model pressed again, of the same kind too) shows its kind's pill; the same ask
	// drawn again keeps the pill the person chose, and a key being saved keeps its pill until the save ends (a refused
	// save spends the ask that waited, connect)
	if (ask !== askShown && !busy) {
		setAskShown(ask);
		if (ask) {
			setKind(ask.kind);
			clearKey();
		}
	}

	const entries = kind === 'coding' ? providerList && providerEntries(providerList) : mediaList && mediaEntries(mediaList, kind);
	const menuChoice = menu[kind];
	// step: a choice whose kind's current choice moved since it was made is dropped, on every pill, shown or not, so it
	// never comes back when the current choice moves back (Disabled chosen in another view after a pick here, then the
	// node again). The panel draws again on every change of the model or the settings, so each move is seen; a kind
	// whose current choice held keeps its choice
	const held = { ...menu };
	for (const k of MODEL_KINDS) {
		const made = held[k];
		if (made && made.over !== currentKeyOf(k)) held[k] = undefined;
	}
	if (MODEL_KINDS.some((k) => held[k] !== menu[k])) setMenu(held);
	const chosenId = menuChoice && menuChoice.over === currentKey ? menuChoice.id : off ? OFF_ENTRY : undefined;
	// the entry the row is about; none while the kind is turned off, or nothing is listed
	const viewed = entries && chosenId !== OFF_ENTRY ? (entries.find((entry) => entry.id === chosenId) ?? startOf(entries, current?.id)) : undefined;
	const slot: Slot = viewed ? `${kind}/${viewed.id}` : '';
	// a layout of its own may still be folding one key field away as it opens the next, so each has its own id
	const fieldId = layout && viewed ? `${keyId}${viewed.id}` : keyId;
	const keyText = key.slot === slot ? key.text : '';
	const shownError = error?.slot === slot ? error.text : null;
	const isCurrent = !!viewed && current?.id === viewed.id;
	// step: a connection the name finds is fixed on the connection screen, never added again under the same name
	const keyType: IConnectionType | undefined = viewed && !viewed.ready && viewed.connection === null ? keyTypeOf(viewed, types) : undefined;

	/** The chat provider a key typed on the Coding row looks like, when the host tells (keyOwner) and a key alone connects that provider. */
	const ownerOf = (text: string): { readonly provider: ProviderOffer; readonly sure: boolean } | undefined => {
		const picked = kind === 'coding' && keyOwner && viewed ? providerList?.find((provider) => provider.id === viewed.id) : undefined;
		const owner = picked && providerList && keyOwner ? keyOwner(providerList, picked, text) : undefined;
		return owner && owner.provider.connection === null && keyTypeOf(owner.provider, types) ? owner : undefined;
	};
	/** Moves the Coding row to the provider a typed key belongs to, the key kept; the key field stays, so the focus does. */
	const moveKey = (provider: ProviderOffer, text: string): void => {
		setMenu({ ...menu, coding: { id: provider.id, over: currentKey } });
		setKey({ slot: `coding/${provider.id}`, text });
		setError(null);
	};
	// a guess, never a sure owner: a sure one moved the row as the key was typed
	const guess = keyType && !busy ? ownerOf(keyText) : undefined;

	/** Sets the shown kind's model on the entry (a media kind's for the person, which turns a kind that was off on), and says so. */
	const pick = (entry: Entry, name: string): void => {
		if (kind === 'coding') setModel({ provider: entry.id, model: name });
		else writeMedia(kind, { service: entry.id, model: name });
		onPicked(kind, entry.title);
	};
	/** Opens the connection screen on the connection the entry's pipeline names. */
	const openConnection = (entry: Entry): void => {
		if (entry.named) onOpenConnection(entry.named.type, entry.named.name, entry.service);
	};
	/** Opens the Connections page in Settings; not while a key is being saved, whose failure only this panel can say. */
	const toConnections = (): void => {
		if (busy) return;
		ConnectionManager.getInstance().emit('shell:openOverlay', { id: 'settings', section: CONNECTIONS_LANDING_SECTION });
		onLeave?.();
	};
	/** The provider menu's choice: Disabled turns the media kind off for the person, clearing its setting; an entry is shown, and picks nothing until a model is chosen. */
	const chooseEntry = (id: string): void => {
		clearKey();
		if (kind !== 'coding' && id === OFF_ENTRY) {
			setMenu({ ...menu, [kind]: undefined });
			writeMedia(kind, undefined);
			onPicked(kind, DISABLED_ENTRY);
			return;
		}
		setMenu({ ...menu, [kind]: { id, over: currentKey } });
		if (!pickMediaOnChoose || kind === 'coding') return;
		const chosen = entries?.find((entry) => entry.id === id);
		if (chosen?.ready && chosen.models.kind === 'listed' && current?.id !== chosen.id) pick(chosen, chosen.models.default);
	};

	/** Saves the key as the person's own connection; the panel keeps what went wrong until it succeeds, then picks the default model. */
	const connect = async (entry: Entry, type: IConnectionType): Promise<void> => {
		const typed = keyText;
		if (!typed.trim() || busy) return;
		const at = slot;
		setBusy(true);
		setError(null);
		onBusy?.(true);
		let failed: string | null = null;
		try {
			await addKeyConnection(type, typed, entry.credentialModes);
		} catch (err) {
			failed = keyNotSavedText(entry.title, err, typed);
		}
		onBusy?.(false);
		setBusy(false);
		if (failed !== null) {
			setError({ slot: at, text: failed });
			// step: an ask that came meanwhile is spent without moving the pill or clearing the field: the failure and the
			// key stay in view, to fix the key and press Connect again
			setAskShown(askNow.current);
			// step: the focus moves only if it is nowhere or still in the panel, never from where the person went
			// meanwhile: back to the key field to fix it (pressing Enter there kept it: the field is read-only
			// while busy, not disabled)
			if (mayMoveFocus(root.current)) document.getElementById(fieldId)?.focus();
			return;
		}
		setKey({ slot: at, text: '' });
		if (entry.models.kind === 'listed') pick(entry, entry.models.default);
	};

	/** The provider menu's entries, each under its menu heading (SelectMenu draws a run of one group under one heading). */
	const menuEntries = (list: readonly Entry[]): MenuEntry[] => list.map((entry) => ({ id: entry.id, label: entry.ready && entry.named ? `${entry.title} (connected)` : entry.title, ...(entry.group ? { group: entry.group } : {}) }));

	/** A provider's models as rows, and the one in use: the current choice when the provider is its own (a model its node retired kept first, marked deprecated). */
	const modelRows = (entry: Entry, models: ModelList): { rows: MenuEntry[]; chosen: string | undefined } => {
		const chosen = isCurrent ? current?.model : undefined;
		const offered = chosen !== undefined && models.offers.some((offer) => offer.model === chosen);
		const kept: MenuEntry[] = chosen !== undefined && !offered ? [{ id: chosen, label: modelTitle(entry.models, chosen) ?? chosen }] : [];
		return { rows: [...kept, ...models.offers.map((offer) => ({ id: offer.model, label: offer.title }))], chosen };
	};
	/** The model menu of a provider that can run and lists its models: with none in use, "Choose a model", so nothing is picked until the person chooses one. */
	const modelMenu = (entry: Entry, models: ModelList): ReactNode => {
		const { rows, chosen } = modelRows(entry, models);
		return <PanelMenu key={slot} label={`${entry.title} model`} entries={rows} value={chosen} placeholder={CHOOSE_MODEL} disabled={disabled || busy} onChoose={(name) => pick(entry, name)} />;
	};

	/** What the provider needs, beside its menu; nothing for a kind turned off. */
	const aside = (entry: Entry): ReactNode => {
		if (entry.ready) {
			if (entry.models.kind === 'typed') return <TypedModel key={slot} initial={isCurrent && current ? current.model : ''} onPick={(name) => pick(entry, name)} />;
			return modelMenu(entry, entry.models);
		}
		if (keyType) {
			return (
				<form
					style={styles.keyRow}
					onSubmit={(e) => {
						e.preventDefault();
						void connect(entry, keyType);
					}}
				>
					<label htmlFor={fieldId} style={commonStyles.srOnly}>
						{entry.title} API key
					</label>
					{/* step: never filled from, nor offered for saving as, a login: password managers ignore autocomplete off on a password field */}
					<InputField
						id={fieldId}
						{...{ [FIRST]: '' }}
						name="provider-api-key"
						type="password"
						autoComplete="new-password"
						data-1p-ignore=""
						data-lpignore="true"
						data-form-type="other"
						spellCheck={false}
						placeholder={`Paste your ${entry.title} key`}
						value={keyText}
						disabled={disabled}
						readOnly={busy}
						aria-busy={busy}
						style={{ width: '100%' }}
						onChange={(e) => {
							// step: an edited key is a new try: the error it answered goes; a key of another provider's own shape takes the row there
							const owner = ownerOf(e.target.value);
							if (owner?.sure) return moveKey(owner.provider, e.target.value);
							setKey({ slot, text: e.target.value });
							setError(null);
						}}
					/>
					<Button variant="primary" disabled={disabled || busy || !keyText.trim()} onClick={() => void connect(entry, keyType)}>
						{busy ? CONNECTING : 'Connect'}
					</Button>
				</form>
			);
		}
		if (!entry.named) return null;
		return (
			<span {...{ [FIRST]: '' }}>
				<Button variant="ghost" disabled={disabled || busy} onClick={() => openConnection(entry)}>
					{entry.connection ? 'Open connection…' : 'Add connection…'}
				</Button>
			</span>
		);
	};

	/** The status line of the entry the row is about. */
	const entryStatus = (entry: Entry): Status => {
		if (entry.ready) return { text: isCurrent && current ? usesText(kind, entry, current.model) : chooseText(kind, entry) };
		if (keyType && guess && !guess.sure) {
			const { provider } = guess;
			const use = (): void => {
				moveKey(provider, keyText);
				document.getElementById(fieldId)?.focus();
			};
			return {
				text: `This looks like ${/^[aeiou]/i.test(provider.title) ? 'an' : 'a'} ${provider.title} key.`,
				action: (
					<Button variant="ghost" small disabled={disabled} onClick={use}>
						{`Use ${provider.title}`}
					</Button>
				),
			};
		}
		if (keyType) return { text: `Paste your ${entry.title} key and press Connect. ${keySavedText}` };
		if (entry.connection) return { text: `${entry.title} cannot run: ${entry.connectionText}. Open its connection to fix it.`, mark: 'warning' };
		if (!entry.named) return { text: `${entry.title} cannot run: ${entry.connectionText}.`, mark: 'warning' };
		return { text: `${setupElsewhereText(entry)} Add its connection.` };
	};

	// step: the row and the line for the state the kind is in; the row is drawn in every state, its menu off when there is nothing to choose
	const read = kind === 'coding' ? providers : media;
	const menuLabel = kind === 'coding' ? 'Provider' : `${KIND_TAB[kind]} node`;
	const nothing = (text: string): ReactNode => <PanelMenu label={menuLabel} entries={[]} value={undefined} placeholder={text} disabled onChoose={() => undefined} />;
	let select: ReactNode;
	let status: Status;
	if (read === 'reading') {
		select = nothing('Reading…');
		status = { text: kind === 'coding' ? 'Reading the models…' : 'Reading the media nodes…' };
	} else if (read === 'unreadable') {
		select = nothing('Not available');
		status = { text: kind === 'coding' ? 'The model list could not be read.' : 'The media nodes could not be read.' };
	} else if (!entries || entries.length === 0) {
		select = nothing(kind === 'coding' ? 'No providers' : `No ${kind} node`);
		status = { text: kind === 'coding' ? 'This server offers no model providers.' : noMediaNodeText(kind) };
	} else {
		// a service is a dotted name, so the entry of a kind turned off cannot be any node's
		const offEntry: MenuEntry[] = kind === 'coding' ? [] : [{ id: OFF_ENTRY, label: DISABLED_ENTRY }];
		select = <PanelMenu label={menuLabel} entries={[...offEntry, ...menuEntries(entries)]} first={!viewed || (!keyType && (viewed.ready || !viewed.named))} value={viewed ? viewed.id : OFF_ENTRY} disabled={disabled || busy} onChoose={chooseEntry} />;
		status = viewed ? entryStatus(viewed) : { text: kind === 'coding' ? '' : ask?.kind === kind ? ask.question : mediaOffText(kind) };
	}
	if (shownError) status = { text: shownError, mark: 'error' };

	if (layout) {
		const locked = disabled || busy;
		/** What a kind uses now, as a layout names it. */
		const valueOf = (k: ModelKind): string => {
			const list = k === 'coding' ? providers : media;
			if (list === 'reading') return 'Reading…';
			if (list === 'unreadable') return 'Not available';
			const now = currentOf(k);
			if (!now) return k === 'coding' ? CHOOSE_MODEL : 'Off';
			const from = k === 'coding' ? providerList?.find((offer) => offer.id === now.id) : mediaList?.find((offer) => offer.kind === k && offer.service === now.id);
			return (from && modelTitle(from.models, now.model)) ?? now.model;
		};
		const stateOf = (entry: Entry): EntryState => (entry.ready ? 'ready' : !entry.named ? 'stuck' : entry.connection ? 'fix' : keyTypeOf(entry, types) ? 'key' : 'add');
		const listed = viewed?.ready && viewed.models.kind === 'listed' ? modelRows(viewed, viewed.models) : undefined;
		return layout({
			root,
			kind,
			kinds: MODEL_KINDS.map((k) => ({ id: k, label: KIND_TAB[k], value: valueOf(k), blocked: blocked[k] })),
			showKind: (k) => {
				if (busy || k === kind) return;
				setKind(k);
				clearKey();
			},
			entries: (entries ?? []).map((entry) => ({ id: entry.id, title: entry.title, service: entry.service, state: stateOf(entry), connectionText: entry.connectionText })),
			viewed: viewed?.id,
			current: current?.id,
			turnOff: kind === 'coding' || !entries?.length ? undefined : () => void (locked || chooseEntry(OFF_ENTRY)),
			choose: (id) => void (locked || chooseEntry(id)),
			models: viewed && listed && { ...listed, pick: (name) => void (locked || pick(viewed, name)) },
			control: viewed && !listed ? aside(viewed) : null,
			status,
			locked,
			toConnections,
		});
	}

	return (
		<div ref={root} style={styles.panel}>
			<ToggleGroup
				aria-label="Model kind"
				wrap
				disabled={busy}
				options={MODEL_KINDS.map((k) => ({ id: k, label: KIND_TAB[k], title: blocked[k] }))}
				value={kind}
				onChange={(k) => {
					setKind(k);
					clearKey();
				}}
			/>
			<div style={rowStyle(narrow)} data-rr-row="">
				{select}
				<div style={styles.aside}>{viewed && aside(viewed)}</div>
			</div>
			<StatusLine status={status} />
			<div style={footStyle(narrow)}>
				<Button variant="ghost" small disabled={disabled || busy} onClick={toConnections}>
					{ADVANCED_LINK}
				</Button>
				{blockedElsewhere.length > 0 && (
					<span style={styles.footWarning} title={cannotRunText(blockedElsewhere)}>
						<TriangleAlert size={12} style={pickerStyles.warning} aria-hidden />
						<span style={commonStyles.textEllipsis}>{cannotRunText(blockedElsewhere)}</span>
					</span>
				)}
			</div>
		</div>
	);
};

