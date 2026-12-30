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
 * message answers it. For a connection the model names the node, the connection's type and the name the node
 * gives; the card says in the server's words why the name does not serve, and its button opens the connection
 * screen for that type and name. The agent never sees or asks for the key itself.
 */

import { cleanName, connectionSentence, usedConnection } from '../connections';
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

/**
 * A choice that answers nothing ("Something else", "Other", "I'll describe it"): pressing it would send those
 * words as the reply. It is left off the card, and the user types their own answer in the reply box. Only the
 * whole choice counts, so "Other languages" stays.
 */
const NO_ANSWER = /^(something else|others?|none of (these|the above)|not listed|(i['’]?ll|let me) (describe|type|explain)( it| that| my own)?)\s*[.…]*$/i;

/** The longest one choice may be, in characters. */
const MAX_CHOICE_CHARS = 80;

/** The longest a node's title may be, in characters, to stand on the card in place of its id. */
const MAX_TITLE_CHARS = 120;

/** What the model reads about asking the user, joined into the prompt with the toolkit. */
const INSTRUCTIONS = `## Asking the user

- When you need something only the user can give, such as a decision or a connection for a node, call ask_user, because the turn then ends with your question and their reply comes as the next message.
- When validate or a refused run says a node's connection cannot serve it, use kind "connection" with the node's id, its title, its connection type and the name it gives, because the chat then offers to add or open that connection. Never ask for a key, password or token itself.
- Give choices when the answer is one of a few, because each becomes a button. Every choice is a real answer: never offer one such as "Something else" or "Other", because the user can always type their own reply.`;

/** What the model reads about the tool. */
const DESCRIPTION = `Ask the user a question and end the turn. Their reply comes as the next message.

- question: what you need from them, in a sentence or two.
- kind: "question", or "connection" for a node whose connection the user must add or fix. Leave it out for a question.
- choices: for a question, up to ${MAX_CHOICES} short answers to offer as buttons.
- node: for kind "connection", the node's component id as the pipeline names it, such as llm_openai_1 (letters, digits, _ . and -, at most 64 characters).
- title: for kind "connection", the node's title as validate's credentials entry or the refusal gives it, such as Summarize; the card shows it in place of the id.
- type: for kind "connection", the connection type the node takes, as validate's credentials entry names it, such as openai: the lowercase id, not the label a save shows (credentials.types() lists them).
- name: for kind "connection", the connection name the node gives in its config; the type's standard name when it gives none.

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
	 * @param client - The host's client getter, for the connection types and the person's connections.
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
						kind: { type: 'string', enum: ['question', 'connection'], description: 'question, or connection for a node whose connection the user must add or fix' },
						choices: { type: 'array', items: { type: 'string' }, description: `Up to ${MAX_CHOICES} short answers to offer` },
						node: { type: 'string', description: 'For kind connection: the node that needs one, such as llm_openai_1' },
						title: { type: 'string', description: "For kind connection: the node's title as validate gives it, such as Summarize" },
						type: { type: 'string', description: 'For kind connection: the connection type the node takes, such as openai' },
						name: { type: 'string', description: "For kind connection: the connection name the node gives; the type's standard name when it gives none" },
					},
					required: ['question'],
					additionalProperties: false,
				},
				execute: (args) => this.ask(args),
			}),
		];
	}

	/** Keeps another toolkit's request (ask_sample's), which ends the turn the same way. */
	hold(request: NeedsInputRequest): void {
		if (this.request) throw new Error('You already asked the user this turn; wait for their reply.');
		this.request = request;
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
			// The node's title, shown on the card in place of its id; dropped when it is not one line of plain text
			const title = textArg(args, 'title');
			const shown = title && title.length <= MAX_TITLE_CHARS && !/[\r\n<>]/.test(title) ? { title } : {};
			this.request = { id, kind, question, node, ...shown, ...(await this.connectionOf(textArg(args, 'type'), args.name)) };
			return ASKED;
		}

		const choices = Array.isArray(args.choices) ? args.choices.filter((c): c is string => typeof c === 'string' && c.trim().length > 0).map((c) => c.trim()).filter((c) => !NO_ANSWER.test(c)) : [];
		if (choices.length > MAX_CHOICES || choices.some((c) => c.length > MAX_CHOICE_CHARS)) throw new Error(`Offer at most ${MAX_CHOICES} choices of up to ${MAX_CHOICE_CHARS} characters each.`);
		this.request = { id, kind, question, ...(choices.length ? { choices } : {}) };
		return ASKED;
	}

	/**
	 * The connection a request names: its type, the name (the type's standard name when none is given), and
	 * why it does not serve in the server's words, from the person's connections as the server lists them.
	 *
	 * @param type - The connection type the model named.
	 * @param given - The name the model gave, if any.
	 * @throws When the type is unknown, the name is not a connection name, or the types or connections cannot be read.
	 */
	private async connectionOf(type: string, given: unknown): Promise<Pick<NeedsInputRequest, 'type' | 'name' | 'text' | 'found'>> {
		const client = requireClient(this.client);
		const types = await client.credentials.types().catch((err: unknown) => {
			throw new Error(`Could not read the connection types: ${messageOf(err)}`);
		});
		const known = types.find((entry) => entry.type === type);
		if (!known) throw new Error(`For kind "connection", pass type: the connection type the node takes, as validate's credentials entry names it (credentials.types() lists every type).`);
		const name = given === undefined || given === '' ? known.standardName : cleanName(given);
		if (!name) throw new Error('For kind "connection", name must be a connection name: 1 to 64 letters, digits, spaces, -, _ and . characters.');
		const rows = await client.credentials.list().catch((err: unknown) => {
			throw new Error(`Could not read your connections: ${messageOf(err)}`);
		});
		const found = usedConnection(rows, type, name);
		return { type, name, text: connectionSentence(known.label, name, found), ...(found ? { found: true } : {}) };
	}
}
