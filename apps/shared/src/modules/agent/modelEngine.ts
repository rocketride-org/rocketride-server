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
// MODEL ENGINE — a model call on the provider's published pipeline, one submit() per send
// =============================================================================

/**
 * The one implementation of the seam in model.ts. Each provider's models are its node's, read from
 * the node's definition as the engine serves it. RocketRide publishes one pipeline per provider
 * (`rocketride.rocket-agent-<provider>`: webhook source, the provider's node, answers), and every
 * send names it with the model as a per-call parameter. The key is never in code or in the browser:
 * the node holds none. Its config names its connection by the type's standard name (`"connection":
 * "Anthropic"`; for a node that takes one credential mode of a type with modes, the standard name with that
 * mode's title, `"Google API key"`, the shell's `connectionNameFor`), and the server finds that name as the
 * caller's own connection, else their home team's, else their organization's.
 */

import { Answer, Question } from 'rocketride';
import type { AnswerError, CredentialRecord, CredentialTypeInfo, MissingCredential, PIPELINE_RESULT, RocketRideClient, ServiceDefinition, ServiceProperty, ServiceSummary, SUBMIT_RESULT } from 'rocketride';
import { connectionNameFor } from 'shell';

import { isAuthRequiredRefusal, isConsentReason, missingNodesOf, refusalDialogOf } from '../../tools/pipelines/authRequired';
import { usedConnection, whoseOf } from './connections';
import { listsModel, ModelFailure, modelAmong, modelSetting, type ChatModel, type KeyTrouble, type ModelChoice, type ModelOffer, type ModelRequest, type ModelResponse, type OfferConnection, type Provider, type ProviderId, type ProviderModels, type ProviderOffer } from './model';
import { messageOf, NOT_CONNECTED_MESSAGE, type ClientGetter } from './toolkits/common';
import { readTokens, type Tokens } from './usage';

// =============================================================================
// THE PROVIDERS
// =============================================================================

/** A provider's node is `rocketride.llm_<provider id>`. */
const SERVICE_PREFIX = 'rocketride.llm_';

/**
 * The credential type of a provider's node, read from its summary in the services list: a chat node
 * (an LLM whose questions lane gives answers) named `rocketride.llm_*` that declares a credential type. A node
 * that still takes its key in its config declares none, and joins once it takes a connection.
 *
 * @returns The credential type, or undefined when the node is not a provider's.
 */
function providerCredentialOf(name: string, summary: ServiceSummary): string | undefined {
	const chats = name.startsWith(SERVICE_PREFIX) && summary.classType?.includes('llm') && summary.lanes?.questions?.includes('answers');
	const credentialType = summary.credentials?.type;
	return chats && typeof credentialType === 'string' && credentialType !== '' ? credentialType : undefined;
}

/** The names of the providers' nodes among the engine's service summaries: the nodes whose full definitions are read. */
function providerNodesOf(services: Readonly<Record<string, ServiceSummary>>): string[] {
	return Object.entries(services).flatMap(([name, summary]) => (providerCredentialOf(name, summary) ? [name] : []));
}

/**
 * The providers, by title: each provider's node of the services list (`summaries`) whose full
 * definition was read (`definitions`), with the models its `model` property offers (modelsOf). A
 * node whose definition is missing is left out. The services list holds no properties, so the
 * models come from each node's full definition, the one `getService(name)` serves the pipeline
 * editor's configure panel too.
 *
 * @param summaries - The services list, as `getServices()` serves it.
 * @param definitions - The full definitions of the providers' nodes, by name, as `getService(name)` serves each.
 */
export function providersOf(summaries: Readonly<Record<string, ServiceSummary>>, definitions: Readonly<Record<string, ServiceDefinition>>): Provider[] {
	return Object.entries(summaries)
		.flatMap(([name, summary]) => {
			const definition = Object.hasOwn(definitions, name) ? definitions[name] : undefined;
			const provider = definition && providerOf(name, summary, definition);
			return provider ? [provider] : [];
		})
		.sort((a, b) => a.title.localeCompare(b.title));
}

function providerOf(name: string, summary: ServiceSummary, definition: ServiceDefinition): Provider | undefined {
	const credentialType = providerCredentialOf(name, summary);
	if (!credentialType) return undefined;
	const id = name.slice(SERVICE_PREFIX.length);
	const field = definition.properties?.find((property) => property.name === 'model');
	const models = modelsOf(field);
	// The modes its node takes, as its definition (else its summary) carries them
	const modes = definition.credentials?.credentialModes ?? summary.credentials?.credentialModes;
	return models && { id, service: name, title: summary.title || name, credentialType, ...(modes && modes.length > 0 ? { credentialModes: modes } : {}), models };
}

/** The model selector's branch for an id the node does not list (tools/sync_models patcher.py CUSTOM_BRANCH): no model of its own. */
const CUSTOM_BRANCH = 'custom';

/**
 * A node's `model` field's models, as its services.json lists them. A selector (an `enum` object
 * keyed by model id, each branch with its `title`) offers each branch in the node's order but the
 * `custom` one and those the node flags `"deprecated": true`, which it keeps apart as retired (a
 * conversation saved on one keeps it), and starts on the field's `default`, or on the first offered
 * when the default is not offered. A plain text field takes any name. Anything else, or a selector
 * that offers nothing, is no provider's.
 */
function modelsOf(field: ServiceProperty | undefined): ProviderModels | undefined {
	if (!field) return undefined;
	const { enum: choices, default: fallback } = field;
	if (choices === undefined) return field.type === 'string' ? { kind: 'typed' } : undefined;
	if (!choices || typeof choices !== 'object' || Array.isArray(choices)) return undefined;
	const offers: ModelOffer[] = [];
	const retired: ModelOffer[] = [];
	for (const [model, branch] of Object.entries(choices as Record<string, unknown>)) {
		if (model === CUSTOM_BRANCH) continue;
		if (!branch || typeof branch !== 'object') {
			offers.push({ model, title: model });
			continue;
		}
		const title: unknown = 'title' in branch ? branch.title : undefined;
		const offer = { model, title: typeof title === 'string' && title !== '' ? title : model };
		((branch as { deprecated?: unknown }).deprecated === true ? retired : offers).push(offer);
	}
	if (offers.length === 0) return undefined;
	const start = typeof fallback === 'string' && offers.some(({ model }) => model === fallback) ? fallback : offers[0].model;
	return { kind: 'listed', offers, retired, default: start };
}

/** Each client's providers: read once, as the canvas reads its node list, since the engine's nodes do not change under a page. */
const providerReads = new WeakMap<RocketRideClient, Promise<ProviderRead>>();

/** One read of the engine's providers, the connection types, and the providers left out of it because their node could not be read. */
interface ProviderRead {
	readonly providers: readonly Provider[];
	readonly unread: readonly ProviderId[];
	/** The connection types, as `credentials.types()` serves them: each with its label and standard name. */
	readonly types: readonly CredentialTypeInfo[];
}

/** The connection a provider's pipeline names: its type and name. */
interface Named {
	readonly type: string;
	readonly name: string;
}

/** One node's full definition, by name, or undefined when it cannot be read: that provider alone is then left out. */
async function readDefinition(c: RocketRideClient, name: string): Promise<[string, ServiceDefinition] | undefined> {
	try {
		return [name, await c.getService(name)];
	} catch (err) {
		console.log(`[agent] could not read the ${name} node: ${messageOf(err)}`);
		return undefined;
	}
}

/**
 * The engine's providers: one read of the services list, then each provider's node's full definition,
 * read singly and in parallel, beside the connection types. A node whose definition cannot be read is
 * left out, and its provider is named in `unread`.
 */
async function readProviderList(c: RocketRideClient): Promise<ProviderRead> {
	const [{ services }, types] = await Promise.all([c.getServices(), c.credentials.types()]);
	const names = providerNodesOf(services);
	const read = await Promise.all(names.map((name) => readDefinition(c, name)));
	const definitions = read.filter((entry): entry is [string, ServiceDefinition] => entry !== undefined);
	const unread = names.filter((_, index) => read[index] === undefined).map((name) => name.slice(SERVICE_PREFIX.length));
	return { providers: providersOf(services, Object.fromEntries(definitions)), unread, types };
}

/**
 * The engine's providers, read once per client. A failed read is tried again on the next call, and so
 * is a read that left a provider out because its node's definition could not be read.
 */
function readProviderRead(c: RocketRideClient): Promise<ProviderRead> {
	let read = providerReads.get(c);
	if (!read) {
		read = readProviderList(c);
		providerReads.set(c, read);
		const forget = () => providerReads.delete(c);
		// A caller that fails before it awaits this read (its other reads throw first) must not
		// leave the read's own failure unhandled; a caller that does await it still gets it
		read.then(({ unread }) => unread.length === 0 || forget(), forget);
	}
	return read;
}


/**
 * The name a provider's pipeline gives its connection, and the name a key added for it is given: its type's
 * standard name, with the title of the one credential mode its node takes for a type with modes (`Google API
 * key`), as the shell's `connectionNameFor` derives it for both; undefined when the type has none.
 */
function connectionNameOf(provider: Provider, types: readonly CredentialTypeInfo[]): string | undefined {
	const type = types.find((candidate) => candidate.type === provider.credentialType);
	return (type && connectionNameFor(type, provider.credentialModes)) ?? undefined;
}

/** The type's display name, or its id when the types do not list it. */
function labelOf(type: string, types: readonly CredentialTypeInfo[]): string {
	return types.find((known) => known.type === type)?.label || type;
}

/** The connection a provider's pipeline name finds for the person. A run can use it when it is active and served as saved (no `problem`). */
function offerConnectionOf(row: CredentialRecord | undefined): OfferConnection | null {
	if (!row) return null;
	return { id: row.id, name: row.name, whose: whoseOf(row.scope), ready: row.status === 'active' && !row.problem };
}

/** Why a found connection cannot serve, in brackets for the menu's line; '' when it can. */
function notReadyText(row: CredentialRecord): string {
	if (row.status === 'disabled') return ' (disabled)';
	if (row.status === 'auth_required') return ' (needs signing in again)';
	return row.problem ? ` (${row.problem})` : '';
}

/**
 * A provider as the menu shows it: the connection its pipeline's name finds for the person, from the rows
 * `credentials.list()` gave. Undefined for a provider whose type has no standard name: its pipeline names none.
 */
function offerOf(provider: Provider, types: readonly CredentialTypeInfo[], rows: readonly CredentialRecord[]): ProviderOffer | undefined {
	const connectionName = connectionNameOf(provider, types);
	if (!connectionName) return undefined;
	// A connection of the name in a credential mode the provider's node does not take is not its connection
	const row = usedConnection(rows, provider.credentialType, connectionName, provider.credentialModes);
	const typeLabel = labelOf(provider.credentialType, types);
	const connectionText = row ? `${row.name} · ${whoseOf(row.scope)}${notReadyText(row)}` : `No ${typeLabel} connection`;
	return { ...provider, connectionName, connection: offerConnectionOf(row), connectionText, typeLabel };
}

/** The providers as the menu shows them, and those a turn may ask: whose connection can serve it. */
interface Reach {
	readonly all: readonly Provider[];
	readonly offers: readonly ProviderOffer[];
	readonly reachable: readonly ProviderOffer[];
	/** The providers `all` lacks because their node could not be read: the engine has them. */
	readonly unread: readonly ProviderId[];
}

/** One read of the engine's providers and the person's connections, or null when either cannot be read. The connections are read fresh, so one added since counts. */
async function readReach(c: RocketRideClient): Promise<Reach | null> {
	try {
		const [{ providers: all, unread, types }, rows] = await Promise.all([readProviderRead(c), c.credentials.list()]);
		const offers = all.flatMap((provider) => offerOf(provider, types, rows) ?? []);
		return { all, offers, reachable: offers.filter((offer) => offer.connection?.ready), unread };
	} catch (err) {
		console.log(`[agent] could not read the providers or connections: ${messageOf(err)}`);
		return null;
	}
}

/**
 * The model a turn asks, by the picker's rule (modelAmong), read fresh: the conversation's own while
 * its provider's node still lists it, marked deprecated or not, else the last pick while its node
 * offers it, its connection able to serve or not (a turn on one that cannot is refused there, and its
 * card says so); else the start among the providers whose connection can serve. When
 * nothing can be read, or nothing gives one, the conversation's own, else the last pick, and the turn
 * finds out.
 *
 * @param wanted - The conversation's own model, then the user's last pick; either may be unset.
 * @returns The model, undefined only when nothing gave one (no model of its own, no last pick, and no
 *   provider read), whether its provider lists it (telemetry names only those), and every provider as the
 *   model menu shows it, null when they could not be read. Never rejects.
 */
export async function turnModel(client: ClientGetter, wanted: readonly [ModelChoice | undefined, ModelChoice | undefined]): Promise<{ choice: ModelChoice | undefined; listed: boolean; offers: readonly ProviderOffer[] | null }> {
	const c = client();
	const reach = c ? await readReach(c) : null;
	const [own, last] = wanted;
	// A conversation's provider that is missing only because its node could not be read keeps the
	// conversation's model: the send reads again, and fails as retryable if the node is still unreadable
	const unread = reach !== null && own !== undefined && reach.unread.includes(own.provider);
	const choice = (!unread && reach && modelAmong(reach.offers, wanted, reach.reachable)) || own || last;
	const provider = choice ? reach?.all.find((p) => p.id === choice.provider) : undefined;
	return { choice, listed: choice !== undefined && provider !== undefined && listsModel(provider, choice.model), offers: reach?.offers ?? null };
}

// =============================================================================
// THE PIPELINE
// =============================================================================

/** The developer id RocketRide publishes its own pipelines under. */
const PUBLISHER = 'rocketride';

/** The published pipeline's source component. */
const SOURCE = 'webhook_1';

/**
 * The address a send names: the provider's published pipeline, `rocketride.rocket-agent-<provider>`,
 * published to the store (`@public`) so it resolves for every org, and its source. Its node names its
 * connection by the type's standard name, so the person's connection of that name serves every chat and
 * every model of the provider.
 */
function addressOf(provider: ProviderId): string {
	return `${PUBLISHER}.rocket-agent-${provider}.${SOURCE}`;
}

/** The provider's node in its published pipeline. */
function nodeIdOf(provider: ProviderId): string {
	return `llm_${provider}_1`;
}

/** What chat() sends a Question as; the webhook routes it to the questions lane. */
const QUESTION_MIMETYPE = 'application/rocketride-question';

/** The control each provider's pipeline last answered from, by address, so a fresh send can end it first. Page lifetime. */
const lastControl = new Map<string, string>();

/**
 * The models whose node refused a turn (`tools_unsupported`), by `provider/model`. Each is asked in
 * text for the rest of the page, so later turns skip the refusal's round trip. By model, not by
 * pipeline: every model of a provider shares one pipeline, and only some lack native tool calling.
 */
const textOnly = new Set<string>();

// =============================================================================
// THE FAILURES
// =============================================================================

/** The start of the answer the pipeline writes when the provider call failed (packages/ai/src/ai/common/llm_base.py:95). */
const LLM_ERROR_PREFIX = '**LLM error** — ';

/**
 * A provider's refusal of the key (the list in packages/ai/src/ai/common/chat.py:348, a malformed
 * key's wording, and the sentence a node gives a refused key, `<node>: <service> refused the key: …`,
 * packages/ai/src/ai/common/provider_errors.py, for a 401 or a 403). Only an answer's text means this: a
 * thrown 401 may be the user's RocketRide session. Only the agent's own model pipelines are read here, so
 * a tool node's refusal never reaches this.
 */
const PROVIDER_REFUSAL = /\b40[13]\b|authentication|unauthori[sz]ed|forbidden|refused the key\b|invalid[ _-]+(?:[\w-]+[ _-]+)?api[ _-]?key|api[ _-]?key not valid/i;

/** The provider is busy or down: asking again now would bill again and likely fail. */
const PROVIDER_BUSY = /\b429\b|\b5\d\d\b|overloaded|rate[ _-]?limit|timeout|timed out/i;

/**
 * The codes of a refused submit() that one fresh send gets past: the control's engine was stopped, or never
 * confirmed running, or the control itself was ended (the server ends a run whose connection was deleted,
 * disabled or signed out), so the fresh send starts another, which looks the connection's name up again
 * (packages/ai/src/ai/modules/task/types.py).
 */
const ENGINE_GONE_CODES: ReadonlySet<string> = new Set(['TASK_ENGINE_UNAVAILABLE', 'TASK_ENGINE_START_FAILED', 'TASK_STOPPED', 'TASK_NOT_REGISTERED']);

/**
 * The one place provider and engine failures get a meaning. `named` is the connection the provider's
 * pipeline names.
 *
 *   what happened                                retryable  billed  key
 *   no client (the send)                         no         no      -
 *   submit() threw TASK_AUTH_REQUIRED, consent   no         no      -
 *   submit() threw TASK_AUTH_REQUIRED            no         no      missing
 *   submit() threw an ENGINE_GONE_CODES code     yes        no      -
 *   submit() threw a code with `mayHaveRun`      yes        yes     -
 *   submit() threw any other server code         no         no      -
 *   submit() threw with no code                  yes        yes     -
 *   a refusal in the answer                      yes        no      rejected
 *   the provider is busy or down                 no         yes     -
 *   any other **LLM error**                      yes        yes     -
 *   an empty answer (readAnswer)                 no         yes     -
 *   a turn the engine refused (invalid_request)  no         no      -
 *   a turn the provider failed (provider_error)  as any other answer's text: it names the exception type
 *
 * A server code (OUT_OF_CREDITS, for one) is a refusal before the request reached the provider, so
 * nothing was billed and the server's own message says why. One that carries `mayHaveRun` is no
 * refusal: the engine ended, or the run was taken away, while the request ran, and the provider may
 * have charged for it. A thrown submit() with no code counts
 * as billed because it hides whether the start or the request failed, and keeping the meter's
 * reservation is the safe side. Retrying a refusal is what makes a fixed key
 * work: the fresh send ends the control that refused, and the next one reads the connection again, so
 * a refusal is not believed until the new control repeats it. "Any other" is retryable for the same
 * reason: a key error this list fails to recognise costs one new control and cannot strand the user
 * behind a stale connection.
 */
function failureOf(provider: Provider, named: Named, cause: { thrown: unknown } | { answer: string }): ModelFailure {
	const { title } = provider;
	if ('thrown' in cause) {
		// step: uses that wait for their owner's answer are no connection to add or fix, so no key card
		if (refusalDialogOf(cause.thrown) === 'consent') return new ModelFailure(consentText(title, cause.thrown), { retryable: false, billed: false });
		if (isAuthRequiredRefusal(cause.thrown)) {
			const key = refusedKey(provider, named, cause.thrown);
			return new ModelFailure(`The agent cannot ask ${title}: ${key.text}.`, { retryable: false, billed: false, key });
		}
		const code = typeof cause.thrown === 'object' && cause.thrown !== null && 'code' in cause.thrown ? cause.thrown.code : undefined;
		const details = (cause.thrown as { dapResult?: { mayHaveRun?: unknown } } | null)?.dapResult;
		if (typeof code === 'string' && details?.mayHaveRun === true) return new ModelFailure(`The model pipeline stopped responding: ${messageOf(cause.thrown)}`, { retryable: true, billed: true });
		if (typeof code === 'string') return new ModelFailure(messageOf(cause.thrown), { retryable: ENGINE_GONE_CODES.has(code), billed: false });
		return new ModelFailure(`The model pipeline stopped responding: ${messageOf(cause.thrown)}`, { retryable: true, billed: true });
	}
	if (PROVIDER_REFUSAL.test(cause.answer)) {
		const text = `${title} refused the key in the ${named.name} connection`;
		return new ModelFailure(`${text}.`, { retryable: true, billed: false, key: { state: 'rejected', provider: title, service: provider.service, type: named.type, name: named.name, text, found: true } });
	}
	return new ModelFailure(`The model provider failed: ${cause.answer}`, { retryable: !PROVIDER_BUSY.test(cause.answer), billed: true });
}

/**
 * What a turn refused until the provider's connections are allowed for the model pipeline says: how
 * many wait, and the server's sentence for each.
 *
 * @param title - The provider's title.
 * @param thrown - The refusal.
 * @returns `The agent cannot ask <title> until its connection is allowed for it: <sentences>.`
 */
function consentText(title: string, thrown: unknown): string {
	const waiting = missingNodesOf(thrown).filter((entry) => isConsentReason(entry.reason));
	const which = waiting.length === 1 ? 'its connection is' : `its ${waiting.length} connections are`;
	return `The agent cannot ask ${title} until ${which} allowed for it: ${waiting.map((entry) => entry.text).join('; ')}.`;
}

/**
 * The connection trouble a `TASK_AUTH_REQUIRED` refusal names for the provider's node, in the server's
 * words: its entry's type, name and sentence. A refusal that lists no entry for the node speaks in its
 * own message, under the connection the pipeline names.
 */
function refusedKey(provider: Provider, named: Named, thrown: unknown): KeyTrouble {
	const missing = (thrown as { missing?: readonly MissingCredential[] }).missing ?? [];
	const entry = missing.find((m) => m.node === nodeIdOf(provider.id)) ?? missing[0];
	if (!entry) return { state: 'missing', provider: provider.title, service: provider.service, type: named.type, name: named.name, text: messageOf(thrown), found: false };
	const found = entry.reason !== 'name_not_found' && entry.reason !== 'no_connection_name';
	return { state: 'missing', provider: provider.title, service: provider.service, type: entry.type, name: entry.name ?? named.name, text: entry.text, found };
}

/** A failed turn's error, read as the session's policy needs it; `tokens` is what the provider billed before it failed. */
function failureOfError(error: AnswerError, provider: Provider, named: Named, tokens: Tokens | undefined): ModelFailure {
	// step: invalid_request means our own turn broke a rule, so asking again repeats it
	const failure = error.code === 'invalid_request' ? new ModelFailure(`The engine refused the agent's turn: ${error.message}`, { retryable: false, billed: false }) : failureOf(provider, named, { answer: error.message });
	return billedWith(failure, tokens);
}

/** A failure with what the provider billed for it, when the engine reported that. */
function billedWith(failure: ModelFailure, tokens: Tokens | undefined): ModelFailure {
	return tokens ? new ModelFailure(failure.message, { retryable: failure.retryable, billed: failure.billed, key: failure.key, tokens }) : failure;
}

/**
 * Reads what a pipeline answered into what the session acts on, or throws the failure it stands
 * for. A turn answers with the model's message, or an error; a node without native tool calling
 * refuses before any provider call. A text answer to a turn comes from an engine that predates
 * turn mode, so that model is asked in text too. The counts are the turn answer's own, or for a
 * text answer the result's `tokens` key, where the response node sums them; every billed failure
 * read here carries them, the `**LLM error**` answer and an empty one included.
 */
function readAnswer(result: PIPELINE_RESULT, asked: ModelRequest['kind'], provider: Provider, named: Named): ModelResponse {
	const entries: unknown = result.answers;
	if (!Array.isArray(entries) || entries.length === 0) throw new ModelFailure('The model returned no answer.', { retryable: false, billed: true });
	const answer = Answer.fromResult(result);
	const tokens = readTokens(answer.tokens ?? result.tokens);
	if (answer.error?.code === 'tools_unsupported') return { kind: 'unsupported' };
	if (answer.error) throw failureOfError(answer.error, provider, named, tokens);
	if (asked === 'turn' && answer.message) return { kind: 'turn', message: answer.message, stop: answer.stopReason ?? 'end_turn', ...(tokens ? { tokens } : {}) };
	const text = answer.getText();
	if (text.startsWith(LLM_ERROR_PREFIX)) throw billedWith(failureOf(provider, named, { answer: text.slice(LLM_ERROR_PREFIX.length) }), tokens);
	if (asked === 'turn') return { kind: 'unsupported' };
	if (text.trim() === '') throw billedWith(new ModelFailure('The model returned no answer.', { retryable: false, billed: true }), tokens);
	return { kind: 'text', text, ...(tokens ? { tokens } : {}) };
}

// =============================================================================
// THE MODEL
// =============================================================================

/**
 * Builds the client's Question. A turn sets cachePrefix, which the engine's turn-mode cache reads
 * too (chat.py), and checks the turn rules here, so a broken turn never reaches a pipe.
 */
function toRocketRideQuestion(request: ModelRequest): Question {
	if (request.kind === 'turn') {
		const question = new Question({ cachePrefix: true, role: request.system.role });
		for (const { title, text } of request.system.instructions) question.addInstruction(title, text);
		question.messages = [...request.messages];
		question.tools = [...request.tools];
		question.checkTurn();
		return question;
	}
	const q = request.spec;
	const question = new Question({ expectJson: q.expectJson, cachePrefix: q.cachePrefix, role: q.role });
	for (const { title, text } of q.instructions) question.addInstruction(title, text);
	for (const turn of q.history) question.addHistory({ role: turn.role, content: turn.content });
	for (const goal of q.goals) question.addGoal(goal);
	for (const item of q.context) question.addContext(item);
	question.addQuestion(q.question);
	return question;
}

/**
 * Opens a model for one turn. Sync, no I/O: nothing is sent until the first send, and each send is
 * one submit() naming the provider's published pipeline, which starts the caller's own control of it
 * or reuses the running one; the server resolves the caller's connection for it.
 */
export function openChatModel(choice: ModelChoice, client: ClientGetter): ChatModel {
	const address = addressOf(choice.provider);
	const choiceKey = modelSetting(choice);
	return {
		name: choice.model,
		send: async (request, o) => {
			if (request.kind === 'turn' && textOnly.has(choiceKey)) return { kind: 'unsupported' };
			const c = client();
			if (!c) throw new ModelFailure(NOT_CONNECTED_MESSAGE, { retryable: false, billed: false });
			let question: Question;
			try {
				question = toRocketRideQuestion(request);
			} catch (error) {
				throw new ModelFailure(`The agent broke a turn rule: ${messageOf(error)}`, { retryable: false, billed: false });
			}
			const { provider, named } = await providerFor(c, choice.provider);
			// step: a connection added or changed since the control started does not reach it, so a fresh send ends the
			// caller's own control of the pipeline first and the submit below starts another, which reads the
			// connection again; a request this person has open on it in another chat ends with it
			const last = o?.fresh ? lastControl.get(address) : undefined;
			if (last) {
				lastControl.delete(address);
				try {
					await c.terminate(last);
				} catch {
					// step: its ttl may have ended it already; the submit below starts one either way
				}
			}
			let result: SUBMIT_RESULT;
			try {
				result = await c.submit({ name: address, params: { model: choice.model }, data: JSON.stringify(question.toDict()), mimetype: QUESTION_MIMETYPE });
			} catch (error) {
				throw failureOf(provider, named, { thrown: error });
			}
			lastControl.set(address, result.token);
			// step: submit() returns the close body chat() did, with its stamps beside it; its type declares only the stamps
			const response = readAnswer(result as unknown as PIPELINE_RESULT, request.kind, provider, named);
			if (response.kind === 'unsupported' && !textOnly.has(choiceKey)) {
				textOnly.add(choiceKey);
				console.log(`[agent] ${choice.model} has no native tool calling; asking in text`);
			}
			return response;
		},
	};
}

/** The engine's provider of a choice and the connection its pipeline names, or the failure that stops its send. */
async function providerFor(c: RocketRideClient, id: ProviderId): Promise<{ provider: Provider; named: Named }> {
	let read: ProviderRead;
	try {
		read = await readProviderRead(c);
	} catch (error) {
		throw new ModelFailure(`The agent could not read the engine's models: ${messageOf(error)}`, { retryable: true, billed: false });
	}
	const provider = read.providers.find((p) => p.id === id);
	if (provider) return { provider, named: { type: provider.credentialType, name: connectionNameOf(provider, read.types) ?? provider.title } };
	// A provider left out because its node could not be read is not a provider the engine lacks: the next read may have it
	if (read.unread.includes(id)) throw new ModelFailure(`The agent could not read the engine's ${id} models.`, { retryable: true, billed: false });
	throw new ModelFailure(`This engine has no ${id} models. Pick another model.`, { retryable: false, billed: false });
}

// =============================================================================
// THE OFFERS
// =============================================================================

/**
 * Everything the model menu shows: each provider, with the connection its pipeline's name (the type's
 * standard name) finds for the person, read fresh every call.
 *
 * @returns One offer per provider whose type has a standard name; null when the providers or the connections cannot be read.
 */
export async function readModelOffers(client: ClientGetter): Promise<ProviderOffer[] | null> {
	const c = client();
	if (!c) return null;
	const reach = await readReach(c);
	return reach ? [...reach.offers] : null;
}

// =============================================================================
// THE START SCREEN
// =============================================================================

/** What a start screen needs before a first turn: the providers a turn asks among, and which of them can answer now. */
export interface ModelSetup {
	/**
	 * Every provider the model menu shows, by title, each with the connection its pipeline's name (the type's
	 * standard name) finds for the person, its line and its type's label: the providers a turn asks among.
	 */
	readonly providers: readonly ProviderOffer[];
	/** The providers whose connection can serve now. */
	readonly ready: readonly ProviderOffer[];
	/** The providers `providers` lacks because their node could not be read: a turn on one of them keeps it (turnModel). */
	readonly unread: readonly ProviderId[];
}

/**
 * Reads what the start screen shows about models, fresh, by the same read the model menu and a turn make. A
 * read that cannot say is no setup: when the providers or the connections cannot be read, or a provider's node
 * could not be read and no other provider can serve. A provider whose node could not be read is named in `unread`.
 *
 * @returns The setup; null when it cannot be told which providers can answer. Never rejects.
 */
export async function readModelSetup(client: ClientGetter): Promise<ModelSetup | null> {
	const c = client();
	if (!c) return null;
	const reach = await readReach(c);
	if (!reach) return null;
	// step: a provider whose node could not be read may be the one that can serve: nothing can be told yet
	if (reach.reachable.length === 0 && reach.unread.length > 0) return null;
	return { providers: reach.offers, ready: reach.reachable, unread: reach.unread };
}
