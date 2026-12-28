// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL — the providers in a start screen's order, and what a failed key says
// =============================================================================

/**
 * What a start screen needs to connect a model provider without a trip to Settings, beside the shell's
 * keyFieldOf and addKeyConnection: the providers in the order it offers them, and what the person reads
 * when a key could not be saved. A provider's pipeline names its connection by the type's standard name
 * (with the title of the one credential mode its node takes, for a type with modes: `Google API key`),
 * so a key saved as the person's own connection under that name is all a provider needs.
 */

import type { Provider, ProviderId } from './model';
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
