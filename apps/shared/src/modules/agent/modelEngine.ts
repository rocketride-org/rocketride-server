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
// MODEL ENGINE — a model call on the provider's pipeline, one submit() per send
// =============================================================================

/**
 * The one implementation of the seam in model.ts: one pipeline per provider, of webhook source, the
 * provider's node and answers lane, with the model as a per-call parameter. The key is never in code
 * or in the browser: the node holds none, and the server fills it in from the connection the user
 * chose for the agent in Agent Connections.
 */

import { Answer, PIPELINE_FORMAT_SCHEMA, Question, agentConnectionsSection } from 'rocketride';
import type { AgentConnections, AnswerError, CredentialRecord, PIPELINE_RESULT, PipelineConfig, RocketRideClient, ServiceDefinition, ServiceProperty, ServiceSummary, SUBMIT_RESULT } from 'rocketride';

import { isAuthRequiredRefusal, pipelineKeyOf } from '../../tools/pipelines/authRequired';
import { CURRENT_MODELS, listsModel, ModelFailure, modelAmong, modelSetting, type ChatModel, type ModelChoice, type ModelRequest, type ModelResponse, type Provider, type ProviderId, type ProviderModels, type ProviderOffer } from './model';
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
 * definition was read (`definitions`), with the models its `model` property offers. A node whose
 * definition is missing is left out.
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
	const models = modelsOf(id, field);
	return models && { id, title: summary.title || name, credentialType, models };
}

/**
 * A model field's models. An enum keyed by model id gives the provider's CURRENT_MODELS row, kept
 * where the enum lists it, and with none kept, the node's own default alone. A plain text field
 * takes any name.
 */
function modelsOf(provider: ProviderId, field: ServiceProperty | undefined): ProviderModels | undefined {
	if (!field) return undefined;
	const { enum: choices, default: fallback } = field;
	if (!choices || typeof choices !== 'object') return field.type === 'string' ? { kind: 'typed' } : undefined;
	const row = Object.hasOwn(CURRENT_MODELS, provider) ? CURRENT_MODELS[provider] : undefined;
	const offers = row?.offers.filter(({ model }) => Object.hasOwn(choices, model)) ?? [];
	if (row && offers.length > 0) return { kind: 'listed', offers, default: offers.some(({ model }) => model === row.default) ? row.default : offers[0].model };
	if (typeof fallback !== 'string' || !Object.hasOwn(choices, fallback)) return undefined;
	const branch: unknown = (choices as Record<string, unknown>)[fallback];
	const title: unknown = branch && typeof branch === 'object' && 'title' in branch ? branch.title : undefined;
	return { kind: 'listed', offers: [{ model: fallback, title: typeof title === 'string' && title !== '' ? title : fallback }], default: fallback };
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
	/** The providers `all` lacks because their node could not be read: the engine has them. */
	readonly unread: readonly ProviderId[];
}

/** One read of the engine's providers and the person's connections, or null when either cannot be read. Connections are read fresh, so one added since counts. */
async function readReach(c: RocketRideClient): Promise<Reach | null> {
	try {
		const [{ providers: all, unread }, connections, { homeTeam }] = await Promise.all([readProviderRead(c), c.credentials.list({ status: 'active' }), c.credentials.context()]);
		const homeTeamId = homeTeam?.id;
		const types = new Set(connections.filter((connection) => usable(connection, homeTeamId)).map((connection) => connection.type));
		return { all, reachable: all.filter((provider) => types.has(provider.credentialType)), homeTeamId, unread };
	} catch (err) {
		console.log(`[agent] could not read the providers or connections: ${messageOf(err)}`);
		return null;
	}
}

/**
 * The model a turn asks: the first of `wanted` the person can reach, by the picker's rule
 * (modelAmong), read fresh. When nothing can be read, or nothing is reachable, the conversation's own,
 * and the turn finds out.
 *
 * @param wanted - The conversation's own model, then the user's last pick.
 * @returns The model, and whether its provider lists it: telemetry names only those. Never rejects.
 */
export async function turnModel(client: ClientGetter, wanted: readonly [ModelChoice, ModelChoice | undefined]): Promise<{ choice: ModelChoice; listed: boolean }> {
	const c = client();
	const reach = c ? await readReach(c) : null;
	// A conversation's provider that is missing only because its node could not be read keeps the
	// conversation's model: the send reads again, and fails as retryable if the node is still unreadable
	const unread = reach !== null && reach.unread.includes(wanted[0].provider);
	const choice = (!unread && reach && modelAmong(reach.reachable, wanted)) || wanted[0];
	const provider = reach?.all.find((p) => p.id === choice.provider);
	return { choice, listed: provider !== undefined && listsModel(provider, choice.model) };
}

// =============================================================================
// THE PIPELINE
// =============================================================================

/**
 * The provider's agent, one per user: the server keeps its connection choice under `dev:<project_id>`
 * and the node id, so one choice covers every chat and every model of the provider.
 */
function projectIdOf(provider: ProviderId): string {
	return `rocket-agent-${provider}`;
}

/** The agent's key, as Agent Connections lists it and a refusal names it. */
function agentKeyOf(provider: ProviderId): string {
	return `dev:${projectIdOf(provider)}`;
}

function nodeIdOf(provider: ProviderId): string {
	return `llm_${provider}_1`;
}

/** The pipeline's source component. */
const SOURCE = 'webhook_1';

/**
 * webhook -> the provider's node -> answers, with no key in it. The model is a per-call parameter, so
 * every model a node lists runs on this one pipeline and one control, and the node's `model` is only
 * its default. A typed name is the config's model too: the node has no default, and requires one to
 * start, so each typed name runs on a control of its own.
 *
 * @param typed - The typed model name, for a provider that takes any name; unset to register the agent before any name is typed.
 */
function modelPipeline(provider: Provider, typed?: string): PipelineConfig {
	const node = nodeIdOf(provider.id);
	const model = provider.models.kind === 'listed' ? provider.models.default : typed;
	return {
		schema: PIPELINE_FORMAT_SCHEMA,
		project_id: projectIdOf(provider.id),
		// step: the agent's name in Settings › Agent Connections; without it the row shows the project id
		name: `Agent: ${provider.title}`,
		source: SOURCE,
		parameters: { model: `${node}.model` },
		components: [
			{
				id: SOURCE,
				provider: 'rocketride.webhook',
				config: { hideForm: true, mode: 'Source', type: 'rocketride.webhook' },
			},
			{
				id: node,
				name: provider.title,
				provider: `${SERVICE_PREFIX}${provider.id}`,
				config: model ? { model } : {},
				input: [{ lane: 'questions', from: SOURCE }],
			},
			{
				id: 'response_answers_1',
				provider: 'rocketride.response_answers',
				config: { laneName: 'answers' },
				input: [{ lane: 'answers', from: node }],
			},
		],
	};
}

/** How long a provider's control lives with no request. */
const IDLE_TTL_SECONDS = 15 * 60;

/** What chat() sends a Question as; the webhook routes it to the questions lane. */
const QUESTION_MIMETYPE = 'application/rocketride-question';

/** The control each provider's pipeline last answered from, by project_id, so a fresh send can restart it first. Page lifetime. */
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
 * A provider's refusal of the key (the list in packages/ai/src/ai/common/chat.py:348, and a malformed
 * key's wording). Only an answer's text means this: a thrown 401 may be the user's RocketRide session.
 */
const PROVIDER_REFUSAL = /\b40[13]\b|authentication|unauthori[sz]ed|forbidden|invalid[ _-]+(?:[\w-]+[ _-]+)?api[ _-]?key|api[ _-]?key not valid/i;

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
 * work: the fresh send restarts the control that refused, which reads the connection again, so a
 * refusal is not believed until the restarted control repeats it. "Any other" is retryable for the
 * same reason: a key error this list fails to recognise costs one restart and cannot strand the user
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
 * one submit(), which starts the provider's control or reuses the running one.
 */
export function openChatModel(choice: ModelChoice, client: ClientGetter): ChatModel {
	const projectId = projectIdOf(choice.provider);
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
			const pipeline = modelPipeline(provider, choice.model);
			// step: a connection chosen or fixed since the control started may not reach it, so a fresh send
			// restarts it in place: the server reads the connection again, and the requests already open on
			// it, other chats' included, finish on what they started on
			const last = o?.fresh ? lastControl.get(projectId) : undefined;
			if (last) {
				try {
					// a spread copy: restart() types the pipeline as a plain record, and the PipelineConfig interface does not fit one
					await c.restart({ token: last, projectId, source: SOURCE, pipeline: { ...pipeline } });
				} catch {
					// step: its ttl may have ended it already; the submit below starts one either way
				}
			}
			let result: SUBMIT_RESULT;
			try {
				result = await c.submit({ pipeline, params: { model: choice.model }, data: JSON.stringify(question.toDict()), mimetype: QUESTION_MIMETYPE, ttl: IDLE_TTL_SECONDS });
			} catch (error) {
				throw failureOf(provider, { thrown: error });
			}
			lastControl.set(projectId, result.token);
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

/** Each client's agents already validated, by provider: validating records an agent's needs, so it is done once per page. */
const registrations = new WeakMap<RocketRideClient, Map<ProviderId, Promise<void>>>();

/**
 * Validates the provider's pipeline once per page, which records its agent in Agent Connections
 * before its first chat (cmd_misc.py, on_rrext_validate). A failed one is tried again on the next read.
 */
function register(c: RocketRideClient, provider: Provider): Promise<void> {
	let registered = registrations.get(c);
	if (!registered) registrations.set(c, (registered = new Map()));
	let done = registered.get(provider.id);
	if (!done) {
		done = c.validate({ pipeline: modelPipeline(provider) }).then(
			() => undefined,
			(err: unknown) => {
				registered.delete(provider.id);
				console.log(`[agent] could not register the ${provider.id} agent: ${messageOf(err)}`);
			}
		);
		registered.set(provider.id, done);
	}
	return done;
}

/**
 * Everything the picker shows: the providers the person can reach, each agent registered, and whether
 * a connection is chosen for it. Connections and choices are read fresh every call.
 *
 * @returns One offer per reachable provider, none when nothing is reachable; null when the providers or connections cannot be read.
 */
export async function readModelOffers(client: ClientGetter): Promise<ProviderOffer[] | null> {
	const c = client();
	if (!c) return null;
	const reach = await readReach(c);
	if (!reach) return null;
	await Promise.all(reach.reachable.map((provider) => register(c, provider)));
	const agents = await readAgents(c);
	return reach.reachable.map((provider) => ({ ...provider, connection: connectionOf(agents, provider.id, reach.homeTeamId), section: agentConnectionsSection(agentKeyOf(provider.id)) }));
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
 * could not be read, or the agent is not listed.
 */
function connectionOf(agents: readonly AgentConnections[] | null, provider: ProviderId, homeTeamId: string | undefined): ProviderOffer['connection'] {
	const node = agents?.find((agent) => agent.key === agentKeyOf(provider))?.nodes.find((n) => n.nodeId === nodeIdOf(provider));
	if (!node) return 'unknown';
	const { user, teams, org } = node.choices;
	return user || org || (homeTeamId !== undefined && teams?.[homeTeamId]) ? 'chosen' : 'missing';
}
