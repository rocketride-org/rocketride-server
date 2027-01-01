/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

import { randomUUID } from 'crypto';
import type { RocketRideClient } from '../src/client';

/**
 * The keyring connection an LLM node runs on: its credential type, the env
 * key that becomes its secret field, and its plain fields (Ollama's server
 * address, from the env host, with no key; for Gemini, a Google connection in
 * its `apiKey` credential mode, whose key is stored under that mode as
 * `apiKey.apikey`). A node's config carries neither a
 * key nor a server address (the converted schemas refuse both); it names the
 * connection instead (`"connection": "<name>"`).
 */
interface LLMConnection {
	type: string;
	secretFields: Record<string, string>;
	fields?: Record<string, unknown>;
}

/** The LLM node the chat pipeline uses, and the connection it needs. */
interface ChatLLM {
	component: { id: string; provider: string; config: Record<string, unknown>; input: Array<{ lane: string; from: string }> };
	connection: LLMConnection;
}

/**
 * Chooses the LLM node from the provider keys in the environment.
 *
 * Priority Order:
 * 1. OpenAI (ROCKETRIDE_OPENAI_KEY) - Uses GPT-5.5
 * 2. Anthropic (ROCKETRIDE_ANTHROPIC_KEY) - Uses Claude Sonnet 5.5
 * 3. Gemini (ROCKETRIDE_GEMINI_KEY) - Uses Gemini Helium
 * 4. Ollama (ROCKETRIDE_OLLAMA_HOST) - Uses local Ollama server
 *
 * A key never goes in the node's config: it becomes a keyring connection
 * ({@link connectChatLLM}) the node names.
 *
 * @returns The node and the connection it needs
 * @throws {Error} When no valid API keys are found in environment variables
 */
function chooseLLM(): ChatLLM {
	const openaiKey = process.env.ROCKETRIDE_OPENAI_KEY;
	const anthropicKey = process.env.ROCKETRIDE_ANTHROPIC_KEY;
	const geminiKey = process.env.ROCKETRIDE_GEMINI_KEY;
	const ollamaHost = process.env.ROCKETRIDE_OLLAMA_HOST;

	if (openaiKey) {
		return {
			component: { id: "llm_openai_1", provider: "rocketride.llm_openai", config: { model: "gpt-5.5" }, input: [{ lane: "questions", from: "chat_1" }] },
			connection: { type: "openai", secretFields: { apikey: openaiKey } },
		};
	}
	else if (anthropicKey) {
		return {
			component: { id: "llm_anthropic_1", provider: "rocketride.llm_anthropic", config: { model: "claude-sonnet-5-5" }, input: [{ lane: "questions", from: "chat_1" }] },
			connection: { type: "anthropic", secretFields: { apikey: anthropicKey } },
		};
	}
	else if (geminiKey) {
		return {
			component: { id: "llm_gemini_1", provider: "rocketride.llm_gemini", config: { model: "models/gemini-helium" }, input: [{ lane: "questions", from: "chat_1" }] },
			connection: { type: "google", secretFields: { "apiKey.apikey": geminiKey }, fields: { credentialMode: "apiKey" } },
		};
	}
	else if (ollamaHost) {
		return {
			component: { id: "llm_ollama_1", provider: "rocketride.llm_ollama", config: { model: "qwen3.8:latest" }, input: [{ lane: "questions", from: "chat_1" }] },
			connection: { type: "ollama", secretFields: {}, fields: { serverbase: ollamaHost } },
		};
	}
	else {
		throw new Error(
			"No LLM API key found. Please set one of the following environment variables:\n" +
			"- ROCKETRIDE_OPENAI_KEY (for OpenAI GPT-5.5)\n" +
			"- ROCKETRIDE_ANTHROPIC_KEY (for Anthropic Claude)\n" +
			"- ROCKETRIDE_GEMINI_KEY (for Google Gemini)\n" +
			"- ROCKETRIDE_OLLAMA_HOST (for Ollama)"
		);
	}
}

/**
 * Get the chat pipeline configuration.
 * 
 * This function creates the pipeline lazily on demand, avoiding the need
 * for LLM API keys to be present at module load time.
 *
 * @param connection - The connection the LLM node names, from {@link connectChatLLM}; none to show the pipeline without one
 * @returns Complete pipeline configuration for chat-based LLM interactions
 */
export function getChatPipeline(connection?: string) {
	const chosen = chooseLLM().component;
	const llmComponent = connection === undefined ? chosen : { ...chosen, config: { ...chosen.config, connection } };

	return {
		schema: 2,
		components: [
			{
				id: "chat_1",
				provider: "rocketride.chat",
				config: {
					hideForm: true,
					mode: "Source",
					type: "rocketride.chat"
				},
			},
			llmComponent,
			{
				id: "response_1",
				provider: "rocketride.response",
				config: { lanes: [] },
				input: [{ lane: "answers", from: llmComponent.id }]
			}
		],
		source: "chat_1",
		project_id: "8b866c3b-6c76-42d7-8091-301be3dce0f2"
	};
}

/** The connection {@link connectChatLLM} made: the name the LLM node gives, and its removal. */
export interface ChatLLMConnection {
	/** The name for the LLM node's `connection`. */
	connection: string;
	/** Removes the connection, rejecting when the removal fails. */
	disconnect: () => Promise<void>;
}

/**
 * Makes the chat pipeline's LLM node its connection: a keyring connection of
 * the caller's own, made from the env key under a name of its own, which the
 * node names ({@link getChatPipeline}). An Ollama connection holds the env
 * host as its server address and no key; Gemini's is a Google connection in
 * its `apiKey` mode. The connection's summary never
 * carries the key, and nothing here logs it.
 *
 * @param client - A connected client
 * @returns The connection's name and its removal
 */
export async function connectChatLLM(client: RocketRideClient): Promise<ChatLLMConnection> {
	const { connection } = chooseLLM();
	const name = `chat-test-${randomUUID().slice(0, 12)}`;
	const created = await client.credentials.create({
		type: connection.type,
		scope: 'user',
		name,
		secretFields: connection.secretFields,
		// Plain fields only where the type has some (Ollama's server address, Google's credential mode)
		...(connection.fields ? { fields: connection.fields } : {}),
	});
	// Teardown raises a removal that fails: a connection left in the developer's keyring is never hidden
	return {
		connection: name,
		disconnect: async () => {
			await client.credentials.delete(created.id);
		},
	};
}
