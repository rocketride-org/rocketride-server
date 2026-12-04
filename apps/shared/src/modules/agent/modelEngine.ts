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

import { Answer, Question, agentConnectionsSection } from 'rocketride';
import type { AgentConnections, AnswerError, PIPELINE_RESULT, PipelineConfig, RocketRideClient, SUBMIT_RESULT } from 'rocketride';

import { isAuthRequiredRefusal, pipelineKeyOf } from '../../tools/pipelines/authRequired';
import { DEFAULT_MODEL, ModelFailure, modelSetting, PROVIDER_IDS, type ChatModel, type ModelChoice, type ModelOffer, type ModelRequest, type ModelResponse, type ProviderId, type ProviderOffer } from './model';
import { messageOf, NOT_CONNECTED_MESSAGE, type ClientGetter } from './toolkits/common';
import { readTokens, type Tokens } from './usage';

// =============================================================================
// PROVIDERS
// =============================================================================

/** One provider the agent can ask. */
interface ProviderRow {
	/** The node. */
	readonly service: 'llm_anthropic' | 'llm_openai';
	readonly title: string;
	/**
	 * What the picker offers, by the node's own `model` ids. A short list, not the node's catalog: that also holds
	 * OpenRouter's names, which the provider's own API refuses. Each has a price in usage.ts.
	 */
	readonly models: readonly ModelOffer[];
}

const PROVIDERS: Readonly<Record<ProviderId, ProviderRow>> = {
	anthropic: {
		service: 'llm_anthropic',
		title: 'Anthropic',
		models: [
			{ model: 'claude-fable-5-1', title: 'Claude Fable 5.1' },
			{ model: 'claude-opus-5-5', title: 'Claude Opus 5.5' },
			{ model: 'claude-opus-5', title: 'Claude Opus 5' },
			{ model: 'claude-sonnet-5-5', title: 'Claude Sonnet 5.5' },
			{ model: 'claude-haiku-5-5', title: 'Claude Haiku 5.5' },
		],
	},
	openai: {
		service: 'llm_openai',
		title: 'OpenAI',
		models: [
			{ model: 'gpt-6-astra', title: 'GPT-6 Astra' },
			{ model: 'gpt-6.1-sol', title: 'GPT-6.1 Sol' },
			{ model: 'gpt-6-sol', title: 'GPT-6 Sol' },
			{ model: 'gpt-6-luna', title: 'GPT-6 Luna' },
			{ model: 'gpt-5.4', title: 'GPT-5.4' },
			{ model: 'gpt-5.4-mini', title: 'GPT-5.4 mini' },
		],
	},
};

/**
 * A stored choice, or DEFAULT_MODEL when its provider no longer offers the model (a `gpt-6-1-sol` saved
 * before the ids were the node's own).
 */
export function offeredModel(choice: ModelChoice): ModelChoice {
	return PROVIDERS[choice.provider].models.some((offer) => offer.model === choice.model) ? choice : DEFAULT_MODEL;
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
	return `${PROVIDERS[provider].service}_1`;
}

/** The pipeline's source component. */
const SOURCE = 'webhook_1';

/**
 * webhook -> the provider's node -> answers, with no key in it. The model is a per-call parameter, so
 * every model of the provider runs on this one pipeline and one control, and the node's `model` is
 * only a default.
 */
function modelPipeline(provider: ProviderId): PipelineConfig {
	const node = nodeIdOf(provider);
	const row = PROVIDERS[provider];
	return {
		project_id: projectIdOf(provider),
		// step: the agent's name in Settings › Agent Connections; without it the row shows the project id
		name: `Agent: ${row.title}`,
		source: SOURCE,
		parameters: { model: `${node}.model` },
		components: [
			{
				id: SOURCE,
				provider: 'webhook',
				config: { hideForm: true, mode: 'Source', type: 'webhook' },
			},
			{
				id: node,
				name: row.title,
				provider: row.service,
				config: { model: row.models[0].model },
				input: [{ lane: 'questions', from: SOURCE }],
			},
			{
				id: 'response_answers_1',
				provider: 'response_answers',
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
function failureOf(provider: ProviderId, cause: { thrown: unknown } | { answer: string }): ModelFailure {
	const { title } = PROVIDERS[provider];
	if ('thrown' in cause) {
		if (isAuthRequiredRefusal(cause.thrown)) {
			const section = agentConnectionsSection(pipelineKeyOf(cause.thrown) || agentKeyOf(provider));
			return new ModelFailure(`Choose an ${title} connection for the agent.`, { retryable: false, billed: false, key: { state: 'missing', provider: title, section } });
		}
		const code = typeof cause.thrown === 'object' && cause.thrown !== null && 'code' in cause.thrown ? cause.thrown.code : undefined;
		if (typeof code === 'string') return new ModelFailure(messageOf(cause.thrown), { retryable: ENGINE_GONE_CODES.has(code), billed: false });
		return new ModelFailure(`The model pipeline stopped responding: ${messageOf(cause.thrown)}`, { retryable: true, billed: true });
	}
	if (PROVIDER_REFUSAL.test(cause.answer)) {
		return new ModelFailure(`${title} refused the key in the agent's connection.`, { retryable: true, billed: false, key: { state: 'rejected', provider: title, section: agentConnectionsSection(agentKeyOf(provider)) } });
	}
	return new ModelFailure(`The model provider failed: ${cause.answer}`, { retryable: !PROVIDER_BUSY.test(cause.answer), billed: true });
}

/** A failed turn's error, read as the session's policy needs it; `tokens` is what the provider billed before it failed. */
function failureOfError(error: AnswerError, provider: ProviderId, tokens: Tokens | undefined): ModelFailure {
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
function readAnswer(result: PIPELINE_RESULT, asked: ModelRequest['kind'], provider: ProviderId): ModelResponse {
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
	const { provider } = choice;
	const pipeline = modelPipeline(provider);
	const projectId = projectIdOf(provider);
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

// =============================================================================
// THE OFFERS
// =============================================================================

/**
 * Everything the picker shows, from one read of the user's agents. Read fresh every call.
 *
 * @returns One offer per provider.
 */
export async function readModelOffers(client: ClientGetter): Promise<ProviderOffer[]> {
	const c = client();
	if (!c) return [];
	const agents = await readAgents(c);
	return PROVIDER_IDS.map((provider) => {
		const row = PROVIDERS[provider];
		return { provider, title: row.title, connection: connectionOf(agents, provider), section: agentConnectionsSection(agentKeyOf(provider)), models: row.models };
	});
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

/** 'unknown' when the agents could not be read, or the provider's agent is not listed yet because it never ran. */
function connectionOf(agents: readonly AgentConnections[] | null, provider: ProviderId): ProviderOffer['connection'] {
	const node = agents?.find((agent) => agent.key === agentKeyOf(provider))?.nodes.find((n) => n.nodeId === nodeIdOf(provider));
	if (!node) return 'unknown';
	const { user, teams, org } = node.choices;
	return user || org || Object.values(teams ?? {}).some(Boolean) ? 'chosen' : 'missing';
}
