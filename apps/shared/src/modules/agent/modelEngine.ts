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
 * the node holds none, and the server fills it in from the connection the caller chose for that
 * pipeline in Agent Connections (their own choice, else their home team's, else their org's).
 */

import { Answer, Question, agentConnectionsSection } from 'rocketride';
import type { AgentConnections, AnswerError, ConnectionLevel, CredentialRecord, PIPELINE_RESULT, RocketRideClient, ServiceDefinition, ServiceProperty, ServiceSummary, SUBMIT_RESULT } from 'rocketride';

import { isAuthRequiredRefusal, pipelineKeyOf } from '../../tools/pipelines/authRequired';
import { listsModel, ModelFailure, modelAmong, modelSetting, type ChatModel, type ModelChoice, type ModelOffer, type ModelRequest, type ModelResponse, type Provider, type ProviderId, type ProviderModels, type ProviderOffer } from './model';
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
	return models && { id, title: summary.title || name, credentialType, models };
}

/** The model selector's branch for an id the node does not list (tools/sync_models patcher.py CUSTOM_BRANCH): no model of its own. */
const CUSTOM_BRANCH = 'custom';

/** How a branch title marks a model its provider retired (tools/sync_models patcher.py DEPRECATED_SUFFIX). */
const DEPRECATED_SUFFIX = ' (deprecated)';

/**
 * A node's `model` field's models, as its services.json lists them. A selector (an `enum` object
 * keyed by model id, each branch with its `title`) offers each branch in the node's order but the
 * `custom` one and those whose title marks them deprecated, and starts on the field's `default`, or
 * on the first offered when the default is not offered. A plain text field takes any name. Anything
 * else, or a selector that offers nothing, is no provider's.
 */
function modelsOf(field: ServiceProperty | undefined): ProviderModels | undefined {
	if (!field) return undefined;
	const { enum: choices, default: fallback } = field;
	if (choices === undefined) return field.type === 'string' ? { kind: 'typed' } : undefined;
	if (!choices || typeof choices !== 'object' || Array.isArray(choices)) return undefined;
	const offers = Object.entries(choices as Record<string, unknown>).flatMap(([model, branch]): ModelOffer[] => {
		if (model === CUSTOM_BRANCH) return [];
		const title: unknown = branch && typeof branch === 'object' && 'title' in branch ? branch.title : undefined;
		if (typeof title === 'string' && title.endsWith(DEPRECATED_SUFFIX)) return [];
		return [{ model, title: typeof title === 'string' && title !== '' ? title : model }];
	});
	if (offers.length === 0) return undefined;
	const start = typeof fallback === 'string' && offers.some(({ model }) => model === fallback) ? fallback : offers[0].model;
	return { kind: 'listed', offers, default: start };
}

/** Each client's providers: read once, as the canvas reads its node list, since the engine's nodes do not change under a page. */
const providerReads = new WeakMap<RocketRideClient, Promise<ProviderRead>>();

/** One read of the engine's providers, and the providers left out of it because their node could not be read. */
interface ProviderRead {
	readonly providers: readonly Provider[];
	readonly unread: readonly ProviderId[];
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
 * read singly and in parallel. A node whose definition cannot be read is left out, and its provider
 * is named in `unread`.
 */
async function readProviderList(c: RocketRideClient): Promise<ProviderRead> {
	const { services } = await c.getServices();
	const names = providerNodesOf(services);
	const read = await Promise.all(names.map((name) => readDefinition(c, name)));
	const definitions = read.filter((entry): entry is [string, ServiceDefinition] => entry !== undefined);
	const unread = names.filter((_, index) => read[index] === undefined).map((name) => name.slice(SERVICE_PREFIX.length));
	return { providers: providersOf(services, Object.fromEntries(definitions)), unread };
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
 * Whether a run can use the connection for the person: active, served as saved (no `problem`), and at
 * a level a run reads (their own, their home team's or the org's; task_credentials.select_account).
 */
function usable(connection: CredentialRecord, homeTeamId: string | undefined): boolean {
	return !connection.problem && (connection.scope !== 'team' || connection.scopeId === homeTeamId);
}

/** The providers, and those the person can reach: with at least one usable connection of their type. */
interface Reach {
	readonly all: readonly Provider[];
	readonly reachable: readonly Provider[];
	readonly homeTeamId: string | undefined;
	/** The person's usable connections, as `credentials.list` gives them. */
	readonly usable: readonly CredentialRecord[];
	/** The providers `all` lacks because their node could not be read: the engine has them. */
	readonly unread: readonly ProviderId[];
	/** Who reads, and in which org: the person's id and their workspace's, as `credentials.context` gives them. */
	readonly account: string;
	/** Whether the person administers the workspace: they may choose a connection for an agent at the org's level. */
	readonly workspaceAdmin: boolean;
	/** Whether the person administers their home team: they may choose a connection for an agent at its level. */
	readonly homeTeamAdmin: boolean;
}

/** The account a read is for: a choice is the person's own, and kept per org. */
function accountOf(context: { user?: { id?: string } | null; workspace?: { id?: string } | null } | null | undefined): string {
	return `${context?.user?.id ?? ''}@${context?.workspace?.id ?? ''}`;
}

/** One read of the engine's providers and the person's connections, or null when either cannot be read. Connections are read fresh, so one added since counts. */
async function readReach(c: RocketRideClient): Promise<Reach | null> {
	try {
		const [{ providers: all, unread }, connections, context] = await Promise.all([readProviderRead(c), c.credentials.list({ status: 'active' }), c.credentials.context()]);
		const homeTeamId = context.homeTeam?.id;
		const workspaceAdmin = context.workspaceAdmin === true;
		const homeTeamAdmin = homeTeamId !== undefined && (context.teamsAdministered ?? []).some((team) => team.id === homeTeamId);
		const usableOnes = connections.filter((connection) => usable(connection, homeTeamId));
		const types = new Set(usableOnes.map((connection) => connection.type));
		return { all, reachable: all.filter((provider) => types.has(provider.credentialType)), homeTeamId, usable: usableOnes, unread, account: accountOf(context), workspaceAdmin, homeTeamAdmin };
	} catch (err) {
		console.log(`[agent] could not read the providers or connections: ${messageOf(err)}`);
		return null;
	}
}

/**
 * The model a turn asks: the first of `wanted` the person can reach, by the picker's rule
 * (modelAmong), read fresh, starting among the providers whose agent has a connection chosen. When
 * nothing can be read, or nothing is reachable, the conversation's own, else the last pick, and the
 * turn finds out. When everything was read and the person has no connection to any provider, no model
 * can answer: `noProvider` says so, and the turn asks for a connection instead.
 *
 * @param wanted - The conversation's own model, then the user's last pick; either may be unset.
 * @returns The model, undefined when nothing gave one (no model of its own, no last pick, and no
 *   provider read) or no provider is connected, and whether its provider lists it: telemetry names
 *   only those. Never rejects.
 */
export async function turnModel(client: ClientGetter, wanted: readonly [ModelChoice | undefined, ModelChoice | undefined]): Promise<{ choice: ModelChoice | undefined; listed: boolean; noProvider: boolean }> {
	const c = client();
	const [reach, agents] = c ? await Promise.all([readReach(c), readAgents(c)]) : [null, null];
	// step: every provider was read and none is reachable, so no connection could answer: the turn asks for one
	if (reach && reach.reachable.length === 0 && reach.unread.length === 0) return { choice: undefined, listed: false, noProvider: true };
	const [own, last] = wanted;
	// A conversation's provider that is missing only because its node could not be read keeps the
	// conversation's model: the send reads again, and fails as retryable if the node is still unreadable
	const unread = reach !== null && own !== undefined && reach.unread.includes(own.provider);
	const ready = (id: ProviderId): boolean => reach !== null && connectionOf(c, agents, id, reach) === 'chosen';
	const choice = (!unread && reach && modelAmong(reach.reachable, wanted, ready)) || own || last;
	const provider = choice ? reach?.all.find((p) => p.id === choice.provider) : undefined;
	return { choice, listed: choice !== undefined && provider !== undefined && listsModel(provider, choice.model), noProvider: false };
}

// =============================================================================
// THE PIPELINE
// =============================================================================

/** The developer id RocketRide publishes its own pipelines under. */
const PUBLISHER = 'rocketride';

/**
 * The provider's published pipeline, by its registry name: `rocketride.rocket-agent-<provider>`,
 * published to the store (`@public`) so it resolves for every org. It is also the key the server keeps every
 * level's connection choice for it under, and the agent's key in Agent Connections, so one choice
 * covers every chat and every model of the provider.
 */
export function agentKeyOf(provider: ProviderId): string {
	return `${PUBLISHER}.rocket-agent-${provider}`;
}

/** The provider's node in its published pipeline. */
export function nodeIdOf(provider: ProviderId): string {
	return `llm_${provider}_1`;
}

/** The published pipeline's source component. */
const SOURCE = 'webhook_1';

/** The address a send names: the provider's published pipeline and its source. */
function addressOf(provider: ProviderId): string {
	return `${agentKeyOf(provider)}.${SOURCE}`;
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

/** The codes of a refused submit() that one fresh send gets past: the control's engine was stopped, or never confirmed running (packages/ai/src/ai/modules/task/types.py). */
const ENGINE_GONE_CODES: ReadonlySet<string> = new Set(['TASK_ENGINE_UNAVAILABLE', 'TASK_ENGINE_START_FAILED']);

/**
 * The one place provider and engine failures get a meaning.
 *
 *   what happened                                retryable  billed  key
 *   no client (the send)                         no         no      -
 *   submit() threw TASK_AUTH_REQUIRED            no         no      missing
 *   submit() threw an ENGINE_GONE_CODES code     yes        no      -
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
 * nothing was billed and the server's own message says why. A thrown submit() with no code counts
 * as billed because it hides whether the start or the request failed, and keeping the meter's
 * reservation is the safe side. Retrying a refusal is what makes a fixed key
 * work: the fresh send ends the control that refused, and the next one reads the connection again, so
 * a refusal is not believed until the new control repeats it. "Any other" is retryable for the same
 * reason: a key error this list fails to recognise costs one new control and cannot strand the user
 * behind a stale connection.
 */
function failureOf(provider: Provider, cause: { thrown: unknown } | { answer: string }): ModelFailure {
	const { title } = provider;
	if ('thrown' in cause) {
		if (isAuthRequiredRefusal(cause.thrown)) {
			const section = agentConnectionsSection(pipelineKeyOf(cause.thrown) || agentKeyOf(provider.id));
			return new ModelFailure(`Choose the agent's ${title} connection.`, { retryable: false, billed: false, key: { state: 'missing', provider: title, section } });
		}
		const code = typeof cause.thrown === 'object' && cause.thrown !== null && 'code' in cause.thrown ? cause.thrown.code : undefined;
		if (typeof code === 'string') return new ModelFailure(messageOf(cause.thrown), { retryable: ENGINE_GONE_CODES.has(code), billed: false });
		return new ModelFailure(`The model pipeline stopped responding: ${messageOf(cause.thrown)}`, { retryable: true, billed: true });
	}
	if (PROVIDER_REFUSAL.test(cause.answer)) {
		return new ModelFailure(`${title} refused the key in the agent's connection.`, { retryable: true, billed: false, key: { state: 'rejected', provider: title, section: agentConnectionsSection(agentKeyOf(provider.id)) } });
	}
	return new ModelFailure(`The model provider failed: ${cause.answer}`, { retryable: !PROVIDER_BUSY.test(cause.answer), billed: true });
}

/** A failed turn's error, read as the session's policy needs it; `tokens` is what the provider billed before it failed. */
function failureOfError(error: AnswerError, provider: Provider, tokens: Tokens | undefined): ModelFailure {
	// step: invalid_request means our own turn broke a rule, so asking again repeats it
	const failure = error.code === 'invalid_request' ? new ModelFailure(`The engine refused the agent's turn: ${error.message}`, { retryable: false, billed: false }) : failureOf(provider, { answer: error.message });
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
function readAnswer(result: PIPELINE_RESULT, asked: ModelRequest['kind'], provider: Provider): ModelResponse {
	const entries: unknown = result.answers;
	if (!Array.isArray(entries) || entries.length === 0) throw new ModelFailure('The model returned no answer.', { retryable: false, billed: true });
	const answer = Answer.fromResult(result);
	const tokens = readTokens(answer.tokens ?? result.tokens);
	if (answer.error?.code === 'tools_unsupported') return { kind: 'unsupported' };
	if (answer.error) throw failureOfError(answer.error, provider, tokens);
	if (asked === 'turn' && answer.message) return { kind: 'turn', message: answer.message, stop: answer.stopReason ?? 'end_turn', ...(tokens ? { tokens } : {}) };
	const text = answer.getText();
	if (text.startsWith(LLM_ERROR_PREFIX)) throw billedWith(failureOf(provider, { answer: text.slice(LLM_ERROR_PREFIX.length) }), tokens);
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
			const provider = await providerFor(c, choice.provider);
			// step: a connection chosen since the control started does not reach it, so a fresh send ends the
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
				throw failureOf(provider, { thrown: error });
			}
			lastControl.set(address, result.token);
			// step: submit() returns the close body chat() did, with its stamps beside it; its type declares only the stamps
			const response = readAnswer(result as unknown as PIPELINE_RESULT, request.kind, provider);
			if (response.kind === 'unsupported' && !textOnly.has(choiceKey)) {
				textOnly.add(choiceKey);
				console.log(`[agent] ${choice.model} has no native tool calling; asking in text`);
			}
			return response;
		},
	};
}

/** The engine's provider of a choice, or the failure that stops its send. */
async function providerFor(c: RocketRideClient, id: ProviderId): Promise<Provider> {
	let read: ProviderRead;
	try {
		read = await readProviderRead(c);
	} catch (error) {
		throw new ModelFailure(`The agent could not read the engine's models: ${messageOf(error)}`, { retryable: true, billed: false });
	}
	const provider = read.providers.find((p) => p.id === id);
	if (provider) return provider;
	// A provider left out because its node could not be read is not a provider the engine lacks: the next read may have it
	if (read.unread.includes(id)) throw new ModelFailure(`The agent could not read the engine's ${id} models.`, { retryable: true, billed: false });
	throw new ModelFailure(`This engine has no ${id} models. Pick another model.`, { retryable: false, billed: false });
}

// =============================================================================
// THE OFFERS
// =============================================================================

/**
 * The connections this page chose for a provider's agent (chooseForAgent), per client and per account
 * (the person and their org), by provider. An agent the person's org has never run is not listed among
 * their agents, so its choice reads 'unknown' until its first run records it; a choice made here is
 * known to be there, for as long as the connection it chose is still one of the person's usable ones.
 * Another account on the same page (a sign-out, an org switch) never sees it.
 */
const chosenHere = new WeakMap<RocketRideClient, Map<string, Map<ProviderId, { connectionId: string; account: string | undefined }>>>();

/** The choices this page made on a client: by account ('' when it could not be read), then by provider. */
function chosenOn(c: RocketRideClient): Map<string, Map<ProviderId, { connectionId: string; account: string | undefined }>> {
	let byProvider = chosenHere.get(c);
	if (!byProvider) {
		byProvider = new Map();
		chosenHere.set(c, byProvider);
	}
	return byProvider;
}

/**
 * Whether this page chose a connection for the provider's agent, for the account `reach` was read for,
 * and that connection is still usable. A record that no longer holds (another account, or the
 * connection is gone) is dropped.
 */
function choseHere(c: RocketRideClient, provider: ProviderId, reach: Pick<Reach, 'account' | 'usable'>): boolean {
	const records = chosenOn(c).get(reach.account) ?? chosenOn(c).get('');
	const record = records?.get(provider);
	if (!record) return false;
	const holds = (record.account === undefined || record.account === reach.account) && reach.usable.some((connection) => connection.id === record.connectionId);
	if (!holds) records?.delete(provider);
	return holds;
}

/**
 * Everything the picker shows: the providers the person can reach, and whether a connection is chosen
 * for each one's published pipeline. Connections and choices are read fresh every call. A pipeline
 * the person's org has never run is not listed among their agents yet (the server records its needs
 * for the org on its first run there), so it reads 'unknown', and its first turn ends on the
 * connection card, which opens its Agent Connections page.
 *
 * @returns One offer per reachable provider, none when nothing is reachable; null when the providers or connections cannot be read.
 */
export async function readModelOffers(client: ClientGetter): Promise<ProviderOffer[] | null> {
	const c = client();
	if (!c) return null;
	const reach = await readReach(c);
	if (!reach) return null;
	const agents = await readAgents(c);
	return reach.reachable.map((provider) => ({ ...provider, connection: connectionOf(c, agents, provider.id, reach), section: agentConnectionsSection(agentKeyOf(provider.id)) }));
}

/** The user's agents, or null when they cannot be read: the picker then says nothing, and the turn finds out. */
async function readAgents(client: RocketRideClient): Promise<readonly AgentConnections[] | null> {
	try {
		return await client.credentials.agents();
	} catch (err) {
		console.log(`[agent] could not read the agents' connections: ${messageOf(err)}`);
		return null;
	}
}

/**
 * Whether a level a run reads chose a connection for the provider's agent: the person's own, their
 * home team's or the org's. Another team's choice is not one their run uses. 'unknown' when the agents
 * could not be read, or the agent is not listed, unless this page chose one for it (chooseForAgent)
 * for the same account, and that connection is still usable.
 */
function connectionOf(c: RocketRideClient | null | undefined, agents: readonly AgentConnections[] | null, provider: ProviderId, reach: Pick<Reach, 'account' | 'usable' | 'homeTeamId'>): ProviderOffer['connection'] {
	const node = agents?.find((agent) => agent.key === agentKeyOf(provider))?.nodes.find((n) => n.nodeId === nodeIdOf(provider));
	if (!node) return c && choseHere(c, provider, reach) ? 'chosen' : 'unknown';
	const { user, teams, org } = node.choices;
	const { homeTeamId } = reach;
	return user || org || (homeTeamId !== undefined && teams?.[homeTeamId]) ? 'chosen' : 'missing';
}

// =============================================================================
// THE FIRST CONNECTION
// =============================================================================

/**
 * Chooses a connection for a provider's agent at a level, the person's own unless said: the one step
 * that makes a connection the one a turn on that provider uses. The server takes it before the agent
 * is listed. A level other than the person's own takes a connection of that level's, and an admin of it.
 *
 * @param c - The client.
 * @param provider - The provider.
 * @param connectionId - A connection of the provider's type, at `level`'s scope.
 * @param level - The level the choice is made at; the person's own by default.
 */
export async function chooseForAgent(c: RocketRideClient, provider: ProviderId, connectionId: string, level: ConnectionLevel = { kind: 'user' }): Promise<void> {
	await c.credentials.choose(agentKeyOf(provider), nodeIdOf(provider), [{ level, connectionId }]);
	// step: the account the choice was made for; when it cannot be read, the connection alone ties the record to the person
	let account: string | undefined;
	try {
		account = accountOf(await c.credentials.context());
	} catch {
		account = undefined;
	}
	const records = chosenOn(c);
	const key = account ?? '';
	const byProvider = records.get(key) ?? new Map<ProviderId, { connectionId: string; account: string | undefined }>();
	byProvider.set(provider, { connectionId, account });
	records.set(key, byProvider);
}

/**
 * Forgets a choice this page made for a provider's agent: its connection was removed again (a key the
 * provider refused).
 *
 * @param c - The client.
 * @param provider - The provider.
 */
export function forgetChoice(c: RocketRideClient, provider: ProviderId): void {
	for (const byProvider of chosenOn(c).values()) byProvider.delete(provider);
}

/** What a start screen needs before a first turn: which providers there are, which can answer now, and what one press could fix. */
export interface ModelSetup {
	/** Every provider the engine has, by title. */
	readonly providers: readonly Provider[];
	/** The providers the person can reach: with at least one usable connection of their type. A turn picks its model among these. */
	readonly reachable: readonly Provider[];
	/** The providers that can answer now: reachable, with a connection chosen for their agent. */
	readonly ready: readonly Provider[];
	/** Per provider that is not ready, the person's own usable connection of its type: choosing it is all it takes. */
	readonly unchosen: ReadonlyMap<ProviderId, CredentialRecord>;
	/**
	 * Per provider that is not ready and has no connection of the person's own, a usable connection their
	 * org or home team has: an admin of that level chooses it, or the person adds their own key.
	 */
	readonly shared: ReadonlyMap<ProviderId, SharedConnection>;
}

/** A connection of the org's or the home team's that no one chose for a provider's agent. */
export interface SharedConnection {
	/** Whose it is: the org's (the workspace's) or the person's home team's. */
	readonly level: 'org' | 'team';
	/** The connection's id. */
	readonly connectionId: string;
	/** The home team's id, for a team's connection. */
	readonly teamId?: string;
	/** Whether the person administers that level, so may choose it for the agent there. */
	readonly mayChoose: boolean;
}

/**
 * The level a shared connection is chosen at for the agent.
 *
 * @param shared - The connection.
 */
export function levelOf(shared: SharedConnection): ConnectionLevel {
	return shared.level === 'team' && shared.teamId !== undefined ? { kind: 'team', teamId: shared.teamId } : { kind: 'org' };
}

/**
 * Reads what the start screen shows about models, fresh. A provider is ready when a connection is
 * chosen for its agent at a level a run reads, or this page chose one for this account. A read that
 * cannot say is no setup: when the providers, the connections or the agents cannot be read, or a
 * provider's node could not be read and nothing else is ready.
 *
 * @returns The setup; null when it cannot be told which providers can answer. Never rejects.
 */
export async function readModelSetup(client: ClientGetter): Promise<ModelSetup | null> {
	const c = client();
	if (!c) return null;
	const [reach, agents] = await Promise.all([readReach(c), readAgents(c)]);
	if (!reach || agents === null) return null;
	const isReady = (id: ProviderId): boolean => connectionOf(c, agents, id, reach) === 'chosen';
	const ready = reach.reachable.filter((provider) => isReady(provider.id));
	// step: a provider whose node could not be read may be the one that is set up: nothing can be told yet
	if (ready.length === 0 && reach.unread.length > 0) return null;
	const unchosen = new Map<ProviderId, CredentialRecord>();
	const shared = new Map<ProviderId, SharedConnection>();
	for (const provider of reach.reachable) {
		if (isReady(provider.id)) continue;
		const ofType = reach.usable.filter((connection) => connection.type === provider.credentialType);
		// step: only the person's own connection can be chosen at their own level
		const own = ofType.find((connection) => connection.scope === 'user');
		if (own) {
			unchosen.set(provider.id, own);
			continue;
		}
		// step: else the org's, then the home team's (usable team connections are the home team's only)
		const org = ofType.find((connection) => connection.scope === 'org');
		const team = ofType.find((connection) => connection.scope === 'team');
		const orgRow: SharedConnection | undefined = org && { level: 'org', connectionId: org.id, mayChoose: reach.workspaceAdmin };
		const teamRow: SharedConnection | undefined = team && { level: 'team', connectionId: team.id, teamId: reach.homeTeamId, mayChoose: reach.homeTeamAdmin && reach.homeTeamId !== undefined };
		// step: the level the person may choose at comes first (a team's admin is offered the team's), else the org's
		const row = [orgRow, teamRow].find((r) => r?.mayChoose) ?? orgRow ?? teamRow;
		if (row) shared.set(provider.id, row);
	}
	return { providers: reach.all, reachable: reach.reachable, ready, unchosen, shared };
}

// =============================================================================
// THE KEY CHECK
// =============================================================================

/** How long a key check may take before the connect goes on without its answer (the engine may still be starting the pipeline). */
const KEY_CHECK_MS = 30_000;

/** The one question a key check asks: the smallest request the provider answers. */
const KEY_CHECK_QUESTION = 'Reply with the single word OK.';

/**
 * Checks a provider's key with one tiny request on its published pipeline, for a server whose
 * connection test cannot say: the connection must already be chosen for the agent. 'refused' when the
 * provider refused the key; 'unknown' for anything else that went wrong (busy, the engine, no answer
 * in time), which the first turn finds out.
 *
 * @param c - The client.
 * @param provider - A provider that lists its models.
 * @returns 'accepted', 'refused' or 'unknown'. Never rejects.
 */
export async function checkKey(c: RocketRideClient, provider: Provider): Promise<'accepted' | 'refused' | 'unknown'> {
	if (provider.models.kind !== 'listed') return 'unknown';
	const model = openChatModel({ provider: provider.id, model: provider.models.default }, () => c);
	const spec = { role: 'You check that a connection works.', instructions: [], history: [], goals: [], context: [], question: KEY_CHECK_QUESTION, expectJson: false, cachePrefix: false };
	let timer: ReturnType<typeof setTimeout> | undefined;
	const late = new Promise<'unknown'>((resolve) => {
		timer = setTimeout(() => resolve('unknown'), KEY_CHECK_MS);
	});
	const asked = model.send({ kind: 'text', spec }, { fresh: true }).then(
		(): 'accepted' => 'accepted',
		(err: unknown): 'refused' | 'unknown' => (err instanceof ModelFailure && err.key?.state === 'rejected' ? 'refused' : 'unknown')
	);
	try {
		return await Promise.race([asked, late]);
	} finally {
		clearTimeout(timer);
	}
}
