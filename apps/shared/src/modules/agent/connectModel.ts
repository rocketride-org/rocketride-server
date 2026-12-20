// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL — a provider's first connection, from a start screen
// =============================================================================

/**
 * What a start screen needs to connect a model provider in one step, with no trip to Settings: the
 * providers in the order it offers them, which ones take only an API key (and in which field), and
 * the connect itself. A connection the server holds is not used until it is chosen for the
 * provider's agent, so connecting is: add the connection, test it where a test exists, choose it for
 * the agent at the person's own level, check the key with one tiny request where the server's test
 * cannot say, and make that provider's default model the conversation's. A step that fails undoes
 * the connection it added, so nothing is left half done without saying so.
 */

import { flattenLeaves } from 'shell';
import type { ConnectionLevel, CredentialTypeInfo, RocketRideClient, ServiceProperty } from 'rocketride';

import type { ModelChoice, Provider, ProviderId } from './model';
import { checkKey, chooseForAgent, forgetChoice } from './modelEngine';
import { messageOf } from './toolkits/common';

// =============================================================================
// THE PROVIDERS, IN ORDER
// =============================================================================

/** The providers a start screen shows first, as tiles, in this order, when the engine has them. */
export const FEATURED_PROVIDERS: readonly ProviderId[] = ['anthropic', 'openai', 'gemini', 'deepseek'];

/**
 * The providers as a start screen offers them: the featured ones the engine has, in their order, then
 * the rest by title, with any that takes a typed model name (OpenAI-compatible) last.
 *
 * @param providers - Every provider the engine has.
 */
export function providerMenu(providers: readonly Provider[]): { featured: Provider[]; more: Provider[] } {
	const featured = FEATURED_PROVIDERS.flatMap((id) => providers.filter((provider) => provider.id === id));
	const more = providers.filter((provider) => !FEATURED_PROVIDERS.includes(provider.id)).sort((a, b) => Number(a.models.kind === 'typed') - Number(b.models.kind === 'typed') || a.title.localeCompare(b.title));
	return { featured, more };
}

// =============================================================================
// THE KEY FIELD
// =============================================================================

/** Whether a field offers a choice of more than one value (a region, an endpoint): its `enum`, as a list or by key. */
function offersChoice(property: ServiceProperty): boolean {
	const choices: unknown = (property as Record<string, unknown>).enum;
	if (Array.isArray(choices)) return choices.length > 1;
	return !!choices && typeof choices === 'object' && Object.keys(choices).length > 1;
}

/**
 * The one field a connection of this type takes its key in, when a key is all it takes: exactly one
 * secret field, reachable without a choice, no other field that must be filled, and no field that
 * offers a choice (a region): left on its default, a key for another region would be refused. A type
 * that signs in, or needs a URL, a region or anything else, has none, and is set up in Agent Connections.
 *
 * @param type - The credential type, as `credentials.types()` serves it.
 * @returns The secret field's path, or undefined.
 */
export function keyFieldOf(type: CredentialTypeInfo | undefined): string | undefined {
	if (!type) return undefined;
	const leaves = flattenLeaves(type.fields as unknown as ServiceProperty[]);
	const flagged = (property: ServiceProperty, flag: string): boolean => (property as Record<string, unknown>)[flag] === true;
	if (leaves.some(({ property }) => property.type === 'oauth2')) return undefined;
	const secrets = leaves.filter(({ property }) => flagged(property, 'secret'));
	if (secrets.length !== 1 || secrets[0].under.length > 0) return undefined;
	const others = leaves.filter((leaf) => leaf !== secrets[0]);
	if (others.some(({ property }) => flagged(property, 'required') && (property.default === undefined || property.default === ''))) return undefined;
	if (others.some(({ property }) => offersChoice(property))) return undefined;
	return secrets[0].path;
}

/**
 * The key field of each provider a start screen can connect with a key alone: one that lists its
 * models (so a default model is there to start on) and whose type takes only a key.
 *
 * @param c - The client.
 * @param providers - Every provider the engine has.
 * @returns The field's path, by provider; null when the types cannot be read. Never rejects.
 */
export async function readKeyFields(c: RocketRideClient, providers: readonly Provider[]): Promise<Map<ProviderId, string> | null> {
	let types: CredentialTypeInfo[];
	try {
		types = await c.credentials.types();
	} catch (err) {
		console.log(`[agent] could not read the connection types: ${messageOf(err)}`);
		return null;
	}
	const fields = new Map<ProviderId, string>();
	for (const provider of providers) {
		if (provider.models.kind !== 'listed') continue;
		const field = keyFieldOf(types.find((type) => type.type === provider.credentialType));
		if (field) fields.set(provider.id, field);
	}
	return fields;
}

// =============================================================================
// THE NAME
// =============================================================================

/** The longest name the keyring takes. */
const NAME_MAX = 64;

/**
 * A name for a new connection the keyring takes (1 to 64 letters, digits, `-` or `_`) that none of
 * the person's own connections has: the type's own (`anthropic`), else the first free `anthropic-2`,
 * `anthropic-3`, and so on.
 *
 * @param type - The credential type.
 * @param taken - The names of the person's own connections.
 */
export function connectionName(type: string, taken: Iterable<string>): string {
	const base =
		type
			.replace(/[^A-Za-z0-9_-]+/g, '-')
			.replace(/^-+|-+$/g, '')
			.slice(0, NAME_MAX - 4) || 'model';
	const names = new Set([...taken].map((name) => name.toLowerCase()));
	if (!names.has(base.toLowerCase())) return base;
	for (let n = 2; ; n++) {
		const name = `${base}-${n}`;
		if (!names.has(name.toLowerCase())) return name;
	}
}

// =============================================================================
// THE CONNECT
// =============================================================================

/** How a connect ended: the provider is ready, or why not, in words the person reads. */
export type ConnectResult = { ok: true } | { ok: false; message: string };

/** A message for the person: the cause as one sentence, ending in a full stop. */
function sentence(err: unknown): string {
	const text = messageOf(err).trim();
	return /[.!?]$/.test(text) ? text : `${text}.`;
}

/** What the person reads when the server never answered (the connection dropped, or the request timed out). */
export const NO_ANSWER = 'The server did not answer. Check your connection and try again.';

/** Why a request failed, for the person: the server's own refusal, or that it never answered. */
function causeOf(err: unknown): string {
	return answered(err) ? sentence(err) : NO_ANSWER;
}

/**
 * Whether a refused create was refused for its name: another connection took it since the names were read.
 *
 * @param err - What create threw.
 */
function nameTaken(err: unknown): boolean {
	const text = messageOf(err);
	return /name/i.test(text) && /exist|taken|already|in use|unique|duplicate/i.test(text);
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
 * Connects a provider with an API key: adds a connection of its type for the person, tests it where
 * the server has a test, chooses it for the provider's agent at the person's own level, checks the key
 * with one tiny request when the test could not say (checkKey), then sets the provider's default model.
 * A refused test, choice or check removes the connection again; when that removal fails too, the
 * message says where the key was saved. A save whose answer was lost (the connection dropped) looks
 * for the connection it may have added and removes it. No message ever holds the key.
 *
 * @param c - The client.
 * @param provider - A provider that lists its models.
 * @param keyField - Its type's key field (keyFieldOf).
 * @param key - The key as typed; it is trimmed.
 * @param setModel - Sets the conversation's model, once the provider is ready.
 */
export async function connectProvider(c: RocketRideClient, provider: Provider, keyField: string, key: string, setModel: (choice: ModelChoice) => void): Promise<ConnectResult> {
	const secret = key.trim();
	const result = await connectSteps(c, provider, keyField, secret, setModel);
	return result.ok ? result : { ok: false, message: withoutKey(result.message, secret) };
}

/** connectProvider's steps, on the trimmed key. */
async function connectSteps(c: RocketRideClient, provider: Provider, keyField: string, secret: string, setModel: (choice: ModelChoice) => void): Promise<ConnectResult> {
	const { title } = provider;
	if (provider.models.kind !== 'listed') return { ok: false, message: `${title} needs a model name. Set it up in Agent Connections.` };
	if (!secret) return { ok: false, message: `Enter your ${title} API key.` };

	// step: add the connection under a name none of the person's own has, once more if another took it meanwhile
	let created: { id: string; name: string } | undefined;
	// step: the name a create was last sent with, and the ids the person had before it, to find a save whose answer was lost
	let tried: string | undefined;
	let before: ReadonlySet<string> = new Set();
	try {
		const own = await c.credentials.list({ scope: 'user' });
		before = new Set(own.map((connection) => connection.id));
		const taken = own.map((connection) => connection.name);
		for (let attempt = 0; !created; attempt++) {
			const name = connectionName(provider.credentialType, taken);
			tried = name;
			try {
				const summary = await c.credentials.create({ type: provider.credentialType, scope: 'user', name, fields: {}, secretFields: { [keyField]: secret } });
				created = { id: summary.id, name: summary.name || name };
			} catch (err) {
				if (attempt > 0 || !nameTaken(err)) throw err;
				taken.push(name);
			}
		}
	} catch (err) {
		// step: a refusal the server answered saved nothing; a lost answer may have saved the key all the same
		const lost = tried !== undefined && !answered(err) ? await lostSave(c, provider.credentialType, tried, before) : '';
		return { ok: false, message: `Could not save your ${title} key. ${causeOf(err)}${lost}` };
	}

	const added = created;
	/** Removes the connection this connect added, after a later step failed, and says what happened. */
	const undo = async (why: string): Promise<ConnectResult> => {
		try {
			await c.credentials.delete(added.id);
			return { ok: false, message: why };
		} catch {
			return { ok: false, message: `${why} Your key is saved as "${added.name}" in Agent Connections.` };
		}
	};

	// step: a server with a test for the type says whether the provider takes the key; with none (or an older one that cannot), the key check below does
	let tested = false;
	try {
		const test = await c.credentials.test(added.id);
		if (test.available !== false && !test.ok) return await undo(`${title} did not accept this key.${test.message ? ` ${sentence(test.message)}` : ''} Check the key and try again.`);
		tested = test.available !== false;
	} catch {
		// step: no test to run: the key check below asks the provider
	}

	try {
		await chooseForAgent(c, provider.id, added.id);
	} catch (err) {
		return await undo(`Could not set up ${title} for the agent. ${answered(err) ? `${sentence(err)} Try again.` : NO_ANSWER}`);
	}

	// step: with no test to say, one tiny request on the provider's pipeline does: a refused key is caught
	// here, while the key field is still on screen, and never takes the person's first prompt with it
	if (!tested) {
		const checked = await checkKey(c, provider);
		if (checked === 'refused') {
			forgetChoice(c, provider.id);
			return await undo(`${title} did not accept this key. Check the key and try again.`);
		}
	}
	setModel({ provider: provider.id, model: provider.models.default });
	return { ok: true };
}

/** Whether the server answered the failed request (a refusal it sent), not the connection losing it on the way. */
function answered(err: unknown): boolean {
	return typeof err === 'object' && err !== null && 'dapResult' in err;
}

/**
 * After a save that failed: when its answer was lost (the connection dropped, or the request timed
 * out), the server may have saved the key all the same. A new connection of the type under the name
 * sent is that save, and is removed. What the person is told: nothing more when nothing was left,
 * else where the key may be.
 */
async function lostSave(c: RocketRideClient, type: string, name: string, before: ReadonlySet<string>): Promise<string> {
	let orphan: { id: string } | undefined;
	try {
		const own = await c.credentials.list({ scope: 'user' });
		orphan = own.find((connection) => !before.has(connection.id) && connection.type === type && connection.name === name);
	} catch {
		return ` Your key may have been saved as "${name}" in Agent Connections.`;
	}
	if (!orphan) return '';
	try {
		await c.credentials.delete(orphan.id);
		return '';
	} catch {
		return ` Your key may have been saved as "${name}" in Agent Connections.`;
	}
}

/**
 * Chooses a connection of a provider's type for its agent, the person's own unless a level is given
 * (the workspace's or the home team's, which an admin of it chooses for everyone there without a
 * choice of their own), then sets the provider's default model (a provider that takes a typed name
 * keeps the conversation's model).
 *
 * @param c - The client.
 * @param provider - The provider.
 * @param connectionId - A connection of its type, at `level`'s scope.
 * @param setModel - Sets the conversation's model, once the provider is ready.
 * @param level - The level the choice is made at; the person's own by default.
 */
export async function chooseConnection(c: RocketRideClient, provider: Provider, connectionId: string, setModel: (choice: ModelChoice) => void, level: ConnectionLevel = { kind: 'user' }): Promise<ConnectResult> {
	try {
		await chooseForAgent(c, provider.id, connectionId, level);
	} catch (err) {
		return { ok: false, message: `Could not set up ${provider.title} for the agent. ${answered(err) ? `${sentence(err)} Try again.` : NO_ANSWER}` };
	}
	if (provider.models.kind === 'listed') setModel({ provider: provider.id, model: provider.models.default });
	return { ok: true };
}
