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
 * connections: that is modelEngine.ts. This file has no runtime imports, so settings code in any
 * realm can read its defaults; the client's turn types come in as types only.
 */

import type { AssistantMessage, Message, StopReason, Tool } from 'rocketride';

import type { Tokens } from './usage';
import type { QuestionSpec } from './wave/plan';

// =============================================================================
// THE CHOICE
// =============================================================================

/** A provider: its chat node's name after `llm_` (`anthropic` for `llm_anthropic`). */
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

/** The model a conversation falls back to while Anthropic shows, and what the setting holds before any pick. */
export const DEFAULT_MODEL: ModelChoice = { provider: 'anthropic', model: 'claude-sonnet-5-5' };
/** DEFAULT_MODEL as the setting holds it. */
export const DEFAULT_MODEL_SETTING = modelSetting(DEFAULT_MODEL);

/**
 * Reads a stored choice, from a session file or the setting's `provider/model` text. Whether the
 * engine still has the provider and the model is the turn's to find out (modelAmong).
 *
 * @returns The choice, or undefined for anything else.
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

/** The user has to choose or fix the agent's connection before this model can answer. */
export interface KeyTrouble {
	readonly state: 'missing' | 'rejected';
	/** The provider, as the user knows it ("Anthropic"). */
	readonly provider: string;
	/** The Settings section where the agent's connection is chosen (its Agent Connections page). */
	readonly section: string;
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
			/** Ends with a user message, as the client's turn rules require. */
			readonly messages: readonly Message[];
			readonly tools: readonly Tool[];
	  }
	| { readonly kind: 'text'; readonly spec: QuestionSpec };

/**
 * What came back, read out of the client's Answer. Failures are not here: they throw ModelFailure,
 * so the send policy reads one error type.
 */
export type ModelResponse =
	/** A native turn: the message to send back as it is, why it stopped, and the provider's tokens when the engine gave them. */
	| { readonly kind: 'turn'; readonly message: AssistantMessage; readonly stop: StopReason; readonly tokens?: Tokens }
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

/** A model the picker offers: its id, as its node's `model` field names it, and its title. */
export interface ModelOffer {
	readonly model: string;
	readonly title: string;
}

/** A provider's models in the picker's order, and the one it starts on. */
export interface ModelList {
	readonly offers: readonly ModelOffer[];
	readonly default: string;
}

/**
 * The current models of each provider, by hand. The engine has the last word: a model shows only
 * while its node lists it, since the engine refuses any other (modelEngine.ts). A provider with no
 * row offers its node's own default model.
 */
export const CURRENT_MODELS: Readonly<Record<ProviderId, ModelList>> = {
	anthropic: {
		offers: [
			{ model: 'claude-fable-5-1', title: 'Claude Fable 5.1' },
			{ model: 'claude-opus-5-5', title: 'Claude Opus 5.5' },
			{ model: 'claude-opus-5', title: 'Claude Opus 5' },
			{ model: 'claude-sonnet-5-5', title: 'Claude Sonnet 5.5' },
			{ model: 'claude-haiku-5-5', title: 'Claude Haiku 5.5' },
		],
		default: 'claude-sonnet-5-5',
	},
	openai: {
		offers: [
			{ model: 'gpt-6-astra', title: 'GPT-6 Astra' },
			{ model: 'gpt-6.1-sol', title: 'GPT-6.1 Sol' },
			{ model: 'gpt-6-sol', title: 'GPT-6 Sol' },
			{ model: 'gpt-6-luna', title: 'GPT-6 Luna' },
			{ model: 'gpt-5.4', title: 'GPT-5.4' },
			{ model: 'gpt-5.4-mini', title: 'GPT-5.4 mini' },
		],
		default: 'gpt-6.1-sol',
	},
	gemini: {
		offers: [
			{ model: 'models/gemini-3.1-pro-preview', title: 'Gemini 3.1 Pro' },
			{ model: 'models/gemini-3-flash-preview', title: 'Gemini 3 Flash' },
			{ model: 'models/gemini-3.1-flash-lite-preview', title: 'Gemini 3.1 Flash Lite' },
		],
		default: 'models/gemini-3.1-pro-preview',
	},
	mistral: {
		offers: [
			{ model: 'mistral-large-2512', title: 'Mistral Large 3' },
			{ model: 'mistral-medium-2508', title: 'Mistral Medium 3.1' },
			{ model: 'magistral-medium-2509', title: 'Magistral Medium 1.2' },
			{ model: 'devstral-2512', title: 'Devstral 2' },
			{ model: 'mistral-small-2506', title: 'Mistral Small 3.2' },
		],
		default: 'mistral-large-2512',
	},
	xai: {
		offers: [
			{ model: 'grok-4-1-fast-reasoning', title: 'Grok 4.1 Fast' },
			{ model: 'grok-4-1-fast-non-reasoning', title: 'Grok 4.1 Fast Non-Reasoning' },
			{ model: 'grok-code-fast-1', title: 'Grok Code Fast 1' },
			{ model: 'grok-4-0709', title: 'Grok 4' },
		],
		default: 'grok-4-1-fast-reasoning',
	},
	qwen: {
		offers: [
			{ model: 'qwen3.7-max', title: 'Qwen3.7 Max' },
			{ model: 'qwen3.7-plus', title: 'Qwen3.7 Plus' },
			{ model: 'qwen3.6-flash', title: 'Qwen3.6 Flash' },
		],
		default: 'qwen3.7-plus',
	},
	deepseek: {
		offers: [
			{ model: 'deepseek-chat', title: 'DeepSeek Chat' },
			{ model: 'deepseek-reasoner', title: 'DeepSeek Reasoner' },
		],
		default: 'deepseek-chat',
	},
	perplexity: {
		offers: [
			{ model: 'sonar-pro', title: 'Sonar Pro' },
			{ model: 'sonar', title: 'Sonar' },
			{ model: 'sonar-reasoning-pro', title: 'Sonar Reasoning Pro' },
		],
		default: 'sonar-pro',
	},
	nebius: {
		offers: [
			{ model: 'meta-llama/Llama-3.3-70B-Instruct', title: 'Llama 3.3 70B' },
			{ model: 'Qwen/Qwen3-235B-A22B', title: 'Qwen3 235B' },
			{ model: 'deepseek-ai/DeepSeek-V3', title: 'DeepSeek V3' },
		],
		default: 'meta-llama/Llama-3.3-70B-Instruct',
	},
};

/**
 * The models a provider takes: the ones it offers, with the one it starts on, or any name the user
 * types (OpenAI-compatible, whose server is the user's own).
 */
export type ProviderModels = ({ readonly kind: 'listed' } & ModelList) | { readonly kind: 'typed' };

/** An LLM provider the agent can ask: a chat node that takes a connection, as the engine describes it. */
export interface Provider {
	readonly id: ProviderId;
	/** As the user knows it ("Anthropic"): its node's title. */
	readonly title: string;
	/** The credential type of the connections it runs on. */
	readonly credentialType: string;
	readonly models: ProviderModels;
}

/** Whether the provider offers the model, as telemetry needs: a typed name is the user's own text. */
export function listsModel(provider: Provider, model: string): boolean {
	return provider.models.kind === 'listed' && provider.models.offers.some((offer) => offer.model === model);
}

/**
 * The model a turn asks among the providers the user can reach: the first of `wanted` whose provider
 * shows and takes it, else DEFAULT_MODEL while Anthropic shows, else the first provider that lists
 * models, at its default.
 *
 * @param providers - The providers the user can reach, in the picker's order.
 * @param wanted - The conversation's own model, then the user's last pick.
 * @returns The model, or undefined when no provider that lists models shows.
 */
export function modelAmong(providers: readonly Provider[], wanted: ReadonlyArray<ModelChoice | undefined>): ModelChoice | undefined {
	const takes = (choice: ModelChoice): boolean => providers.some((provider) => provider.id === choice.provider && (provider.models.kind === 'typed' || listsModel(provider, choice.model)));
	const taken = [...wanted, DEFAULT_MODEL].find((choice) => choice !== undefined && takes(choice));
	if (taken) return taken;
	for (const { id, models } of providers) if (models.kind === 'listed') return { provider: id, model: models.default };
	return undefined;
}

/** What the picker shows of a provider the user can reach. */
export interface ProviderOffer extends Provider {
	/** Whether the user chose a connection for the provider's agent. 'unknown': it could not be read; the turn finds out. */
	readonly connection: 'chosen' | 'missing' | 'unknown';
	/** Where the picker's connection link goes: the agent's Agent Connections page. */
	readonly section: string;
}
