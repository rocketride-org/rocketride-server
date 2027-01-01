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
// MODEL — which model a conversation uses, and the seam a model call goes through
// =============================================================================

/**
 * What the run's retry and meter policy knows about a model. Nothing here knows pipelines, nodes or
 * connections: that is modelEngine.ts, which reads each provider's models from its node. This file
 * has no runtime imports; the client's turn types come in as types only.
 */

import type { Item, QuestionHistory, StopReason, Tool } from 'rocketride';

import type { Tokens } from './usage';
import type { QuestionSpec } from './wave/plan';

// =============================================================================
// THE CHOICE
// =============================================================================

/** A provider: its chat node's name after `rocketride.llm_` (`anthropic` for `rocketride.llm_anthropic`). */
export type ProviderId = string;

/**
 * Which model a conversation uses. Saved with the session and read when a turn starts; a turn
 * holds its copy to the end.
 */
export interface ModelChoice {
	readonly provider: ProviderId;
	/** The model as its node's `model` field names it, or as the user typed it for a provider that takes any name. */
	readonly model: string;
}

/**
 * The provider a conversation starts on when nothing was picked, at its node's default model as the
 * engine serves it (modelAmong). No model id is kept here: the node names it.
 */
export const DEFAULT_PROVIDER: ProviderId = 'anthropic';

/**
 * Reads a stored choice, from a session file or the setting's `provider/model` text. Whether the
 * engine still has the provider and the model is the turn's to find out (modelAmong).
 *
 * @returns The choice, or undefined for anything else: the setting's empty default included.
 */
export function parseModelChoice(raw: unknown): ModelChoice | undefined {
	let provider: unknown;
	let model: unknown;
	if (typeof raw === 'string') {
		const text = raw.trim();
		const slash = text.indexOf('/');
		provider = text.slice(0, Math.max(slash, 0));
		model = text.slice(slash + 1);
	} else if (raw && typeof raw === 'object') {
		({ provider, model } = raw as { provider?: unknown; model?: unknown });
	}
	if (typeof provider !== 'string' || provider === '' || provider.includes('/') || typeof model !== 'string' || model === '') return undefined;
	return { provider, model };
}

/** A choice as the setting holds it. */
export function modelSetting(choice: ModelChoice): string {
	return `${choice.provider}/${choice.model}`;
}

// =============================================================================
// THE SEAM
// =============================================================================

/**
 * The user has to add or fix the connection the provider's pipeline names before this model can answer:
 * the run was refused for it ('missing'), or the provider refused its key ('rejected').
 */
export interface KeyTrouble {
	readonly state: 'missing' | 'rejected';
	/** The provider, as the user knows it ("Anthropic"). */
	readonly provider: string;
	/** The provider's chat node (`rocketride.llm_anthropic`): the connection screen opens on that node's choices. */
	readonly service: string;
	/** The connection type its node takes. */
	readonly type: string;
	/** The name its pipeline gives the connection. */
	readonly name: string;
	/** Why, in the server's words: the refused node's sentence, or the provider's refusal of the key. */
	readonly text: string;
	/** The name finds a connection for the person (disabled, signed out, refused, or not allowing): it is fixed, not added. */
	readonly found: boolean;
}

/**
 * Why a model did not answer. It tells the session's send policy what it may do, not what
 * happened: the message is for the user, and the causes stay with the implementation.
 */
export class ModelFailure extends Error {
	/** One fresh try may fix it. */
	readonly retryable: boolean;
	/** The provider may have charged for it, so the meter keeps the reservation. */
	readonly billed: boolean;
	readonly key?: KeyTrouble;
	/** What a failed request still billed, when the engine reported it; the meter settles at that. */
	readonly tokens?: Tokens;

	constructor(message: string, o: { retryable: boolean; billed: boolean; key?: KeyTrouble; tokens?: Tokens }) {
		super(message);
		this.name = 'ModelFailure';
		this.retryable = o.retryable;
		this.billed = o.billed;
		if (o.key) this.key = o.key;
		if (o.tokens) this.tokens = o.tokens;
	}
}

/**
 * What the session sends: the conversation with its tools (native tool calling), or one text
 * question (the text adapter). Plain data; modelEngine.ts turns it into the client's Question.
 */
export type ModelRequest =
	| {
			readonly kind: 'turn';
			/** The system prompt, as Question.role and one addInstruction per section. */
			readonly system: { readonly role: string; readonly instructions: ReadonlyArray<{ title: string; text: string }> };
			/**
			 * The conversation as the Question's history, ending with the user's entry: earlier turns as text,
			 * each reply as the items the engine returned, and the entry after it holding the tool results as
			 * `toolResult` items.
			 */
			readonly history: readonly QuestionHistory[];
			readonly tools: readonly Tool[];
	  }
	| { readonly kind: 'text'; readonly spec: QuestionSpec };

/**
 * What came back, read out of the client's Answer. Failures are not here: they throw ModelFailure,
 * so the send policy reads one error type.
 */
export type ModelResponse =
	/**
	 * A native turn: the Answer's items in the model's order (text, tool calls, reasoning with its opaque
	 * state, and any type this version does not know), to send back exactly as they are, why it stopped,
	 * and the provider's tokens when the engine gave them.
	 */
	| { readonly kind: 'turn'; readonly items: readonly Item[]; readonly stop: StopReason; readonly tokens?: Tokens }
	/** A text question's answer, and the provider's tokens when the engine gave them (an engine before the response node's `tokens` key gives none). */
	| { readonly kind: 'text'; readonly text: string; readonly tokens?: Tokens }
	/** The node has no native tool calling (`tools_unsupported`). The engine decides that before any provider call, so it is never billed. */
	| { readonly kind: 'unsupported' };

/**
 * Sends one request and resolves with what came back, or rejects with a ModelFailure.
 *
 * @param o.fresh - Do not reuse whatever served the last send. Passed only when retrying a retryable failure.
 */
export type ModelSend = (request: ModelRequest, o?: { fresh?: boolean }) => Promise<ModelResponse>;

/** One turn's model. The session knows nothing else about what is behind it. */
export interface ChatModel {
	/** The model, as the turn's record names it. */
	readonly name: string;
	readonly send: ModelSend;
}

// =============================================================================
// THE PROVIDERS
// =============================================================================

/** A model the picker offers: its id, as its node's `model` field names it, and its title there. */
export interface ModelOffer {
	readonly model: string;
	readonly title: string;
}

/**
 * A provider's models in its node's order, and the one it starts on: its node's default. The models
 * its node marks deprecated are apart: a conversation saved on one keeps it, and none is offered for
 * a new choice.
 */
export interface ModelList {
	readonly offers: readonly ModelOffer[];
	/** The models its node still lists but marks deprecated, in its node's order. */
	readonly retired: readonly ModelOffer[];
	readonly default: string;
}

/**
 * The models a provider takes: the ones its node lists, current and retired apart, with the one it
 * starts on, or any name the user types (OpenAI-compatible, whose server is the user's own).
 */
export type ProviderModels = ({ readonly kind: 'listed' } & ModelList) | { readonly kind: 'typed' };

/** An LLM provider the agent can ask: a chat node that takes a connection, as the engine describes it. */
export interface Provider {
	readonly id: ProviderId;
	/** Its chat node's service (`rocketride.llm_anthropic`): the connection screen opens on that node's choices. */
	readonly service: string;
	/** As the user knows it ("Anthropic"): its node's title. */
	readonly title: string;
	/** The credential type of the connections it runs on. */
	readonly credentialType: string;
	/** The credential modes of that type its node takes (its credentials block's `credentialModes`, Gemini's `apiKey`); absent: every one. */
	readonly credentialModes?: readonly string[];
	readonly models: ProviderModels;
}

/** Whether the provider (or media node) offers the model for a new choice: one its node lists and does not mark deprecated. */
export function offersModel(provider: Pick<Provider, 'models'>, model: string): boolean {
	return provider.models.kind === 'listed' && provider.models.offers.some((offer) => offer.model === model);
}

/** Whether the provider's (or media node's) node lists the model, marked deprecated or not, as telemetry needs: a typed name is the user's own text. */
export function listsModel(provider: Pick<Provider, 'models'>, model: string): boolean {
	return offersModel(provider, model) || (provider.models.kind === 'listed' && provider.models.retired.some((offer) => offer.model === model));
}

/**
 * The model a turn asks: the conversation's own when its provider shows and its node lists it, marked
 * deprecated or not (a conversation saved on a model keeps it); else the user's last pick when its
 * provider shows and offers it (a model its node marks deprecated is never where a conversation
 * starts). Either is taken whether or not its connection can serve it now: the turn then stops on that
 * provider's connection card, and never moves to another provider. Else, among the providers whose
 * connection can serve, DEFAULT_PROVIDER at its node's default, else the first that lists models, at
 * its node's default. A model its node no longer lists at all is not taken, so a conversation that
 * stored one moves on.
 *
 * @param providers - The providers the user sees, in the picker's order.
 * @param wanted - The conversation's own model, then the user's last pick; either may be unset.
 * @param ready - The providers whose connection can serve now, where a turn with nothing wanted starts; all by default.
 * @returns The model, or undefined when nothing is wanted and no ready provider lists models.
 */
export function modelAmong(providers: readonly Provider[], wanted: readonly [ModelChoice | undefined, ModelChoice | undefined], ready: readonly Provider[] = providers): ModelChoice | undefined {
	const [own, last] = wanted;
	const takes = (choice: ModelChoice | undefined, keeps: (provider: Provider, model: string) => boolean): choice is ModelChoice =>
		choice !== undefined && providers.some((provider) => provider.id === choice.provider && (provider.models.kind === 'typed' || keeps(provider, choice.model)));
	const taken = takes(own, listsModel) ? own : takes(last, offersModel) ? last : undefined;
	if (taken) return taken;
	const listing = ready.filter(({ models }) => models.kind === 'listed');
	const start = listing.find(({ id }) => id === DEFAULT_PROVIDER) ?? listing[0];
	return start?.models.kind === 'listed' ? { provider: start.id, model: start.models.default } : undefined;
}

/** The connection a provider's pipeline name finds for the user. */
export interface OfferConnection {
	/** The connection's id. */
	readonly id: string;
	/** Its name, as its owner wrote it. */
	readonly name: string;
	/** Whose it is, in the server's words: `yours`, `your team's` or `the organization's`. */
	readonly whose: string;
	/** Whether a run can use it now: active and served as saved. */
	readonly ready: boolean;
}

/** What the model menu shows of a provider. */
export interface ProviderOffer extends Provider {
	/** The name its pipeline gives its connection: the type's standard name, with the title of the one credential mode its node takes (`Google API key`). */
	readonly connectionName: string;
	/** The connection that name finds for the user, or null when none is available to them. */
	readonly connection: OfferConnection | null;
	/**
	 * The menu's line for it: `<name> · <whose>`, with why in brackets when the connection cannot serve
	 * (`(disabled)`), or `No <Label> connection`.
	 */
	readonly connectionText: string;
	/** Its connection type's display name ("Mistral AI"), or the type's id when the types do not list it. */
	readonly typeLabel: string;
}

// =============================================================================
// THE MEDIA NODES
// =============================================================================

/** What a media node generates: its lane, and the type of the items its answer holds. */
export type MediaKind = 'image' | 'audio' | 'video';

/** Every media kind, in the order the media menu shows them. */
export const MEDIA_KINDS: readonly MediaKind[] = ['image', 'audio', 'video'];

/** One item of each kind, as a sentence names it ("an image"). */
export const MEDIA_NOUNS: Readonly<Record<MediaKind, string>> = { image: 'an image', audio: 'an audio clip', video: 'a video' };

/**
 * A node that generates one kind of media, as the engine describes it: its questions lane gives answers
 * and the lane of its kind. Its own `model` field lists its models, as a provider's chat node lists its.
 */
export interface MediaNode {
	/** Its service (`rocketride.image_generate_gemini`); its published pipeline is named after it. */
	readonly service: string;
	readonly kind: MediaKind;
	/** As the user knows it ("Gemini Images"): its node's title. */
	readonly title: string;
	/** The credential type of the connection it runs on; absent for a node that takes none (a model the engine runs itself). */
	readonly credentialType?: string;
	/** The credential modes of that type its node takes (its credentials block's `credentialModes`, Gemini Speech's `apiKey`); absent: every one. */
	readonly credentialModes?: readonly string[];
	readonly models: ProviderModels;
}

/** Which node and model one kind of media is generated with: the person's setting for the kind. */
export interface MediaChoice {
	/** The media node's service. */
	readonly service: string;
	/** The model as its node's `model` field names it. */
	readonly model: string;
}

/**
 * The person's media settings, by kind, the same in every chat: the node and model they chose for it. A kind
 * with none is off (the panel's Disabled): nothing is generated until they choose one, and the agent asks.
 */
export type MediaSettings = Readonly<Partial<Record<MediaKind, MediaChoice>>>;

/** Each media kind as a sentence names all of it (the leave-off button, the agent's ask). */
export const MEDIA_TITLES: Readonly<Record<MediaKind, string>> = { image: 'Images', audio: 'Audio', video: 'Video' };

/** A model of each media kind, as a sentence names one (the agent's ask, the reply once one is chosen). */
export const MEDIA_MODEL_NOUNS: Readonly<Record<MediaKind, string>> = { image: 'an image model', audio: 'an audio model', video: 'a video model' };

/**
 * A kind's setting as it is stored: `<service>/<model>` (a service holds no slash, so the first one splits them).
 *
 * @param setting - The node and model.
 * @returns Its stored text.
 */
export function mediaSettingText(setting: MediaChoice): string {
	return `${setting.service}/${setting.model}`;
}

/**
 * Reads a kind's stored setting (mediaSettingText). Anything else, the empty default included, is no setting:
 * the kind is off; whether the engine still has that node and model is mediaAmong's to tell.
 *
 * @param raw - The stored value.
 * @returns The setting, or undefined for none.
 */
export function parseMediaSetting(raw: unknown): MediaChoice | undefined {
	if (typeof raw !== 'string') return undefined;
	const at = raw.indexOf('/');
	return at > 0 && at < raw.length - 1 ? { service: raw.slice(0, at), model: raw.slice(at + 1) } : undefined;
}

/** What the media menu shows of a node. */
export interface MediaOffer extends MediaNode {
	/** The name its pipeline gives its connection: the type's standard name, with the title of the one credential mode its node takes (`Google API key`); absent for a node that takes none. */
	readonly connectionName?: string;
	/** The connection that name finds for the user; null when none is available to them, or the node takes none. */
	readonly connection: OfferConnection | null;
	/** The menu's line for it: a provider's line (ProviderOffer.connectionText), or that it takes no connection. */
	readonly connectionText: string;
}

/** Whether a call can run on a media node now: it takes no connection, or the one its pipeline's name finds can serve. */
export function mediaReady(offer: MediaOffer): boolean {
	return offer.credentialType === undefined || offer.connection?.ready === true;
}

/**
 * The node and model a kind of media is generated with: the person's setting while a node of that kind shows and
 * lists its model, marked deprecated or not, whether or not its connection can serve now (the agent then asks
 * the person to fix it, and never moves to another node). Nothing is picked for the person: a kind with no
 * setting, or one whose node or model the engine no longer has, is off until they choose.
 *
 * @param offers - The media nodes the user sees, by title.
 * @param kind - The kind to generate.
 * @param wanted - The person's setting for the kind, if any.
 * @returns The node and model, or undefined when the kind is off.
 */
export function mediaAmong(offers: readonly MediaOffer[], kind: MediaKind, wanted: MediaChoice | undefined): MediaChoice | undefined {
	if (!wanted) return undefined;
	return offers.some((offer) => offer.kind === kind && offer.service === wanted.service && (offer.models.kind === 'typed' || listsModel(offer, wanted.model))) ? wanted : undefined;
}
