// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL — the providers in a start screen's order, what a key alone connects, and what a failed key says
// =============================================================================

/**
 * What the model panel needs to connect a model provider or a media node without a trip to Settings, beside
 * the shell's keyFieldOf and addKeyConnection: the providers in the order it offers them, which ones a key
 * alone connects, and what the person reads when a key could not be saved. A provider's pipeline names its connection by the type's standard name
 * (with the title of the one credential mode its node takes, for a type with modes: `Google API key`),
 * so a key saved as the person's own connection under that name is all a provider needs.
 */

import { keyFieldOf } from 'shell';
import type { IConnectionType } from 'shell';
import type { MediaNode, MediaOffer, Provider, ProviderId } from './model';
import { messageOf } from './toolkits/common';

// =============================================================================
// THE PROVIDERS, IN ORDER
// =============================================================================

/** The providers a start screen shows first, in this order, when the engine has them. */
export const FEATURED_PROVIDERS: readonly ProviderId[] = ['anthropic', 'openai', 'gemini', 'deepseek'];

/**
 * The providers as a start screen offers them: the featured ones the engine has, in their order, then
 * the rest by title, with any that takes a typed model name (OpenAI-compatible) last.
 */
export function providerMenu<P extends Provider>(providers: readonly P[]): { featured: P[]; more: P[] } {
	const featured = FEATURED_PROVIDERS.flatMap((id) => providers.filter((provider) => provider.id === id));
	const more = providers.filter((provider) => !FEATURED_PROVIDERS.includes(provider.id)).sort((a, b) => Number(a.models.kind === 'typed') - Number(b.models.kind === 'typed') || a.title.localeCompare(b.title));
	return { featured, more };
}

/** What Builder mode calls a node whose own title says more than the provider's name, by service. */
const BUILDER_TITLES: Readonly<Record<string, string>> = {
	'rocketride.llm_deepseek': 'DeepSeek',
	'rocketride.image_generate_gemini': 'Gemini',
	'rocketride.image_generate_openai': 'OpenAI',
	'rocketride.audio_generate_gemini': 'Gemini',
	'rocketride.video_generate_gemini': 'Gemini',
};

/** A provider or media node under its Builder name; the same object when that is its own title. */
function builderNamed<N extends { readonly service: string; readonly title: string }>(node: N): N {
	const title = BUILDER_TITLES[node.service] ?? node.title;
	return title === node.title ? node : { ...node, title };
}

/** The model Builder mode starts a provider on, where it is not the node's own default (which every pipeline on the canvas starts on too). */
const BUILDER_MODELS: Readonly<Record<ProviderId, string>> = { anthropic: 'claude-opus-5-6' };

/**
 * A provider as Builder mode starts it: on Builder's own model for it, listed first, when the provider offers that
 * model; else the same object, on its node's default.
 */
export function builderStart<P extends Provider>(provider: P): P {
	const { models } = provider;
	if (models.kind !== 'listed') return provider;
	const start = models.offers.find(({ model }) => model === BUILDER_MODELS[provider.id]);
	if (!start) return provider;
	return { ...provider, models: { ...models, offers: [start, ...models.offers.filter((offer) => offer !== start)], default: start.model } };
}

/**
 * The chat providers Builder mode offers: the featured ones, the only ones its agent's native tool calling is
 * tested on, and the one in use when it is another, so a choice made elsewhere still shows and still runs. Each
 * starts on Builder's model for it (builderStart).
 *
 * @param providers - Every provider the engine has.
 * @param current - The provider of the model a turn would ask, when there is one.
 */
export function builderProviders<P extends Provider>(providers: readonly P[], current: ProviderId | undefined): P[] {
	const { featured, more } = providerMenu(providers);
	return [...featured, ...more.filter((provider) => provider.id === current)].map((provider) => builderStart(builderNamed(provider)));
}

/** The media nodes as Builder mode names them: the kind is said above them, so a provider's node goes by the provider's name. */
export function builderMedia(media: readonly MediaOffer[]): MediaOffer[] {
	return media.map(builderNamed);
}

// =============================================================================
// WHAT A KEY ALONE CONNECTS
// =============================================================================

/**
 * The connection type a key alone connects a provider or a media node with: the node lists its models (so a
 * default model is there to start on) and its type takes only a key (the shell's keyFieldOf, which also needs
 * the type's standard name, the name the node's pipeline gives its connection), in the one credential mode
 * its node takes for a type with modes.
 *
 * @param node - The chat provider or media node.
 * @param types - The connection types, as `useConnections()` gives them.
 * @returns The type; undefined when the node takes no connection, or its connection needs more than a key.
 */
export function keyTypeOf(node: Pick<MediaNode, 'credentialType' | 'credentialModes' | 'models'>, types: readonly IConnectionType[]): IConnectionType | undefined {
	if (node.models.kind !== 'listed' || node.credentialType === undefined) return undefined;
	const type = types.find((candidate) => candidate.type === node.credentialType);
	return type && keyFieldOf(type, node.credentialModes) !== null ? type : undefined;
}

// =============================================================================
// A KEY THAT WAS NOT SAVED
// =============================================================================

/** A message for the person: the cause as one sentence, ending in a full stop. */
function sentence(err: unknown): string {
	const text = messageOf(err).trim();
	return /[.!?]$/.test(text) ? text : `${text}.`;
}

/** What the person reads when the server never answered (the connection dropped, or the request timed out). */
export const NO_ANSWER = 'The server did not answer. Check your connection and try again.';

/** Whether the server answered the failed request (a refusal it sent), not the connection losing it on the way. */
function answered(err: unknown): boolean {
	return typeof err === 'object' && err !== null && 'dapResult' in err;
}

/** A key this long or longer is taken out of any message the person reads (a shorter one would match ordinary words). */
const KEY_SHOWN_MIN = 6;

/**
 * A message with the key taken out, in case a server's error repeats what it was sent.
 *
 * @param message - The message.
 * @param secret - The key, trimmed.
 */
export function withoutKey(message: string, secret: string): string {
	return secret.length < KEY_SHOWN_MIN ? message : message.split(secret).join('[your key]');
}

/**
 * What the person reads when a key could not be saved as their connection: the server's own refusal, or
 * that it never answered, in which case the key may have been saved all the same. It never holds the key.
 *
 * @param title - The provider, as the person knows it.
 * @param err - Why the save failed.
 * @param key - The key as typed.
 */
export function keyNotSavedText(title: string, err: unknown, key: string): string {
	const cause = answered(err) ? sentence(err) : `${NO_ANSWER} Your key may have been saved in Agent Connections.`;
	return withoutKey(`Could not save your ${title} key. ${cause}`, key.trim());
}
