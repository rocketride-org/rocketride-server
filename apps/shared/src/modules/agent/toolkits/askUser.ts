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
// ASK USER — ask_user ends the turn with a question for the user
// =============================================================================

/**
 * `ask_user`: the model asks the user something no tool can answer (a decision, a connection a node needs).
 * The turn ends after that wave with the question as its answer and outcome needs_input; the user's next
 * message answers it. A connection is chosen by the user in Agent Connections, so the card's button opens
 * Settings there: at the pipeline's own page when the model names an agent Agent Connections lists, else at
 * the landing. The agent never sees or asks for the key itself.
 */

import { connectionsSectionOf } from '../../../tools/pipelines/authRequired';
import { AgentTool, AgentToolkit } from '../tools';
import type { NeedsInputRequest } from '../turn';
import { messageOf, requireClient, textArg, type ClientGetter } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/**
 * The shape of the node a connection request names: a component id (letters, digits, `_`, `.` and `-`,
 * 1 to 64 characters, such as llm_openai_1). The card shows it, so free text from the model never does.
 */
const NODE_ID = /^[A-Za-z0-9_.-]{1,64}$/;

/** The most choices a question offers. */
const MAX_CHOICES = 4;

/** The longest one choice may be, in characters. */
const MAX_CHOICE_CHARS = 80;

/** What the model reads about asking the user, joined into the prompt with the toolkit. */
const INSTRUCTIONS = `## Asking the user

- When you need something only the user can give, such as a decision or a connection for a node, call ask_user, because the turn then ends with your question and their reply comes as the next message.
- When a node has no usable connection (validate reports it unbound or insufficient), use kind "connection" with the node's id, because the chat then offers to open Agent Connections, where the user chooses one. Never ask for a key or password itself.
- Give choices when the answer is one of a few, because each becomes a button.`;

/** What the model reads about the tool. */
const DESCRIPTION = `Ask the user a question and end the turn. Their reply comes as the next message.

- question: what you need from them, in a sentence or two.
- kind: "question" (default) or "connection" for a node they must choose a connection for in Agent Connections.
- choices: for a question, up to ${MAX_CHOICES} short answers to offer as buttons.
- node: for kind "connection", the node's component id as the pipeline names it, such as llm_openai_1 (letters, digits, _ . and -, at most 64 characters).
- agent: for kind "connection", optional: the pipeline's agent key (agentKey) as rocketride_client's credentials.overview() lists it among its uses, so the button opens that pipeline's own page.

Call it alone or last in a step, because nothing after it in the turn runs.`;

const ASKED = 'Asked the user. The turn ends here; their reply comes as the next message.';

// =============================================================================
// TOOLKIT
// =============================================================================

/** The ask_user toolkit. One per run: it keeps the run's one question. */
export class AskUserToolkit extends AgentToolkit {
	readonly name = 'ask-user';
	readonly instructions = INSTRUCTIONS;

	/** The run's question once ask_user has asked it. */
	request: NeedsInputRequest | null = null;

	/**
	 * @param client - The host's client getter, for the agents Agent Connections lists.
	 */
	constructor(private readonly client: ClientGetter) {
		super();
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: 'ask_user',
				description: DESCRIPTION,
				parameters: {
					type: 'object',
					properties: {
						question: { type: 'string', description: 'What you need from the user' },
						kind: { type: 'string', enum: ['question', 'connection'], description: 'question (default) or connection' },
						choices: { type: 'array', items: { type: 'string' }, description: `Up to ${MAX_CHOICES} short answers to offer` },
						node: { type: 'string', description: 'For kind connection: the node that needs one, such as llm_openai_1' },
						agent: { type: 'string', description: "For kind connection, optional: the pipeline's agent key (agentKey) as credentials.overview() lists it among its uses" },
					},
					required: ['question'],
					additionalProperties: false,
				},
				execute: (args) => this.ask(args),
			}),
		];
	}

	/**
	 * Keeps the question, which ends the turn after this wave.
	 *
	 * @throws When the arguments are wrong, or the run already asked; the message says how to fix it.
	 */
	private async ask(args: Record<string, unknown>): Promise<string> {
		if (this.request) throw new Error('You already asked the user this turn; wait for their reply.');
		const question = textArg(args, 'question');
		if (!question) throw new Error('Pass question: what you need from the user.');
		const kind = args.kind ?? 'question';
		if (kind !== 'question' && kind !== 'connection') throw new Error('kind must be "question" or "connection".');
		const id = crypto.randomUUID().slice(0, 8);

		if (kind === 'connection') {
			const node = textArg(args, 'node');
			if (!NODE_ID.test(node)) throw new Error('For kind "connection", pass node: the component id of the node that needs one, as the pipeline names it, such as llm_openai_1 (letters, digits, _ . and -, at most 64 characters).');
			const section = connectionsSectionOf(await this.listedAgent(textArg(args, 'agent')));
			this.request = { id, kind, question, node, section };
			return ASKED;
		}

		const choices = Array.isArray(args.choices) ? args.choices.filter((c): c is string => typeof c === 'string' && c.trim().length > 0).map((c) => c.trim()) : [];
		if (choices.length > MAX_CHOICES || choices.some((c) => c.length > MAX_CHOICE_CHARS)) throw new Error(`Offer at most ${MAX_CHOICES} choices of up to ${MAX_CHOICE_CHARS} characters each.`);
		this.request = { id, kind, question, ...(choices.length ? { choices } : {}) };
		return ASKED;
	}

	/**
	 * The agent key the model named, when Agent Connections lists it, so the button opens a page that exists;
	 * '' for none named, one not listed, or a list that cannot be read (the button then opens the landing).
	 */
	private async listedAgent(key: string): Promise<string> {
		if (!key) return '';
		try {
			return (await requireClient(this.client).credentials.overview()).uses.some((use) => use.agentKey === key) ? key : '';
		} catch (err) {
			console.log(`[agent] could not read the agents Agent Connections lists: ${messageOf(err)}`);
			return '';
		}
	}
}
